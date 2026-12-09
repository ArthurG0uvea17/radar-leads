"""Classificação do site (função pura sobre as evidências coletadas)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from radar_leads.models import ClasseSite, Confianca

# Fontes cujo campo "site" vem do Google Maps (ausência é evidência forte de não ter site).
FONTES_SITE_CONFIAVEL = {"google_places", "outscraper", "apify"}

HOSTS_REDE = {
    "instagram.com": "instagram", "facebook.com": "facebook", "fb.com": "facebook", "fb.me": "facebook",
    "tiktok.com": "tiktok", "linkedin.com": "linkedin", "twitter.com": "x", "x.com": "x",
    "youtube.com": "youtube", "wa.me": "whatsapp", "api.whatsapp.com": "whatsapp",
    "whatsapp.com": "whatsapp", "t.me": "telegram", "threads.net": "threads", "kwai.com": "kwai",
    "pinterest.com": "pinterest", "ifood.com.br": "ifood",
    "linktr.ee": "linktree",  # link na bio: lista de links, não é site (D-011, D-033)
}

# Agenda online de terceiros: o negócio tem página na plataforma, não site próprio (D-033). Inclui subdomínios
# (ex.: agendeonline.salonsoft.com.br). Os 3 primeiros vieram no campo "website" do Google Maps no spike do Apify.
HOSTS_AGENDAMENTO = (
    "appbarber.com.br", "cashbarber.com.br", "salonsoft.com.br",
    "trinks.com", "booksy.com", "fresha.com", "simplesagenda.com.br", "calendly.com", "doctoralia.com.br",
)

MARCADORES_FORTES = (
    "domain is for sale", "this domain is for sale", "buy this domain", "domínio está à venda",
    "dominio esta a venda", "este domínio está à venda", "this domain has been registered",
    "account suspended", "conta suspensa", "site suspenso", "hospedagem suspensa", "index of /",
    "apache2 ubuntu default page", "apache2 debian default page", "welcome to nginx!",
    "website expired", "domínio expirado", "this site is temporarily unavailable",
    "parkingcrew", "sedoparking", "this domain is parked",
)
MARCADORES_FRACOS = ("em construção", "em construcao", "under construction", "coming soon", "em breve",
                     "site em manutenção", "default web site page", "hostgator", "locaweb", "cpanel")


def rede_do_host(url: str | None) -> str | None:
    if not url:
        return None
    h = _host(url)
    for dom, nome in HOSTS_REDE.items():
        if h == dom or h.endswith("." + dom):
            return nome
    return None


def _host(url: str) -> str:
    h = (urlsplit(url if "://" in url else "https://" + url).hostname or "").lower()
    return h.removeprefix("www.").removeprefix("m.").removeprefix("web.")


def plataforma_do_host(url: str | None) -> str | None:
    """'https://agendeonline.salonsoft.com.br/x' -> 'salonsoft.com.br' (agenda online de terceiros); senão None."""
    if not url:
        return None
    h = _host(url)
    return next((d for d in HOSTS_AGENDAMENTO if h == d or h.endswith("." + d)), None)


def _casa_dominio(h: str, padrao: str) -> bool:
    """"foursquare.com" casa com o host e os subdomínios; "tripadvisor.*" casa com qualquer domínio final
    (tripadvisor.pt, pt.tripadvisor.com, tripadvisor.com.br)."""
    if padrao.endswith(".*"):
        return f".{padrao[:-2]}." in f".{h}"
    return h == padrao or h.endswith("." + padrao)


def agregador_do_host(url: str | None, agregadores: Iterable[str]) -> str | None:
    """O padrão da lista de agregadores e diretórios (`fontes.site_inspector.agregadores`, D-052) que casa com a URL,
    ou None. Página de agregador ou diretório (Foursquare, TripAdvisor, Yelp, Google Maps...) não é site do negócio.
    Padrão com "/" olha também o começo do caminho: "google.*/maps"."""
    if not url:
        return None
    partes = urlsplit(url if "://" in url else "https://" + url)
    h = _host(url)
    caminho = (partes.path or "/").lower()
    for padrao in agregadores:
        dom, _, prefixo = padrao.lower().partition("/")
        if _casa_dominio(h, dom) and (not prefixo or caminho.startswith("/" + prefixo)):
            return padrao
    return None


def nao_e_site_proprio(url: str | None) -> bool:
    """Perfil de rede, link na bio (Linktree), WhatsApp ou agenda online: nunca conta como site do negócio."""
    return bool(url) and (rede_do_host(url) is not None or plataforma_do_host(url) is not None)


def pagina_estacionada(texto: str) -> bool:
    t = texto.lower()
    if any(m in t for m in MARCADORES_FORTES):
        return True
    return len(t) < 400 and any(m in t for m in MARCADORES_FRACOS)


@dataclass
class Evidencia:
    url: str | None = None                 # URL testada (None = nenhuma conhecida)
    origem_url: str | None = None          # fonte | dominio_email
    rede_social: str | None = None         # a URL "do site" é perfil/WhatsApp/Linktree
    plataforma: str | None = None          # a URL "do site" (ou a conhecida) é agenda online de terceiros
    tem_redes: bool = False                # há perfis de rede conhecidos
    status: int | None = None
    erro: str | None = None                # dns | timeout | conexao | redirecionamento | robots
    texto_len: int = 0
    html_len: int = 0
    estacionado: bool = False
    construtor_gratuito: bool = False
    fontes: set[str] = field(default_factory=set)


# Por que o site foi marcado como quebrado (D-052). DNS inexistente, erro de SSL e domínio estacionado são falha
# medida; 404, outro erro HTTP e falta de resposta são falha com confiança menor; 403 (ou 401 e 429) e página quase
# vazia são "não verificado": o site pode estar bloqueando robôs ou depender de JavaScript para mostrar o conteúdo.
CAUSAS_QUEBRA = {
    "dns": "o domínio não existe (DNS)",
    "ssl": "erro no certificado de segurança (SSL)",
    "estacionado": "domínio estacionado ou à venda",
    "nao_encontrada": "página não encontrada (HTTP 404)",
    "erro_http": "o servidor respondeu com erro",
    "sem_resposta": "não respondeu a tempo",
    "bloqueio": "acesso negado ao robô (HTTP 403)",
    "pagina_vazia": "página quase vazia para o robô",
}
CAUSAS_NAO_VERIFICADAS = frozenset({"bloqueio", "pagina_vazia"})
CONFIANCA_QUEBRA: dict[str, Confianca] = {
    "dns": "alta", "ssl": "alta", "estacionado": "alta",
    "nao_encontrada": "media", "erro_http": "media", "sem_resposta": "media",
    "bloqueio": "baixa", "pagina_vazia": "baixa",
}
# Gravadas no campo `erro` da inspeção quando a página respondeu 200 (o HTTP não tem erro a gravar).
ERROS_DE_PAGINA = frozenset({"estacionado", "pagina_vazia"})


def causa_quebra(http_status: int | None, erro: str | None) -> str:
    """A causa do "site quebrado" a partir do que fica gravado na inspeção (status HTTP e erro). Inspeção antiga com
    200 e sem causa gravada (antes do D-052) não diz se a página estava vazia ou estacionada: na dúvida, "página quase
    vazia", que não afirma nada sobre o site."""
    if erro in ("dns", "ssl") or erro in ERROS_DE_PAGINA:
        return erro
    if erro is not None:  # timeout, conexao, redirecionamento
        return "sem_resposta"
    if http_status in (401, 403, 429):
        return "bloqueio"
    if http_status in (404, 410):
        return "nao_encontrada"
    if http_status is not None and http_status >= 400:
        return "erro_http"
    return "pagina_vazia"


