"""Extração de sinais de uma página HTML (funções puras, sem rede)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urljoin, urlsplit

import phonenumbers
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from radar_leads.normalize.address import host, normalizar_email

_WA = re.compile(
    r"(?:wa\.me/|whatsapp\.com/send/?\?(?:[^\"'\s<>]*?&(?:amp;)?)?phone=|whatsapp://send/?\?(?:[^\"'\s<>]*?&(?:amp;)?)?phone=)"
    r"(?:%2B|\+)?(\d{10,15})",
    re.I,
)
_EMAIL_TXT = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24}")
_EMAIL_LIXO = ("example.com", "exemplo.com", "sentry.io", "wixpress.com", "domain.com", "seudominio",
               "yourdomain", "email.com", "sentry-next", "u00", "godaddy.com")
_ARQUIVO = re.compile(r"\.(?:pdf|jpe?g|png|gif|webp|svg|zip|rar|mp4|mp3|docx?|xlsx?|pptx?)(?:\?|$)", re.I)
_PRIORIDADE_INTERNA = ("contato", "contact", "fale", "sobre", "about", "quem-somos", "quemsomos",
                       "agend", "servico", "serviço", "localiza", "onde-estamos", "atendimento")

_REDES = {
    "instagram": (re.compile(r"(?:^|\.)instagram\.com$"), re.compile(r"^/([A-Za-z0-9_.]{2,30})/?$"),
                  {"p", "reel", "reels", "explore", "accounts", "stories", "tv", "direct"}),
    "facebook": (re.compile(r"(?:^|\.)(?:facebook|fb)\.com$"), re.compile(r"^/([A-Za-z0-9_.\-]{2,80})/?$"),
                 {"sharer", "sharer.php", "plugins", "tr", "dialog", "share", "login", "groups", "events",
                  "watch", "profile.php", "pages", "hashtag"}),
    "tiktok": (re.compile(r"(?:^|\.)tiktok\.com$"), re.compile(r"^/(@[A-Za-z0-9_.]{2,30})/?$"), set()),
    "linkedin": (re.compile(r"(?:^|\.)linkedin\.com$"),
                 re.compile(r"^/((?:company|in)/[A-Za-z0-9_\-%.]{2,100})/?$"), set()),
    "youtube": (re.compile(r"(?:^|\.)youtube\.com$"),
                re.compile(r"^/((?:@|channel/|c/|user/)[A-Za-z0-9_\-.]{2,100})/?$"), set()),
    "x": (re.compile(r"(?:^|\.)(?:twitter|x)\.com$"), re.compile(r"^/([A-Za-z0-9_]{2,30})/?$"),
          {"intent", "share", "home", "search", "hashtag", "i"}),
}

_ANALYTICS = {
    "ga4_gtag": ("googletagmanager.com/gtag/js",),
    "gtm": ("googletagmanager.com/gtm.js", "googletagmanager.com/ns.html"),
    "google_analytics": ("google-analytics.com/analytics.js", "google-analytics.com/ga.js"),
    "meta_pixel": ("connect.facebook.net", "fbq("),
    "tiktok_pixel": ("analytics.tiktok.com",),
    "hotjar": ("static.hotjar.com",),
    "clarity": ("clarity.ms",),
    "linkedin_insight": ("snap.licdn.com",),
}
_FORM_EMBED = ("docs.google.com/forms", "forms.gle", "typeform.com", "jotform", "formstack", "tally.so",
               "rdstation", "hsforms")


@dataclass
class Extracao:
    titulo: str | None = None
    generator: str | None = None
    texto_len: int = 0
    html_len: int = 0
    links_internos: list[str] = field(default_factory=list)
    whatsapp: list[str] = field(default_factory=list)  # só dígitos, com DDI
    telefones: list[str] = field(default_factory=list)  # E.164
    emails: list[str] = field(default_factory=list)
    redes: dict[str, str] = field(default_factory=dict)
    viewport_mobile: bool = False
    form_contato: bool = False
    analytics: list[str] = field(default_factory=list)
    texto: str = ""


def rede_de_url(url: str) -> tuple[str, str] | None:
    """('instagram', 'https://instagram.com/fulano') para links de perfil; None para o resto."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    h = (parts.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    for nome, (host_re, path_re, proibidos) in _REDES.items():
        if not host_re.search(h):
            continue
        m = path_re.match(parts.path or "/")
        if not m:
            return None
        handle = m.group(1)
        if handle.split("/")[0].lower() in proibidos:
            return None
        dominio = {"facebook": "facebook.com", "x": "x.com"}.get(nome, f"{nome}.com")
        return nome, f"https://{dominio}/{handle.rstrip('/')}"
    return None


