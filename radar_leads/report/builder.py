"""Relatório diário (HTML + Markdown): top leads novos, motivos do score, contatos e rascunhos."""

from __future__ import annotations

import contextlib
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import phonenumbers
from jinja2 import Environment, FileSystemLoader, select_autoescape

from radar_leads.config import CANAIS, Config
from radar_leads.db.repo import Repo, _row
from radar_leads.inspection.classify import nao_e_site_proprio
from radar_leads.normalize.address import dominio_email, email_de_contador, host, provedor_com_erro
from radar_leads.normalize.pessoa import parece_nome_de_pessoa
from radar_leads.normalize.phone import digitos_whatsapp
from radar_leads.report.drafts import NOMES_IDIOMA, assinatura_completa
from radar_leads.report.drafts import rascunho as escrever_rascunho
from radar_leads.report.grandes import GrandesERedes
from radar_leads.report.oportunidades import analisar
from radar_leads.report.publico import (
    AVISO_MEI,
    PESSOA_FISICA,
    e_pessoa_fisica,
    lead_publico_de_mei,
    visao_publica_completa,
)
from radar_leads.scoring import ROTULOS
from radar_leads.scoring.scorer import FONTES_SEM_VERIFICACAO_DE_SITE

TEMPLATES = Path(__file__).parent / "templates"
ROTULO_CLASSE = {
    "sem_site": "Sem site encontrado", "so_rede_social": "Só rede social",
    "plataforma_agendamento": "Só plataforma de agendamento",
    "construtor_gratuito": "Construtor gratuito", "site_real": "Site próprio", "site_quebrado": "Site quebrado",
}
ROTULO_NAO_VERIFICADO = "Site não verificado (só CNPJ)"
# Privacidade por país (D-048): aviso de risco, não aconselhamento jurídico.
AVISO_JURIDICO = "Aviso de risco, não aconselhamento jurídico: confira a regra do país antes de abordar."
CHECAR_REGRA_LOCAL = "checar regra local antes de abordar"
AVISO_SEM_PERFIL = "País sem perfil de privacidade cadastrado: checar a regra local antes de qualquer contato."


def privacidade_do_pais(cfg: Config, pais: str | None) -> tuple[str, str, str, list[str]]:
    """(chave, rótulo, aviso, canais a checar) do perfil do país. Sem perfil: todos os canais marcados."""
    chave, perfil = cfg.perfil_privacidade(pais)
    if perfil is None:
        return chave, chave, AVISO_SEM_PERFIL, list(CANAIS)
    return chave, perfil.rotulo, perfil.aviso, list(perfil.canais_checar)


@dataclass
class Selecao:
    leads: list[dict[str, Any]] = field(default_factory=list)
    omitidos_pessoa_fisica: int = 0
    omitidos_nome_de_pessoa: int = 0  # já contados em omitidos_pessoa_fisica: sem CNPJ, nome de pessoa (D-039)
    fora_do_alvo: int = 0
    suprimidos: int = 0
    sem_contato: int = 0
    candidatos: int = 0
    grandes_e_redes: list[tuple[str, str]] = field(default_factory=list)  # (nome, motivo) fora do relatório (D-021)
    elegiveis: int = 0  # passaram em todos os filtros; o relatório mostra os `top_n` primeiros
    mei_com_canal_publico: int = 0  # MEI/EI entre os elegíveis, só com o canal público (D-044)


def _fmt_tel(e164: str | None) -> str | None:
    if not e164:
        return None
    try:
        n = phonenumbers.parse(e164, None)
        fmt = phonenumbers.PhoneNumberFormat.NATIONAL if e164.startswith("+55") else \
            phonenumbers.PhoneNumberFormat.INTERNATIONAL
        return phonenumbers.format_number(n, fmt)
    except phonenumbers.NumberParseException:
        return e164


