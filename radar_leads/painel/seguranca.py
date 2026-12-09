"""Segurança do painel local (D-051): só 127.0.0.1, Host conferido e token CSRF nas ações que alteram dados.

Sem login: quem alcança 127.0.0.1 já está no computador. O que se evita é outra página aberta no navegador mandar
ações para o painel (CSRF) ou um domínio externo apontar para 127.0.0.1 e ler as páginas (DNS rebinding).
"""

from __future__ import annotations

import hmac
import secrets
from urllib.parse import urlsplit

HOST = "127.0.0.1"
PORTA_PADRAO = 8765
NOMES_LOCAIS = frozenset({"127.0.0.1", "localhost"})
CAMPO_CSRF = "csrf"
CABECALHO_CSRF = "x-csrf-token"
METODOS_SEGUROS = frozenset({"GET", "HEAD", "OPTIONS"})

CABECALHOS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    # same-origin, e não no-referrer: com no-referrer o navegador manda "Origin: null" no POST do próprio painel
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}


class EnderecoNaoLocal(ValueError):
    """Pedido para servir fora de 127.0.0.1."""


def exigir_local(host: str) -> str:
    """O painel só escuta em 127.0.0.1. Qualquer outro endereço (0.0.0.0, IP da rede, nome) é recusado."""
    if host != HOST:
        raise EnderecoNaoLocal(f"o painel só escuta em {HOST}, nunca em {host!r}")
    return host


def host_permitido(cabecalho_host: str | None) -> bool:
    """Host do pedido é 127.0.0.1 ou localhost (com qualquer porta). Barra DNS rebinding."""
    if not cabecalho_host:
        return False
    try:
        nome = urlsplit(f"//{cabecalho_host}").hostname
    except ValueError:
        return False
    return nome in NOMES_LOCAIS


def origem_local(origem: str | None) -> bool:
    """Origin (ou Referer) de uma página do próprio painel. Ausente vale (quem decide é o token); "null" não."""
    if origem is None:
        return True
    if origem.strip() == "null":
        return False
    try:
        partes = urlsplit(origem)
    except ValueError:
        return False
    return partes.scheme == "http" and partes.hostname in NOMES_LOCAIS


class TokenCSRF:
    """Um token por processo do painel, posto em toda página e exigido em todo POST."""

    def __init__(self, valor: str | None = None) -> None:
        self.valor = valor or secrets.token_urlsafe(32)

    def confere(self, recebido: object) -> bool:
        return isinstance(recebido, str) and bool(recebido) and hmac.compare_digest(
            recebido.encode("utf-8"), self.valor.encode("utf-8"))
