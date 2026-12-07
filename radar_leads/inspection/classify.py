"""Classificação do site (função pura sobre as evidências coletadas)."""

from __future__ import annotations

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
        return "site_quebrado", "alta"

    if ev.construtor_gratuito:
        return "construtor_gratuito", "alta"
    return "site_real", "alta"
