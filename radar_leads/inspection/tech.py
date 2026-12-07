"""Detecção de tecnologia/CMS/construtor por host, cabeçalhos e HTML."""

from __future__ import annotations

from dataclasses import dataclass

# Subdomínios gratuitos de construtores -> construtor_gratuito.
SUBDOMINIOS_CONSTRUTOR: dict[str, str] = {
    "wixsite.com": "wix", "wordpress.com": "wordpress.com", "webnode.page": "webnode",
    "webnode.com.br": "webnode", "webnode.com": "webnode", "blogspot.com": "blogger",
    "blogspot.com.br": "blogger", "sites.google.com": "google_sites", "linktr.ee": "linktree",
    "site123.me": "site123", "godaddysites.com": "godaddy", "carrd.co": "carrd", "weebly.com": "weebly",
    "jimdofree.com": "jimdo", "jimdosite.com": "jimdo", "squarespace.com": "squarespace",
    "webflow.io": "webflow", "business.site": "google_business_site", "negocio.site": "google_business_site",
    "canva.site": "canva", "my.canva.site": "canva", "lojaintegrada.com.br": "loja_integrada",
    "nuvemshop.com.br": "nuvemshop", "mercadoshops.com.br": "mercado_shops", "beacons.ai": "beacons",
    "bio.link": "biolink", "taplink.cc": "taplink", "linkr.bio": "linkr", "ueniweb.com": "ueni",
    "zyrosite.com": "hostinger_builder", "wixstudio.io": "wix",
}

# (tecnologia, é construtor, marcadores no HTML/cabeçalhos em minúsculas)
ASSINATURAS: list[tuple[str, bool, tuple[str, ...]]] = [
    ("wix", True, ("static.wixstatic.com", "wix.com website builder", "x-wix-request-id", "_wixcssimports")),
    ("squarespace", True, ("static1.squarespace.com", "squarespace-cdn.com", "squarespace.com")),
    ("webnode", True, ("webnode.page", "webnode.com", "generator\" content=\"webnode")),
    ("site123", True, ("site123.me", "cdn-cms.f-static", "site123")),
    ("godaddy", True, ("img1.wsimg.com", "godaddy website builder")),
    ("weebly", True, ("editmysite.com", "weebly")),
    ("jimdo", True, ("jimdo", "jimcdn.com")),
    ("hostinger_builder", True, ("zyrosite", "zyro.com", "hostinger website builder")),
    ("webflow", True, ("webflow.com", "data-wf-site")),
    ("duda", True, ("dudaone", "multiscreensite", "dudamobile")),
    ("shopify", True, ("cdn.shopify.com", "myshopify.com")),
    ("nuvemshop", True, ("nuvemshop", "tiendanube", "d26lpennugtm8s.cloudfront.net")),
    ("loja_integrada", True, ("lojaintegrada",)),
    ("wordpress", False, ("wp-content/", "wp-includes/", "content=\"wordpress")),
    ("joomla", False, ("content=\"joomla", "/media/jui/")),
    ("drupal", False, ("drupal-settings-json", "content=\"drupal")),
]
LINK_EM_BIO = {"linktree", "beacons", "biolink", "taplink", "linkr"}


@dataclass(frozen=True)
class Tecnologia:
    nome: str | None
    construtor: bool
    gratuito: bool  # hospedado em subdomínio do construtor


def construtor_por_host(host: str | None) -> str | None:
    if not host:
        return None
    h = host.lower().removeprefix("www.")
    for dom, nome in SUBDOMINIOS_CONSTRUTOR.items():
        if h == dom or h.endswith("." + dom):
            return nome
    return None


def detectar(host: str | None, html: str, headers: dict[str, str] | None = None,
             generator: str | None = None) -> Tecnologia:
    por_host = construtor_por_host(host)
    if por_host:
        return Tecnologia(por_host, True, True)
    alvo = (html[:300_000] + " " + " ".join(f"{k}: {v}" for k, v in (headers or {}).items())).lower()
    if generator:
        alvo += f' content="{generator.lower()}'
    for nome, construtor, marcadores in ASSINATURAS:
        if any(m in alvo for m in marcadores):
            return Tecnologia(nome, construtor, False)
    return Tecnologia(None, False, False)
