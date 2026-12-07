"""Conferência dos candidatos de casamento pelo usuário (D-041). Nada é aplicado sem um destes comandos.

- confirmar: o registro da fonte é o negócio do banco. Mescla (site, telefone, redes, nome sem propaganda), liga a
  fonte, reinspeciona o site e recalcula a nota.
- recusar: são negócios diferentes. O registro entra como negócio próprio, é inspecionado e pontuado, e o par não é
  proposto de novo (nem pela ingestão, nem pelo `radar recasar`).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from radar_leads.config import Config
from radar_leads.db.connection import transaction
from radar_leads.db.repo import Repo
from radar_leads.http import HttpClient
from radar_leads.ingest import ingest
from radar_leads.models import RawBusiness
from radar_leads.pipeline import RunOptions, _abrir_db, executar, montar_queries
from radar_leads.recasar import fonte_de_replay
from radar_leads.report.publico import ROTULO_TIPO_CNPJ, e_pessoa_fisica, nome_do_banco, nome_publico

Out = Callable[[str], None]


class CandidatoInvalido(ValueError):
    pass


def listar(con: sqlite3.Connection, status: str | None = "pendente") -> list[dict[str, Any]]:
    out = []
    for c in Repo(con).candidatos(status):
        d = c.get("dados") or {}
        out.append({"id": c["id"], "status": c["status"], "nome_fonte": c["nome_fonte"],
                    "nome_banco": nome_do_banco(c["nome_banco"], c.get("tipo_banco"), c["business_id"]),
                    "id_banco": c["business_id"], "similaridade": c["similaridade"],
                    "similaridade_endereco": d.get("similaridade_endereco"), "motivo": d.get("motivo"),
                    "endereco_fonte": d.get("endereco"), "endereco_banco": c.get("endereco_banco"),
                    "tipo_cnpj": ROTULO_TIPO_CNPJ.get(c.get("tipo_banco") or "")})
    return out


def _pendente(repo: Repo, cid: int) -> tuple[dict[str, Any], RawBusiness]:
    c = repo.candidato(cid)
    if c is None:
        raise CandidatoInvalido(f"candidato {cid} não existe")
    if c["status"] != "pendente":
        raise CandidatoInvalido(f"candidato {cid} já está {c['status']}")
    registro = (c.get("dados") or {}).get("registro")
    if not registro:
        raise CandidatoInvalido(f"candidato {cid} não guardou o registro da fonte; rode `radar recasar` antes")
    return c, RawBusiness.model_validate(registro)


def _decidir(cfg: Config, cid: int, confirmar: bool, *, http: HttpClient | None, con: sqlite3.Connection | None,
             out: Out) -> dict[str, Any]:
    proprio_con = con is None
    con = con or _abrir_db(cfg)
    repo = Repo(con)
    try:
        c, raw = _pendente(repo, cid)
        opts = RunOptions(cidade=c["cidade_banco"] or raw.cidade, uf=c["regiao_banco"] or raw.regiao,
                          gerar_relatorio=False, origem="candidato_confirmado" if confirmar else "candidato_recusado")
        q, cid_cfg = montar_queries(cfg, opts)[0]
        with transaction(con):
            r = ingest(repo, raw, cfg.dedupe, regiao_telefone=q.regiao_telefone, ddd_padrao=cid_cfg.ddd,
                       destino=c["business_id"] if confirmar else None, separado=not confirmar,
                       similaridade=c["similaridade"])
            repo.set_status_candidato(cid, "confirmado" if confirmar else "recusado")
            if confirmar:  # outro par pendente do mesmo registro deixa de fazer sentido
                for outro in repo.candidatos("pendente"):
                    if (outro["fonte"], outro["id_externo"]) == (raw.fonte, raw.id_externo):
                        repo.set_status_candidato(outro["id"], "recusado")
        # mesmo registro de novo pela ingestão normal: já ligado, só reinspeciona e recalcula a nota
        res = executar(cfg, opts, http=http, con=con, out=out, fontes=fonte_de_replay(raw.fonte, [raw]))
        b = repo.get_business(r.business_id) or {}
        score = repo.latest_score(r.business_id)
        insp = repo.latest_inspection(r.business_id) or {}
        nome = nome_publico(repo, b, cfg)[0] if e_pessoa_fisica(b) else b.get("nome")  # MEI/EI: D-044
        return {"candidato": cid, "business_id": r.business_id, "nome": nome, "run": res.run_id,
                "score": score["score"] if score else None, "classe_site": insp.get("classe_site")}
    finally:
        if proprio_con:
            con.close()


def confirmar(cfg: Config, cid: int, *, http: HttpClient | None = None, con: sqlite3.Connection | None = None,
              out: Out = print) -> dict[str, Any]:
    return _decidir(cfg, cid, True, http=http, con=con, out=out)


def recusar(cfg: Config, cid: int, *, http: HttpClient | None = None, con: sqlite3.Connection | None = None,
            out: Out = print) -> dict[str, Any]:
    return _decidir(cfg, cid, False, http=http, con=con, out=out)