def _whatsapp(html: str) -> list[str]:
    return list(dict.fromkeys(_WA.findall(unquote(html))))


def _telefones(texto: str, hrefs_tel: list[str], regiao: str) -> list[str]:
    out: list[str] = []
    for raw in hrefs_tel:
        try:
            n = phonenumbers.parse(unquote(raw), regiao)
            if phonenumbers.is_valid_number(n):
                out.append(phonenumbers.format_number(n, phonenumbers.PhoneNumberFormat.E164))
        except phonenumbers.NumberParseException:
            continue
    for m in phonenumbers.PhoneNumberMatcher(texto[:100_000], regiao, leniency=phonenumbers.Leniency.VALID):
        out.append(phonenumbers.format_number(m.number, phonenumbers.PhoneNumberFormat.E164))
    return list(dict.fromkeys(out))


def _emails(texto: str, mailtos: list[str]) -> list[str]:
    out = []
    for raw in [*mailtos, *_EMAIL_TXT.findall(texto)]:
        e = normalizar_email(unquote(raw))
        if e and not any(x in e for x in _EMAIL_LIXO):
            out.append(e)
    return list(dict.fromkeys(out))


def _form_contato(tree: HTMLParser, html_lower: str) -> bool:
    for form in tree.css("form"):
        attrs = " ".join(str(v) for v in form.attributes.values() if v).lower()
        if "search" in attrs or "busca" in attrs or form.css_first("input[type=search]"):
            continue
        if form.css_first("textarea, input[type=email], input[type=tel]"):
            return True
        for inp in form.css("input"):
            nome = (inp.attributes.get("name") or "").lower()
            if any(k in nome for k in ("email", "telefone", "phone", "mensagem", "message", "whats")):
                return True
    return any(s in html_lower for s in _FORM_EMBED)


def extrair(html: str, base_url: str, *, regiao_telefone: str = "BR") -> Extracao:
    ex = Extracao(html_len=len(html))
    if not html.strip():
        return ex
    tree = HTMLParser(html)
    lower = html.lower()

    t = tree.css_first("title")
    ex.titulo = t.text(strip=True) if t else None
    gen = tree.css_first("meta[name=generator]")
    ex.generator = (gen.attributes.get("content") or None) if gen else None
    vp = tree.css_first("meta[name=viewport]")
    ex.viewport_mobile = bool(vp and "width=device-width" in (vp.attributes.get("content") or "").lower())
    ex.form_contato = _form_contato(tree, lower)
    ex.analytics = [k for k, pads in _ANALYTICS.items() if any(p in lower for p in pads)]

    hrefs: list[str] = []
    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if href:
            hrefs.append(href)

    base_host = host(base_url)
    mailtos, tels, internos_vistos = [], [], set()
    internos: list[str] = []
    for href in hrefs:
        low = href.lower()
        if low.startswith("mailto:"):
            mailtos.append(href[7:])
            continue
        if low.startswith("tel:"):
            tels.append(href[4:])
            continue
        if low.startswith(("javascript:", "#", "data:")):
            continue
        absoluto = urljoin(base_url, href).split("#")[0]
        r = rede_de_url(absoluto)
        if r:
            ex.redes.setdefault(r[0], r[1])
            continue
        interno = (
            host(absoluto) == base_host
            and absoluto.startswith("http")
            and not _ARQUIVO.search(absoluto)
            and absoluto.rstrip("/") != base_url.rstrip("/")
        )
        if interno and absoluto not in internos_vistos:
            internos_vistos.add(absoluto)
            internos.append(absoluto)

    internos.sort(key=lambda u: (not any(k in u.lower() for k in _PRIORIDADE_INTERNA), len(u)))
    ex.links_internos = internos

    for n in tree.css("script, style, noscript, template, svg"):
        n.decompose()
    body = tree.body
    ex.texto = body.text(separator=" ", strip=True) if body else ""
    ex.texto_len = len(ex.texto)

    ex.whatsapp = _whatsapp(html)
    ex.telefones = _telefones(ex.texto, tels, regiao_telefone)
    ex.emails = _emails(ex.texto, mailtos)
    return ex