def suprimido(repo: Repo, b: dict[str, Any], sets: dict[str, set[str]]) -> bool:
    if b.get("cnpj") and b["cnpj"] in sets["cnpj"]:
        return True
    dominios = {host(b.get("site_url")), dominio_email(b.get("email"))}
    for c in repo.contacts(b["id"]):
        if c["tipo"] in ("telefone", "whatsapp") and c["valor"] in sets["telefone"]:
            return True
        if c["tipo"] == "email":
            if c["valor"] in sets["email"]:
                return True
            dominios.add(dominio_email(c["valor"]))
        if c["tipo"] == "site":
            dominios.add(host(c["valor"]))
    return bool({d for d in dominios if d} & sets["dominio"])


def tem_contato(repo: Repo, b: dict[str, Any]) -> bool:
    """Telefone próprio, e-mail ou WhatsApp. Telefone compartilhado (contador) não conta (D-010)."""
    if b.get("telefone_e164") or b.get("email"):
        return True
    return bool((repo.latest_inspection(b["id"]) or {}).get("whatsapp"))


def sinais_reais_de_contato(b: dict[str, Any]) -> int:
    """Desempate de nota (D-032): telefone válido + e-mail do próprio negócio (não de contador, sem domínio
    digitado errado). O contato principal já vem sem os compartilhados (D-010)."""
    n = 0
    tel = b.get("telefone_e164")
    if tel:
        with contextlib.suppress(phonenumbers.NumberParseException):
            n += phonenumbers.is_valid_number(phonenumbers.parse(tel, None))
    email = b.get("email")
    if email and not email_de_contador(email) and provedor_com_erro(dominio_email(email)) is None:
        n += 1
    return n


def chave_de_ordem(b: dict[str, Any]) -> tuple[float, int, int]:
    """Nota maior primeiro; empate: mais sinais reais de contato; depois o id (D-032)."""
    score = b.get("score")
    return (-(score if score is not None else float("-inf")), -sinais_reais_de_contato(b), b["id"])


def site_nao_verificado(insp: dict[str, Any], fontes: list[str]) -> bool:
    """Sem site e só o CNPJ conhece o negócio: ninguém procurou o site (D-031)."""
    return insp.get("classe_site") == "sem_site" and bool(fontes) and set(fontes) <= FONTES_SEM_VERIFICACAO_DE_SITE


def carregar_candidatos(con: sqlite3.Connection, *, incluir_reportados: bool,
                        status: tuple[str, ...] = ("novo",)) -> list[dict[str, Any]]:
    ph = ", ".join("?" for _ in status)
    sql = (
        "SELECT b.*, ls.status, ls.reportado_em, s.score, s.breakdown, s.versao_config"
        " FROM businesses b JOIN leads_status ls ON ls.business_id = b.id"
        " JOIN scores s ON s.id = (SELECT id FROM scores WHERE business_id = b.id"
        "                          ORDER BY calculado_em DESC, id DESC LIMIT 1)"
        f" WHERE ls.status IN ({ph})"
    )
    if not incluir_reportados:
        sql += " AND ls.reportado_em IS NULL"
    return sorted((_row(r) for r in con.execute(sql, status)), key=chave_de_ordem)  # type: ignore[arg-type]


CLASSES_COM_SITE = ("site_real", "construtor_gratuito", "site_quebrado")


def site_exibido(b: dict[str, Any], insp: dict[str, Any]) -> str | None:
    """URL inspecionada só quando há site; senão, o que a fonte informou. Palpite que falhou não aparece."""
    if insp.get("classe_site") in CLASSES_COM_SITE:
        return insp.get("url_final") or insp.get("url_testada") or b.get("site_url")
    site = b.get("site_url")
    return None if nao_e_site_proprio(site) else site  # Instagram, Linktree, agenda online: não é site (D-033)


def avisos_de_contato(repo: Repo, b: dict[str, Any]) -> list[str]:
    avisos = []
    dom = dominio_email(b.get("email"))
    certo = provedor_com_erro(dom)
    if certo:
        avisos.append(f"o domínio do e-mail parece erro de digitação ({dom} → {certo}?); confira antes de usar")
    if any(c["tipo"] == "email" and email_de_contador(c["valor"]) for c in repo.contacts(b["id"])):
        avisos.append("um e-mail do cadastro parece ser do escritório de contabilidade e não foi usado (D-028)")
    return avisos