def causa_da_evidencia(ev: Evidencia) -> str:
    return causa_quebra(ev.status, ev.erro or ("estacionado" if ev.estacionado else None))


def confianca_sem_site(ev: Evidencia) -> Confianca:
    if ev.fontes & FONTES_SITE_CONFIAVEL:
        return "alta"
    if ev.origem_url == "dominio_email":
        return "media"
    return "baixa"


def classificar(ev: Evidencia) -> tuple[ClasseSite, Confianca]:
    if ev.plataforma:
        # Agenda online não é site próprio; a presença existe, então não é "sem site" (D-033).
        return "plataforma_agendamento", "media"

    if ev.url is None:
        if ev.tem_redes:
            return "so_rede_social", ("alta" if ev.fontes & FONTES_SITE_CONFIAVEL else "baixa")
        return "sem_site", confianca_sem_site(ev)

    if ev.rede_social:
        return "so_rede_social", "media"

    if ev.erro == "robots":
        # Não pudemos olhar: assume site existente, sem pontuar como oportunidade.
        return "site_real", "baixa"

    falhou = (
        ev.erro is not None
        or (ev.status is not None and ev.status >= 400)
        or ev.estacionado
        or (ev.texto_len < 30 and ev.html_len < 2000)
    )
    if falhou:
        if ev.origem_url == "dominio_email":
            # O domínio foi um palpite (e-mail corporativo); não responder não é "site quebrado".
            ev_sem = Evidencia(origem_url="dominio_email", fontes=ev.fontes)
            return ("so_rede_social" if ev.tem_redes else "sem_site"), confianca_sem_site(ev_sem)
        return "site_quebrado", CONFIANCA_QUEBRA[causa_da_evidencia(ev)]

    if ev.construtor_gratuito:
        return "construtor_gratuito", "alta"
    return "site_real", "alta"
