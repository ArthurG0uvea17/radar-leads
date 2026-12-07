"""Rascunhos de primeira mensagem (D-047). NUNCA são enviados pelo sistema: você revisa e envia manualmente.

Formato curto para WhatsApp, terminando com uma pergunta e com o opt-out:
"Oi, tudo bem? Aqui é o <primeiro nome>, de <cidade>. Pesquisei <negócio> no Google e <fato medido>. Eu faço
<oferta curta>. Posso te mostrar uma ideia rápida? Se preferir não receber mensagens minhas, é só responder SAIR."

Regras:
- o fato vem só do que o sistema mediu (`Fatos`) e é dito em primeira pessoa, para seguir "Pesquisei ... e":
  "não encontrei um site", "vi que ...", "tentei abrir ...". Sem fato medido, a frase "e <fato>" sai inteira;
- "Pesquisei ... no Google" só quando uma fonte do Maps trouxe o negócio. Das outras fontes: "Achei ... no
  OpenStreetMap" (ou no Foursquare, ou no cadastro público de CNPJ), sem repetir o "encontrei" do fato;
- "vocês não têm site, só o Instagram" só quando o Instagram é o único canal online encontrado; "o site demora para
  abrir no celular" só com a medição do PageSpeed; WhatsApp só é afirmado com link wa.me, nunca com um celular;
- o nome do negócio entra como está, sem artigo ("pessoal da/do" não existe mais);
- a primeira mensagem não leva sobrenome, link nem e-mail. A assinatura completa fica para a segunda mensagem, se a
  pessoa responder (`remetente.assinatura_completa` no config.local.yaml);
- sem promessa de resultado e sem pressão. Opt-out: "responder SAIR" em português, "reply STOP" em inglês.

Idiomas (D-048): cada idioma é um `Idioma` registrado em `IDIOMAS`. O país escolhe o idioma (`paises.*.idioma`);
idioma sem textos (ES, FR e DE por enquanto) ou fora da tabela sai em inglês. Para traduzir, preencha um `Idioma`
com as mesmas regras acima (fato medido, opt-out no fim) e troque o `None` dele em `IDIOMAS`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from radar_leads.config import RemetenteCfg
from radar_leads.report.oportunidades import Analise, Fatos

# Como o negócio foi achado, na ordem de preferência: o Google primeiro. "{nome}" é o nome do negócio, como está.
ORIGEM_PT = {
    "apify": "Pesquisei {nome} no Google",
    "google_places": "Pesquisei {nome} no Google",
    "outscraper": "Pesquisei {nome} no Google",
    "osm_overpass": "Achei {nome} no OpenStreetMap",
    "foursquare": "Achei {nome} no Foursquare",
    "cnpj_receita": "Achei {nome} no cadastro público de CNPJ",
}
ORIGEM_EN = {
    "apify": "I looked up {nome} on Google",
    "google_places": "I looked up {nome} on Google",
    "outscraper": "I looked up {nome} on Google",
    "osm_overpass": "I came across {nome} on OpenStreetMap",
    "foursquare": "I came across {nome} on Foursquare",
}
GANCHO_PT = {
    "barbearia": "agendamento online e botão de WhatsApp",
    "salao_beleza": "agendamento online e uma vitrine dos serviços",
    "restaurante": "cardápio digital e pedidos pelo WhatsApp",
    "hamburgueria": "cardápio digital e pedidos pelo WhatsApp",
    "oficina_mecanica": "pedido de orçamento pelo WhatsApp",
    "clinica_estetica": "agendamento online e uma página para cada procedimento",
}
GANCHO_EN = {
    "barbearia": "online booking", "salao_beleza": "online booking", "restaurante": "a digital menu and orders",
    "hamburgueria": "a digital menu and orders", "oficina_mecanica": "quote requests",
    "clinica_estetica": "online booking and treatment pages",
}
AUTOMACAO_PT = {
    "barbearia": "marcação de horário", "salao_beleza": "marcação de horário",
    "clinica_estetica": "marcação de horário", "restaurante": "cardápio e pedidos",
    "hamburgueria": "cardápio e pedidos", "oficina_mecanica": "pedidos de orçamento",
}
AUTOMACAO_EN = {
    "barbearia": "bookings", "salao_beleza": "bookings", "clinica_estetica": "bookings",
    "restaurante": "the menu and orders", "hamburgueria": "the menu and orders", "oficina_mecanica": "quote requests",
}

_MAX_PROBLEMAS = 2  # mensagem curta: no máximo dois problemas do site


def _mesmo_texto(a: str | None, b: str | None) -> bool:
    return " ".join((a or "").split()).casefold() == " ".join((b or "").split()).casefold()


def primeiro_nome(rem: RemetenteCfg) -> str:
    """Só o primeiro nome: a primeira mensagem não leva sobrenome."""
    partes = (rem.nome or "").split()
    return partes[0] if partes else ""


def assinatura_completa(rem: RemetenteCfg) -> str:
    """Assinatura da segunda mensagem, se a pessoa responder. `remetente.assinatura_completa` aceita {nome},
    {marca}, {site}, {email} e {whatsapp}; vazia, junta nome, marca (se diferente do nome), site e e-mail."""
    if rem.assinatura_completa:
        return rem.assinatura_completa.format(nome=rem.nome, marca=rem.marca, site=rem.site, email=rem.email,
                                              whatsapp=rem.whatsapp)
    itens: list[str] = []
    for x in (rem.nome, rem.marca, rem.site, rem.email):
        if x and not any(_mesmo_texto(x, y) for y in itens):
            itens.append(x)
    return " · ".join(itens)


def _juntar(itens: list[str], e: str) -> str:
    if len(itens) <= 1:
        return "".join(itens)
    return ", ".join(itens[:-1]) + f" {e} " + itens[-1]


def _segundos(ms: float) -> int:
    return max(1, round(ms / 1000))


def _origem(fontes: list[str], tabela: dict[str, str], padrao: str) -> str:
    return next((tabela[f] for f in tabela if f in fontes), padrao)


def _nota(x: float, sep: str) -> str:
    return f"{x:.1f}".replace(".", sep)


# ---- fato medido -----------------------------------------------------------------------------------------------

def _problemas_site_pt(f: Fatos) -> list[str]:
    """Problemas medidos do site próprio, com "o site" como sujeito. "Demora para abrir no celular" só vem do
    PageSpeed (D-046); a demora medida pelo inspetor é outra frase. Com a demora no celular já dita, a nota,
    o tempo sem responder e o CLS do mesmo teste não se repetem."""
    probs = []
    if f.lcp_lento:
        probs.append("demora para abrir no celular")
    if f.sem_https:
        probs.append("não tem o cadeado de segurança (HTTPS)")
    if f.sem_mobile:
        probs.append("não está adaptado para celular")
    if not f.lcp_lento:
        if f.nota_celular_baixa and f.nota_celular is not None:
            probs.append(f"tirou nota {f.nota_celular} de 100 no teste de velocidade do Google, no celular")
        if f.lento and f.tempo_ms:
            n = _segundos(f.tempo_ms)
            probs.append(f"levou cerca de {n} segundo{'s' if n > 1 else ''} para abrir quando eu testei")
        if f.tbt_alto:
            probs.append("fica alguns segundos sem responder ao abrir no celular")
        if f.cls_alto:
            probs.append("muda de lugar enquanto carrega no celular")
    return probs[:_MAX_PROBLEMAS]


def _problemas_site_en(f: Fatos) -> list[str]:
    probs = []
    if f.lcp_lento:
        probs.append("is slow to open on mobile")
    if f.sem_https:
        probs.append("doesn't have the security padlock (HTTPS)")
    if f.sem_mobile:
        probs.append("isn't mobile-friendly")
    if not f.lcp_lento:
        if f.nota_celular_baixa and f.nota_celular is not None:
            probs.append(f"scored {f.nota_celular} out of 100 on Google's speed test on mobile")
        if f.lento and f.tempo_ms:
            n = _segundos(f.tempo_ms)
            probs.append(f"took about {n} second{'s' if n > 1 else ''} to open when I tested it")
        if f.tbt_alto:
            probs.append("freezes for a few seconds while opening on mobile")
        if f.cls_alto:
            probs.append("shifts around while loading on mobile")
    return probs[:_MAX_PROBLEMAS]


def fato_pt(analise: Analise) -> str | None:
    """O fato medido que justifica a oportunidade principal, em primeira pessoa (segue "Pesquisei ... e"), ou None
    quando não há fato para citar."""
    tipo, f = analise.principal.tipo, analise.fatos
    if tipo == "site_novo":
        if f.classe_site in ("so_rede_social", "sem_site") and f.redes_sociais and not f.site_nao_verificado:
            if f.redes_sociais == ("Instagram",):
                return "vi que vocês não têm site, só o Instagram"
            return f"não encontrei um site, só {_juntar([f'o {r}' for r in f.redes_sociais], 'e')}"
        if f.classe_site == "plataforma_agendamento":
            agenda = f" ({f.agenda})" if f.agenda else ""
            return f"vi que vocês usam uma agenda online{agenda}, mas não encontrei um site próprio"
        if f.classe_site == "construtor_gratuito":
            return f"vi que o site está num endereço gratuito ({f.host_site})" if f.host_site else None
        if f.classe_site == "site_quebrado":
            return f"tentei abrir o site {f.host_site}, mas ele não abriu" if f.host_site \
                else "tentei abrir o site, mas ele não abriu"
        if f.classe_site == "sem_site" and not f.site_nao_verificado:  # só o CNPJ: ninguém procurou o site (D-031)
            return "não encontrei um site"
        return None
    if tipo == "reforma_site":
        probs = _problemas_site_pt(f)
        return f"vi que o site {_juntar(probs, 'e')}" if probs else None
    if tipo == "automacao_atendimento" and f.num_avaliacoes is not None and f.avaliacao is not None:
        aval = f"{f.num_avaliacoes} avaliações, com nota {_nota(f.avaliacao, ',')}"
        return (f"vi que vocês atendem pelo WhatsApp e têm {aval}" if f.whatsapp == "wa_me"
                else f"vi que vocês têm {aval}")
    return None


def fato_en(analise: Analise) -> str | None:
    """Same as fato_pt, after "I looked up ... and" (the subject "I" is shared)."""
    tipo, f = analise.principal.tipo, analise.fatos
    if tipo == "site_novo":
        if f.classe_site in ("so_rede_social", "sem_site") and f.redes_sociais and not f.site_nao_verificado:
            if f.redes_sociais == ("Instagram",):
                return "saw you don't have a website, just Instagram"
            return f"couldn't find a website, just {_juntar(list(f.redes_sociais), 'and')}"
        if f.classe_site == "plataforma_agendamento":
            agenda = f" ({f.agenda})" if f.agenda else ""
            return f"saw you use an online booking page{agenda}, but couldn't find a website of your own"
        if f.classe_site == "construtor_gratuito":
            return f"saw your website is on a free address ({f.host_site})" if f.host_site else None
        if f.classe_site == "site_quebrado":
            return (f"tried to open {f.host_site}, but it didn't load" if f.host_site
                    else "tried to open your website, but it didn't load")
        if f.classe_site == "sem_site" and not f.site_nao_verificado:
            return "couldn't find a website"
        return None
    if tipo == "reforma_site":
        probs = _problemas_site_en(f)
        return f"saw that the website {_juntar(probs, 'and')}" if probs else None
    if tipo == "automacao_atendimento" and f.num_avaliacoes is not None and f.avaliacao is not None:
        aval = f"{f.num_avaliacoes} reviews, rated {_nota(f.avaliacao, '.')}"
        return (f"saw you take messages on WhatsApp and have {aval}" if f.whatsapp == "wa_me"
                else f"saw you have {aval}")
    return None


# ---- oferta curta ----------------------------------------------------------------------------------------------

def oferta_pt(tipo: str, categoria: str | None) -> str:
    """O que vem depois de "Eu faço"."""
    if tipo == "site_novo":
        return f"sites simples, com {GANCHO_PT.get(categoria or '', 'botão de WhatsApp')}"
    if tipo == "reforma_site":
        return "ajustes em sites, sem refazer tudo do zero"
    if tipo == "automacao_atendimento":
        return f"atendimento automático pelo WhatsApp, para {AUTOMACAO_PT.get(categoria or '', 'as perguntas comuns')}"
    return "sites e atendimento automático pelo WhatsApp para negócios locais"


def oferta_en(tipo: str, categoria: str | None) -> str:
    """O que vem depois de "I"."""
    if tipo == "site_novo":
        return f"build simple websites, with {GANCHO_EN.get(categoria or '', 'a contact button')}"
    if tipo == "reforma_site":
        return "fix up websites, without rebuilding them from scratch"
    if tipo == "automacao_atendimento":
        return f"set up automated WhatsApp replies for {AUTOMACAO_EN.get(categoria or '', 'common questions')}"
    return "build websites and WhatsApp customer-service automation for local businesses"


# ---- idiomas e rascunhos ----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Idioma:
    """Tudo o que muda de um idioma para outro no rascunho. A ordem das frases é a mesma em todos: saudação, quem
    escreve, como achou o negócio e o fato medido, a oferta, a pergunta e o opt-out."""

    saudacao: str  # "Oi, tudo bem?"
    quem: str  # "Aqui é o {nome}" (só o primeiro nome)
    de_cidade: str  # ", de {cidade}" (some sem remetente.cidade)
    origem: dict[str, str]  # fonte -> "Pesquisei {nome} no Google", na ordem de preferência
    origem_padrao: str  # fonte fora da tabela
    e_fato: str  # " e {fato}" (some sem fato medido)
    fato: Callable[[Analise], str | None]  # só o que o sistema mediu
    oferta: Callable[[str, str | None], str]  # (tipo da oportunidade, categoria) -> oferta curta
    eu_faco: str  # "Eu faço {oferta}."
    fechamento: str  # pergunta + opt-out
    optout: str  # palavra do opt-out, que precisa estar no fechamento


PT = Idioma(
    saudacao="Oi, tudo bem?", quem="Aqui é o {nome}", de_cidade=", de {cidade}", origem=ORIGEM_PT,
    origem_padrao="Achei {nome} numa pesquisa pública", e_fato=" e {fato}", fato=fato_pt, oferta=oferta_pt,
    eu_faco="Eu faço {oferta}.",
    fechamento="Posso te mostrar uma ideia rápida? Se preferir não receber mensagens minhas, é só responder SAIR.",
    optout="SAIR",
)
EN = Idioma(
    saudacao="Hi, how are you?", quem="This is {nome}", de_cidade=", from {cidade}", origem=ORIGEM_EN,
    origem_padrao="I came across {nome} in a public listing", e_fato=" and {fato}", fato=fato_en, oferta=oferta_en,
    eu_faco="I {oferta}.",
    fechamento="Could I show you a quick idea? If you'd rather not get messages from me, just reply STOP.",
    optout="STOP",
)

# Idiomas do rascunho. None = estrutura pronta, sem tradução ainda: o rascunho sai em inglês (D-048).
IDIOMAS: dict[str, Idioma | None] = {"pt": PT, "en": EN, "es": None, "fr": None, "de": None}
NOMES_IDIOMA = {"pt": "português", "en": "inglês", "es": "espanhol", "fr": "francês", "de": "alemão"}


def idioma_do_rascunho(idioma: str | None) -> str:
    """O idioma em que o rascunho sai: o do país, se tiver textos; senão, inglês."""
    return idioma if idioma and IDIOMAS.get(idioma) else "en"


def montar_rascunho(idioma: Idioma, lead: dict[str, Any], analise: Analise, fontes: list[str],
                    rem: RemetenteCfg) -> str:
    quem = idioma.quem.format(nome=primeiro_nome(rem)) + (idioma.de_cidade.format(cidade=rem.cidade)
                                                          if rem.cidade else "") + "."
    fato = idioma.fato(analise)
    achei = _origem(fontes, idioma.origem, idioma.origem_padrao).format(nome=lead["nome"])
    achei += (idioma.e_fato.format(fato=fato) if fato else "") + "."
    oferta = idioma.eu_faco.format(oferta=idioma.oferta(analise.principal.tipo, lead.get("categoria")))
    return f"{idioma.saudacao} {quem} {achei} {oferta} {idioma.fechamento}"


def rascunho(idioma: str | None, lead: dict[str, Any], analise: Analise, fontes: list[str],
             rem: RemetenteCfg) -> tuple[str, str]:
    """(idioma usado, texto). Idioma sem textos sai em inglês."""
    usado = idioma_do_rascunho(idioma)
    texto = IDIOMAS[usado]
    assert texto is not None
    return usado, montar_rascunho(texto, lead, analise, fontes, rem)


def rascunho_pt(lead: dict[str, Any], analise: Analise, fontes: list[str], rem: RemetenteCfg) -> str:
    return montar_rascunho(PT, lead, analise, fontes, rem)


def rascunho_en(lead: dict[str, Any], analise: Analise, fontes: list[str], rem: RemetenteCfg) -> str:
    return montar_rascunho(EN, lead, analise, fontes, rem)
