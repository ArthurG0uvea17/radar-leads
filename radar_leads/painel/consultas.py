"""Leituras do painel local (D-051). Nenhuma regra própria: a lista de leads é a seleção do relatório
(`report.builder.selecionar`) com todos os status, sem exigir contato e sem rascunho; as cotas vêm do guard.

Cada lead mostra a oportunidade principal e o "também" (D-052); o filtro de oportunidade olha as duas, e a etiqueta
"não verificado" marca o lead sem medição do site.

Por isso o que o relatório esconde o painel também esconde: opt-out, MEI/EI sem canal público (e o MEI/EI com canal
público aparece só pela visão pública, D-044), nome de pessoa sem CNPJ, grandes ou redes e categoria fora do alvo.
"""

from __future__ import annotations

import math
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlencode

from radar_leads.config import Config
from radar_leads.db.repo import STATUS_VALIDOS
from radar_leads.normalize.names import remover_acentos
from radar_leads.quota import QuotaGuard, QuotaLedger
from radar_leads.report.builder import Selecao, selecionar
from radar_leads.report.oportunidades import REDES_SOCIAIS, ROTULO_OPORTUNIDADE

STATUS_ROTULO = {"novo": "Novo", "revisado": "Revisado", "contatado": "Contatado", "respondeu": "Respondeu",
                 "sem_interesse": "Sem interesse", "ignorado": "Ignorado", "descartado": "Descartado",
                 "cliente": "Cliente"}
FONTES_COTA = {"apify": "Apify (Google Maps)", "pagespeed": "PageSpeed", "osm_overpass": "Overpass (OpenStreetMap)"}
UNIDADE_ROTULO = {"usd": "US$", "requisicoes": "requisições", "paginas": "páginas", "details": "detalhes",
                  "registros": "registros"}
PERIODO_ROTULO = {"mes": "no mês", "dia": "hoje", "janela30d": "em 30 dias"}
POR_PAGINA = 100
ORDENS = ("score", "nome", "categoria", "cidade", "oportunidade", "canal", "status")


def rotulo_status(status: str) -> str:
    return STATUS_ROTULO.get(status, status.replace("_", " ").capitalize())


def texto_de_busca(s: str | None) -> str:
    """Nome para a busca: sem acento, sem diferença de maiúsculas e com espaços simples ("Café  Á" -> "cafe a")."""
    return " ".join(remover_acentos(s or "").casefold().split())


def rotulo_cidade(cidade: str | None, regiao: str | None, pais: str | None) -> str:
    r = cidade or "(sem cidade)"
    if regiao:
        r += f"/{regiao}"
    if pais and pais.upper() != "BR":
        r += f" ({pais.upper()})"
    return r


def canais(lead: dict[str, Any]) -> list[str]:
    """Canais para abordar que o lead mostra. MEI/EI: o lead já é a visão pública, sem nada do cadastro (D-044).
    E-mail de domínio inexistente (o site do domínio falhou no DNS) não é canal (D-053)."""
    c = []
    if lead.get("whatsapp"):
        c.append("WhatsApp")
    if lead.get("telefone"):
        c.append("Telefone")
    if lead.get("email") and not lead.get("email_dominio_inexistente"):
        c.append("E-mail")
    c += [REDES_SOCIAIS.get(k, k.capitalize()) for k, v in (lead.get("redes") or {}).items() if v]
    return c


def linhas_de_leads(con: sqlite3.Connection, cfg: Config) -> tuple[list[dict[str, Any]], Selecao]:
    """Uma linha por lead que passa nos filtros do relatório, na ordem do relatório (nota, depois contato)."""
    sel = selecionar(con, cfg, incluir_reportados=True, limite=sys.maxsize, status=STATUS_VALIDOS,
                     exigir_contato=False, com_rascunho=False)
    status = {r[0]: r[1] for r in con.execute("SELECT business_id, status FROM leads_status")}
    linhas = []
    for lead in sel.leads:
        linhas.append({
            "id": lead["id"],
            "nome": lead["nome"],
            "nome_busca": texto_de_busca(lead["nome"]),
            "categoria": lead["categoria"] or "",
            "categoria_rotulo": lead["categoria_rotulo"],
            "cidade": lead["cidade"] or "",
            "cidade_rotulo": rotulo_cidade(lead["cidade"], lead["regiao"], lead["pais"]),
            "score": lead["score"],
            "oportunidade": lead["oportunidade_principal"],
            "oportunidade_rotulo": lead["oportunidade_rotulo"],
            "tambem": [o["tipo"] for o in lead["oportunidades_secundarias"]],
            "tambem_rotulos": [o["rotulo"] for o in lead["oportunidades_secundarias"]],
            "nao_verificado": lead["nao_verificado"],
            "etiqueta_nao_verificado": lead["etiqueta_nao_verificado"],
            "canais": canais(lead),
            "status": status.get(lead["id"], "novo"),
            "mei_publico": lead["mei_publico"],
            "categoria_a_conferir": lead["categoria_a_conferir"],  # selo (D-055); o motivo fica no detalhe
        })
    return linhas, sel


