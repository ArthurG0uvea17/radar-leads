"""Oportunidade de venda de cada lead (D-042): site novo, reforma do site ou automação do atendimento.

É um rótulo à parte e não mexe na nota. Motivo e rascunho usam só o que o sistema mediu: a inspeção do site,
o link de WhatsApp, a agenda online, a nota e as avaliações do Google Maps e, para o site próprio dos leads do topo,
o PageSpeed no celular (D-046). A versão do CMS não é medida, então não entra.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from radar_leads.config import Config
from radar_leads.normalize.address import host
from radar_leads.scoring.scorer import FONTES_SEM_VERIFICACAO_DE_SITE

ROTULO_OPORTUNIDADE = {
    "site_novo": "Site novo", "reforma_site": "Reforma do site",
    "automacao_atendimento": "Automação de atendimento", "nenhuma": "Nenhuma medida",
}
CLASSES_SITE_NOVO = frozenset({"sem_site", "so_rede_social", "plataforma_agendamento", "construtor_gratuito",
                               "site_quebrado"})
CLASSES_COM_URL = frozenset({"construtor_gratuito", "site_quebrado", "site_real"})
REDES_SOCIAIS = {"instagram": "Instagram", "facebook": "Facebook", "tiktok": "TikTok"}


@dataclass(frozen=True)
class Fatos:
    """O que foi medido e pode ser citado no motivo e no rascunho."""

    classe_site: str | None = None
    site_nao_verificado: bool = False  # só o CNPJ conhece o negócio: ninguém procurou o site no Maps (D-031)
    host_site: str | None = None  # site testado (construtor, fora do ar ou site próprio)
    redes_sociais: tuple[str, ...] = ()  # "Instagram", "Facebook"...
    whatsapp: str | None = None  # "wa_me" (link encontrado), "celular_br" (celular, provável WhatsApp) ou None
    agenda: str | None = None  # host da agenda online reconhecida
    avaliacao: float | None = None  # Google Maps
    num_avaliacoes: int | None = None  # Google Maps
    sem_https: bool = False
    sem_mobile: bool = False
    tempo_ms: int | None = None
    lento: bool = False  # tempo_ms acima de `oportunidades.reforma_site.lento_ms`
    # PageSpeed no celular (D-046), só da medição do próprio site testado; cada "ruim" passa do limite do config
    nota_celular: int | None = None  # desempenho, 0-100
    nota_celular_baixa: bool = False
    lcp_ms: float | None = None  # tempo até o conteúdo principal aparecer
    lcp_lento: bool = False
    cls: float | None = None  # quanto a página muda de lugar enquanto carrega
    cls_alto: bool = False
    tbt_ms: float | None = None  # tempo em que a página fica sem responder enquanto carrega
    tbt_alto: bool = False


@dataclass(frozen=True)
class Oportunidade:
    tipo: str
    motivo: str  # uma linha, só com fatos medidos
    enfraquecida: bool = False  # automação com agenda online já em uso: nunca é a principal

    @property
    def rotulo(self) -> str:
        return ROTULO_OPORTUNIDADE[self.tipo]


@dataclass(frozen=True)
class Analise:
    principal: Oportunidade
    secundarias: tuple[Oportunidade, ...]
    fatos: Fatos


def _nao(valor: Any) -> bool:
    """Medido e negativo. O SQLite devolve 0/1; None = não medido."""
    return valor is not None and not bool(valor)


def _pagespeed(ps: dict[str, Any] | None, host_site: str | None, cfg: Config) -> dict[str, Any]:
    """Campos do PageSpeed para os Fatos: só medição sem erro e da mesma URL do site testado."""
    if not ps or ps.get("erro") or not host_site or host(ps.get("url")) != host_site:
        return {}
    lim = cfg.oportunidades.reforma_site
    nota, lcp, cls, tbt = ps.get("nota_desempenho"), ps.get("lcp_ms"), ps.get("cls"), ps.get("tbt_ms")
    return {
        "nota_celular": nota, "nota_celular_baixa": nota is not None and nota < lim.pagespeed_nota_min,
        "lcp_ms": lcp, "lcp_lento": lcp is not None and lcp > lim.pagespeed_lcp_max_ms,
        "cls": cls, "cls_alto": cls is not None and cls > lim.pagespeed_cls_max,
        "tbt_ms": tbt, "tbt_alto": tbt is not None and tbt > lim.pagespeed_tbt_max_ms,
    }


def fatos_de(b: dict[str, Any], insp: dict[str, Any] | None, payloads: dict[str, dict[str, Any]],
             cfg: Config, pagespeed: dict[str, Any] | None = None) -> Fatos:
    """`pagespeed`: a última medição do negócio (D-046); só conta se for do site testado e o site for próprio."""
    insp = insp or {}
    classe = insp.get("classe_site")
    redes = {**(b.get("redes") or {}), **(insp.get("redes") or {})}
    agenda = redes.get("agendamento") or (insp.get("url_testada") if classe == "plataforma_agendamento" else None)
    url = insp.get("url_final") or insp.get("url_testada") or b.get("site_url")
    mapa = [p for f, p in payloads.items() if f in cfg.dedupe.fontes_mapa and p.get("avaliacao") is not None]
    fontes = set(payloads)
    host_site = host(url) if classe in CLASSES_COM_URL and url else None
    return Fatos(
        classe_site=classe,
        site_nao_verificado=classe == "sem_site" and bool(fontes) and fontes <= FONTES_SEM_VERIFICACAO_DE_SITE,
        host_site=host_site,
        redes_sociais=tuple(r for k, r in REDES_SOCIAIS.items() if redes.get(k)),
        whatsapp=insp.get("whatsapp_origem") if insp.get("whatsapp") else None,
        agenda=host(agenda) or agenda if agenda else None,
        avaliacao=float(mapa[0]["avaliacao"]) if mapa else None,
        num_avaliacoes=int(mapa[0]["num_avaliacoes"]) if mapa and mapa[0].get("num_avaliacoes") is not None else None,
        sem_https=classe == "site_real" and _nao(insp.get("ssl")),
        sem_mobile=classe == "site_real" and _nao(insp.get("mobile")),
        tempo_ms=insp.get("tempo_ms") if classe == "site_real" else None,
        lento=classe == "site_real" and (insp.get("tempo_ms") or 0) > cfg.oportunidades.reforma_site.lento_ms,
        **(_pagespeed(pagespeed, host_site, cfg) if classe == "site_real" else {}),
    )


def _juntar(itens: list[str], e: str = "e") -> str:
    return itens[0] if len(itens) == 1 else ", ".join(itens[:-1]) + f" {e} " + itens[-1]


def _segundos(ms: float) -> str:
    return f"{ms / 1000:.1f}".replace(".", ",")


def problemas_do_site(f: Fatos) -> list[str]:
    probs = []
    if f.sem_https:
        probs.append("sem HTTPS")
    if f.sem_mobile:
        probs.append("não adaptado ao celular")
    if f.lento and f.tempo_ms:
        probs.append(f"levou {_segundos(f.tempo_ms)} s para responder")
    return probs + problemas_pagespeed(f)


def problemas_pagespeed(f: Fatos) -> list[str]:
    """Problemas do PageSpeed no celular (D-046), para o motivo."""
    probs = []
    if f.nota_celular_baixa and f.nota_celular is not None:
        probs.append(f"nota {f.nota_celular}/100 de desempenho no celular (PageSpeed)")
    if f.lcp_lento and f.lcp_ms:
        probs.append(f"conteúdo principal em {_segundos(f.lcp_ms)} s no celular")
    if f.cls_alto and f.cls is not None:
        probs.append(f"página muda de lugar ao carregar (CLS {f.cls:.2f})".replace(".", ","))
    if f.tbt_alto and f.tbt_ms:
        probs.append(f"{_segundos(f.tbt_ms)} s sem responder ao carregar")
    return probs


def _canal_unico(f: Fatos) -> str:
    if len(f.redes_sociais) == 1:
        return f"o {f.redes_sociais[0]} é o único canal online que encontrei"
    if f.redes_sociais:
        return f"as redes sociais ({_juntar(list(f.redes_sociais))}) são os únicos canais online que encontrei"
    return "só encontrei rede social, sem site próprio"


def _motivo_site_novo(f: Fatos) -> str:
    if f.classe_site == "sem_site":
        return "não encontrei site" + (" (só no CNPJ; não conferido no Google Maps)" if f.site_nao_verificado else "")
    if f.classe_site == "so_rede_social":
        return _canal_unico(f)
    if f.classe_site == "plataforma_agendamento":
        return f"só agenda online ({f.agenda}), sem site próprio" if f.agenda else "só agenda online, sem site próprio"
    if f.classe_site == "construtor_gratuito":
        return f"site em endereço gratuito ({f.host_site})"
    return f"o site {f.host_site} não abriu" if f.host_site else "o site não abriu"


def whatsapp_aceito(f: Fatos, cfg: Config) -> bool:
    return f.whatsapp == "wa_me" or (f.whatsapp == "celular_br"
                                      and cfg.oportunidades.automacao_atendimento.aceitar_celular_como_whatsapp)


def tem_movimento(f: Fatos, cfg: Config) -> bool:
    c = cfg.oportunidades.automacao_atendimento
    return (f.avaliacao is not None and f.num_avaliacoes is not None
            and f.avaliacao >= c.avaliacao_min and f.num_avaliacoes >= c.avaliacoes_min)


def _nota(x: float) -> str:
    return f"{x:.1f}".replace(".", ",")


def _motivo_automacao(f: Fatos) -> str:
    wa = ("atende pelo WhatsApp (link encontrado)" if f.whatsapp == "wa_me"
          else "contato por celular (provável WhatsApp)")
    mov = f"{f.num_avaliacoes} avaliações no Google Maps, nota {_nota(f.avaliacao or 0)}"
    agenda = f"já usa agenda online ({f.agenda})" if f.agenda else "sem agenda online encontrada"
    return f"{wa}; {mov}; {agenda}"


def _motivo_nenhuma(f: Fatos, cfg: Config) -> str:
    partes = []
    if f.classe_site == "site_real":
        partes.append("site próprio sem problema medido")
    elif f.classe_site is None:
        partes.append("site ainda não inspecionado")
    if f.agenda:
        partes.append(f"já usa agenda online ({f.agenda})")
    if not whatsapp_aceito(f, cfg):
        partes.append("sem WhatsApp encontrado")
    elif f.num_avaliacoes is None or f.avaliacao is None:
        partes.append("sem avaliações do Google Maps")
    elif f.avaliacao < cfg.oportunidades.automacao_atendimento.avaliacao_min:
        partes.append(f"nota {_nota(f.avaliacao)} no Google Maps (abaixo de "
                      f"{_nota(cfg.oportunidades.automacao_atendimento.avaliacao_min)})")
    elif not tem_movimento(f, cfg):
        partes.append(f"{f.num_avaliacoes} avaliações no Google Maps (abaixo de "
                      f"{cfg.oportunidades.automacao_atendimento.avaliacoes_min})")
    return "; ".join(partes) or "nenhum sinal medido"


def classificar(f: Fatos, cfg: Config) -> Analise:
    """Oportunidades que valem, na ordem de `oportunidades.prioridade`; a primeira que não está enfraquecida é a
    principal. Sem nenhuma forte: principal "nenhuma", e as enfraquecidas viram secundárias."""
    achadas: dict[str, Oportunidade] = {}
    if f.classe_site in CLASSES_SITE_NOVO:
        achadas["site_novo"] = Oportunidade("site_novo", _motivo_site_novo(f))
    probs = problemas_do_site(f) if f.classe_site == "site_real" else []
    if probs:
        achadas["reforma_site"] = Oportunidade("reforma_site", f"site no ar, mas {_juntar(probs)}")
    if whatsapp_aceito(f, cfg) and tem_movimento(f, cfg):
        achadas["automacao_atendimento"] = Oportunidade("automacao_atendimento", _motivo_automacao(f),
                                                        enfraquecida=bool(f.agenda))
    ordem = [achadas[t] for t in cfg.oportunidades.prioridade if t in achadas]
    principal = next((o for o in ordem if not o.enfraquecida), None)
    if principal is None:
        return Analise(Oportunidade("nenhuma", _motivo_nenhuma(f, cfg)), tuple(ordem), f)
    return Analise(principal, tuple(o for o in ordem if o is not principal), f)


def analisar(b: dict[str, Any], insp: dict[str, Any] | None, payloads: dict[str, dict[str, Any]],
             cfg: Config, pagespeed: dict[str, Any] | None = None) -> Analise:
    return classificar(fatos_de(b, insp, payloads, cfg, pagespeed), cfg)