def montar_lead(repo: Repo, b: dict[str, Any], cfg: Config) -> dict[str, Any]:
    insp = repo.latest_inspection(b["id"]) or {}
    fontes, payloads = repo.sources_of(b["id"]), repo.source_payloads(b["id"])
    mei = e_pessoa_fisica(b)
    if mei:  # D-044: daqui em diante só o público; nada do cadastro do CNPJ chega ao lead nem ao rascunho, nem a
        # origem: o rascunho diz "no Google Maps" e a nota e os motivos são refeitos sem o e-mail e a abertura
        v = visao_publica_completa(repo, b, insp, cfg)
        b, insp, fontes, payloads = v.negocio, v.inspecao, v.fontes, v.payloads
    pais = (b.get("pais") or "BR").upper()
    exterior = pais != "BR"
    op = analisar(b, insp, payloads, cfg, repo.latest_pagespeed(b["id"]))  # rótulo à parte: não mexe na nota (D-042)
    # o rascunho cita o fato medido da oportunidade, mesmo com a oportunidade escondida do relatório (D-047), no
    # idioma do país; idioma ainda sem textos sai em inglês (D-048)
    idioma_pais = cfg.pais(pais).idioma
    idioma, rascunho = escrever_rascunho(idioma_pais, b, op, fontes, cfg.remetente)
    perfil, perfil_rotulo, perfil_aviso, checar = privacidade_do_pais(cfg, pais)
    nao_verif = site_nao_verificado(insp, fontes)
    sem_tipo = tipo_nao_verificado(repo, b, cfg)
    whats = insp.get("whatsapp")
    cat = b.get("categoria")
    return {
        "id": b["id"],
        "nome": b["nome"],
        "categoria": cat,
        "categoria_rotulo": cfg.categorias[cat].rotulo if cat in cfg.categorias else (cat or "-"),
        "cidade": b.get("cidade"),
        "regiao": b.get("regiao"),
        "pais": b.get("pais"),
        "endereco": b.get("endereco"),
        "telefone": _fmt_tel(b.get("telefone_e164")),
        "telefone_e164": b.get("telefone_e164"),
        "whatsapp": _fmt_tel(whats),
        "whatsapp_origem": insp.get("whatsapp_origem"),
        "whatsapp_link": (f"https://wa.me/{digitos_whatsapp(whats)}?text={quote(rascunho)}" if whats else None),
        "email": b.get("email"),
        "site": site_exibido(b, insp),
        # MEI: os avisos de contato olham o e-mail do cadastro, então saem; fica só o aviso de negócio individual
        "avisos": [AVISO_MEI] if mei else avisos_de_contato(repo, b) + [AVISO_TIPO_NAO_VERIFICADO] * sem_tipo,
        "mei_publico": mei,
        "tipo_nao_verificado": sem_tipo,
        "redes": {**(b.get("redes") or {}), **(insp.get("redes") or {})},
        "classe_site": insp.get("classe_site"),
        "classe_rotulo": (ROTULO_NAO_VERIFICADO if nao_verif
                          else ROTULO_CLASSE.get(insp.get("classe_site") or "", "Não inspecionado")),
        "confianca": "baixa" if nao_verif else insp.get("confianca"),
        "tecnologia": insp.get("tecnologia"),
        "score": b.get("score"),
        "motivos": [(ROTULOS.get(k, k), v) for k, v in sorted((b.get("breakdown") or {}).items(),
                                                               key=lambda kv: -abs(kv[1]))],
        "fontes": fontes,
        "tipo_pessoa": b.get("tipo_pessoa"),
        "abertura": rotulo_abertura(b.get("data_abertura")),
        "oportunidade_principal": op.principal.tipo,
        "oportunidade_rotulo": op.principal.rotulo,
        "oportunidade_motivo": op.principal.motivo,
        "oportunidades_secundarias": [{"tipo": o.tipo, "rotulo": o.rotulo, "motivo": o.motivo}
                                      for o in op.secundarias],
        "exterior": exterior,
        "privacidade": perfil,
        "privacidade_rotulo": perfil_rotulo,
        "privacidade_aviso": perfil_aviso,
        "checar": checar,  # canais marcados "checar regra local antes de abordar" (D-048)
        "rascunho": rascunho,
        "idioma": idioma,
        "idioma_rotulo": NOMES_IDIOMA.get(idioma, idioma),
        "idioma_sem_traducao": NOMES_IDIOMA.get(idioma_pais, idioma_pais) if idioma_pais != idioma else None,
    }