# "descartado" fica para o opt-out (botão SAIR), que também registra os contatos: não é um botão de status.
STATUS_PAINEL = tuple(s for s in STATUS_VALIDOS if s != "descartado")


def detalhe(con: sqlite3.Connection, cfg: Config, bid: int) -> dict[str, Any] | None:
    """O lead como no relatório, com rascunho, pela mesma seleção da tabela (só para ele). None se a seleção o
    esconde (opt-out, MEI/EI sem canal público, nome de pessoa, grandes ou redes, fora do alvo) ou se não existe."""
    sel = selecionar(con, cfg, incluir_reportados=True, limite=1, status=STATUS_VALIDOS, exigir_contato=False,
                     ids=(bid,))
    if not sel.leads:
        return None
    lead = sel.leads[0]
    linha = con.execute("SELECT status FROM leads_status WHERE business_id = ?", (bid,)).fetchone()
    lead["status"] = linha[0] if linha else "novo"
    lead["cidade_rotulo"] = rotulo_cidade(lead["cidade"], lead["regiao"], lead["pais"])
    lead["canais"] = canais(lead)
    return lead


def canais_para_optout(lead: Mapping[str, Any]) -> list[tuple[str, str | None]]:
    """Os canais que o painel mostra do lead (já normalizados), para o SAIR. Num MEI/EI são só os públicos."""
    return [("telefone", lead.get("telefone_e164")), ("telefone", lead.get("whatsapp_e164")),
            ("email", lead.get("email"))]


def _numero(v: str | None) -> float | None:
    try:
        n = float((v or "").replace(",", "."))
    except ValueError:
        return None
    return n if math.isfinite(n) else None


@dataclass
class Filtros:
    busca: str = ""  # parte do nome, sem diferenciar maiúsculas e acentos; com várias palavras, todas precisam estar
    cidade: str = ""
    categoria: str = ""
    oportunidade: str = ""
    score_min: float | None = None
    score_max: float | None = None
    status: str = ""
    canal: str = ""  # "sim", "nao" ou "" (todos)
    conferir: str = ""  # categoria a conferir (D-055): "sim", "nao" ou "" (todos)
    ordem: str = "score"
    direcao: str = "desc"
    pagina: int = 1

    @classmethod
    def de_query(cls, q: Mapping[str, str]) -> Filtros:
        """Lê a query string sem nunca dar erro: valor inválido vira o padrão."""
        ordem = q.get("ordem", "score")
        try:
            pagina = max(1, int(q.get("pagina", "1")))
        except ValueError:
            pagina = 1
        return cls(
            busca=" ".join(q.get("busca", "").split())[:100],
            cidade=q.get("cidade", "").strip(), categoria=q.get("categoria", "").strip(),
            oportunidade=q.get("oportunidade", "").strip(),
            score_min=_numero(q.get("score_min")), score_max=_numero(q.get("score_max")),
            status=q.get("status", "").strip(), canal=q.get("canal", "") if q.get("canal") in ("sim", "nao") else "",
            conferir=q.get("conferir", "") if q.get("conferir") in ("sim", "nao") else "",
            ordem=ordem if ordem in ORDENS else "score",
            direcao="asc" if q.get("direcao") == "asc" else "desc", pagina=pagina,
        )

    def query(self, **mudar: Any) -> str:
        """Query string com os filtros atuais e as mudanças pedidas (sem os valores padrão)."""
        padrao = asdict(Filtros())
        d = {**asdict(self), **mudar}
        return urlencode({k: (f"{v:g}" if isinstance(v, float) else v) for k, v in d.items()
                          if v not in ("", None) and v != padrao[k]})


def _chave(ordem: str) -> Callable[[dict[str, Any]], Any]:
    return {
        "score": lambda x: x["score"] if x["score"] is not None else float("-inf"),
        "nome": lambda x: x["nome"].casefold(),
        "categoria": lambda x: x["categoria_rotulo"].casefold(),
        "cidade": lambda x: x["cidade_rotulo"].casefold(),
        "oportunidade": lambda x: x["oportunidade_rotulo"].casefold(),
        "canal": lambda x: len(x["canais"]),
        "status": lambda x: STATUS_VALIDOS.index(x["status"]) if x["status"] in STATUS_VALIDOS else len(STATUS_VALIDOS),
    }[ordem]


def filtrar(linhas: list[dict[str, Any]], f: Filtros) -> list[dict[str, Any]]:
    """Filtra e ordena. Empate mantém a ordem do relatório (a ordenação do Python é estável)."""
    palavras = texto_de_busca(f.busca).split()

    def passa(x: dict[str, Any]) -> bool:
        s = x["score"] if x["score"] is not None else float("-inf")
        return (all(p in x["nome_busca"] for p in palavras)
                and (not f.cidade or x["cidade"] == f.cidade)
                and (not f.categoria or x["categoria"] == f.categoria)
                and (not f.oportunidade or f.oportunidade == x["oportunidade"] or f.oportunidade in x["tambem"])
                and (f.score_min is None or s >= f.score_min)
                and (f.score_max is None or s <= f.score_max)
                and (not f.status or x["status"] == f.status)
                and (not f.canal or bool(x["canais"]) == (f.canal == "sim"))
                and (not f.conferir or x["categoria_a_conferir"] == (f.conferir == "sim")))

    saida = [x for x in linhas if passa(x)]
    return sorted(saida, key=_chave(f.ordem), reverse=f.direcao == "desc")


