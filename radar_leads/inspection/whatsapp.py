"""Sinal de WhatsApp: link wa.me no site/redes OU celular brasileiro (9 dígitos) normalizado.

Verificação ativa de número (APIs tipo checkPhones/numberExists) está FORA do escopo:
`NumberChecker` existe só como interface, com implementação nula.
"""

from __future__ import annotations

from typing import Protocol

from radar_leads.normalize.phone import is_celular_br, normalizar_telefone


class NumberChecker(Protocol):
    def existe(self, e164: str) -> bool | None:
        """True/False se souber; None = não verificado."""


class NullNumberChecker:
    def existe(self, e164: str) -> bool | None:
        return None


def sinal_whatsapp(wa_digitos: list[str], telefones: list[str]) -> tuple[str | None, str | None]:
    """Retorna (e164, origem) com origem em {'wa_me', 'celular_br'}, ou (None, None)."""
    for d in wa_digitos:
        p = normalizar_telefone("+" + d.lstrip("+"), "BR")
        if p:
            return p.e164, "wa_me"
    for t in telefones:
        if is_celular_br(t):
            return t, "celular_br"
    return None, None
