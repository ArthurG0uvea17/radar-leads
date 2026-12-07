"""País da busca (D-048): código ISO de 2 letras, fontes que rodam em cada país e idiomas.

O país vem de `radar run --pais` (padrão: `busca.pais`, BR). Fora do Brasil não há CNPJ: o `cnpj_receita` nunca
roda, e as fontes padrão são as de `busca.fontes_fora_do_br` (OSM e Apify). Uma fonte pedida pelo nome em `--fonte`
roda em qualquer país, menos as que só existem no Brasil.
"""

from __future__ import annotations

import phonenumbers

# Apelidos aceitos na linha de comando. O código ISO do Reino Unido é GB; "UK" é o que se costuma digitar.
APELIDOS = {"UK": "GB"}

# Fontes que só existem no Brasil: nunca rodam com outro país, nem pedidas pelo nome.
FONTES_SO_NO_BRASIL = frozenset({"cnpj_receita"})

EXEMPLOS = "BR, PT, ES, FR, DE, GB, US, CA"


def normalizar_pais(codigo: str | None, padrao: str = "BR") -> str:
    """"pt" -> "PT", "uk" -> "GB". Aceita só códigos de 2 letras que a biblioteca de telefones conhece (os mesmos
    usados para ler telefones locais do país)."""
    c = (codigo or padrao or "BR").strip().upper()
    c = APELIDOS.get(c, c)
    if len(c) != 2 or c not in phonenumbers.SUPPORTED_REGIONS:
        raise ValueError(f"país desconhecido: {codigo!r} (use o código ISO de 2 letras, ex.: {EXEMPLOS})")
    return c


def fonte_roda_no_pais(nome: str, pais: str, pedidas: set[str], fora_do_br: list[str]) -> bool:
    """No Brasil, todas as fontes ativas. Fora dele: nunca as só do Brasil; com `--fonte`, as pedidas; sem
    `--fonte`, as de `busca.fontes_fora_do_br`."""
    if pais == "BR":
        return True
    if nome in FONTES_SO_NO_BRASIL:
        return False
    return nome in pedidas if pedidas else nome in fora_do_br
