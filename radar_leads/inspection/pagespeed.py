"""PageSpeed Insights API v5: notas Lighthouse de uma URL (D-025) e a medição dos leads do topo (D-046).

- Chave no header `x-goog-api-key` (nunca na URL).
- Respeita o robots.txt do endpoint e do site analisado (o nosso agente precisa poder acessar o site).
- Cada chamada passa pelo guard (unidade "requisicoes"), sem retry automático.
- No pipeline, mede só o site próprio no ar dos leads mais bem colocados, com teto por run, e não mede de novo a
  mesma URL antes de `remedir_apos_dias`. O resultado alimenta a "reforma do site"; a nota do lead não muda.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
from dataclasses import dataclass, field
from typing import Any

from radar_leads.config import Config, get_secret
from radar_leads.db.repo import Repo
from radar_leads.http import HttpClient, RobotsBlocked
from radar_leads.quota import QuotaExceeded, QuotaGuard, QuotaNotConfigured
from radar_leads.sources.erros import ApiError, classificar

log = logging.getLogger(__name__)
# Erros que valem para todas as chamadas seguintes: para o passo e avisa (cobrança: nunca contornar).
_PARA_TUDO = {"chave": "chave do PageSpeed recusada", "cota": "cota do PageSpeed esgotada no Google",
              "cobranca": "o Google pediu cobrança ou plano pago: parei sem tentar contornar"}

ENDPOINT = "https://pagespeedonline.googleapis.com/pagespeedonline/v5/runPagespeed"
CATEGORIAS = ("PERFORMANCE", "ACCESSIBILITY", "BEST_PRACTICES", "SEO")
AUDITS = ("first-contentful-paint", "largest-contentful-paint", "total-blocking-time", "cumulative-layout-shift",
          "speed-index")


def resumir(data: dict[str, Any]) -> dict[str, Any]:
    lh = data.get("lighthouseResult") or {}
    notas = {nome: (round(c["score"] * 100) if isinstance(c.get("score"), int | float) else None)
             for nome, c in (lh.get("categories") or {}).items()}
    audits = lh.get("audits") or {}
    metricas = {a: {"valor": (audits.get(a) or {}).get("displayValue"),
                    "numerico": (audits.get(a) or {}).get("numericValue")} for a in AUDITS if a in audits}
    campo = data.get("loadingExperience") or {}
    return {
        "url_final": lh.get("finalDisplayedUrl") or lh.get("finalUrl") or data.get("id"),
        "estrategia": (lh.get("configSettings") or {}).get("formFactor"),
        "notas": notas,
        "metricas": metricas,
        "dados_de_campo": campo.get("overall_category"),
        "erro_lighthouse": (lh.get("runtimeError") or {}).get("code"),
        "avisos": lh.get("runWarnings") or [],
    }


class PageSpeedClient:
    nome = "pagespeed"

    def __init__(self, http: HttpClient, cfg: Config, guard: QuotaGuard) -> None:
        self.http = http
        self.guard = guard
        opts = cfg.fonte(self.nome)
        self.endpoint: str = opts.get("endpoint", ENDPOINT)
        self.respeitar_robots = bool(opts.get("respeitar_robots_txt", True))
        self.timeout = float(opts.get("timeout_s", 120))

    def analisar(self, url: str, estrategia: str = "mobile") -> dict[str, Any]:
        key = get_secret("PAGESPEED_API_KEY")
        if not key:
            raise ApiError(self.nome, "chave", "PAGESPEED_API_KEY ausente no .env")
        if self.respeitar_robots and not self.http.robots_permite(self.endpoint):
            raise RobotsBlocked(f"robots.txt não permite {self.endpoint}")
        if not self.http.robots_permite(url):
            raise RobotsBlocked(f"robots.txt do site não permite {url}")
        params: list[tuple[str, str]] = [("url", url), ("strategy", estrategia.upper())]
        params += [("category", c) for c in CATEGORIAS]
        with self.guard.spend(self.nome, "requisicoes", 1, nota=f"{estrategia} {url}"):
            resp = self.http.request("GET", self.endpoint, params=params, headers={"x-goog-api-key": key},
                                     respeitar_robots=False, tentativas=1, timeout=self.timeout)
        if resp.status_code != 200:
            # erro do Google: {"error": {"status": ..., "details": [{"reason": ...}]}}; o texto desempata
            raise ApiError(self.nome, classificar(resp.status_code, resp.text), resp.text[:400],
                           status=resp.status_code)
        return resumir(resp.json())


def medicao_de(resumo: dict[str, Any]) -> dict[str, Any]:
    """Nota de desempenho no celular e as métricas usadas na reforma do site (LCP e TBT em ms, CLS sem unidade)."""
    metricas = resumo.get("metricas") or {}

    def num(audit: str) -> float | None:
        v = (metricas.get(audit) or {}).get("numerico")
        return float(v) if isinstance(v, int | float) else None

    return {"nota_desempenho": (resumo.get("notas") or {}).get("performance"),
            "lcp_ms": num("largest-contentful-paint"), "cls": num("cumulative-layout-shift"),
            "tbt_ms": num("total-blocking-time"), "resumo": resumo}


@dataclass(frozen=True)
class Alvo:
    business_id: int
    nome: str
    url: str
    posicao: int  # na ordem do relatório, entre todos os leads que passam nos filtros


@dataclass
class ResultadoPagespeed:
    com_site: list[Alvo] = field(default_factory=list)  # os `topo` mais bem colocados com site próprio no ar
    fila: list[Alvo] = field(default_factory=list)  # sem medição recente
    medidos: list[Alvo] = field(default_factory=list)
    falhas: list[tuple[Alvo, str]] = field(default_factory=list)
    chamadas: int = 0
    parou: str | None = None  # por que parou antes do fim da fila


def alvos(con: sqlite3.Connection, cfg: Config, topo: int) -> list[Alvo]:
    """Os `topo` leads mais bem colocados, na ordem do relatório (com os já reportados), que têm site próprio no ar
    (classe site_real). O topo do relatório quase nunca tem site, porque ter site baixa a nota: por isso a fila
    olha os mais bem colocados entre os que têm. MEI/EI entram com o site público, como no relatório (D-044)."""
    from radar_leads.report.builder import selecionar  # o relatório importa a inspeção: import tardio

    leads = selecionar(con, cfg, incluir_reportados=True, limite=sys.maxsize).leads
    com_site = [Alvo(lead["id"], lead["nome"], lead["site"], i) for i, lead in enumerate(leads, 1)
                if lead["classe_site"] == "site_real" and lead["site"]]
    return com_site[:topo]


def medir_topo(con: sqlite3.Connection, cfg: Config, http: HttpClient, guard: QuotaGuard, *,
               dry_run: bool = False) -> ResultadoPagespeed:
    """Mede a fila no celular. Com dry_run, só monta a fila (sem chamar a API)."""
    opts = cfg.fonte("pagespeed")
    topo, teto = int(opts.get("topo", 30)), int(opts.get("max_por_run", 10))
    dias = int(opts.get("remedir_apos_dias", 30))
    repo = Repo(con)
    res = ResultadoPagespeed(com_site=alvos(con, cfg, topo))
    res.fila = [a for a in res.com_site if not repo.pagespeed_recente(a.business_id, a.url, dias)]
    if dry_run or not res.fila:
        return res
    if not get_secret("PAGESPEED_API_KEY"):
        res.parou = "PAGESPEED_API_KEY ausente no .env"
        return res
    cliente = PageSpeedClient(http, cfg, guard)
    for a in res.fila:
        if res.chamadas >= teto:
            res.parou = f"teto de {teto} chamadas por run (fontes.pagespeed.max_por_run)"
            break
        try:
            res.chamadas += 1
            resumo = cliente.analisar(a.url, "mobile")
        except (QuotaExceeded, QuotaNotConfigured) as e:
            res.chamadas -= 1  # o guard barrou antes da chamada
            res.parou = f"cota local do PageSpeed: {e}"
            break
        except RobotsBlocked:
            res.chamadas -= 1  # nenhuma chamada: o robots.txt do site não deixa
            repo.add_pagespeed(a.business_id, a.url, None, erro="robots")
            res.falhas.append((a, "robots.txt do site não permite"))
            continue
        except ApiError as e:
            if e.tipo in _PARA_TUDO:
                res.parou = _PARA_TUDO[e.tipo]
                break
            repo.add_pagespeed(a.business_id, a.url, None, erro=f"api:{e.tipo}")
            res.falhas.append((a, f"erro da API ({e.tipo})"))
            continue
        except Exception as e:  # rede: registra e segue com o próximo
            log.warning("pagespeed falhou para o negócio %s: %s", a.business_id, type(e).__name__)
            repo.add_pagespeed(a.business_id, a.url, None, erro=f"rede:{type(e).__name__}")
            res.falhas.append((a, f"falha de rede ({type(e).__name__})"))
            continue
        med = medicao_de(resumo)
        repo.add_pagespeed(a.business_id, a.url, med, erro=resumo.get("erro_lighthouse"))
        res.medidos.append(a)
    return res


def resumo_do_passo(res: ResultadoPagespeed, dias: int) -> str:
    recentes = len(res.com_site) - len(res.fila)
    linha = (f"PageSpeed: {len(res.com_site)} leads do topo com site próprio no ar · {recentes} medidos há menos de "
             f"{dias} dias · {len(res.medidos)} medidos agora · {len(res.falhas)} falhas · {res.chamadas} chamadas")
    return linha + (f" · parou: {res.parou}" if res.parou else "")
