"""Cidade, endereço, e-mail e URL."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from rapidfuzz.distance import OSA

from radar_leads.normalize.names import remover_acentos

PROVEDORES_GRATUITOS = {
    "gmail.com", "googlemail.com", "hotmail.com", "hotmail.com.br", "outlook.com", "outlook.com.br",
    "live.com", "msn.com", "yahoo.com", "yahoo.com.br", "ymail.com", "bol.com.br", "uol.com.br",
    "terra.com.br", "icloud.com", "me.com", "ig.com.br", "globo.com", "globomail.com", "r7.com",
    "zipmail.com.br", "oi.com.br", "aol.com", "proton.me", "protonmail.com", "gmx.com", "gmx.net",
}
# Domínio a até 2 edições de um destes é erro de digitação (gmil.com, hotmai.com, gmail.conm, altlook.com), não
# domínio próprio (D-028). Só os grandes, para não pegar domínio real parecido com um provedor pequeno.
PROVEDORES_GRANDES = ("gmail.com", "hotmail.com", "hotmail.com.br", "outlook.com", "outlook.com.br", "yahoo.com",
                      "yahoo.com.br", "icloud.com")
# Domínios reais que ficam perto de um provedor grande e não são erro de digitação (D-030). Comparação exata.
# hotmart.com: a 2 edições de hotmail.com, com 11 caracteres.
NAO_SAO_ERRO_DE_DIGITACAO = frozenset({"hotmart.com"})
_CONTADOR = re.compile(r"contab|contador")  # contabilidade, contábil (sem acento no e-mail), contador(a/es)

_EMAIL = re.compile(r"^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,24}$")
_EXT_ARQUIVO = {"png", "jpg", "jpeg", "gif", "webp", "svg", "css", "js", "ico", "avif"}
_ABREV = {
    r"\br\b": "rua", r"\bav\b": "avenida", r"\btv\b": "travessa", r"\bestr\b": "estrada",
    r"\brod\b": "rodovia", r"\bpca\b": "praca", r"\bal\b": "alameda", r"\bn\b": "", r"\bno\b": "",
}


def normalizar_cidade(cidade: str | None) -> str | None:
    if not cidade:
        return None
    s = remover_acentos(cidade).lower()
    s = re.sub(r"\s*[-/(]\s*[a-z]{2}\)?\s*$", "", s)  # "rio bonito - rj", "rio bonito/rj"
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s or None


def normalizar_endereco(endereco: str | None) -> str | None:
    if not endereco:
        return None
    s = remover_acentos(endereco).lower()
    s = s.replace("º", "").replace("°", "")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    for pat, rep in _ABREV.items():
        s = re.sub(pat, rep, s)
    s = re.sub(r"\s+", " ", s).strip()
    return s or None


def montar_endereco(*partes: str | None, sep: str = ", ") -> str | None:
    limpas = [re.sub(r"\s{2,}", " ", p).strip() for p in partes if p and p.strip()]
    return sep.join(limpas) or None


def normalizar_email(email: str | None) -> str | None:
    if not email:
        return None
    e = email.strip().strip("<>.,;:").lower()
    e = e.removeprefix("mailto:").split("?")[0]
    if not _EMAIL.match(e) or e.rsplit(".", 1)[-1] in _EXT_ARQUIVO:
        return None
    return e


def dominio_email(email: str | None) -> str | None:
    if not email or "@" not in email:
        return None
    return email.rsplit("@", 1)[1].lower()


def email_dominio_inexistente(email: str | None, insp: Mapping[str, Any] | None) -> bool:
    """O e-mail é do domínio cujo site falhou no DNS (D-053): o domínio não existe, então o e-mail não chega. Vale
    para o próprio domínio e seus subdomínios; um subdomínio que falhou não diz nada do domínio de cima."""
    dom = dominio_email(email)
    h = host((insp or {}).get("url_testada"))
    return bool(dom and h and (insp or {}).get("erro") == "dns" and (dom == h or dom.endswith("." + h)))


def provedor_com_erro(dominio: str | None) -> str | None:
    """'gmil.com' -> 'gmail.com' (provável erro de digitação de um provedor grande); senão None."""
    if not dominio or dominio in PROVEDORES_GRATUITOS or dominio in NAO_SAO_ERRO_DE_DIGITACAO:
        return None
    dist, certo = min((OSA.distance(dominio, g), g) for g in PROVEDORES_GRANDES)
    # 2 edições só em domínio longo: "altlook.com" sim, "gmax.com" (domínio real possível) não.
    return certo if dist <= 1 or (dist == 2 and len(dominio) >= 10) else None


def email_de_contador(email: str | None) -> bool:
    """E-mail de escritório de contabilidade (no usuário ou no domínio): não é contato nem domínio do negócio."""
    return bool(email) and bool(_CONTADOR.search(remover_acentos(email).lower()))


def email_corporativo(email: str | None) -> bool:
    """Domínio próprio do negócio: não é provedor gratuito, nem erro de digitação de um, nem de contador."""
    d = dominio_email(email)
    return (bool(d) and d not in PROVEDORES_GRATUITOS and provedor_com_erro(d) is None
            and not email_de_contador(email))


def normalizar_url(url: str | None) -> str | None:
    """Garante esquema, host em minúsculas e remove fragmento. Não acessa a rede."""
    if not url:
        return None
    u = url.strip()
    if not u or " " in u:
        return None
    if not re.match(r"^[a-z][a-z0-9+.\-]*://", u, re.I):
        u = "https://" + u.lstrip("/")
    parts = urlsplit(u)
    if parts.scheme not in ("http", "https") or not parts.hostname or "." not in parts.hostname:
        return None
    netloc = parts.hostname.lower() + (f":{parts.port}" if parts.port else "")
    path = parts.path or "/"
    return urlunsplit((parts.scheme.lower(), netloc, path, parts.query, ""))


def host(url: str | None) -> str | None:
    if not url:
        return None
    h = urlsplit(url if "://" in url else "https://" + url).hostname
    if not h:
        return None
    h = h.lower()
    return h[4:] if h.startswith("www.") else h
