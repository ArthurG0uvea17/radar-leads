"""Modelos compartilhados entre fontes, normalização, inspeção, scoring e relatório."""

from __future__ import annotations

import calendar
import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field

TipoPessoa = Literal["pj", "mei", "empresario_individual", "desconhecido"]
# CNPJ de pessoa física: cadastro com dados do dono (D-008, D-044).
PESSOA_FISICA: frozenset[str] = frozenset({"mei", "empresario_individual"})
ClasseSite = Literal["sem_site", "so_rede_social", "plataforma_agendamento", "construtor_gratuito", "site_real",
                     "site_quebrado"]
Confianca = Literal["baixa", "media", "alta"]


def resolver_aberta_desde(valor: Any, hoje: date | None = None) -> date | None:
    """`aberta_desde` do config ou de `--aberta-desde` (D-022): "AAAA-MM-DD" ou "N meses" (contados de hoje)."""
    if valor is None or valor == "":
        return None
    if isinstance(valor, date):  # o YAML já entrega 2025-12-01 sem aspas como data
        return valor
    s = str(valor).strip().lower()
    m = re.fullmatch(r"(\d{1,3})\s*(?:m|mes|mês|meses)", s)
    if m:
        hoje = hoje or date.today()
        total = hoje.year * 12 + hoje.month - 1 - int(m.group(1))
        ano, mes = divmod(total, 12)
        return date(ano, mes + 1, min(hoje.day, calendar.monthrange(ano, mes + 1)[1]))
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise ValueError(f"aberta_desde inválido: {valor!r} (use AAAA-MM-DD ou \"12 meses\")") from None


class SearchQuery(BaseModel):
    cidade: str
    regiao: str | None = None  # UF no Brasil
    pais: str = "BR"
    categorias: list[str] = Field(default_factory=list)
    regiao_telefone: str = "BR"
    limite: int | None = None
    aberta_desde: date | None = None  # só empresas abertas a partir desta data; só o cnpj_receita usa (D-022)


class RawBusiness(BaseModel):
    """Registro como veio da fonte (antes de normalizar e deduplicar)."""

    fonte: str
    id_externo: str
    nome: str
    razao_social: str | None = None
    categoria: str | None = None
    cidade: str | None = None
    regiao: str | None = None
    pais: str = "BR"
    endereco: str | None = None
    lat: float | None = None
    lon: float | None = None
    telefones: list[str] = Field(default_factory=list)
    whatsapp: list[str] = Field(default_factory=list)  # números declarados como WhatsApp pela fonte
    emails: list[str] = Field(default_factory=list)
    site_url: str | None = None
    redes: dict[str, str] = Field(default_factory=dict)
    cnpj: str | None = None
    tipo_pessoa: TipoPessoa = "desconhecido"
    data_abertura: str | None = None  # AAAA-MM-DD
    # Fontes com avaliações (Fase 2/3); None = desconhecido.
    avaliacao: float | None = None
    num_avaliacoes: int | None = None
    payload_resumido: dict[str, Any] = Field(default_factory=dict)


class Phone(BaseModel):
    e164: str
    movel: bool
    regiao: str


class NormalizedBusiness(BaseModel):
    raw: RawBusiness
    nome: str
    nome_normalizado: str
    cidade: str | None
    cidade_normalizada: str | None
    telefones: list[Phone]
    emails: list[str]
    site_url: str | None
    cnpj: str | None


class InspectionResult(BaseModel):
    classe_site: ClasseSite
    confianca: Confianca = "alta"
    url_testada: str | None = None
    url_final: str | None = None
    http_status: int | None = None
    tecnologia: str | None = None
    construtor: bool = False
    ssl: bool | None = None
    mobile: bool | None = None
    tempo_ms: int | None = None
    form_contato: bool | None = None
    analytics: list[str] = Field(default_factory=list)
    whatsapp: str | None = None
    whatsapp_origem: str | None = None  # wa_me | celular_br
    emails: list[str] = Field(default_factory=list)
    telefones: list[str] = Field(default_factory=list)
    redes: dict[str, str] = Field(default_factory=dict)
    paginas: int = 0
    erro: str | None = None


class ScoreResult(BaseModel):
    score: float
    breakdown: dict[str, float]
    versao: str
