"""Inspecionar pendentes (D-052): inspeciona só os leads da tabela do painel que nunca foram inspecionados, sem
descoberta nova.

Fila: os leads da seleção do relatório com todos os status e sem exigir contato (a mesma tabela do painel) que não
têm nenhuma inspeção. Primeiro os que têm site informado pela fonte, depois os demais, cada grupo na ordem do
relatório. Opt-out, MEI/EI sem canal público, grandes ou redes e categoria fora do alvo não entram (não estão na
tabela).

Cada execução inspeciona um lote de até `app.max_inspecoes_por_run`. Cada página passa pelo robots.txt, pela pausa
por domínio e pela cota diária do site_inspector no ledger; a cota atingida para o lote. Depois do lote: contatos
principais dos inspecionados recalculados e a nota de todos os negócios refeita com a versão atual do config (grava
só o que mudou; as notas antigas ficam no banco). Sem PageSpeed (segue limitado ao topo, D-046), sem relatório (ele
marcaria os leads como reportados) e sem nenhuma chamada paga.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from radar_leads.config import Config
from radar_leads.db.connection import transaction
from radar_leads.db.repo import STATUS_VALIDOS, Repo
from radar_leads.http import HttpClient
from radar_leads.inspection.crawler import FONTE as FONTE_INSPECAO
from radar_leads.inspection.crawler import SiteInspector
from radar_leads.normalize.address import email_corporativo
from radar_leads.pipeline import _abrir_db, _aplicar_inspecao, _contatos_proprios, _erro, _http, repontuar
from radar_leads.quota import QuotaExceeded, QuotaGuard, QuotaLedger
from radar_leads.report.builder import selecionar

log = logging.getLogger(__name__)
Out = Callable[[str], None]
MODO = "inspecionar_pendentes"


@dataclass(frozen=True)
class Pendente:
    id: int
    pais: str
    site_url: str | None


@dataclass
class ResultadoPendentes:
    run_id: int | None = None
    pendentes: int = 0  # leads da tabela nunca inspecionados, antes do lote
    com_site: int = 0  # desses, com site informado pela fonte
    lote: int = 0  # quantos este lote tentou
    inspecionados: int = 0
    restantes: int = 0  # leads da tabela ainda nunca inspecionados depois do lote
    pontuados: int = 0  # notas gravadas (só as que mudaram)
    cota: str | None = None  # a cota que parou o lote, se parou
    erros: list[dict[str, Any]] = field(default_factory=list)


def nunca_inspecionados(con: sqlite3.Connection) -> set[int]:
    return {r[0] for r in con.execute(
        "SELECT b.id FROM businesses b WHERE NOT EXISTS (SELECT 1 FROM inspections i WHERE i.business_id = b.id)")}


def listar_pendentes(con: sqlite3.Connection, cfg: Config) -> list[Pendente]:
    """Leads da tabela do painel nunca inspecionados: os com site informado primeiro, cada grupo na ordem do
    relatório."""
    sem_inspecao = nunca_inspecionados(con)
    if not sem_inspecao:
        return []
    sel = selecionar(con, cfg, incluir_reportados=True, limite=sys.maxsize, status=STATUS_VALIDOS,
                     exigir_contato=False, com_rascunho=False)
    repo = Repo(con)
    fila = []
    for lead in sel.leads:
        if lead["id"] in sem_inspecao:
            b = repo.get_business(lead["id"]) or {}
            fila.append(Pendente(lead["id"], (b.get("pais") or "BR").upper(), b.get("site_url")))
    return sorted(fila, key=lambda p: p.site_url is None)  # ordenação estável: a ordem do relatório fica


def regiao_do_pais(cfg: Config, pais: str) -> str:
    """Telefone sem DDI achado no site é lido com a região do país do negócio (D-048)."""
    return cfg.busca.regiao_telefone if pais == "BR" else pais


def _previa(con: sqlite3.Connection, cfg: Config, lote: list[Pendente], res: ResultadoPendentes, out: Out) -> None:
    """Fila e cota, sem rede e sem escrita. Páginas: teto por site (home, uma segunda tentativa sem SSL e as páginas
    internas); negócio sem site só gasta página se tiver e-mail corporativo (palpite pelo domínio)."""
    repo = Repo(con)
    si = cfg.fonte("site_inspector")
    por_site = 2 + int(si.get("paginas_internas", 3))
    com_url = sum(1 for p in lote if p.site_url
                  or any(email_corporativo(e) for e in _contatos_proprios(repo, p.id,
                                                                          cfg.dedupe.telefone_compartilhado_min)[0]))
    com_site_lote = sum(1 for p in lote if p.site_url)
    out(f"pendentes: {res.pendentes} leads da tabela nunca inspecionados ({res.com_site} com site informado)")
    out(f"este lote: {len(lote)} (até {cfg.app.max_inspecoes_por_run} por execução): {com_site_lote} com site "
        f"informado, {len(lote) - com_site_lote} sem")
    guard = QuotaGuard(QuotaLedger(con), cfg.cotas)
    for st in guard.status(FONTE_INSPECAO):
        out(f"páginas previstas: até {com_url * por_site} ({com_url} endereços a testar); cota do site_inspector "
            f"{st.periodo}: {st.consumido:g} de {st.teto_efetivo:g}, saldo {st.saldo:g}")
    out("sem descoberta, sem PageSpeed, sem relatório e sem custo; depois do lote a nota de todos é refeita com a "
        f"versão {cfg.scoring.versao}")


def inspecionar_pendentes(cfg: Config, *, limite: int | None = None, dry_run: bool = False,
                          http: HttpClient | None = None, con: sqlite3.Connection | None = None,
                          out: Out = print) -> ResultadoPendentes:
    """Um lote. `limite`: quantos (no máximo `app.max_inspecoes_por_run`)."""
    teto = cfg.app.max_inspecoes_por_run
    n = teto if limite is None else max(0, min(limite, teto))
    proprio_con = con is None
    con = con or _abrir_db(cfg)
    repo = Repo(con)
    res = ResultadoPendentes()
    try:
        fila = listar_pendentes(con, cfg)
        res.pendentes, res.com_site = len(fila), sum(1 for p in fila if p.site_url)
        lote = fila[:n]
        res.lote = len(lote)
        if dry_run:
            res.restantes = res.pendentes
            _previa(con, cfg, lote, res, out)
            return res
        if not cfg.fonte_ligada("site_inspector"):
            raise ValueError("site_inspector está desligado (fontes.site_inspector.enabled)")
        proprio_http = http is None
        http = http or _http(cfg)
        try:
            res.run_id = repo.start_run({"modo": MODO, "limite": n})
            guard = QuotaGuard(QuotaLedger(con), cfg.cotas, run_id=res.run_id)
            si = cfg.fonte("site_inspector")
            min_comp = cfg.dedupe.telefone_compartilhado_min
            inspetores: dict[str, SiteInspector] = {}
            tocados: set[int] = set()
            for p in lote:
                regiao = regiao_do_pais(cfg, p.pais)
                if regiao not in inspetores:
                    inspetores[regiao] = SiteInspector(http, si, guard=guard, regiao_telefone=regiao)
                b = repo.get_business(p.id)
                if b is None:
                    continue
                emails, tels = _contatos_proprios(repo, p.id, min_comp)
                try:
                    r = inspetores[regiao].inspecionar(site_url=b.get("site_url"), emails=emails, telefones=tels,
                                                       redes=b.get("redes") or {}, fontes=set(repo.sources_of(p.id)))
                except QuotaExceeded as e:
                    res.cota = str(e)
                    out(f"[site_inspector] cota atingida: {e}")
                    res.erros.append(_erro("inspect", "site_inspector", e))
                    break
                except Exception as e:  # um site ruim não derruba o lote
                    log.exception("inspeção falhou", extra={"business_id": p.id})
                    res.erros.append(_erro("inspect", str(p.id), e))
                    continue
                with transaction(con):
                    _aplicar_inspecao(repo, p.id, r)
                tocados.add(p.id)
                res.inspecionados += 1
                if res.inspecionados % 25 == 0:
                    out(f"  {res.inspecionados}/{len(lote)} inspecionados")
            with transaction(con):
                if tocados:
                    repo.recompute_primary_contacts(min_comp, tocados)
                res.pontuados = repontuar(repo, cfg, repo.all_business_ids(), res.run_id)
            res.restantes = len(nunca_inspecionados(con) & {p.id for p in fila})
            for st in guard.status(FONTE_INSPECAO):
                out(f"cota do site_inspector {st.periodo}: {st.consumido:g} de {st.teto_efetivo:g} páginas, "
                    f"saldo {st.saldo:g}")
            repo.finish_run(res.run_id, {
                "modo": MODO, "inspecionados": res.inspecionados, "pontuados": res.pontuados,
                "pendentes_antes": res.pendentes, "restantes": res.restantes, "cota": res.cota,
            }, res.erros)
        finally:
            if proprio_http:
                http.close()
        return res
    finally:
        if proprio_con:
            con.close()
