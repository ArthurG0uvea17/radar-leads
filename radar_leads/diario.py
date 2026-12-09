"""Rotina diária (D-050): `radar diario`, feita para o Agendador de Tarefas do Windows.

Plano de cotas, nesta ordem, em cada cidade de `agendamento.cidades` (lista no config.local.yaml):
1. fontes grátis todo dia (`agendamento.fontes_gratis`: cnpj_receita e osm_overpass). O cnpj_receita só roda no
   Brasil (D-048). Cada fonte segue com a própria cota no ledger;
2. Apify só com `agendamento.apify.ligado` e `fontes.apify.enabled`, e em volume baixo:
   - poucas buscas por dia (`buscas_por_dia`, uma categoria de uma cidade cada), com poucos lugares por busca;
   - a mesma categoria na mesma cidade só volta depois de `refazer_apos_dias` (olha os runs do banco; um run com o
     Apify ativo conta, mesmo que tenha falhado, para nunca pagar duas vezes por engano);
   - teto do dia (`max_usd_por_dia`, somado no ledger) e teto do mês do ledger (`cotas.apify`). O teto que sobrar
     vira o `maxTotalChargeUsd` da execução. A rotina nunca aprova nada: estimativa acima de `aprovar_acima_usd`
     não roda;
3. no fim, um relatório novo, só com leads ainda não reportados.
Log de execução: uma linha por passo em `agendamento.log` (padrão <app.data_dir>/logs/diario.log), além do
log JSON de sempre.
Nada é enviado a ninguém.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from radar_leads.config import CidadeCfg, Config
from radar_leads.normalize.address import normalizar_cidade
from radar_leads.paises import FONTES_SO_NO_BRASIL, normalizar_pais
from radar_leads.pipeline import RunOptions, _abrir_db, executar
from radar_leads.quota import QuotaLedger
from radar_leads.trava import BuscaEmAndamento, Trava

Out = Callable[[str], None]


@dataclass
class ResumoDiario:
    cidades: int = 0
    novos: int = 0
    atualizados: int = 0
    buscas_apify: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)  # erros isolados (fonte fora do ar, cota): o dia segue
    falhas: list[str] = field(default_factory=list)  # run que quebrou inteiro
    relatorio: str | None = None


def _rotulo(c: CidadeCfg) -> str:
    return f"{c.nome}{'/' + c.uf if c.uf else ''} ({normalizar_pais(c.pais)})"


def apify_ja_buscou(con: sqlite3.Connection, cfg: Config, cidade: CidadeCfg, categoria: str,
                    desde: datetime) -> bool:
    """O Apify já buscou esta categoria nesta cidade desde `desde`? Um run conta quando o Apify estava ativo nele,
    tenha dado certo ou não, e não era dry-run. Run sem --cidade usou `busca.cidades`; sem --categoria (nem a lista
    `categorias` do painel), todas."""
    alvo_cidade, alvo_pais = normalizar_cidade(cidade.nome), normalizar_pais(cidade.pais)
    padrao = {(normalizar_cidade(c.nome), normalizar_pais(c.pais)) for c in cfg.busca.cidades}
    rows = con.execute("SELECT parametros, resultado FROM runs WHERE inicio >= ?",
                       (desde.astimezone(UTC).isoformat(timespec="seconds"),)).fetchall()
    for parametros, resultado in rows:
        p: dict[str, Any] = json.loads(parametros or "{}")
        r: dict[str, Any] = json.loads(resultado or "{}")
        if p.get("dry_run") or "apify" not in (r.get("por_fonte") or {}):
            continue
        cats = p.get("categorias") or ([p["categoria"]] if p.get("categoria") else None)  # painel: várias
        if cats is not None and categoria not in cats:
            continue
        try:
            pais = normalizar_pais(p.get("pais"), cfg.busca.pais)
        except ValueError:
            continue
        cidades = {(normalizar_cidade(p["cidade"]), pais)} if p.get("cidade") else padrao
        if (alvo_cidade, alvo_pais) in cidades:
            return True
    return False


def escolher_buscas_apify(con: sqlite3.Connection, cfg: Config, agora: datetime) -> list[tuple[CidadeCfg, str]]:
    """As próximas (cidade, categoria) sem busca no Apify há `refazer_apos_dias`, na ordem do config."""
    ap = cfg.agendamento.apify
    desde = agora - timedelta(days=ap.refazer_apos_dias)
    escolhidas: list[tuple[CidadeCfg, str]] = []
    for c in cfg.agendamento.cidades:
        for cat in cfg.busca.categorias:
            if len(escolhidas) >= ap.buscas_por_dia:
                return escolhidas
            if not apify_ja_buscou(con, cfg, c, cat, desde):
                escolhidas.append((c, cat))
    return escolhidas


def cfg_apify_do_dia(cfg: Config, gasto_hoje: float) -> tuple[Config, float]:
    """Cópia do config com o teto da execução = o que sobra do teto do dia (nunca acima do teto normal) e poucos
    lugares por busca. Devolve (config, teto)."""
    ap = cfg.agendamento.apify
    copia = cfg.model_copy(deep=True)
    fonte = copia.fontes.setdefault("apify", {})
    teto = round(max(0.0, min(float(fonte.get("max_usd_por_execucao", 0.50)), ap.max_usd_por_dia - gasto_hoje)), 4)
    fonte["max_usd_por_execucao"] = teto
    fonte["max_lugares_por_busca"] = ap.lugares_por_busca
    return copia, teto


def arquivo_de_log(cfg: Config) -> Path:
    """`agendamento.log` ou, vazio, `<app.data_dir>/logs/diario.log` (ao lado do radar.log)."""
    return cfg.path(cfg.agendamento.log) if cfg.agendamento.log else cfg.data_dir / "logs" / "diario.log"


class _Log:
    """Escreve no console e, fora do dry-run, numa linha com data e hora no log da rotina (UTF-8)."""

    def __init__(self, cfg: Config, out: Out, gravar: bool) -> None:
        self.out = out
        self.arquivo = arquivo_de_log(cfg) if gravar else None
        if self.arquivo:
            self.arquivo.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, msg: str) -> None:
        self.out(msg)
        if self.arquivo:
            with self.arquivo.open("a", encoding="utf-8") as f:
                for linha in msg.splitlines() or [""]:
                    f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {linha}\n")


def rodar_diario(cfg: Config, *, dry_run: bool = False, out: Out = print, agora: datetime | None = None,
                 executar_fn: Callable[..., Any] = executar, con: sqlite3.Connection | None = None) -> ResumoDiario:
    ag = cfg.agendamento
    if not ag.cidades:
        raise ValueError("agendamento.cidades está vazio: defina as cidades da rotina no config.local.yaml")
    agora = agora or datetime.now(UTC)
    log = _Log(cfg, out, gravar=not dry_run)
    res = ResumoDiario()
    trava = None
    if not dry_run:  # uma busca por vez, entre o painel e os comandos (D-051)
        trava = Trava(cfg.data_dir)
        try:
            trava.adquirir("comando diario")
        except BuscaEmAndamento as e:
            log(f"rotina diária não rodou: {e}")
            res.falhas.append(str(e))
            return res
    proprio_con = con is None
    try:
        con = con or _abrir_db(cfg)
        log(f"rotina diária{' (DRY-RUN: nada é gravado nem cobrado)' if dry_run else ''}: "
            f"{len(ag.cidades)} cidade(s). Nada é enviado a ninguém.")

        # 1) fontes grátis, todo dia
        for c in ag.cidades:
            pais = normalizar_pais(c.pais)
            fontes = [f for f in ag.fontes_gratis if cfg.fonte_ligada(f)
                      and (pais == "BR" or f not in FONTES_SO_NO_BRASIL)]
            if not fontes:
                log(f"- {_rotulo(c)}: nenhuma fonte grátis ligada para este país")
                continue
            log(f"- {_rotulo(c)}: fontes grátis {', '.join(fontes)}")
            _rodar(log, res, executar_fn, cfg, con, c, fonte=",".join(fontes), dry_run=dry_run)
            res.cidades += 1

        # 2) Apify, só dentro do teto do dia e do mês
        ap = ag.apify
        if not ap.ligado or not cfg.fonte_ligada("apify"):
            log("- Apify fora da rotina (agendamento.apify.ligado ou fontes.apify.enabled desligado)")
        else:
            gasto_hoje = QuotaLedger(con).consumed("apify", "usd", "dia")
            cfg_a, teto = cfg_apify_do_dia(cfg, gasto_hoje)
            buscas = escolher_buscas_apify(con, cfg, agora)
            if teto <= 0:
                log(f"- Apify: teto do dia atingido (gasto hoje US$ {gasto_hoje:.4f} de US$ {ap.max_usd_por_dia:.2f})")
            elif not buscas:
                log(f"- Apify: nenhuma categoria sem busca nos últimos {ap.refazer_apos_dias} dias")
            for c, cat in buscas if teto > 0 else []:
                rotulo = f"{cat} em {_rotulo(c)}"
                log(f"- Apify: {rotulo}, até {ap.lugares_por_busca} lugares, teto da execução US$ {teto:.2f}")
                _rodar(log, res, executar_fn, cfg_a, con, c, fonte="apify", categoria=cat, dry_run=dry_run)
                res.buscas_apify.append(rotulo)
                if not dry_run:  # o próximo teto já desconta o que esta busca gastou
                    cfg_a, teto = cfg_apify_do_dia(cfg, QuotaLedger(con).consumed("apify", "usd", "dia"))
                    if teto <= 0:
                        log("- Apify: teto do dia atingido; o resto fica para amanhã")
                        break

        # 3) relatório novo
        if ag.gerar_relatorio and not dry_run:
            from radar_leads.report.builder import gerar_relatorio

            html, _md, sel = gerar_relatorio(con, cfg)
            res.relatorio = str(html)
            log(f"relatório: {html} ({len(sel.leads)} leads novos)")
        log(f"fim: {res.novos} novos, {res.atualizados} atualizados, {len(res.buscas_apify)} busca(s) no Apify, "
            f"{len(res.avisos)} aviso(s), {len(res.falhas)} falha(s)")
        return res
    finally:
        if proprio_con and con is not None:
            con.close()
        if trava is not None:
            trava.liberar()


def _rodar(log: _Log, res: ResumoDiario, executar_fn: Callable[..., Any], cfg: Config, con: sqlite3.Connection,
           c: CidadeCfg, *, fonte: str, categoria: str | None = None, dry_run: bool) -> None:
    opts = RunOptions(cidade=c.nome, uf=c.uf, pais=c.pais, categoria=categoria, fonte=fonte, dry_run=dry_run,
                      gerar_relatorio=False, origem="diario")
    try:
        r = executar_fn(cfg, opts, con=con, out=lambda s: log(f"    {s}"))
    except Exception as e:  # uma cidade que quebra não para as outras
        res.falhas.append(f"{c.nome} {fonte}: {type(e).__name__}: {str(e)[:200]}")
        log(f"    falhou: {type(e).__name__}: {str(e)[:200]}")
        return
    if dry_run:
        return
    res.novos += r.novos
    res.atualizados += r.atualizados
    for e in r.erros:
        res.avisos.append(f"{c.nome} {e['etapa']} {e['alvo']}: {e['tipo']}")
    log(f"    run #{r.run_id}: {r.novos} novos, {r.atualizados} atualizados, {r.inspecionados} sites inspecionados, "
        f"{len(r.erros)} erro(s) isolado(s)")
