"""Rascunhos de primeira mensagem (D-047). NUNCA são enviados pelo sistema: você revisa e envia manualmente.

Formato curto para WhatsApp, terminando com uma pergunta e com o opt-out:
"Oi, tudo bem? Aqui é o <primeiro nome>, de <cidade>. Pesquisei <negócio> no Google e <fato medido>. Eu faço
<oferta curta>. Posso te mostrar uma ideia rápida? Se preferir não receber mensagens minhas, é só responder SAIR."

Regras (valem em todas as variantes):
- o fato vem só do que o sistema mediu (`Fatos`) e é dito em primeira pessoa, para seguir "Pesquisei ... e":
  "não encontrei um site", "vi que ...". Sem fato medido, a frase "e <fato>" sai inteira;
- "Pesquisei ... no Google" só quando uma fonte do Maps trouxe o negócio. Das outras fontes: "Achei ... no
  OpenStreetMap" (ou no Foursquare, ou no cadastro público de CNPJ), sem repetir o "encontrei" do fato ("Dei com"
  em Portugal, "Di con" na Espanha);
- "vocês não têm site, só o Instagram" só quando o Instagram é o único canal online encontrado; "o site demora para
  abrir no celular" só com a medição do PageSpeed;
- site que não abre (DNS, SSL, 404...): só "o endereço do site que encontrei não abre", nunca "vocês não têm site";
  site que respondeu 403 ou uma página quase vazia ao robô: nada sobre o site (não verificado, D-052);
- um único fato medido por mensagem (D-052);
- a palavra "WhatsApp" só aparece quando um link wa.me foi medido, em qualquer país e em qualquer parte do texto
  (fato e oferta). Com só um telefone medido (mesmo um celular brasileiro), o rascunho diz "telefone" (D-052);
- o nome do negócio entra como está, sem artigo ("pessoal da/do" não existe mais);
- a primeira mensagem não leva sobrenome, link nem e-mail. A assinatura completa fica para a segunda mensagem, se a
  pessoa responder (`remetente.assinatura_completa` no config.local.yaml);
- a localidade de quem escreve ("de <cidade>") é `remetente.cidade` só para negócios do país do remetente
  (`remetente.pais`, BR). Nos outros países é `remetente.cidade_exterior`, que vazia tira a localidade (D-053);
- sem promessa de resultado ou de ganho e sem pressão. Opt-out no fim, no idioma do texto: "responder SAIR",
  "reply STOP", "responder BAJA".

Variantes (D-048, D-053): cada texto é um `Idioma` registrado em `VARIANTES` ("pt-BR", "pt-PT", "en-CA"...). O país
do negócio escolhe a variante "<idioma>-<país>" quando ela existe; senão, a variante padrão do idioma do país
(`PADRAO_DO_IDIOMA`). Idioma sem textos (francês e alemão por enquanto) ou fora da tabela sai em inglês. Para traduzir,
preencha `Frases` e `Ofertas` com as mesmas regras acima e registre a variante.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from radar_leads.config import RemetenteCfg
from radar_leads.report.oportunidades import Analise, Fatos, SinaisAutomacao

_MAX_PROBLEMAS = 1  # um único fato medido por mensagem (D-052)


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


def localidade(rem: RemetenteCfg, pais_do_negocio: str | None) -> str:
    """A cidade de quem escreve: `remetente.cidade` no país do remetente; fora dele, `remetente.cidade_exterior`
    (vazia: a frase sai sem localidade, D-053)."""
    pais = (pais_do_negocio or "BR").upper()
    return rem.cidade if pais == (rem.pais or "BR").upper() else rem.cidade_exterior


def _conjuncao(e: str, seguinte: str) -> str:
    """Em espanhol, "y" vira "e" antes de som de "i" ("Facebook e Instagram"), menos em "hie"/"hia"."""
    s = seguinte.casefold()
    if e == "y" and (s.startswith("i") or (s.startswith("hi") and not s.startswith(("hie", "hia")))):
        return "e"
    return e


def _juntar(itens: list[str], e: str) -> str:
    if len(itens) <= 1:
        return "".join(itens)
    return ", ".join(itens[:-1]) + f" {_conjuncao(e, itens[-1])} " + itens[-1]


def _segundos(ms: float) -> int:
    return max(1, round(ms / 1000))


def _origem(fontes: list[str], tabela: dict[str, str], padrao: str) -> str:
    return next((tabela[f] for f in tabela if f in fontes), padrao)


# ---- textos por variante ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Frases:
    """O fato medido, em primeira pessoa, para seguir "Pesquisei <negócio> no Google e"."""

    so_instagram: str  # Instagram é o único canal online encontrado
    so_redes: str  # "{redes}": as redes encontradas, juntas com `e`
    rede: str  # como cada rede entra na lista: "o {r}" ou "{r}"
    e: str  # conjunção das listas
    agenda: str  # "{agenda}": " (Booksy)" ou vazio
    gratuito: str  # "{host}"
    quebrado: str  # o endereço do site não abre (o host entra depois, entre parênteses)
    sem_site: str
    reforma: str  # "{probs}": o problema medido do site, com o site como sujeito
    problemas: dict[str, str]  # lcp, https, mobile, nota {n}, lento {n}, lento_1, tbt, cls
    automacao: dict[str, str]  # wa_me, volume {n}, sem_botao_nem_form, telefone


@dataclass(frozen=True)
class Ofertas:
    """A oferta curta, depois de "Eu faço"."""

    site: str  # "{gancho}"
    ganchos_whatsapp: dict[str, str]  # por categoria, quando um link wa.me foi medido
    ganchos: dict[str, str]  # por categoria, sem a palavra WhatsApp (D-052)
    gancho_padrao_whatsapp: str
    gancho_padrao: str
    reforma: str
    canal_whatsapp: str
    canal: str
    automacao: str  # "{canal}" e "{para}"
    para: dict[str, str]  # para que serve o atendimento automático, por categoria
    para_padrao: str
    geral: str  # "{canal}"


@dataclass(frozen=True)
class Idioma:
    """Um texto de rascunho (uma variante). A ordem das frases é a mesma em todos: saudação, quem escreve, como achou
    o negócio e o fato medido, a oferta, a pergunta e o opt-out."""

    codigo: str  # "pt-BR", "pt-PT", "en", "en-CA", "es-ES"...
    rotulo: str  # como o painel e o relatório mostram a variante: "português de Portugal"
    saudacao: str  # "Oi, tudo bem?"
    quem: str  # "Aqui é o {nome}" (só o primeiro nome)
    de_cidade: str  # ", de {cidade}" (some sem localidade)
    origem: dict[str, str]  # fonte -> "Pesquisei {nome} no Google", na ordem de preferência
    origem_padrao: str  # fonte fora da tabela
    e_fato: str  # " e {fato}" (some sem fato medido)
    frases: Frases
    ofertas: Ofertas
    eu_faco: str  # "Eu faço {oferta}."
    fechamento: str  # pergunta + opt-out
    optout: str  # palavra do opt-out, que precisa estar no fim do fechamento
    idioma: str = field(init=False)  # "pt", "en", "es"

    def __post_init__(self) -> None:
        object.__setattr__(self, "idioma", self.codigo.split("-")[0])

    def fato(self, analise: Analise) -> str | None:
        return _fato(analise, self.frases)

    def oferta(self, analise: Analise, categoria: str | None) -> str:
        return _oferta(analise, categoria, self.ofertas)


# ---- fato medido -----------------------------------------------------------------------------------------------

def _problemas_site(f: Fatos, p: dict[str, str]) -> list[str]:
    """Problemas medidos do site próprio, com "o site" como sujeito. "Demora para abrir no celular" só vem do
    PageSpeed (D-046); a demora medida pelo inspetor é outra frase. Com a demora no celular já dita, a nota,
    o tempo sem responder e o CLS do mesmo teste não se repetem."""
    probs = []
    if f.lcp_lento:
        probs.append(p["lcp"])
    if f.sem_https:
        probs.append(p["https"])
    if f.sem_mobile:
        probs.append(p["mobile"])
    if not f.lcp_lento:
        if f.nota_celular_baixa and f.nota_celular is not None:
            probs.append(p["nota"].format(n=f.nota_celular))
        if f.lento and f.tempo_ms:
            n = _segundos(f.tempo_ms)
            probs.append(p["lento"].format(n=n) if n > 1 else p["lento_1"])
        if f.tbt_alto:
            probs.append(p["tbt"])
        if f.cls_alto:
            probs.append(p["cls"])
    return probs[:_MAX_PROBLEMAS]


def _fato_automacao(f: Fatos, s: SinaisAutomacao | None, frases: dict[str, str]) -> str | None:
    """Um único fato medido para a automação, nesta ordem: link wa.me, volume de avaliações, site sem formulário nem
    botão de mensagem, telefone publicado. Celular sem link wa.me é "telefone": WhatsApp não confirmado (D-052)."""
    if f.whatsapp == "wa_me":
        return frases["wa_me"]
    if s and s.volume and f.num_avaliacoes is not None:
        return frases["volume"].format(n=f.num_avaliacoes)
    if s and s.sem_botao_nem_form:
        return frases["sem_botao_nem_form"]
    if f.telefone or f.whatsapp:
        return frases["telefone"]
    return None


def _fato(analise: Analise, fr: Frases) -> str | None:
    """O fato medido que justifica a oportunidade principal, em primeira pessoa (segue "Pesquisei ... e"), ou None
    quando não há fato para citar."""
    tipo, f = analise.principal.tipo, analise.fatos
    if tipo == "site_novo":
        if f.classe_site in ("so_rede_social", "sem_site") and f.redes_sociais and not f.site_nao_verificado:
            if f.redes_sociais == ("Instagram",):
                return fr.so_instagram
            return fr.so_redes.format(redes=_juntar([fr.rede.format(r=r) for r in f.redes_sociais], fr.e))
        if f.classe_site == "plataforma_agendamento":
            return fr.agenda.format(agenda=f" ({f.agenda})" if f.agenda else "")
        if f.classe_site == "construtor_gratuito":
            return fr.gratuito.format(host=f.host_site) if f.host_site else None
        if f.classe_site == "site_quebrado":
            if f.site_bloqueado_ou_vazio:  # 403 ou página quase vazia: pode abrir para uma pessoa (D-052)
                return None
            return fr.quebrado + (f" ({f.host_site})" if f.host_site else "")
        if f.classe_site == "sem_site" and not f.site_nao_verificado:  # só o CNPJ: ninguém procurou o site (D-031)
            return fr.sem_site
        return None
    if tipo == "reforma_site":
        probs = _problemas_site(f, fr.problemas)
        return fr.reforma.format(probs=_juntar(probs, fr.e)) if probs else None
    if tipo == "automacao_atendimento":
        return _fato_automacao(f, analise.sinais, fr.automacao)
    return None


# ---- oferta curta ----------------------------------------------------------------------------------------------

def _com_whatsapp(analise: Analise) -> bool:
    """WhatsApp só entra no texto com um link wa.me medido (D-052)."""
    return analise.fatos.whatsapp == "wa_me"


def _oferta(analise: Analise, categoria: str | None, o: Ofertas) -> str:
    tipo, wa, cat = analise.principal.tipo, _com_whatsapp(analise), categoria or ""
    if tipo == "site_novo":
        gancho = (o.ganchos_whatsapp.get(cat, o.gancho_padrao_whatsapp) if wa
                  else o.ganchos.get(cat, o.gancho_padrao))
        return o.site.format(gancho=gancho)
    if tipo == "reforma_site":
        return o.reforma
    canal = o.canal_whatsapp if wa else o.canal
    if tipo == "automacao_atendimento":
        return o.automacao.format(canal=canal, para=o.para.get(cat, o.para_padrao))
    return o.geral.format(canal=canal)


# ---- português do Brasil ---------------------------------------------------------------------------------------

ORIGEM_PT = {
    "apify": "Pesquisei {nome} no Google",
    "google_places": "Pesquisei {nome} no Google",
    "outscraper": "Pesquisei {nome} no Google",
    "osm_overpass": "Achei {nome} no OpenStreetMap",
    "foursquare": "Achei {nome} no Foursquare",
    "cnpj_receita": "Achei {nome} no cadastro público de CNPJ",
}
GANCHO_PT = {
    "barbearia": "agendamento online e botão de WhatsApp",
    "salao_beleza": "agendamento online e uma vitrine dos serviços",
    "restaurante": "cardápio digital e pedidos pelo WhatsApp",
    "hamburgueria": "cardápio digital e pedidos pelo WhatsApp",
    "oficina_mecanica": "pedido de orçamento pelo WhatsApp",
    "clinica_estetica": "agendamento online e uma página para cada procedimento",
}
# Os mesmos ganchos sem a palavra WhatsApp, para quando nenhum link wa.me foi medido (D-052).
GANCHO_PT_SEM_WHATSAPP = {
    **GANCHO_PT,
    "barbearia": "agendamento online e botão de contato",
    "restaurante": "cardápio digital e pedidos por mensagem",
    "hamburgueria": "cardápio digital e pedidos por mensagem",
    "oficina_mecanica": "pedido de orçamento por mensagem",
}
AUTOMACAO_PT = {
    "barbearia": "marcação de horário", "salao_beleza": "marcação de horário",
    "clinica_estetica": "marcação de horário", "restaurante": "cardápio e pedidos",
    "hamburgueria": "cardápio e pedidos", "oficina_mecanica": "pedidos de orçamento",
}
FATO_AUTOMACAO_PT = {
    "wa_me": "vi que vocês atendem pelo WhatsApp",
    "volume": "vi que vocês têm {n} avaliações",
    "sem_botao_nem_form": "vi que o site não tem formulário de contato nem botão de mensagem",
    "telefone": "vi que vocês divulgam um telefone para contato",
}

PT_BR = Idioma(
    codigo="pt-BR", rotulo="português do Brasil",
    saudacao="Oi, tudo bem?", quem="Aqui é o {nome}", de_cidade=", de {cidade}", origem=ORIGEM_PT,
    origem_padrao="Achei {nome} numa pesquisa pública", e_fato=" e {fato}",
    frases=Frases(
        so_instagram="vi que vocês não têm site, só o Instagram",
        so_redes="não encontrei um site, só {redes}", rede="o {r}", e="e",
        agenda="vi que vocês usam uma agenda online{agenda}, mas não encontrei um site próprio",
        gratuito="vi que o site está num endereço gratuito ({host})",
        quebrado="vi que o endereço do site que encontrei não abre",
        sem_site="não encontrei um site",
        reforma="vi que o site {probs}",
        problemas={
            "lcp": "demora para abrir no celular",
            "https": "não tem o cadeado de segurança (HTTPS)",
            "mobile": "não está adaptado para celular",
            "nota": "tirou nota {n} de 100 no teste de velocidade do Google, no celular",
            "lento": "levou cerca de {n} segundos para abrir quando eu testei",
            "lento_1": "levou cerca de 1 segundo para abrir quando eu testei",
            "tbt": "fica alguns segundos sem responder ao abrir no celular",
            "cls": "muda de lugar enquanto carrega no celular",
        },
        automacao=FATO_AUTOMACAO_PT,
    ),
    ofertas=Ofertas(
        site="sites simples, com {gancho}", ganchos_whatsapp=GANCHO_PT, ganchos=GANCHO_PT_SEM_WHATSAPP,
        gancho_padrao_whatsapp="botão de WhatsApp", gancho_padrao="botão de contato",
        reforma="ajustes em sites, sem refazer tudo do zero",
        canal_whatsapp="pelo WhatsApp", canal="por mensagem",
        automacao="atendimento automático {canal}, para {para}", para=AUTOMACAO_PT,
        para_padrao="as perguntas comuns",
        geral="sites e atendimento automático {canal} para negócios locais",
    ),
    eu_faco="Eu faço {oferta}.",
    fechamento="Posso te mostrar uma ideia rápida? Se preferir não receber mensagens minhas, é só responder SAIR.",
    optout="SAIR",
)

# ---- português de Portugal -------------------------------------------------------------------------------------

GANCHO_PT_PT = {
    "barbearia": "marcações online e botão de WhatsApp",
    "salao_beleza": "marcações online e uma montra dos serviços",
    "restaurante": "menu digital e encomendas pelo WhatsApp",
    "hamburgueria": "menu digital e encomendas pelo WhatsApp",
    "oficina_mecanica": "pedidos de orçamento pelo WhatsApp",
    "clinica_estetica": "marcações online e uma página para cada tratamento",
}
GANCHO_PT_PT_SEM_WHATSAPP = {
    **GANCHO_PT_PT,
    "barbearia": "marcações online e botão de contacto",
    "restaurante": "menu digital e encomendas por mensagem",
    "hamburgueria": "menu digital e encomendas por mensagem",
    "oficina_mecanica": "pedidos de orçamento por mensagem",
}

PT_PT = Idioma(
    codigo="pt-PT", rotulo="português de Portugal",
    saudacao="Olá, tudo bem?", quem="Sou o {nome}", de_cidade=", de {cidade}",
    origem={"apify": "Pesquisei {nome} no Google", "google_places": "Pesquisei {nome} no Google",
            "outscraper": "Pesquisei {nome} no Google", "osm_overpass": "Dei com {nome} no OpenStreetMap",
            "foursquare": "Dei com {nome} no Foursquare"},
    origem_padrao="Dei com {nome} numa pesquisa pública", e_fato=" e {fato}",
    frases=Frases(
        so_instagram="vi que não têm site, só o Instagram",
        so_redes="não encontrei um site, só {redes}", rede="o {r}", e="e",
        agenda="vi que usam uma agenda online{agenda}, mas não encontrei um site próprio",
        gratuito="vi que o site está num endereço gratuito ({host})",
        quebrado="vi que o endereço do site que encontrei não abre",
        sem_site="não encontrei um site",
        reforma="vi que o site {probs}",
        problemas={
            "lcp": "demora a abrir no telemóvel",
            "https": "não tem o cadeado de segurança (HTTPS)",
            "mobile": "não está adaptado para telemóvel",
            "nota": "teve nota {n} em 100 no teste de velocidade da Google, no telemóvel",
            "lento": "demorou cerca de {n} segundos a abrir quando o testei",
            "lento_1": "demorou cerca de 1 segundo a abrir quando o testei",
            "tbt": "fica alguns segundos sem responder ao abrir no telemóvel",
            "cls": "muda de lugar enquanto carrega no telemóvel",
        },
        automacao={
            "wa_me": "vi que atendem pelo WhatsApp",
            "volume": "vi que têm {n} avaliações",
            "sem_botao_nem_form": "vi que o site não tem formulário de contacto nem botão de mensagem",
            "telefone": "vi que divulgam um telefone para contacto",
        },
    ),
    ofertas=Ofertas(
        site="sites simples, com {gancho}", ganchos_whatsapp=GANCHO_PT_PT, ganchos=GANCHO_PT_PT_SEM_WHATSAPP,
        gancho_padrao_whatsapp="botão de WhatsApp", gancho_padrao="botão de contacto",
        reforma="ajustes em sites, sem refazer tudo de raiz",
        canal_whatsapp="pelo WhatsApp", canal="por mensagem",
        automacao="atendimento automático {canal}, para {para}",
        para={"barbearia": "marcações", "salao_beleza": "marcações", "clinica_estetica": "marcações",
              "restaurante": "o menu e as encomendas", "hamburgueria": "o menu e as encomendas",
              "oficina_mecanica": "pedidos de orçamento"},
        para_padrao="as perguntas mais comuns",
        geral="sites e atendimento automático {canal} para negócios locais",
    ),
    eu_faco="Faço {oferta}.",
    fechamento="Posso mostrar-vos uma ideia rápida? Se preferirem não receber mensagens minhas, basta responder SAIR.",
    optout="SAIR",
)

# ---- inglês ----------------------------------------------------------------------------------------------------

ORIGEM_EN = {
    "apify": "I looked up {nome} on Google",
    "google_places": "I looked up {nome} on Google",
    "outscraper": "I looked up {nome} on Google",
    "osm_overpass": "I came across {nome} on OpenStreetMap",
    "foursquare": "I came across {nome} on Foursquare",
}
GANCHO_EN = {
    "barbearia": "online booking", "salao_beleza": "online booking", "restaurante": "a digital menu and orders",
    "hamburgueria": "a digital menu and orders", "oficina_mecanica": "quote requests",
    "clinica_estetica": "online booking and treatment pages",
}
AUTOMACAO_EN = {
    "barbearia": "bookings", "salao_beleza": "bookings", "clinica_estetica": "bookings",
    "restaurante": "the menu and orders", "hamburgueria": "the menu and orders", "oficina_mecanica": "quote requests",
}
FATO_AUTOMACAO_EN = {
    "wa_me": "saw you take messages on WhatsApp",
    "volume": "saw you have {n} reviews",
    "sem_botao_nem_form": "saw your website has no contact form or message button",
    "telefone": "saw you list a phone number for contact",
}

EN = Idioma(
    codigo="en", rotulo="inglês",
    saudacao="Hi, how are you?", quem="This is {nome}", de_cidade=", from {cidade}", origem=ORIGEM_EN,
    origem_padrao="I came across {nome} in a public listing", e_fato=" and {fato}",
    frases=Frases(
        so_instagram="saw you don't have a website, just Instagram",
        so_redes="couldn't find a website, just {redes}", rede="{r}", e="and",
        agenda="saw you use an online booking page{agenda}, but couldn't find a website of your own",
        gratuito="saw your website is on a free address ({host})",
        quebrado="noticed the website address I found doesn't open",
        sem_site="couldn't find a website",
        reforma="saw that the website {probs}",
        problemas={
            "lcp": "is slow to open on mobile",
            "https": "doesn't have the security padlock (HTTPS)",
            "mobile": "isn't mobile-friendly",
            "nota": "scored {n} out of 100 on Google's speed test on mobile",
            "lento": "took about {n} seconds to open when I tested it",
            "lento_1": "took about 1 second to open when I tested it",
            "tbt": "freezes for a few seconds while opening on mobile",
            "cls": "shifts around while loading on mobile",
        },
        automacao=FATO_AUTOMACAO_EN,
    ),
    ofertas=Ofertas(
        site="build simple websites, with {gancho}", ganchos_whatsapp=GANCHO_EN, ganchos=GANCHO_EN,
        gancho_padrao_whatsapp="a contact button", gancho_padrao="a contact button",
        reforma="fix up websites, without rebuilding them from scratch",
        canal_whatsapp="WhatsApp", canal="message",
        automacao="set up automated {canal} replies for {para}", para=AUTOMACAO_EN, para_padrao="common questions",
        geral="build websites and automated {canal} replies for local businesses",
    ),
    eu_faco="I {oferta}.",
    fechamento="Could I show you a quick idea? If you'd rather not get messages from me, just reply STOP.",
    optout="STOP",
)
# O mesmo texto nos EUA e no Canadá; no Reino Unido muda só a saudação.
EN_US = replace(EN, codigo="en-US", rotulo="inglês dos EUA")
EN_CA = replace(EN, codigo="en-CA", rotulo="inglês do Canadá")
EN_GB = replace(EN, codigo="en-GB", rotulo="inglês do Reino Unido", saudacao="Hi, hope you're well.")

# ---- espanhol da Espanha ---------------------------------------------------------------------------------------

GANCHO_ES = {
    "barbearia": "reserva de citas online y botón de WhatsApp",
    "salao_beleza": "reserva de citas online y un escaparate de los servicios",
    "restaurante": "carta digital y pedidos por WhatsApp",
    "hamburgueria": "carta digital y pedidos por WhatsApp",
    "oficina_mecanica": "solicitud de presupuesto por WhatsApp",
    "clinica_estetica": "reserva de citas online y una página para cada tratamiento",
}
GANCHO_ES_SEM_WHATSAPP = {
    **GANCHO_ES,
    "barbearia": "reserva de citas online y botón de contacto",
    "restaurante": "carta digital y pedidos por mensaje",
    "hamburgueria": "carta digital y pedidos por mensaje",
    "oficina_mecanica": "solicitud de presupuesto por mensaje",
}

ES_ES = Idioma(
    codigo="es-ES", rotulo="espanhol da Espanha",
    saudacao="Hola, ¿qué tal?", quem="Soy {nome}", de_cidade=", de {cidade}",
    origem={"apify": "Busqué {nome} en Google", "google_places": "Busqué {nome} en Google",
            "outscraper": "Busqué {nome} en Google", "osm_overpass": "Di con {nome} en OpenStreetMap",
            "foursquare": "Di con {nome} en Foursquare"},
    origem_padrao="Di con {nome} en un listado público", e_fato=" y {fato}",
    frases=Frases(
        so_instagram="vi que no tienen página web, solo Instagram",
        so_redes="no encontré una página web, solo {redes}", rede="{r}", e="y",
        agenda="vi que usan una agenda online{agenda}, pero no encontré una página web propia",
        gratuito="vi que la web está en una dirección gratuita ({host})",
        quebrado="vi que la dirección de la web que encontré no abre",
        sem_site="no encontré una página web",
        reforma="vi que la web {probs}",
        problemas={
            "lcp": "tarda en abrir en el móvil",
            "https": "no tiene el candado de seguridad (HTTPS)",
            "mobile": "no está adaptada al móvil",
            "nota": "sacó un {n} sobre 100 en la prueba de velocidad de Google, en el móvil",
            "lento": "tardó unos {n} segundos en abrir cuando la probé",
            "lento_1": "tardó alrededor de un segundo en abrir cuando la probé",
            "tbt": "se queda unos segundos sin responder al abrir en el móvil",
            "cls": "se mueve mientras carga en el móvil",
        },
        automacao={
            "wa_me": "vi que atienden por WhatsApp",
            "volume": "vi que tienen {n} reseñas",
            "sem_botao_nem_form": "vi que la web no tiene formulario de contacto ni botón de mensaje",
            "telefone": "vi que publican un teléfono de contacto",
        },
    ),
    ofertas=Ofertas(
        site="hacer webs sencillas, con {gancho}", ganchos_whatsapp=GANCHO_ES, ganchos=GANCHO_ES_SEM_WHATSAPP,
        gancho_padrao_whatsapp="botón de WhatsApp", gancho_padrao="botón de contacto",
        reforma="ajustar webs, sin rehacerlas desde cero",
        canal_whatsapp="por WhatsApp", canal="por mensaje",
        automacao="configurar respuestas automáticas {canal} para {para}",
        para={"barbearia": "la reserva de citas", "salao_beleza": "la reserva de citas",
              "clinica_estetica": "la reserva de citas", "restaurante": "la carta y los pedidos",
              "hamburgueria": "la carta y los pedidos", "oficina_mecanica": "las solicitudes de presupuesto"},
        para_padrao="las preguntas habituales",
        geral="hacer webs y respuestas automáticas {canal} para negocios locales",
    ),
    eu_faco="Me dedico a {oferta}.",
    fechamento="¿Puedo enseñarles una idea rápida? Si prefieren no recibir mensajes míos, basta con responder BAJA.",
    optout="BAJA",
)

# ---- escolha da variante ---------------------------------------------------------------------------------------

VARIANTES: dict[str, Idioma] = {i.codigo: i for i in (PT_BR, PT_PT, EN, EN_US, EN_CA, EN_GB, ES_ES)}
# Variante de cada idioma quando o país não tem a sua. None = idioma ainda sem textos: o rascunho sai em inglês.
PADRAO_DO_IDIOMA: dict[str, str | None] = {"pt": "pt-BR", "en": "en", "es": "es-ES", "fr": None, "de": None}
NOMES_IDIOMA = {"pt": "português", "en": "inglês", "es": "espanhol", "fr": "francês", "de": "alemão"}


def variante_do_rascunho(idioma: str | None, pais: str | None = None) -> str:
    """A variante em que o rascunho sai: a do país ("pt-PT", "en-CA"), se existir; senão, a padrão do idioma do país;
    idioma sem textos sai em inglês (a variante inglesa do país, se houver)."""
    pais = (pais or "").upper()
    if idioma and f"{idioma}-{pais}" in VARIANTES:
        return f"{idioma}-{pais}"
    padrao = PADRAO_DO_IDIOMA.get(idioma or "")
    if padrao:
        return padrao
    return f"en-{pais}" if f"en-{pais}" in VARIANTES else "en"


def rotulo_variante(codigo: str) -> str:
    v = VARIANTES.get(codigo)
    return v.rotulo if v else NOMES_IDIOMA.get(codigo, codigo)


def montar_rascunho(idioma: Idioma, lead: dict[str, Any], analise: Analise, fontes: list[str],
                    rem: RemetenteCfg) -> str:
    cidade = localidade(rem, lead.get("pais"))
    quem = idioma.quem.format(nome=primeiro_nome(rem)) + (idioma.de_cidade.format(cidade=cidade)
                                                          if cidade else "") + "."
    fato = idioma.fato(analise)
    achei = _origem(fontes, idioma.origem, idioma.origem_padrao).format(nome=lead["nome"])
    achei += (idioma.e_fato.format(fato=fato) if fato else "") + "."
    oferta = idioma.eu_faco.format(oferta=idioma.oferta(analise, lead.get("categoria")))
    return f"{idioma.saudacao} {quem} {achei} {oferta} {idioma.fechamento}"


def rascunho(idioma: str | None, lead: dict[str, Any], analise: Analise, fontes: list[str],
             rem: RemetenteCfg) -> tuple[str, str]:
    """(variante usada, texto) para o idioma do país do lead (`lead["pais"]`, padrão BR)."""
    usada = variante_do_rascunho(idioma, lead.get("pais") or "BR")
    return usada, montar_rascunho(VARIANTES[usada], lead, analise, fontes, rem)


# Atalhos usados nos testes e no código antigo.
def fato_pt(analise: Analise) -> str | None:
    return PT_BR.fato(analise)


def fato_en(analise: Analise) -> str | None:
    return EN.fato(analise)


def oferta_pt(analise: Analise, categoria: str | None) -> str:
    return PT_BR.oferta(analise, categoria)


def oferta_en(analise: Analise, categoria: str | None) -> str:
    return EN.oferta(analise, categoria)


def rascunho_pt(lead: dict[str, Any], analise: Analise, fontes: list[str], rem: RemetenteCfg) -> str:
    return montar_rascunho(PT_BR, lead, analise, fontes, rem)


def rascunho_en(lead: dict[str, Any], analise: Analise, fontes: list[str], rem: RemetenteCfg) -> str:
    return montar_rascunho(EN, lead, analise, fontes, rem)