def rotulo_abertura(data_iso: str | None, hoje: date | None = None) -> str | None:
    """"aberta em 10/03/2025 (há 8 meses)". Só o CNPJ informa a data de abertura (D-022)."""
    try:
        d = date.fromisoformat((data_iso or "")[:10])
    except ValueError:
        return None
    hoje = hoje or date.today()
    meses = (hoje.year - d.year) * 12 + hoje.month - d.month - (hoje.day < d.day)
    if meses < 1:
        tempo = "há menos de 1 mês"
    elif meses < 12:
        tempo = f"há {meses} {'mês' if meses == 1 else 'meses'}"
    else:
        anos = meses // 12
        tempo = f"há {anos} {'ano' if anos == 1 else 'anos'}"
    return f"aberta em {d:%d/%m/%Y} ({tempo})"


def nome_original(repo: Repo, b: dict[str, Any]) -> str:
    """Nome como a fonte escreveu (o do Maps tem a propaganda, que ajuda a ver se é negócio)."""
    for p in repo.source_payloads(b["id"]).values():
        if p.get("nome_maps"):
            return str(p["nome_maps"])
    return str(b.get("nome") or "")


AVISO_TIPO_NAO_VERIFICADO = "tipo não verificado (pode ser MEI): não achei o CNPJ deste negócio"


def tipo_nao_verificado(repo: Repo, b: dict[str, Any], cfg: Config) -> bool:
    """Sem CNPJ casado e sem nome de pessoa (D-043): não dá para saber se é empresa, MEI ou empresário individual.
    Segue no relatório, com o aviso; o nome de pessoa sem CNPJ é outra regra (D-039). Fora do Brasil não existe
    CNPJ: o aviso não se aplica (D-048)."""
    if b.get("cnpj") or b.get("tipo_pessoa") in PESSOA_FISICA or (b.get("pais") or "BR").upper() != "BR":
        return False
    return parece_nome_de_pessoa(nome_original(repo, b), cfg.nome_de_pessoa) is None


def possivel_mei_pelo_nome(repo: Repo, b: dict[str, Any], cfg: Config) -> str | None:
    """Sem CNPJ e com nome de pessoa: possível MEI/EI (D-039). Só com `nome_de_pessoa.omitir_sem_cnpj` ligado."""
    if not cfg.nome_de_pessoa.omitir_sem_cnpj or b.get("cnpj") or b.get("tipo_pessoa") in PESSOA_FISICA:
        return None
    return parece_nome_de_pessoa(nome_original(repo, b), cfg.nome_de_pessoa)


