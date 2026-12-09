"""Leituras do painel para a etapa D (D-051): candidatos a duplicata, histórico de buscas e cotas.

Nenhuma regra própria. Os candidatos vêm de `radar_leads.candidatos` (os mesmos do `radar candidatos listar`), e a
decisão usa o mesmo `confirmar`/`recusar` do comando, dentro da trava de busca. O histórico lê a tabela `runs` e o
consumo de cada run em `quota_events`. As cotas vêm do guard (teto = limite menos a margem).

Privacidade: o negócio do banco que é MEI ou empresário individual aparece sem o nome e sem o endereço do cadastro
(D-044). No histórico, o registro do CNPJ e qualquer e-mail ou CNPJ numa mensagem de erro aparecem ocultos, e nas
cotas o endereço de site na nota de um consumo sai.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections.abc import Callable
from datetime import datetime
from pathlib import PurePath
from typing import Any

from radar_leads.candidatos import listar
from radar_leads.config import Config
from radar_leads.db.repo import Repo
from radar_leads.painel.consultas import FONTES_COTA, PERIODO_ROTULO, UNIDADE_ROTULO, rotulo_cidade
from radar_leads.quota import QuotaGuard, QuotaLedger
from radar_leads.scoring import ROTULOS
from radar_leads.trava import trava_de_busca

STATUS_CANDIDATO = {"pendente": "Pendentes", "confirmado": "Confirmados", "recusado": "Recusados", "todos": "Todos"}
ROTULO_FONTE = {**FONTES_COTA, "site_inspector": "Inspeção de sites", "foursquare": "Foursquare",
                "google_places": "Google Places", "outscraper": "Outscraper", "cnpj_receita": "CNPJ (Receita)"}
ORIGEM_ROTULO = {
    None: "Busca pelo terminal (radar run)",
    "painel": "Nova busca (painel)",
    "diario": "Rotina diária",
    "recasar": "Recasar",
    "candidato_confirmado": "Candidato confirmado",
    "candidato_recusado": "Candidato recusado",
    "inspecionar_pendentes": "Inspecionar pendentes",
    "reinspecionar_agregadores": "Reinspeção de agregadores",
    "repontuar": "Nota refeita",
}
# Parâmetros que só dizem como o run foi chamado (já estão na origem ou não interessam na tela).
_PARAMETROS_OCULTOS = {"origem", "modo", "dry_run", "gerar_relatorio"}
_ROTULO_PARAMETRO = {"cidade": "Cidade", "uf": "Região", "pais": "País", "categoria": "Categoria",
                     "categorias": "Categorias", "fonte": "Fontes", "limite": "Limite", "versao": "Versão da nota",
                     "ids": "Leads", "pagespeed": "PageSpeed"}
_ROTULO_RESULTADO = {"novos": "Novos", "atualizados": "Juntados", "inspecionados": "Sites inspecionados",
                     "pontuados": "Notas gravadas", "pagespeed": "Sites no PageSpeed",
                     "reinspecionados": "Reinspecionados", "paginas": "Páginas", "pendentes_antes": "Pendentes antes",
                     "restantes": "Restantes", "cota": "Cota"}
_UNIDADE_SINGULAR = {"requisicoes": "requisição", "paginas": "página", "details": "detalhe", "registros": "registro"}
POR_PAGINA = 50
GRUPOS_RECENTES = 30  # grupos (busca + fonte) em "Últimos registros"
NOTAS_POR_GRUPO = 3

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_CNPJ = re.compile(r"\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b")
_URL = re.compile(r"https?://\S+", re.I)

Decisor = Callable[[Config, int, bool], dict[str, Any]]


# ---- candidatos -------------------------------------------------------------------------------------------------

def candidatos_para_tela(con: sqlite3.Connection, cfg: Config, status: str = "pendente") -> list[dict[str, Any]]:
    """Os pares de `radar candidatos listar`. MEI/EI no CNPJ: nome e endereço do cadastro ocultos (D-044); a
    similaridade do endereço continua, para você decidir sem ver o endereço da pessoa."""
    efeito = ("se confirmar, entra só com o canal público do negócio (D-044)" if cfg.relatorio.mei_canal_publico
              else "se confirmar, sai do relatório pelo filtro de MEI/EI")
    saida = []
    for c in listar(con, None if status == "todos" else status):
        individual = bool(c["tipo_cnpj"])
        saida.append({**c, "endereco_banco": None if individual else c["endereco_banco"],
                      "endereco_oculto": individual and bool(c["endereco_banco"]),
                      "efeito": efeito if individual else None})
    return saida


def contar_candidatos(con: sqlite3.Connection) -> dict[str, int]:
    n = dict(con.execute("SELECT status, COUNT(*) FROM candidatos_casamento GROUP BY status").fetchall())
    return {s: int(n.get(s, 0)) for s in ("pendente", "confirmado", "recusado")}


def resultado_candidato(con: sqlite3.Connection, cid: int) -> dict[str, Any] | None:
    """O que a decisão deixou, lido do banco (a URL leva só o id do candidato): o negócio que ficou, a nota e o site."""
    repo = Repo(con)
    c = repo.candidato(cid)
    if c is None or c["status"] == "pendente":
        return None
    if c["status"] == "confirmado":
        bid = c["business_id"]
    else:  # recusado: o registro da fonte virou um negócio próprio
        linha = con.execute("SELECT business_id FROM source_records WHERE fonte = ? AND id_externo = ?",
                            (c["fonte"], c["id_externo"])).fetchone()
        bid = linha[0] if linha else None
    score = repo.latest_score(bid) if bid else None
    insp = (repo.latest_inspection(bid) or {}) if bid else {}
    return {"id": cid, "status": c["status"], "nome_fonte": c["nome_fonte"], "business_id": bid,
            "score": score["score"] if score else None, "classe_site": insp.get("classe_site"),
            "site": ROTULOS.get(insp.get("classe_site") or "", (insp.get("classe_site") or "-").replace("_", " "))}


def decidir_candidato(cfg: Config, cid: int, confirmar: bool, decisor: Decisor) -> dict[str, Any]:
    """A decisão do painel: a mesma do `radar candidatos confirmar|recusar`, dentro da trava de busca (ela grava um
    run e reinspeciona o site). Levanta `BuscaEmAndamento` se outra busca estiver rodando."""
    with trava_de_busca(cfg.data_dir, f"painel: candidato #{cid}"):
        return decisor(cfg, cid, confirmar)


def decisor_padrao(cfg: Config, cid: int, confirmar: bool) -> dict[str, Any]:
    from radar_leads.candidatos import confirmar as confirmar_par
    from radar_leads.candidatos import recusar as recusar_par

    return (confirmar_par if confirmar else recusar_par)(cfg, cid, out=lambda _linha: None)


# ---- histórico ---------------------------------------------------------------------------------------------------

def data_local(iso: str | None) -> str:
    """'2026-12-01T19:09:03+00:00' -> '01/12/2026 16:09' no fuso deste computador."""
    if not iso:
        return "-"
    try:
        return f"{datetime.fromisoformat(iso).astimezone():%d/%m/%Y %H:%M}"
    except ValueError:
        return iso


def duracao(inicio: str | None, fim: str | None) -> str:
    try:
        s = (datetime.fromisoformat(fim or "") - datetime.fromisoformat(inicio or "")).total_seconds()
    except ValueError:
        return "-"
    if s < 60:
        return f"{s:.0f} s"
    if s < 3600:
        return f"{s // 60:.0f} min {s % 60:02.0f} s"
    return f"{s // 3600:.0f} h {s % 3600 // 60:02.0f} min"


def origem_do_run(parametros: dict[str, Any]) -> str:
    origem = parametros.get("origem") or parametros.get("modo")
    return ORIGEM_ROTULO.get(origem) or str(origem).replace("_", " ").capitalize()


def mensagem_segura(msg: object) -> str:
    """Mensagem de erro sem e-mail nem CNPJ (podem ser do titular de um MEI)."""
    s = _EMAIL.sub("(e-mail oculto)", str(msg or ""))
    return _CNPJ.sub("(CNPJ oculto)", s)


def alvo_seguro(alvo: object) -> dict[str, Any]:
    """O alvo do erro: um lead (#id, com link), o registro de uma fonte (o do CNPJ fica oculto) ou uma etapa."""
    a = str(alvo or "")
    if a.isdigit():
        return {"texto": f"lead #{a}", "lead": int(a)}
    fonte, sep, _registro = a.partition(":")
    if sep and fonte == "cnpj_receita":
        return {"texto": "cnpj_receita: (registro oculto)", "lead": None}
    return {"texto": mensagem_segura(a), "lead": None}


def _local(p: dict[str, Any]) -> str | None:
    if not p.get("cidade"):
        return None
    return rotulo_cidade(p.get("cidade"), p.get("uf"), p.get("pais"))


def _categorias(p: dict[str, Any], cfg: Config) -> str | None:
    cats = p.get("categorias") or ([p["categoria"]] if p.get("categoria") else [])
    return ", ".join(cfg.categorias[c].rotulo if c in cfg.categorias else str(c) for c in cats) or None


def _custos(con: sqlite3.Connection, ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    if not ids:
        return {}
    marcas = ",".join("?" * len(ids))
    saida: dict[int, list[dict[str, Any]]] = {}
    for rid, fonte, unidade, soma in con.execute(
            f"SELECT run_id, fonte, unidade, SUM(quantidade) FROM quota_events WHERE run_id IN ({marcas})"
            " GROUP BY run_id, fonte, unidade ORDER BY fonte", ids):
        saida.setdefault(rid, []).append(_consumo(fonte, unidade, soma))
    return saida


def _consumo(fonte: str, unidade: str, quantidade: float | None) -> dict[str, Any]:
    q = float(quantidade or 0)
    nome = _UNIDADE_SINGULAR.get(unidade, unidade) if q == 1 else UNIDADE_ROTULO.get(unidade, unidade)
    texto = f"US$ {q:.2f}" if unidade == "usd" else f"{q:g} {nome}"
    return {"fonte": fonte, "rotulo": ROTULO_FONTE.get(fonte, fonte), "unidade": unidade, "quantidade": q,
            "texto": texto}


def _run(linha: sqlite3.Row, cfg: Config) -> dict[str, Any]:
    p = json.loads(linha["parametros"] or "{}")
    r = json.loads(linha["resultado"] or "{}")
    erros = json.loads(linha["erros"] or "[]")
    return {
        "id": linha["id"], "inicio": data_local(linha["inicio"]), "fim": data_local(linha["fim"]),
        "em_andamento": not linha["fim"], "duracao": duracao(linha["inicio"], linha["fim"]) if linha["fim"] else "-",
        "origem": origem_do_run(p), "local": _local(p), "categorias": _categorias(p, cfg),
        "fontes": p.get("fonte"), "novos": r.get("novos"), "juntados": r.get("atualizados"),
        "inspecionados": r.get("inspecionados"), "pontuados": r.get("pontuados"), "erros": len(erros),
        "parametros": p, "resultado": r, "lista_erros": erros,
    }


def historico(con: sqlite3.Connection, cfg: Config, pagina: int = 1) -> dict[str, Any]:
    """Os runs gravados, do mais novo para o mais antigo, com o consumo de cota de cada um. O plano (dry-run) não
    grava run e não aparece."""
    total = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    paginas = max(1, math.ceil(total / POR_PAGINA))
    atual = min(max(1, pagina), paginas)
    linhas = con.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ? OFFSET ?",
                         (POR_PAGINA, (atual - 1) * POR_PAGINA)).fetchall()
    runs = [_run(x, cfg) for x in linhas]
    custos = _custos(con, [x["id"] for x in runs])
    for x in runs:
        x["consumo"] = custos.get(x["id"], [])
    return {"runs": runs, "total": total, "atual": atual, "paginas": paginas}


def detalhe_run(con: sqlite3.Connection, cfg: Config, rid: int) -> dict[str, Any] | None:
    linha = con.execute("SELECT * FROM runs WHERE id = ?", (rid,)).fetchone()
    if linha is None:
        return None
    run = _run(linha, cfg)
    p, r = run["parametros"], run["resultado"]
    parametros = []
    for k, v in p.items():
        if k in _PARAMETROS_OCULTOS or v in (None, "", [], {}):
            continue
        if k == "ids" and isinstance(v, list):
            v = f"{len(v)} lead{'s' if len(v) != 1 else ''}"
        elif k == "categorias" or k == "categoria":
            v = _categorias(p, cfg)
        elif k == "fonte" and isinstance(v, str):
            v = ", ".join(ROTULO_FONTE.get(f.strip(), f.strip()) for f in v.split(",") if f.strip())
        elif isinstance(v, (list, tuple)):
            v = ", ".join(map(str, v))
        parametros.append((_ROTULO_PARAMETRO.get(k, k.replace("_", " ").capitalize()), mensagem_segura(v)))
    numeros = [(_ROTULO_RESULTADO[k], r[k]) for k in _ROTULO_RESULTADO
               if k in r and isinstance(r[k], (int, float)) and not isinstance(r[k], bool)]
    por_fonte = [{"fonte": f, "rotulo": ROTULO_FONTE.get(f, f), **{k: v for k, v in d.items() if isinstance(v, int)}}
                 for f, d in (r.get("por_fonte") or {}).items() if isinstance(d, dict)]
    erros = [{"etapa": e.get("etapa") or "-", "alvo": alvo_seguro(e.get("alvo")), "tipo": e.get("tipo") or "-",
              "msg": mensagem_segura(e.get("msg"))} for e in run["lista_erros"]]
    return {**run, "lista_parametros": parametros, "numeros": numeros, "por_fonte": por_fonte, "erros_tela": erros,
            "relatorio": PurePath(str(r["relatorio"])).name if r.get("relatorio") else None,
            "grupos": consumo_agrupado(con, cfg, run_id=rid, limite=None),
            "consumo": list(_custos(con, [rid]).get(rid, []))}


# ---- cotas -------------------------------------------------------------------------------------------------------

def nota_segura(nota: str | None) -> str:
    """A nota de um consumo sem o endereço do site medido (o PageSpeed grava "mobile <endereço>")."""
    return mensagem_segura(_URL.sub("(endereço do site)", nota or "")).strip() or "-"


def consumo_agrupado(con: sqlite3.Connection, cfg: Config, *, run_id: int | None = None,
                     limite: int | None = GRUPOS_RECENTES) -> list[dict[str, Any]]:
    """Os registros do ledger juntados por busca e fonte, do grupo mais recente para o mais antigo: uma linha com o
    total, o número de registros e as notas diferentes (sem o endereço do site). Registro sem busca (ex.: spike)
    junta por dia. `run_id`: só os daquela busca."""
    grupo = "CASE WHEN run_id IS NULL THEN 'dia:' || substr(ts, 1, 10) ELSE 'run:' || run_id END"
    sql = (f"SELECT {grupo} AS grupo, run_id, fonte, unidade, SUM(quantidade) AS soma, COUNT(*) AS n,"
           " SUM(custo_estimado) AS custo, MIN(ts) AS primeiro, MAX(ts) AS ultimo, MAX(id) AS ordem"
           " FROM quota_events" + (" WHERE run_id = ?" if run_id is not None else "") +
           " GROUP BY grupo, fonte, unidade ORDER BY ordem DESC" + (" LIMIT ?" if limite else ""))
    args: list[Any] = ([run_id] if run_id is not None else []) + ([limite] if limite else [])
    linhas = con.execute(sql, args).fetchall()
    ids = sorted({x["run_id"] for x in linhas if x["run_id"] is not None})
    runs: dict[int, dict[str, Any]] = {}
    if ids:
        marcas = ",".join("?" * len(ids))
        for rid, parametros in con.execute(f"SELECT id, parametros FROM runs WHERE id IN ({marcas})", ids):
            p = json.loads(parametros or "{}")
            runs[rid] = {"origem": origem_do_run(p), "local": _local(p)}
    saida = []
    for x in linhas:
        if x["run_id"] is None:
            filtro, fargs = "run_id IS NULL AND substr(ts, 1, 10) = ?", [x["grupo"][4:]]
        else:
            filtro, fargs = "run_id = ?", [x["run_id"]]
        notas = list(dict.fromkeys(nota_segura(n) for (n,) in con.execute(
            f"SELECT DISTINCT nota FROM quota_events WHERE {filtro} AND fonte = ? AND unidade = ?",
            [*fargs, x["fonte"], x["unidade"]])))
        notas = [n for n in notas if n != "-"]
        saida.append({
            **_consumo(x["fonte"], x["unidade"], x["soma"]), "run_id": x["run_id"],
            "busca": runs.get(x["run_id"]) if x["run_id"] is not None else None,
            "registros": x["n"], "custo_estimado": x["custo"],
            "quando": data_local(x["ultimo"]), "desde": data_local(x["primeiro"]) if x["n"] > 1 else None,
            "notas": notas[:NOTAS_POR_GRUPO], "mais_notas": max(0, len(notas) - NOTAS_POR_GRUPO),
        })
    return saida


def cotas_completas(con: sqlite3.Connection, cfg: Config) -> dict[str, Any]:
    """Todas as fontes com cota no config: consumo no período, teto, limite e saldo; o consumo por mês e os
    últimos registros do ledger."""
    ledger = QuotaLedger(con)
    guard = QuotaGuard(ledger, cfg.cotas)
    fontes = []
    for fonte in cfg.cotas.fontes:
        for st in guard.status(fonte):
            fontes.append({
                "fonte": fonte, "rotulo": ROTULO_FONTE.get(fonte, fonte), "ligada": cfg.fonte_ligada(fonte),
                "usd": st.unidade == "usd", "unidade": UNIDADE_ROTULO.get(st.unidade, st.unidade),
                "periodo": PERIODO_ROTULO.get(st.periodo, st.periodo), "consumido": st.consumido,
                "consumido_texto": _consumo(fonte, st.unidade, st.consumido)["texto"],
                "teto": st.teto_efetivo, "limite": st.limite, "saldo": st.saldo,
                "pct": min(100.0, 100.0 * st.consumido / st.teto_efetivo) if st.teto_efetivo > 0 else 100.0,
            })
    por_mes = [{"mes": f"{mes[5:7]}/{mes[:4]}", **_consumo(fonte, unidade, soma), "registros": n}
               for mes, fonte, unidade, soma, n in con.execute(
                   "SELECT substr(ts, 1, 7) AS mes, fonte, unidade, SUM(quantidade), COUNT(*) FROM quota_events"
                   " GROUP BY mes, fonte, unidade ORDER BY mes DESC, fonte")]
    return {"margem": cfg.cotas.margem, "fontes": fontes, "por_mes": por_mes, "recentes": consumo_agrupado(con, cfg),
            "apify_mes": ledger.consumed("apify", "usd", "mes")}
