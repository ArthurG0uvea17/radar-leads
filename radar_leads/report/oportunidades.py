"""Oportunidade de venda de cada lead: site novo, reforma do site ou automação do atendimento (D-042, D-052).

Cada lead tem uma oportunidade principal e um "também" com as outras que valem (ex.: o pacote site novo + automação).
É um rótulo à parte e não mexe na nota. Motivo e rascunho usam só o que o sistema mediu: a inspeção do site, o link de
WhatsApp e o telefone publicados, a agenda online, as avaliações do Google Maps, o horário publicado no OpenStreetMap
e, para o site próprio dos leads do topo, o PageSpeed no celular (D-046). A versão do CMS não é medida, então não entra.

Nada é presumido (D-052): "sem site" de negócio que só fontes sem informação de site conhecem (CNPJ, OpenStreetMap) é
"não verificado", site ainda não inspecionado também, e site que respondeu 403 ou uma página quase vazia ao robô
também (pode estar bloqueando robôs ou depender de JavaScript); os três ficam com confiança baixa. Site que não abre
por DNS inexistente ou erro de SSL é falha medida; 404 e afins, falha com confiança menor.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from radar_leads.config import Config
from radar_leads.inspection.classify import CAUSAS_NAO_VERIFICADAS, CAUSAS_QUEBRA, causa_quebra
from radar_leads.normalize.address import host

ROTULO_OPORTUNIDADE = {
    "site_novo": "Site novo", "reforma_site": "Reforma do site",
    "automacao_atendimento": "Automação de atendimento", "nenhuma": "Nenhuma medida",
}
CLASSES_SITE_NOVO = frozenset({"sem_site", "so_rede_social", "plataforma_agendamento", "construtor_gratuito",
                               "site_quebrado"})
CLASSES_COM_URL = frozenset({"construtor_gratuito", "site_quebrado", "site_real"})
# Classes que dizem "não há site próprio": só valem como fato quando alguém procurou o site (D-031, D-052).
CLASSES_SEM_SITE_PROPRIO = frozenset({"sem_site", "so_rede_social"})
REDES_SOCIAIS = {"instagram": "Instagram", "facebook": "Facebook", "tiktok": "TikTok"}
NOME_FONTE = {"cnpj_receita": "CNPJ", "osm_overpass": "OpenStreetMap", "foursquare": "Foursquare"}
# Site que respondeu 403 ou uma página quase vazia ao robô (D-052): pode abrir normalmente para uma pessoa.
MOTIVO_BLOQUEIO = "pode estar bloqueando robôs ou depender de JavaScript"


@dataclass(frozen=True)
class Fatos:
    """O que foi medido e pode ser citado no motivo e no rascunho."""

    classe_site: str | None = None  # None = site ainda não inspecionado
    # "sem site" ou "só rede social", mas só fontes sem informação de site conhecem o negócio: ninguém procurou o site
    site_nao_verificado: bool = False
    fontes_sem_site: tuple[str, ...] = ()  # essas fontes, quando o site não foi verificado
    host_site: str | None = None  # site testado (construtor, fora do ar ou site próprio)
    quebra: str | None = None  # causa do "site quebrado" (chave de CAUSAS_QUEBRA), só nessa classe (D-052)
    redes_sociais: tuple[str, ...] = ()  # "Instagram", "Facebook"...
    whatsapp: str | None = None  # "wa_me" (link encontrado), "celular_br" (celular, provável WhatsApp) ou None
    telefone: bool = False  # telefone publicado (o contato principal; num MEI/EI, só o público)
    agenda: str | None = None  # host da agenda online reconhecida
    avaliacao: float | None = None  # Google Maps
    num_avaliacoes: int | None = None  # Google Maps
    categoria: str | None = None
    horario: bool = False  # horário de funcionamento publicado (OpenStreetMap)
    form_contato: bool | None = None  # site próprio: formulário de contato (None = não medido)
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

    @property
    def inspecionado(self) -> bool:
        return self.classe_site is not None

    @property
    def site_bloqueado_ou_vazio(self) -> bool:
        """"Site quebrado" por 403 ou página quase vazia: o robô não conseguiu ver o site (D-052)."""
        return self.quebra in CAUSAS_NAO_VERIFICADAS

    @property
    def nao_verificado(self) -> bool:
        """Sem medição do site: "sem site" que ninguém conferiu, site ainda não inspecionado, ou site que respondeu 403
        ou uma página quase vazia ao robô (D-052)."""
        return self.site_nao_verificado or not self.inspecionado or self.site_bloqueado_ou_vazio


@dataclass(frozen=True)
class Oportunidade:
    tipo: str
    motivo: str  # uma linha, só com fatos medidos
    enfraquecida: bool = False  # nunca é a principal: fica só em "também"

    @property
    def rotulo(self) -> str:
        return ROTULO_OPORTUNIDADE[self.tipo]


@dataclass(frozen=True)
class Analise:
    principal: Oportunidade
    secundarias: tuple[Oportunidade, ...]  # o "também"
    fatos: Fatos
    sinais: SinaisAutomacao | None = None  # sinais da automação, para o rascunho citar um deles (D-052)

    @property
    def tambem(self) -> tuple[Oportunidade, ...]:
        return self.secundarias

    @property
    def confianca(self) -> str:
        """"baixa" sem medição do site (D-031, D-052); senão "normal"."""
        return "baixa" if self.fatos.nao_verificado else "normal"


def _nao(valor: Any) -> bool:
    """Medido e negativo. O SQLite devolve 0/1; None = não medido."""
    return valor is not None and not bool(valor)


def _bool(valor: Any) -> bool | None:
    return None if valor is None else bool(valor)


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
    from radar_leads.scoring.scorer import fontes_sem_verificacao

    insp = insp or {}
    classe = insp.get("classe_site")
    redes = {**(b.get("redes") or {}), **(insp.get("redes") or {})}
    agenda = redes.get("agendamento") or (insp.get("url_testada") if classe == "plataforma_agendamento" else None)
    url = insp.get("url_final") or insp.get("url_testada") or b.get("site_url")
    mapa = [p for f, p in payloads.items() if f in cfg.dedupe.fontes_mapa and p.get("avaliacao") is not None]
    fontes = set(payloads)
    nao_verif = classe in CLASSES_SEM_SITE_PROPRIO and fontes_sem_verificacao(fontes, cfg)
    host_site = host(url) if classe in CLASSES_COM_URL and url else None
    osm = payloads.get("osm_overpass") or {}
    return Fatos(
        classe_site=classe,
        site_nao_verificado=nao_verif,
        fontes_sem_site=tuple(sorted(fontes)) if nao_verif else (),
        host_site=host_site,
        quebra=causa_quebra(insp.get("http_status"), insp.get("erro")) if classe == "site_quebrado" else None,
        redes_sociais=tuple(r for k, r in REDES_SOCIAIS.items() if redes.get(k)),
        whatsapp=insp.get("whatsapp_origem") if insp.get("whatsapp") else None,
        telefone=bool(b.get("telefone_e164")),
        agenda=host(agenda) or agenda if agenda else None,
        avaliacao=float(mapa[0]["avaliacao"]) if mapa else None,
        num_avaliacoes=int(mapa[0]["num_avaliacoes"]) if mapa and mapa[0].get("num_avaliacoes") is not None else None,
        categoria=b.get("categoria"),
        horario=bool((osm.get("tags") or {}).get("opening_hours")),
        form_contato=_bool(insp.get("form_contato")) if classe == "site_real" else None,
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


def _nota(x: float) -> str:
    return f"{x:.1f}".replace(".", ",")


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


def _so_nas_fontes(f: Fatos) -> str:
    """"só no CNPJ", "só no OpenStreetMap", "só no CNPJ e no OpenStreetMap"."""
    nomes = [NOME_FONTE.get(x, x) for x in f.fontes_sem_site]
    return "só " + _juntar([f"no {n}" for n in nomes]) if nomes else ""


def fatos_legiveis(f: Fatos) -> list[tuple[str, str]]:
    """Os fatos medidos, em (rótulo, valor), para o detalhe do painel (D-051). Só o que foi medido: o que ninguém mediu
    não aparece, nem como "não"."""
    out: list[tuple[str, str]] = []
    if f.site_nao_verificado:
        onde = _so_nas_fontes(f)
        out.append(("Site", f"não verificado: {onde + ', ' if onde else ''}ninguém procurou no Google Maps"))
    elif not f.inspecionado:
        out.append(("Site", "não verificado: ainda não inspecionado"))
    elif f.site_bloqueado_ou_vazio:
        out.append(("Site", f"não verificado: {MOTIVO_BLOQUEIO}"))
    if f.host_site:
        out.append(("Site testado", f.host_site))
    if f.quebra:
        out.append(("Resultado do teste", CAUSAS_QUEBRA[f.quebra]))
    if f.tempo_ms:
        out.append(("Resposta do site", f"{_segundos(f.tempo_ms)} s" + (" (lento)" if f.lento else "")))
    if f.sem_https:
        out.append(("HTTPS", "não tem"))
    if f.sem_mobile:
        out.append(("Celular", "página não adaptada"))
    if f.form_contato is not None:
        out.append(("Formulário de contato", "tem" if f.form_contato else "não tem"))
    if f.nota_celular is not None:
        baixa = " (baixa)" if f.nota_celular_baixa else ""
        out.append(("PageSpeed no celular", f"nota {f.nota_celular}/100{baixa}"))
    if f.lcp_ms:
        out.append(("Conteúdo principal (LCP)", f"{_segundos(f.lcp_ms)} s" + (" (lento)" if f.lcp_lento else "")))
    if f.cls is not None:
        out.append(("Mudança de lugar (CLS)", f"{f.cls:.2f}".replace(".", ",") + (" (alta)" if f.cls_alto else "")))
    if f.tbt_ms:
        out.append(("Sem responder ao carregar (TBT)", f"{_segundos(f.tbt_ms)} s" + (" (alto)" if f.tbt_alto else "")))
    if f.whatsapp:
        out.append(("WhatsApp", "link wa.me encontrado" if f.whatsapp == "wa_me"
                    else "celular (provável WhatsApp, não confirmado)"))
    if f.telefone:
        out.append(("Telefone", "publicado"))
    if f.agenda:
        out.append(("Agenda online", f.agenda))
    if f.avaliacao is not None:
        n = f" com {f.num_avaliacoes} avaliações" if f.num_avaliacoes is not None else ""
        out.append(("Google Maps", f"nota {_nota(f.avaliacao)}{n}"))
    if f.horario:
        out.append(("Horário de funcionamento", "publicado (OpenStreetMap)"))
    if f.redes_sociais:
        out.append(("Redes sociais", _juntar(list(f.redes_sociais))))
    return out


def _canal_unico(f: Fatos) -> str:
    if len(f.redes_sociais) == 1:
        return f"o {f.redes_sociais[0]} é o único canal online que encontrei"
    if f.redes_sociais:
        return f"as redes sociais ({_juntar(list(f.redes_sociais))}) são os únicos canais online que encontrei"
    return "só encontrei rede social, sem site próprio"


def _motivo_site_novo(f: Fatos) -> str:
    if f.classe_site == "sem_site":
        if not f.site_nao_verificado:
            return "não encontrei site"
        onde = _so_nas_fontes(f)
        return f"não encontrei site ({onde + '; ' if onde else ''}não conferido no Google Maps)"
    if f.classe_site == "so_rede_social":
        if not f.site_nao_verificado:
            return _canal_unico(f)
        onde = _so_nas_fontes(f)
        return f"{_canal_unico(f)} ({onde + '; ' if onde else ''}site não conferido no Google Maps)"
    if f.classe_site == "plataforma_agendamento":
        return f"só agenda online ({f.agenda}), sem site próprio" if f.agenda else "só agenda online, sem site próprio"
    if f.classe_site == "construtor_gratuito":
        return f"site em endereço gratuito ({f.host_site})"
    site = f"o site {f.host_site}" if f.host_site else "o site"
    if f.site_bloqueado_ou_vazio:
        return f"{site} não foi verificado ({MOTIVO_BLOQUEIO})"
    causa = f": {CAUSAS_QUEBRA[f.quebra]}" if f.quebra else ""
    return f"{site} não abre{causa}"


# ---- automação do atendimento (D-052) ------------------------------------------------------------------------

@dataclass(frozen=True)
class SinaisAutomacao:
    """Sinais medidos para a automação do atendimento. Nenhum é presumido."""

    canal: str | None  # "wa_me" (link medido), "celular" (provável WhatsApp, não confirmado), "telefone" ou None
    agenda_importa: bool  # categoria em que agenda e atendimento importam: sinal forte
    volume: bool  # avaliações no Google Maps acima do mínimo: sinal forte
    pedidos_com_horario: bool  # restaurante/hamburgueria com horário publicado: sinal fraco (só "também")
    sem_botao_nem_form: bool  # site próprio medido sem link wa.me e sem formulário de contato

    @property
    def forte(self) -> bool:
        return self.agenda_importa or self.volume


def sinais_automacao(f: Fatos, cfg: Config) -> SinaisAutomacao:
    c = cfg.oportunidades.automacao_atendimento
    canal = ("wa_me" if f.whatsapp == "wa_me" else "celular" if f.whatsapp == "celular_br"
             else "telefone" if f.telefone else None)
    return SinaisAutomacao(
        canal=canal,
        agenda_importa=f.categoria in c.categorias_agenda,
        volume=f.num_avaliacoes is not None and f.num_avaliacoes >= c.avaliacoes_min,
        pedidos_com_horario=f.categoria in c.categorias_pedidos and f.horario,
        sem_botao_nem_form=f.classe_site == "site_real" and f.whatsapp != "wa_me" and f.form_contato is False,
    )


def _rotulo_categoria(cat: str | None, cfg: Config) -> str:
    return cfg.categorias[cat].rotulo.lower() if cat in cfg.categorias else (cat or "categoria")


def _motivo_automacao(f: Fatos, s: SinaisAutomacao, cfg: Config) -> str:
    partes = [{"wa_me": "atende pelo WhatsApp (link encontrado)",
               "celular": "celular publicado (provável WhatsApp, não confirmado)",
               "telefone": "telefone publicado"}[s.canal or "telefone"]]
    if s.agenda_importa:
        partes.append(f"{_rotulo_categoria(f.categoria, cfg)}: agenda e atendimento importam")
    if s.volume:
        nota = f" (nota {_nota(f.avaliacao)})" if f.avaliacao is not None else ""
        partes.append(f"{f.num_avaliacoes} avaliações no Google Maps{nota}")
    if not s.forte and s.pedidos_com_horario:
        partes.append(f"{_rotulo_categoria(f.categoria, cfg)} com horário publicado (sinal fraco: só também)")
    elif f.horario:
        partes.append("horário publicado")
    if s.sem_botao_nem_form:
        partes.append("site sem link de WhatsApp nem formulário de contato")
    if f.agenda:
        partes.append(f"já usa agenda online ({f.agenda})")
    elif f.inspecionado:
        partes.append("sem agenda online encontrada")
    else:
        partes.append("agenda não verificada (site ainda não inspecionado)")
    return "; ".join(partes)


def _motivo_nenhuma(f: Fatos, s: SinaisAutomacao, cfg: Config) -> str:
    partes = []
    if f.classe_site == "site_real":
        partes.append("site próprio sem problema medido")
    elif not f.inspecionado:
        partes.append("site ainda não inspecionado")
    if f.agenda:
        partes.append(f"já usa agenda online ({f.agenda})")
    if not s.canal:
        partes.append("sem WhatsApp nem telefone publicado")
    elif not s.forte and s.pedidos_com_horario:
        partes.append(f"{_rotulo_categoria(f.categoria, cfg)} com horário publicado é sinal fraco para automação")
    elif not s.forte:
        partes.append("sem sinal forte de demanda (categoria de agenda ou "
                      f"{cfg.oportunidades.automacao_atendimento.avaliacoes_min}+ avaliações no Google Maps)")
    return "; ".join(partes) or "nenhum sinal medido"


def classificar(f: Fatos, cfg: Config) -> Analise:
    """Oportunidades que valem, na ordem de `oportunidades.prioridade`; a primeira que não está enfraquecida é a
    principal e as outras ficam em "também". Sem nenhuma forte: principal "nenhuma", e as enfraquecidas vão para o
    "também".

    Automação (D-052): canal público medido (WhatsApp ou telefone) e um sinal de demanda medido. Com sinal forte
    (categoria de agenda ou volume de avaliações) pode ser a principal; com sinal fraco (restaurante ou hamburgueria
    com horário publicado), com agenda online já em uso ou com o site ainda não inspecionado, fica só em "também"."""
    achadas: dict[str, Oportunidade] = {}
    if f.classe_site in CLASSES_SITE_NOVO:
        achadas["site_novo"] = Oportunidade("site_novo", _motivo_site_novo(f))
    probs = problemas_do_site(f) if f.classe_site == "site_real" else []
    if probs:
        achadas["reforma_site"] = Oportunidade("reforma_site", f"site no ar, mas {_juntar(probs)}")
    s = sinais_automacao(f, cfg)
    if s.canal and (s.forte or s.pedidos_com_horario):
        so_tambem = not s.forte or bool(f.agenda) or not f.inspecionado
        achadas["automacao_atendimento"] = Oportunidade("automacao_atendimento", _motivo_automacao(f, s, cfg),
                                                        enfraquecida=so_tambem)
    ordem = [achadas[t] for t in cfg.oportunidades.prioridade if t in achadas]
    principal = next((o for o in ordem if not o.enfraquecida), None)
    if principal is None:
        return Analise(Oportunidade("nenhuma", _motivo_nenhuma(f, s, cfg)), tuple(ordem), f, s)
    return Analise(principal, tuple(o for o in ordem if o is not principal), f, s)


def analisar(b: dict[str, Any], insp: dict[str, Any] | None, payloads: dict[str, dict[str, Any]],
             cfg: Config, pagespeed: dict[str, Any] | None = None) -> Analise:
    return classificar(fatos_de(b, insp, payloads, cfg, pagespeed), cfg)