def selecionar(con: sqlite3.Connection, cfg: Config, *, incluir_reportados: bool = False,
               limite: int | None = None) -> Selecao:
    """Leads que passam nos filtros, na ordem do relatório. `limite`: quantos montar (padrão: relatorio.top_n)."""
    top_n = cfg.relatorio.top_n if limite is None else limite
    repo = Repo(con)
    sets = repo.suppression_sets()
    sel = Selecao()
    elegiveis: list[dict[str, Any]] = []
    grandes: GrandesERedes | None = None  # monta os grupos de nome só se a regra estiver ligada
    for b in carregar_candidatos(con, incluir_reportados=incluir_reportados):
        sel.candidatos += 1
        if suprimido(repo, b, sets):
            sel.suprimidos += 1
            continue
        if cfg.relatorio.so_categorias_alvo and b.get("categoria") not in cfg.categorias:
            sel.fora_do_alvo += 1  # ex.: dentista que veio da busca de estética (D-038)
            continue
        mei = e_pessoa_fisica(b) and not cfg.relatorio.incluir_pessoa_fisica_no_topo
        if mei:
            publico = lead_publico_de_mei(repo, b, cfg)  # D-044: só com canal público, na visão pública
            if publico is None:
                sel.omitidos_pessoa_fisica += 1
                continue
            b = publico
        if possivel_mei_pelo_nome(repo, b, cfg) and not cfg.relatorio.incluir_pessoa_fisica_no_topo:
            sel.omitidos_pessoa_fisica += 1
            sel.omitidos_nome_de_pessoa += 1
            continue
        if cfg.grandes_e_redes.omitir_do_relatorio:
            grandes = grandes or GrandesERedes(con, cfg)
            motivo = grandes.motivo(repo, b)
            if motivo:
                sel.grandes_e_redes.append((b["nome"], motivo))  # continua no banco e no CSV (D-021)
                continue
        if cfg.relatorio.exigir_contato and not mei and not tem_contato(repo, b):  # MEI: já tem canal público
            sel.sem_contato += 1  # continua no banco e no CSV; só não vira rascunho
            continue
        sel.elegiveis += 1
        sel.mei_com_canal_publico += mei
        elegiveis.append(b)
    # MEI/EI entra com a nota pública, que pode ser menor que a gravada: a ordem é refeita com ela (D-044)
    elegiveis.sort(key=chave_de_ordem)
    sel.leads = [montar_lead(repo, b, cfg) for b in elegiveis[:top_n]]
    return sel


def _env() -> Environment:
    # Escape HTML só no template .html.j2 (o .md.j2 fica literal).
    return Environment(loader=FileSystemLoader(str(TEMPLATES)),
                       autoescape=select_autoescape(enabled_extensions=("html.j2",), default=False),
                       trim_blocks=True, lstrip_blocks=True)


def gerar_relatorio(con: sqlite3.Connection, cfg: Config, *, marcar: bool = True, incluir_reportados: bool = False,
                    agora: datetime | None = None) -> tuple[Path, Path, Selecao]:
    agora = agora or datetime.now()
    sel = selecionar(con, cfg, incluir_reportados=incluir_reportados)
    ctx = {
        "gerado_em": agora.strftime("%d/%m/%Y %H:%M"),
        "sel": sel,
        "cfg": cfg,
        "remetente_placeholder": cfg.remetente.nome == "SEU NOME",
        "assinatura_segunda": assinatura_completa(cfg.remetente),
        "aviso_juridico": AVISO_JURIDICO,
        "checar_regra_local": CHECAR_REGRA_LOCAL,
        # um aviso por perfil de privacidade presente no relatório (D-048)
        "perfis_privacidade": list({lead["privacidade"]: (lead["privacidade_rotulo"], lead["privacidade_aviso"])
                                    for lead in sel.leads}.values()),
    }
    pasta = cfg.data_dir / "reports"
    pasta.mkdir(parents=True, exist_ok=True)
    stamp = agora.strftime("%Y-%m-%d_%H%M")
    html_path, md_path = pasta / f"{stamp}.html", pasta / f"{stamp}.md"
    env = _env()
    html = env.get_template("report.html.j2").render(**ctx)
    md = env.get_template("report.md.j2").render(**ctx)
    html_path.write_text(html, encoding="utf-8")
    md_path.write_text(md, encoding="utf-8")
    (pasta / "ultimo.html").write_text(html, encoding="utf-8")
    (pasta / "ultimo.md").write_text(md, encoding="utf-8")
    if marcar and sel.leads:
        Repo(con).mark_reported(lead["id"] for lead in sel.leads)
    return html_path, md_path, sel