def pagina(itens: list[dict[str, Any]], numero: int) -> tuple[list[dict[str, Any]], int, int]:
    """(itens da página, página atual, total de páginas)."""
    total = max(1, math.ceil(len(itens) / POR_PAGINA))
    n = min(max(1, numero), total)
    return itens[(n - 1) * POR_PAGINA:n * POR_PAGINA], n, total


def opcoes(linhas: list[dict[str, Any]], cfg: Config) -> dict[str, list[tuple[str, str]]]:
    """Valores dos filtros: só o que existe na tabela (cidade, categoria, oportunidade principal ou "também") e todos
    os status."""
    cidades = sorted({(x["cidade"], x["cidade_rotulo"]) for x in linhas if x["cidade"]}, key=lambda c: c[1].casefold())
    cats = sorted({(x["categoria"], x["categoria_rotulo"]) for x in linhas if x["categoria"]},
                  key=lambda c: c[1].casefold())
    ops = [(k, v) for k, v in ROTULO_OPORTUNIDADE.items()
           if any(x["oportunidade"] == k or k in x["tambem"] for x in linhas)]
    return {"cidades": cidades, "categorias": cats, "oportunidades": ops,
            "status": [(s, rotulo_status(s)) for s in STATUS_VALIDOS]}


def cotas(con: sqlite3.Connection, cfg: Config) -> list[dict[str, Any]]:
    """Consumo de Apify, PageSpeed e Overpass no período de cada cota (teto = limite menos a margem) e no mês."""
    ledger = QuotaLedger(con)
    guard = QuotaGuard(ledger, cfg.cotas)
    saida = []
    for fonte, rotulo in FONTES_COTA.items():
        if fonte not in cfg.cotas.fontes:
            continue
        for st in guard.status(fonte):
            saida.append({
                "fonte": fonte, "rotulo": rotulo, "usd": st.unidade == "usd",
                "unidade": UNIDADE_ROTULO.get(st.unidade, st.unidade),
                "periodo": PERIODO_ROTULO.get(st.periodo, st.periodo),
                "consumido": st.consumido, "teto": st.teto_efetivo, "limite": st.limite, "saldo": st.saldo,
                "no_mes": ledger.consumed(fonte, st.unidade, "mes") if st.periodo != "mes" else None,
            })
    return saida


def resumo(con: sqlite3.Connection, cfg: Config) -> dict[str, Any]:
    """Tela inicial: leads por cidade, oportunidades por tipo, status, o que ficou fora da tabela e as cotas."""
    linhas, sel = linhas_de_leads(con, cfg)
    por_cidade = Counter((x["cidade"], x["cidade_rotulo"]) for x in linhas)
    por_op = Counter(x["oportunidade"] for x in linhas)
    por_tambem = Counter(t for x in linhas for t in x["tambem"])
    por_status = Counter(x["status"] for x in linhas)
    ultima = con.execute("SELECT id, inicio, fim FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    return {
        "total": len(linhas),
        "com_canal": sum(1 for x in linhas if x["canais"]),
        "nao_verificado": sum(1 for x in linhas if x["nao_verificado"]),
        "categoria_a_conferir": sum(1 for x in linhas if x["categoria_a_conferir"]),
        "mei_publico": sel.mei_com_canal_publico,
        "fora": {
            "MEI/EI sem canal público ou nome de pessoa": sel.omitidos_pessoa_fisica,
            "opt-out": sel.suprimidos,
            "grandes ou redes": len(sel.grandes_e_redes),
            "categoria fora do alvo": sel.fora_do_alvo,
            **({"categoria a conferir (ocultos pelo config)": sel.categoria_a_conferir_ocultos}
               if cfg.categoria_a_conferir.ocultar else {}),
        },
        "por_cidade": [{"cidade": c, "rotulo": r, "n": n} for (c, r), n in
                       sorted(por_cidade.items(), key=lambda kv: (-kv[1], kv[0][1].casefold()))],
        # principal e "também" (D-052); o link filtra pelas duas
        "por_oportunidade": [{"tipo": k, "rotulo": ROTULO_OPORTUNIDADE.get(k, k), "n": por_op[k],
                              "tambem": por_tambem[k]}
                             for k in ROTULO_OPORTUNIDADE if por_op[k] or por_tambem[k]],
        "por_status": [{"status": s, "rotulo": rotulo_status(s), "n": por_status[s]}
                       for s in STATUS_VALIDOS if por_status[s]],
        "cotas": cotas(con, cfg),
        "candidatos_pendentes": con.execute(
            "SELECT COUNT(*) FROM candidatos_casamento WHERE status = 'pendente'").fetchone()[0],
        "ultima_busca": dict(ultima) if ultima else None,
    }
