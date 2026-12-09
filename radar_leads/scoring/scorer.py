"""Scoring configurável (pesos versionados em config.yaml), com breakdown salvo por lead."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from radar_leads.config import Config
from radar_leads.inspection.classify import CAUSAS_NAO_VERIFICADAS, CONFIANCA_QUEBRA, causa_quebra
from radar_leads.models import ScoreResult
from radar_leads.normalize.address import email_dominio_inexistente, normalizar_cidade
from radar_leads.normalize.phone import is_celular_br

CLASSES_FRACAS = {"sem_site", "so_rede_social", "plataforma_agendamento", "construtor_gratuito", "site_quebrado"}
# Negócio que só fontes sem informação de site conhecem: ninguém procurou o site dele. A lista vem do config
# (`scoring.fontes_sem_verificacao_de_site`, versionada com a nota): v2 só o CNPJ (D-031), v3 também o OSM (D-052).

ROTULOS = {
    "sem_site": "não encontrei site",
    "site_nao_verificado": "site não verificado",
    "so_rede_social": "só rede social",
    "plataforma_agendamento": "só plataforma de agendamento",
    "construtor_gratuito": "site em construtor gratuito",
    "site_quebrado": "site fora do ar ou quebrado",
    "site_quebrado_nao_verificado": "site não verificado (pode bloquear robôs ou depender de JavaScript)",
    "site_real": "já tem site próprio",
    "construtor_dominio_proprio": "site de construtor (Wix etc.)",
    "sem_ssl": "sem HTTPS",
    "sem_mobile": "não adaptado ao celular",
    "site_lento": "site lento",
    "sem_form_contato": "sem formulário de contato",
    "whatsapp": "tem WhatsApp",
    "telefone_movel": "tem celular",
    "email": "tem e-mail",
    "sem_contato": "sem forma de contato",
    "categoria_alvo": "categoria-alvo",
    "cidade_alvo": "cidade-alvo",
    "empresa_recente": "empresa aberta recentemente",
    "avaliacoes_altas_presenca_fraca": "bem avaliada e com presença fraca",
}


@dataclass
class Sinais:
    classe_site: str | None = None
    confianca: str | None = None
    http_status: int | None = None  # da inspeção: com `erro`, dá a causa do "site quebrado" (D-052)
    erro: str | None = None
    ssl: bool | None = None
    mobile: bool | None = None
    tempo_ms: int | None = None
    form_contato: bool | None = None
    construtor: bool = False
    whatsapp: bool = False
    telefone_movel: bool = False
    telefone_fixo: bool = False
    email: bool = False
    email_dominio_inexistente: bool = False  # o site do domínio do e-mail falhou no DNS (D-053)
    categoria: str | None = None
    cidade: str | None = None
    data_abertura: str | None = None
    avaliacao: float | None = None
    num_avaliacoes: int | None = None
    fontes: frozenset[str] = frozenset()


def sinais_de(business: dict[str, Any], inspecao: dict[str, Any] | None,
              payloads: dict[str, dict[str, Any]] | None = None) -> Sinais:
    insp = inspecao or {}
    avaliacao = num = None
    for p in (payloads or {}).values():
        if p.get("avaliacao") is not None:
            avaliacao, num = p.get("avaliacao"), p.get("num_avaliacoes")
    tel = business.get("telefone_e164")
    return Sinais(
        classe_site=insp.get("classe_site"),
        confianca=insp.get("confianca"),
        http_status=insp.get("http_status"),
        erro=insp.get("erro"),
        ssl=_b(insp.get("ssl")),
        mobile=_b(insp.get("mobile")),
        tempo_ms=insp.get("tempo_ms"),
        form_contato=_b(insp.get("form_contato")),
        construtor=bool(insp.get("tecnologia")) and insp.get("tecnologia") not in ("wordpress", "joomla", "drupal"),
        whatsapp=bool(insp.get("whatsapp")),
        telefone_movel=is_celular_br(tel) if tel else False,
        telefone_fixo=bool(tel) and not is_celular_br(tel),
        email=bool(business.get("email")),
        email_dominio_inexistente=email_dominio_inexistente(business.get("email"), insp),
        categoria=business.get("categoria"),
        cidade=business.get("cidade_normalizada") or normalizar_cidade(business.get("cidade")),
        data_abertura=business.get("data_abertura"),
        avaliacao=avaliacao,
        num_avaliacoes=num,
        fontes=frozenset((payloads or {}).keys()),
    )


def fontes_sem_verificacao(fontes: frozenset[str] | set[str], cfg: Config) -> bool:
    """O negócio só veio de fontes que não dizem nada sobre site (ex.: só do CNPJ ou só do OpenStreetMap)."""
    return bool(fontes) and set(fontes) <= set(cfg.scoring.fontes_sem_verificacao_de_site)


def site_nao_verificado(s: Sinais, cfg: Config) -> bool:
    return fontes_sem_verificacao(s.fontes, cfg)


def _b(v: Any) -> bool | None:
    return None if v is None else bool(v)


def pontuar(s: Sinais, cfg: Config, hoje: date | None = None) -> ScoreResult:
    p = cfg.scoring.pesos
    lim = cfg.scoring.limiares
    hoje = hoje or datetime.now(UTC).date()
    bd: dict[str, float] = {}

    def add(chave: str, mult: float = 1.0, *, como: str | None = None) -> None:
        if chave in p and p[chave] != 0:
            bd[como or chave] = round(p[chave] * mult, 2)

    classe = s.classe_site
    if classe == "sem_site":
        if site_nao_verificado(s, cfg):
            # Ninguém procurou o site (só CNPJ ou OSM): confiança no máximo baixa e motivo honesto (D-031, D-052).
            add("sem_site", cfg.scoring.confianca_sem_site.get("baixa", 0.6), como="site_nao_verificado")
        else:
            add("sem_site", cfg.scoring.confianca_sem_site.get(s.confianca or "baixa", 0.6))
    elif classe == "site_quebrado" and cfg.scoring.confianca_site_quebrado:
        # O peso segue a causa (D-052, v4): DNS/SSL inteiro, 404 e afins com confiança média, 403 e página quase
        # vazia como "site não verificado".
        causa = causa_quebra(s.http_status, s.erro)
        mult = cfg.scoring.confianca_site_quebrado.get(CONFIANCA_QUEBRA[causa], 1.0)
        add("site_quebrado", mult,
            como="site_quebrado_nao_verificado" if causa in CAUSAS_NAO_VERIFICADAS else None)
    elif classe in ("so_rede_social", "plataforma_agendamento", "construtor_gratuito", "site_quebrado", "site_real"):
        add(classe)

    if classe in ("site_real", "construtor_gratuito"):
        if classe == "site_real" and s.construtor:
            add("construtor_dominio_proprio")
        if s.ssl is False:
            add("sem_ssl")
        if s.mobile is False:
            add("sem_mobile")
        if s.tempo_ms is not None and s.tempo_ms > lim.get("site_lento_ms", 3000):
            add("site_lento")
        if s.form_contato is False:
            add("sem_form_contato")

    # v5 (D-054): e-mail de domínio inexistente não chega, então não é contato. Sem a chave no config (notas
    # antigas), ele conta como antes.
    email = s.email and not (s.email_dominio_inexistente and not cfg.scoring.email_de_dominio_inexistente_conta)
    if s.whatsapp:
        add("whatsapp")
    if s.telefone_movel:
        add("telefone_movel")
    if email:
        add("email")
    if not (s.whatsapp or s.telefone_movel or s.telefone_fixo or email):
        add("sem_contato")

    if s.categoria and s.categoria in cfg.busca.categorias:
        add("categoria_alvo")
    cidades = {normalizar_cidade(c.nome) for c in cfg.busca.cidades}
    if s.cidade and s.cidade in cidades:
        add("cidade_alvo")
    if s.data_abertura:
        try:
            dias = (hoje - date.fromisoformat(s.data_abertura)).days
            if 0 <= dias <= lim.get("empresa_recente_dias", 365):
                add("empresa_recente")
        except ValueError:
            pass
    if (s.avaliacao is not None and s.num_avaliacoes is not None and classe in CLASSES_FRACAS
            and s.avaliacao >= lim.get("avaliacao_min", 4.5) and s.num_avaliacoes >= lim.get("avaliacoes_min", 20)):
        add("avaliacoes_altas_presenca_fraca")

    return ScoreResult(score=round(sum(bd.values()), 2), breakdown=bd, versao=cfg.scoring.versao)
