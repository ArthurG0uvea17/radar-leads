"""Possível MEI/EI pelo nome (D-039): negócio sem CNPJ cujo nome parece de pessoa física.

Sem CNPJ não há natureza jurídica; o nome é o único sinal. Regras, nesta ordem:
- qualquer termo de negócio no nome ("Espaço", "Lanches", "Clínica") -> é negócio, não pessoa;
- começa com título ("Dra. Fulana de Tal") -> pessoa;
- nome + profissão ("Joana Cabeleireira", "Pedro Mecânico"), o resto só letras -> pessoa.
Nome sem título nem profissão ("Exemploburguer", "Garage Exemplo") não é tratado como pessoa: sem uma lista de nomes
próprios não dá para separar marca de nome.
"""

from __future__ import annotations

import re

from radar_leads.config import NomeDePessoaCfg
from radar_leads.normalize.names import remover_acentos

_PARTICULAS = {"de", "da", "do", "das", "dos", "e"}


def _tokens(s: str) -> list[str]:
    return re.sub(r"[^a-z0-9]+", " ", remover_acentos(s).lower()).split()


def _contem(tokens: list[str], termo: str) -> bool:
    """Termo (uma ou mais palavras) como palavras inteiras; aceita plural com "s" na última."""
    t = _tokens(termo)
    n = len(t)
    for i in range(len(tokens) - n + 1):
        janela = tokens[i:i + n]
        if janela[:-1] == t[:-1] and janela[-1] in (t[-1], t[-1] + "s"):
            return True
    return False


def parece_nome_de_pessoa(nome: str | None, cfg: NomeDePessoaCfg) -> str | None:
    """Qual regra indicou pessoa ("título", "nome + profissão") ou None."""
    tokens = _tokens(nome or "")
    if not tokens or any(_contem(tokens, t) for t in cfg.termos_de_negocio):
        return None
    if tokens[0] in {_tokens(t)[0] for t in cfg.titulos if _tokens(t)} and len(tokens) >= 2:
        return "título"
    prof = [p for p in cfg.profissoes if _contem(tokens, p)]
    if prof:
        usados = {w for p in prof for w in _tokens(p)} | {w + "s" for p in prof for w in _tokens(p)}
        resto = [t for t in tokens if t not in usados and t not in _PARTICULAS]
        if resto and all(t.isalpha() for t in resto):
            return "nome + profissão"
    return None
