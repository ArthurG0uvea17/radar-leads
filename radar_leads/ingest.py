"""Ingestão: RawBusiness -> normalização -> dedupe -> insert/mescla -> contatos e source_record."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from radar_leads.config import DedupeCfg
from radar_leads.db.repo import Repo
from radar_leads.inspection.classify import nao_e_site_proprio, rede_do_host
from radar_leads.inspection.extractors import rede_de_url
from radar_leads.models import NormalizedBusiness, RawBusiness
from radar_leads.normalize.address import (
    email_de_contador,
    normalizar_cidade,
    normalizar_email,
    normalizar_endereco,
    normalizar_url,
)
from radar_leads.normalize.dedupe import CAMADAS_CANDIDATO, NOME_FRACO, Match, encontrar_duplicata, mesclar
from radar_leads.normalize.names import limpar_nome_maps, nome_exibicao, normalizar_nome, remover_cpf
from radar_leads.normalize.phone import normalizar_telefone, split_telefones


@dataclass(frozen=True)
class IngestResult:
    business_id: int
    novo: bool
    camada: str | None  # como foi casado (None = novo ou mesmo registro da mesma fonte)
    similaridade: float | None = None  # casamento por nome: token_sort_ratio
    candidato: bool = False  # casamento por nome abaixo de `limiar_nome_aplicar`: nada foi aplicado (D-035)
    motivo: str | None = None  # candidato: por que não aplicou (D-037)


def normalizar_cnpj(cnpj: str | None) -> str | None:
    d = re.sub(r"\D", "", cnpj or "")
    return d if len(d) == 14 else None


def separar_site(url: str | None) -> tuple[str | None, dict[str, str], list[str]]:
    """(site próprio, redes, WhatsApp) a partir do "site" informado pela fonte. Instagram, Linktree, wa.me e agenda
    online nunca são site do negócio: viram rede, contato de WhatsApp ou "agendamento" (D-033)."""
    if not url or not nao_e_site_proprio(url):
        return url, {}, []
    rede = rede_do_host(url)
    if rede == "whatsapp":
        return None, {}, [f"+{d}" for d in re.findall(r"\d{10,15}", url)]
    if rede is None:
        return None, {"agendamento": url}, []
    perfil = rede_de_url(url)
    return None, {rede: perfil[1] if perfil else url}, []


def normalizar(raw: RawBusiness, *, regiao_telefone: str = "BR", ddd_padrao: str | None = None) -> NormalizedBusiness:
    nome = nome_exibicao(remover_cpf(raw.nome) or raw.nome.strip())
    telefones = []
    vistos: set[str] = set()
    for bruto in raw.telefones:
        for parte in split_telefones(bruto):
            p = normalizar_telefone(parte, regiao_telefone, ddd_padrao)
            if p and p.e164 not in vistos:
                vistos.add(p.e164)
                telefones.append(p)
    emails = list(dict.fromkeys(e for e in (normalizar_email(x) for x in raw.emails) if e))
    return NormalizedBusiness(
        raw=raw,
        nome=nome,
        nome_normalizado=normalizar_nome(nome),
        cidade=raw.cidade.strip() if raw.cidade else None,
        cidade_normalizada=normalizar_cidade(raw.cidade),
        telefones=telefones,
        emails=emails,
        site_url=separar_site(normalizar_url(raw.site_url))[0],
        cnpj=normalizar_cnpj(raw.cnpj),
    )


def _campos(n: NormalizedBusiness, redes: dict[str, str]) -> dict[str, Any]:
    r = n.raw
    return {
        "nome": n.nome,
        "nome_normalizado": n.nome_normalizado,
        "razao_social": remover_cpf(r.razao_social),
        "categoria": r.categoria,
        "cidade": n.cidade,
        "cidade_normalizada": n.cidade_normalizada,
        "regiao": r.regiao,
        "pais": r.pais,
        "endereco": r.endereco,
        "lat": r.lat,
        "lon": r.lon,
        "email": next((e for e in n.emails if not email_de_contador(e)), None),  # contador não é contato (D-028)
        "site_url": n.site_url,
        "redes": redes,
        "cnpj": n.cnpj,
        "tipo_pessoa": r.tipo_pessoa,
        "data_abertura": r.data_abertura,
    }


def preparar(raw: RawBusiness, dedupe_cfg: DedupeCfg) -> RawBusiness:
    """Fonte do Maps: nome sem a propaganda para casar e exibir; o original fica no payload (D-036)."""
    if raw.fonte not in dedupe_cfg.fontes_mapa:
        return raw
    return raw.model_copy(update={
        "nome": limpar_nome_maps(raw.nome, raw.cidade),
        "payload_resumido": {**raw.payload_resumido, "nome_maps": raw.payload_resumido.get("nome_maps") or raw.nome},
    })


def casar(repo: Repo, raw: RawBusiness, n: NormalizedBusiness, dedupe_cfg: DedupeCfg,
          ignorar: Collection[int] = ()) -> Match | None:
    """Procura o negócio já cadastrado (CNPJ, telefone, nome). `ignorar`: ids fora da busca (o próprio registro
    quando se recasa um negócio que já está no banco)."""
    por_tel = []
    for p in n.telefones:
        donos = [c for c in repo.find_by_phone(p.e164) if c.id not in ignorar]
        if len(donos) < dedupe_cfg.telefone_compartilhado_min:  # mesmo critério de contact_usage, sem os ignorados
            por_tel.extend(donos)
    por_cnpj = repo.find_by_cnpj(n.cnpj) if n.cnpj else None
    m = encontrar_duplicata(
        cnpj=n.cnpj,
        nome_normalizado=n.nome_normalizado,
        endereco_normalizado=normalizar_endereco(raw.endereco),
        por_cnpj=por_cnpj if por_cnpj and por_cnpj.id not in ignorar else None,
        por_telefone=por_tel,
        mesma_cidade=[c for c in repo.find_by_city(n.cidade_normalizada) if c.id not in ignorar],
        cfg=dedupe_cfg,
        modo_mapa=raw.fonte in dedupe_cfg.fontes_mapa,
        cidade_normalizada=n.cidade_normalizada,
        endereco=raw.endereco,
        categoria=raw.categoria,
    )
    if m and repo.par_recusado(raw.fonte, raw.id_externo, m.business_id):
        return None  # o usuário já recusou este par: fica separado e não é proposto de novo (D-041)
    return m


def e_candidato(m: Match | None, dedupe_cfg: DedupeCfg) -> bool:
    """Parece o mesmo negócio, mas não o bastante para aplicar (D-035, D-037, D-043)."""
    return bool(m and (m.camada in CAMADAS_CANDIDATO
                       or (m.camada == "nome_cidade" and (m.similaridade or 0) < dedupe_cfg.limiar_nome_aplicar)))


def ingest(
    repo: Repo,
    raw: RawBusiness,
    dedupe_cfg: DedupeCfg,
    *,
    regiao_telefone: str = "BR",
    ddd_padrao: str | None = None,
    destino: int | None = None,
    separado: bool = False,
    similaridade: float | None = None,
) -> IngestResult:
    """`destino`: candidato confirmado pelo usuário, mescla neste negócio sem procurar (camada "confirmado").
    `separado`: candidato recusado, entra como negócio próprio sem procurar. `similaridade`: a do candidato."""
    original = raw
    raw = preparar(raw, dedupe_cfg)
    n = normalizar(raw, regiao_telefone=regiao_telefone, ddd_padrao=ddd_padrao)
    _site, redes_do_site, wa_do_site = separar_site(normalizar_url(raw.site_url))
    redes = {**redes_do_site, **{k: v for k, v in raw.redes.items() if v}}
    campos = _campos(n, redes)
    nome_fraco = raw.payload_resumido.get("nome_origem") == NOME_FRACO

    bid = repo.business_by_source(raw.fonte, raw.id_externo)
    camada: str | None = None
    m = None
    if bid is None and destino is not None:
        bid, camada = destino, "confirmado"
    elif bid is None and not separado:
        m = casar(repo, raw, n, dedupe_cfg)
        if m and e_candidato(m, dedupe_cfg):
            # Parece o mesmo negócio, mas não o bastante para mexer no cadastro: fica como candidato para o usuário
            # conferir. Nada é aplicado (site, telefone, redes) e a fonte não é ligada ao negócio (D-035, D-037).
            # O registro inteiro fica guardado: se não for o mesmo negócio, entra como novo sem nova consulta paga.
            motivo = m.motivo or f"nome abaixo de {dedupe_cfg.limiar_nome_aplicar:g}"
            dados = {"site": raw.site_url, "telefones": [p.e164 for p in n.telefones], "redes": redes,
                     "endereco": raw.endereco, "categoria": raw.categoria, "motivo": motivo,
                     "similaridade_endereco": m.similaridade_endereco, "registro": original.model_dump(mode="json")}
            repo.upsert_candidato(m.business_id, raw.fonte, raw.id_externo, original.nome, m.similaridade, dados)
            return IngestResult(m.business_id, False, m.camada, m.similaridade, candidato=True, motivo=motivo)
        if m:
            bid, camada = m.business_id, m.camada

    novo = bid is None
    if bid is None:
        campos["primeira_fonte"] = raw.fonte
        campos["telefone_e164"] = n.telefones[0].e164 if n.telefones else None
        origem = {k: raw.fonte for k, v in campos.items()
                  if v not in (None, "", {}) and k not in ("nome_normalizado", "primeira_fonte")}
        if nome_fraco:
            origem["nome"] = f"{raw.fonte}:{NOME_FRACO}"
        bid = repo.insert_business(campos, origem)
    else:
        existente = repo.get_business(bid) or {}
        upd, origem = mesclar(existente, campos, raw.fonte, existente.get("origem_campos") or {},
                              nome_fraco=nome_fraco)
        if "nome" in upd:
            upd["nome_normalizado"] = normalizar_nome(upd["nome"])
        repo.update_business(bid, upd, origem)

    for p in n.telefones:
        repo.add_contact(bid, "telefone", p.e164, raw.fonte, p.movel)
    for bruto in [*raw.whatsapp, *wa_do_site]:
        w = normalizar_telefone(bruto, regiao_telefone, ddd_padrao)
        if w:
            repo.add_contact(bid, "telefone", w.e164, raw.fonte, w.movel)
            repo.add_contact(bid, "whatsapp", w.e164, raw.fonte, w.movel)
    for e in n.emails:
        repo.add_contact(bid, "email", e, raw.fonte)
    if n.site_url:
        repo.add_contact(bid, "site", n.site_url, raw.fonte)
    for rede, url in redes.items():
        if url:
            repo.add_contact(bid, "rede", f"{rede}:{url}", raw.fonte)

    payload = dict(raw.payload_resumido)
    if raw.avaliacao is not None:
        payload["avaliacao"] = raw.avaliacao
        payload["num_avaliacoes"] = raw.num_avaliacoes
    sim = m.similaridade if camada and m else similaridade if camada == "confirmado" else None
    if camada:  # como esta fonte foi ligada ao negócio (para conferência)
        payload["casamento"] = {"camada": camada, "similaridade": round(sim, 1) if sim is not None else None}
    elif not novo and (ant := repo.source_payloads(bid).get(raw.fonte, {}).get("casamento")):
        payload["casamento"] = ant  # re-leitura do mesmo registro: mantém como foi casado da 1ª vez
    repo.upsert_source_record(bid, raw.fonte, raw.id_externo, payload)
    return IngestResult(bid, novo, camada, sim)
