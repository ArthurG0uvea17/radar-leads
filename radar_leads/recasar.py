"""Refaz o casamento de negócios que só uma fonte trouxe, com os dados já pagos e sem consultar a fonte (D-040).

Uso típico: a regra de casamento do Maps mudou (D-036, D-037) depois de um run do Apify. Para cada negócio que só
o Maps trouxe, o registro é remontado a partir do banco e passa de novo pela regra atual:
- continua sem par: fica onde está, com o nome sem propaganda e a categoria conferida pelo Maps (D-038);
- casou (nome limpo >= 90 e endereço compatível): o negócio duplicado sai e o registro é mesclado no existente;
- parece, mas é duvidoso: o duplicado sai e o registro vira candidato para conferência, sem aplicar nada.
Mescla e candidato passam pela ingestão normal (um run com origem "recasar"), que reinspeciona e repontua.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from typing import Any

from radar_leads.categorias import validar_pelo_maps
from radar_leads.config import Config
from radar_leads.db.repo import Repo
from radar_leads.http import HttpClient
from radar_leads.ingest import casar, e_candidato, normalizar, preparar
from radar_leads.models import RawBusiness, SearchQuery
from radar_leads.normalize.address import normalizar_cidade
from radar_leads.pipeline import RunOptions, RunResult, _abrir_db, executar
from radar_leads.report.publico import nome_do_banco
from radar_leads.sources.base import CostModel, Source, SourceContext

Out = Callable[[str], None]
_FORA_DO_PAYLOAD = {"avaliacao", "num_avaliacoes", "casamento"}


class _Replay(Source):
    """Entrega registros já coletados como se viessem da fonte: sem rede e sem custo."""

    cost_model = CostModel.FREE

    def __init__(self, ctx: SourceContext, raws: list[RawBusiness]) -> None:
        super().__init__(ctx)
        self._raws = list(raws)

    def discover(self, query: SearchQuery) -> Iterator[RawBusiness]:
        cid = normalizar_cidade(query.cidade)
        daqui = [r for r in self._raws if normalizar_cidade(r.cidade) == cid]
        self._raws = [r for r in self._raws if normalizar_cidade(r.cidade) != cid]
        yield from daqui


def fonte_de_replay(nome: str, raws: list[RawBusiness]) -> Callable[[SourceContext], list[Source]]:
    cls = type(f"Replay_{nome}", (_Replay,), {"name": nome})
    return lambda ctx: [cls(ctx, raws)]


def _categoria_da_busca(cfg: Config, fonte: str, payload: dict[str, Any], atual: str | None) -> str | None:
    """Categoria que a busca deu ao lugar (antes da conferência pelo Maps)."""
    if (payload.get("categoria_maps") or {}).get("busca"):
        return str(payload["categoria_maps"]["busca"])
    busca = payload.get("busca")  # o termo digitado no Maps, em qualquer idioma de `categorias.*.termos` (D-048)
    return next((c for c, cc in cfg.categorias.items() if busca and busca in cc.termos.values()), None) or atual


def raw_de_negocio(repo: Repo, b: dict[str, Any], fonte: str, cfg: Config) -> RawBusiness:
    """Remonta o registro da fonte a partir do banco: o que o Maps trouxe, sem o que a inspeção do site achou."""
    p = dict(b["sr_payload"])
    contatos = [c for c in repo.contacts(b["id"]) if c["fonte"] == fonte]
    nome = str(p.get("nome_maps") or b["nome"])
    padrao = _categoria_da_busca(cfg, fonte, p, b.get("categoria"))
    categoria, decisao, base = validar_pelo_maps(list(p.get("categorias_gmaps") or []), nome, padrao, cfg)
    redes = {}
    for c in contatos:
        if c["tipo"] == "rede" and ":" in c["valor"]:
            rede, _, url = c["valor"].partition(":")
            redes[rede] = url
    payload = {k: v for k, v in p.items() if k not in _FORA_DO_PAYLOAD}
    payload.update({"nome_maps": nome, "categoria_maps": {"decisao": decisao, "base": base, "busca": padrao}})
    return RawBusiness(
        fonte=fonte,
        id_externo=str(b["sr_id_externo"]),
        nome=nome,
        categoria=categoria,
        cidade=b.get("cidade"),
        regiao=b.get("regiao"),
        pais=b.get("pais") or "BR",
        endereco=b.get("endereco"),
        lat=b.get("lat"),
        lon=b.get("lon"),
        telefones=[c["valor"] for c in contatos if c["tipo"] == "telefone"],
        whatsapp=[c["valor"] for c in contatos if c["tipo"] == "whatsapp"],
        emails=[c["valor"] for c in contatos if c["tipo"] == "email"],
        site_url=p.get("site_informado") or next((c["valor"] for c in contatos if c["tipo"] == "site"), None),
        redes=redes,
        avaliacao=p.get("avaliacao"),
        num_avaliacoes=p.get("num_avaliacoes"),
        payload_resumido=payload,
    )


def recasar(cfg: Config, opts: RunOptions, *, fonte: str = "apify", dry_run: bool = False,
            http: HttpClient | None = None, con: sqlite3.Connection | None = None,
            out: Out = print) -> dict[str, Any]:
    """Recasa os negócios que só `fonte` trouxe na cidade de `opts` (obrigatória). Com dry_run, faz tudo numa
    transação e desfaz no fim: a prévia é exatamente o que seria gravado."""
    if not opts.cidade:
        raise ValueError("informe a cidade: o recasamento só mexe em negócios da cidade do run")
    proprio_con = con is None
    con = con or _abrir_db(cfg)
    repo = Repo(con)
    cidade_n = normalizar_cidade(opts.cidade)
    rel: dict[str, Any] = {"avaliados": 0, "renormalizados": 0, "seguem_novos": 0, "desfeitos": [], "candidatos": [],
                           "reclassificados": [], "fora_do_alvo": [], "run": None, "conferencia": []}
    try:
        replay: list[RawBusiness] = []
        con.execute("BEGIN")
        try:
            # 0) nomes do banco com a regra atual de normalização (D-043), para os dois lados casarem igual
            rel["renormalizados"] = repo.renormalizar_nomes(cidade_n)
            # 1) todos com o nome sem propaganda e a categoria conferida, como se tivessem entrado agora
            prontos = []
            for b in repo.negocios_so_da_fonte(fonte, cidade_n):
                rel["avaliados"] += 1
                raw = raw_de_negocio(repo, b, fonte, cfg)
                cm = raw.payload_resumido["categoria_maps"]
                if cm["decisao"] == "reclassificada":
                    rel["reclassificados"].append((raw.nome, cm["busca"], raw.categoria, cm["base"]))
                elif cm["decisao"] == "fora_do_alvo":
                    rel["fora_do_alvo"].append((raw.nome, cm["busca"], cm["base"]))
                pronto = preparar(raw, cfg.dedupe)
                n = normalizar(pronto, regiao_telefone=cfg.busca.regiao_telefone)
                upd = {"nome": n.nome, "nome_normalizado": n.nome_normalizado, "categoria": raw.categoria}
                atual = {k: b.get(k) for k in upd}
                if upd != atual:
                    repo.update_business(b["id"], {k: v for k, v in upd.items() if atual[k] != v})
                repo.upsert_source_record(b["id"], fonte, str(b["sr_id_externo"]),
                                          pronto.payload_resumido | _mantidos(b["sr_payload"]))
                prontos.append((b, raw, pronto, n))
            # 2) casamento pela regra atual, contra todo o resto do banco
            remover = []
            for b, raw, pronto, n in prontos:
                m = casar(repo, pronto, n, cfg.dedupe, ignorar={b["id"]})
                if m is None:
                    rel["seguem_novos"] += 1
                    continue
                alvo = repo.get_business(m.business_id) or {}
                item = {"maps": raw.nome, "id_banco": m.business_id,
                        "banco": nome_do_banco(alvo.get("nome"), alvo.get("tipo_pessoa"), m.business_id),
                        "id_externo": raw.id_externo,
                        "similaridade": round(m.similaridade, 1) if m.similaridade is not None else None,
                        "endereco": round(m.similaridade_endereco, 1) if m.similaridade_endereco is not None
                        else None, "camada": m.camada, "motivo": m.motivo,
                        "tipo_banco": alvo.get("tipo_pessoa")}  # MEI/EI: confirmado, só canal público (D-044)
                rel["candidatos" if e_candidato(m, cfg.dedupe) else "desfeitos"].append(item)
                remover.append(b["id"])
                replay.append(raw)
            for bid in remover:
                repo.remover_business(bid)
        except BaseException:
            con.execute("ROLLBACK")
            raise
        if dry_run:
            con.execute("ROLLBACK")
            return rel
        con.execute("COMMIT")
        # 3) mescla e candidatos pela ingestão normal; reinspeciona quem recebeu dados e repontua a cidade
        res: RunResult = executar(cfg, RunOptions(cidade=opts.cidade, uf=opts.uf, gerar_relatorio=False,
                                                  origem="recasar"),
                                  http=http, con=con, out=out, fontes=fonte_de_replay(fonte, replay))
        rel["run"] = res
        # 4) confere o gravado contra a prévia
        pendentes = {c["id_externo"]: c for c in repo.candidatos() if c["fonte"] == fonte}
        for item in rel["desfeitos"] + rel["candidatos"]:
            bid = repo.business_by_source(fonte, item["id_externo"])
            if bid is not None:
                gravado = f"mesclado em #{bid}" if bid == item["id_banco"] else f"entrou como #{bid}"
            elif item["id_externo"] in pendentes:
                gravado = f"candidato de #{pendentes[item['id_externo']]['business_id']}"
            else:
                gravado = "não encontrado"
            esperado = (f"mesclado em #{item['id_banco']}" if item in rel["desfeitos"]
                        else f"candidato de #{item['id_banco']}")
            rel["conferencia"].append((item["maps"], esperado, gravado))
        return rel
    finally:
        if proprio_con:
            con.close()


def _mantidos(payload: dict[str, Any]) -> dict[str, Any]:
    """Campos do payload gravado que o registro remontado não traz (avaliação, como casou)."""
    return {k: v for k, v in payload.items() if k in _FORA_DO_PAYLOAD}
