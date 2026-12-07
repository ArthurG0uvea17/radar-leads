"""Telefones em E.164 com phonenumbers (região padrão configurável por busca)."""

from __future__ import annotations

import re

import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberType

from radar_leads.models import Phone

_PREFIXO_ROTULO = re.compile(r"(?i)^\s*(tel(efone)?|fone|cel(ular)?|whats(app)?|zap|contato)\s*[:.\-]?\s*")
_SEPARADORES = re.compile(r"\s*(?:[;/|]|,(?=\s*[+(\d])|\bou\b)\s*")


def split_telefones(raw: str | None) -> list[str]:
    """Quebra campos com vários números ("21 2000-0002; 21 90000-0024")."""
    if not raw:
        return []
    return [p.strip() for p in _SEPARADORES.split(raw) if p and p.strip()]


def normalizar_telefone(raw: str | None, regiao: str = "BR", ddd_padrao: str | None = None) -> Phone | None:
    if not raw:
        return None
    s = _PREFIXO_ROTULO.sub("", str(raw)).strip()
    s = re.sub(r"(?i)0\s*x\s*x", "0", s)  # (0xx21) -> (021)
    digits = re.sub(r"\D", "", s)
    if len(digits) < 8 or len(digits) > 15:
        return None
    n = _parse(s, regiao)
    if (n is None or not phonenumbers.is_valid_number(n)) and ddd_padrao and regiao == "BR" and len(digits) in (8, 9):
        n = _parse(ddd_padrao + digits, regiao)
    if n is None or not phonenumbers.is_valid_number(n):
        return None
    e164 = phonenumbers.format_number(n, phonenumbers.PhoneNumberFormat.E164)
    reg = phonenumbers.region_code_for_number(n) or regiao
    return Phone(e164=e164, movel=_is_movel(n, reg), regiao=reg)


def _parse(s: str, regiao: str) -> phonenumbers.PhoneNumber | None:
    try:
        return phonenumbers.parse(s, regiao)
    except NumberParseException:
        return None


def _is_movel(n: phonenumbers.PhoneNumber, regiao: str) -> bool:
    if regiao == "BR":
        nsn = phonenumbers.national_significant_number(n)
        return len(nsn) == 11 and nsn[2] == "9"
    return phonenumbers.number_type(n) == PhoneNumberType.MOBILE


def telefone_de_partes(ddd: str | None, numero: str | None) -> str | None:
    """Formato do CNPJ: DDD e número em colunas separadas."""
    ddd_d = re.sub(r"\D", "", ddd or "")
    num_d = re.sub(r"\D", "", numero or "")
    if not num_d or set(num_d) == {"0"}:
        return None
    return f"{ddd_d}{num_d}" if ddd_d else num_d


def is_celular_br(e164: str | None) -> bool:
    if not e164 or not e164.startswith("+55"):
        return False
    nsn = e164[3:]
    return len(nsn) == 11 and nsn[2] == "9"


def digitos_whatsapp(e164: str) -> str:
    """Formato aceito por https://wa.me/<digitos> (sem +)."""
    return e164.lstrip("+")
