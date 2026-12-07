"""Lugares grandes e redes (D-021): sinais medidos, com os limites em `grandes_e_redes` no config.yaml.

- o nome está na lista de redes e franquias conhecidas (comparado como palavras inteiras);
- o mesmo nome, com alguma palavra distintiva, aparece em N ou mais endereços diferentes no banco;
- o lugar tem um número muito alto de avaliações no Google Maps.

Quem cai numa regra continua no banco e no CSV (coluna `grande_ou_rede`). Com `omitir_do_relatorio`, sai do
relatório.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from typing import Any

from rapidfuzz import fuzz

from radar_leads.config import Config
from radar_leads.db.repo import Repo
from radar_leads.normalize.address import normalizar_endereco
from radar_leads.normalize.names import chave_de_rede, nome_distintivo, normalizar_nome


def _numero(endereco_normalizado: str) -> str | None:
    """Primeiro número do endereço: o da casa ("rua doutor matta 100 ..."), ou o da rua ("rua 7 de setembro 50")."""
    m = re.search(r"\d+", endereco_normalizado)
    return m.group() if m else None


def mesmo_endereco(a: str, b: str, limiar: float) -> bool:
    """Parecidos (token_set_ratio >= limiar, o critério do dedupe) e sem números diferentes: "rua das flores 100" e
    "rua das flores 200" são dois lugares. Na dúvida (um sem número), conta como o mesmo: a regra erra para menos."""
    na, nb = _numero(a), _numero(b)
    return fuzz.token_set_ratio(a, b) >= limiar and (na is None or nb is None or na == nb)


def enderecos_por_nome(con: sqlite3.Connection, limiar_endereco: float) -> dict[str, int]:
    """Quantos endereços diferentes cada nome normalizado tem no banco. O mesmo lugar escrito pelo CNPJ e pelo Maps
    conta uma vez."""
    grupos: dict[str, list[str]] = defaultdict(list)
    for nn, end in con.execute("SELECT nome_normalizado, endereco FROM businesses WHERE endereco IS NOT NULL"):
        e = normalizar_endereco(end)
        if not nn or not e:
            continue
        vistos = grupos[nn]
        if not any(mesmo_endereco(e, x, limiar_endereco) for x in vistos):
            vistos.append(e)
    return {nn: len(v) for nn, v in grupos.items()}


def avaliacoes_no_maps(repo: Repo, bid: int, fontes_mapa: set[str]) -> int | None:
    """Maior número de avaliações informado por uma fonte do Google Maps."""
    ns = [int(p["num_avaliacoes"]) for f, p in repo.source_payloads(bid).items()
          if f in fontes_mapa and p.get("num_avaliacoes") is not None]
    return max(ns) if ns else None


class GrandesERedes:
    """Monta os grupos de nome uma vez por relatório; `motivo(repo, b)` diz por que o lugar é grande ou rede."""

    def __init__(self, con: sqlite3.Connection, cfg: Config) -> None:
        self.cfg = cfg.grandes_e_redes
        self.fontes_mapa = set(cfg.dedupe.fontes_mapa)
        self.redes = [(chave, rede) for rede in self.cfg.redes if (chave := chave_de_rede(rede))]
        self.enderecos = enderecos_por_nome(con, cfg.dedupe.limiar_endereco)

    def rede(self, nome: str | None) -> str | None:
        """Rede da lista cujo nome aparece, em palavras inteiras, no nome do negócio (o de exibição)."""
        alvo = f" {chave_de_rede(nome)} "
        return next((rede for chave, rede in self.redes if f" {chave} " in alvo), None)

    def motivo(self, repo: Repo, b: dict[str, Any]) -> str | None:
        nn = b.get("nome_normalizado") or normalizar_nome(b.get("nome"))
        rede = self.rede(b.get("nome"))
        if rede:
            return f"rede conhecida ({rede})"
        n = self.enderecos.get(nn, 0)
        if n >= self.cfg.mesmo_nome_enderecos_min and nome_distintivo(nn.split()):
            return f"mesmo nome em {n} endereços no banco"
        av = avaliacoes_no_maps(repo, b["id"], self.fontes_mapa)
        if av is not None and av >= self.cfg.avaliacoes_min:
            return f"{av} avaliações no Google Maps"
        return None
