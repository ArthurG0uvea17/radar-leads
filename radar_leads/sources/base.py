"""Interface comum das fontes + registry.

Cada fonte implementa `discover(query) -> Iterator[RawBusiness]` e declara `cost_model`,
`requires_keys` e `free_quota`. Fonte sem chave no .env fica desativada com aviso (não quebra o run).
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, ClassVar

from radar_leads.config import Config, get_secret
from radar_leads.http import HttpClient
from radar_leads.models import RawBusiness, SearchQuery
from radar_leads.quota import QuotaGuard

log = logging.getLogger(__name__)


class CostModel(StrEnum):
    FREE = "free"                # sem custo nem cota externa (ex.: arquivos locais)
    FREE_RATE_LIMITED = "free_rate_limited"  # grátis, mas com política de uso (cota própria no ledger)
    PER_REQUEST = "per_request"
    PER_RESULT = "per_result"
    USD = "usd"


@dataclass(frozen=True)
class QuotaSpec:
    unidade: str
    periodo: str
    limite: float
    nota: str = ""


@dataclass
class SourceContext:
    cfg: Config
    http: HttpClient
    guard: QuotaGuard


class Source(ABC):
    name: ClassVar[str]
    cost_model: ClassVar[CostModel]
    requires_keys: ClassVar[tuple[str, ...]] = ()
    free_quota: ClassVar[QuotaSpec | None] = None

    def __init__(self, ctx: SourceContext) -> None:
        self.ctx = ctx
        self.cfg = ctx.cfg
        self.opts: dict[str, Any] = ctx.cfg.fonte(self.name)

    @abstractmethod
    def discover(self, query: SearchQuery) -> Iterator[RawBusiness]: ...

    def disponivel(self) -> tuple[bool, str | None]:
        """Checagens além de enabled/chaves (ex.: dados locais presentes, robots). (ok, motivo)"""
        return True, None

    def plano(self, query: SearchQuery) -> dict[str, Any]:
        """Estimativa para --dry-run: consumo de cota projetado, sem rede."""
        return {}

    def secret(self, name: str) -> str | None:
        return get_secret(name)


REGISTRY: dict[str, type[Source]] = {}


def register(cls: type[Source]) -> type[Source]:
    REGISTRY[cls.name] = cls
    return cls


NAO_DESCOBERTA = frozenset({"site_inspector", "pagespeed"})  # ligadas no config, mas não descobrem negócios


def nomes_de_fontes(somente: str | None) -> set[str]:
    """'cnpj_receita, osm_overpass' -> {'cnpj_receita', 'osm_overpass'}; None ou vazio -> set() (todas)."""
    return {s.strip() for s in (somente or "").split(",") if s.strip()}


def build_sources(ctx: SourceContext, *, somente: str | None = None) -> list[Source]:
    # importa as implementações para popular o registry
    from radar_leads.sources import apify_gmaps, cnpj_receita, foursquare, osm_overpass  # noqa: F401

    pedidas = nomes_de_fontes(somente)
    ativas: list[Source] = []
    for nome, opts in ctx.cfg.fontes.items():
        if nome in NAO_DESCOBERTA or (pedidas and nome not in pedidas):
            continue
        if not (opts or {}).get("enabled", False):
            continue
        if not pedidas and (opts or {}).get("fora_do_run_padrao"):
            log.info("fonte fora do run padrão; só roda pedida em --fonte (D-023)", extra={"fonte": nome})
            continue
        cls = REGISTRY.get(nome)
        if cls is None:
            log.warning("fonte habilitada mas ainda não implementada; ignorando", extra={"fonte": nome})
            continue
        faltando = [k for k in cls.requires_keys if not get_secret(k)]
        if faltando:
            log.warning("fonte desativada: chave ausente no .env", extra={"fonte": nome, "chaves": faltando})
            continue
        if cls.cost_model not in (CostModel.FREE,) and not ctx.cfg.cotas.fontes.get(nome):
            log.warning("fonte desativada: sem cota configurada (fail-closed)", extra={"fonte": nome})
            continue
        src = cls(ctx)
        ok, motivo = src.disponivel()
        if not ok:
            log.warning("fonte desativada: %s", motivo, extra={"fonte": nome})
            continue
        ativas.append(src)
    for nome in sorted(pedidas - {s.name for s in ativas}):
        log.warning("fonte pedida não está ativa", extra={"fonte": nome})
    return ativas
