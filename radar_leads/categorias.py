"""Escolha de categoria quando um registro casa com mais de uma (ex.: barbearia × salão no mesmo CNAE)."""

from __future__ import annotations

import re

from radar_leads.config import Config
from radar_leads.normalize.names import remover_acentos


def _norm(s: str) -> str:
    return remover_acentos(s).lower()


def _norm_cat(s: str) -> str:
    """Sem acento, caixa baixa e pontuação como espaço ("Restaurante fast-food" -> "restaurante fast food")."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", _norm(s)).split())


def _casa(palavra: str, texto_norm: str) -> bool:
    """A palavra casa só no início de uma palavra do texto ("unha" casa "Unhas", não "Cunhado")."""
    return re.search(r"(?<![a-z0-9])" + re.escape(_norm(palavra)), texto_norm) is not None


def escolher_categoria(candidatas: list[str], texto: str, cfg: Config) -> str | None:
    """1ª candidata cujas palavras aparecem no texto; senão a marcada `fallback: true`; senão a 1ª."""
    if not candidatas:
        return None
    if len(candidatas) == 1:
        return candidatas[0]
    alvo = _norm(texto)
    for c in candidatas:
        if any(_casa(p, alvo) for p in cfg.categorias[c].palavras):
            return c
    for c in candidatas:
        if getattr(cfg.categorias[c], "fallback", False):
            return c
    return candidatas[0]


def categorias_por_cnae(cnae: str, categorias: list[str], cfg: Config) -> list[str]:
    return [c for c in categorias if cnae in cfg.categorias[c].cnae]


def tags_osm(categorias: list[str], cfg: Config) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for c in categorias:
        for kv in cfg.categorias[c].osm:
            k, _, v = kv.partition("=")
            par = (k.strip(), v.strip())
            if par not in out:
                out.append(par)
    return out


def categorias_por_tags(tags: dict[str, str], categorias: list[str], cfg: Config) -> list[str]:
    out = []
    for c in categorias:
        for kv in cfg.categorias[c].osm:
            k, _, v = kv.partition("=")
            if tags.get(k.strip()) == v.strip():
                out.append(c)
                break
    return out


def validar_pelo_maps(
    cats_maps: list[str], nome: str, padrao: str | None, cfg: Config
) -> tuple[str | None, str, str | None]:
    """Confere a categoria com o que o Google Maps diz do lugar (D-038). Devolve (categoria, decisão, base):

    - percorre as categorias do Maps na ordem (a principal primeiro); na 1ª que casar com alguma lista,
      ganha o termo mais longo entre os `gmaps` das categorias-alvo e o `fora_do_alvo.categorias_maps`;
    - casou com uma categoria-alvo: "confirmada" (a mesma da busca) ou "reclassificada" (outra);
    - casou com fora do alvo: (None, "fora_do_alvo", categoria do Maps);
    - nenhuma decidiu (ex.: "Clínica especializada"): palavra de `fora_do_alvo.nomes` no nome tira do alvo;
      senão mantém a da busca ("sem_confirmacao")."""
    termos: list[tuple[str, str | None]] = [(_norm_cat(t), c) for c, cc in cfg.categorias.items() for t in cc.gmaps]
    termos += [(_norm_cat(t), None) for t in cfg.fora_do_alvo.categorias_maps]
    for cat_maps in cats_maps:
        alvo = _norm_cat(cat_maps)
        casam = [(len(t), c) for t, c in termos if _casa(t, alvo)]
        if not casam:
            continue
        _, cat = max(casam, key=lambda x: x[0])
        if cat is None:
            return None, "fora_do_alvo", cat_maps
        return cat, "confirmada" if cat == padrao else "reclassificada", cat_maps
    nome_n = _norm_cat(nome)
    palavra = next((p for p in cfg.fora_do_alvo.nomes if _casa(p, nome_n)), None)
    if palavra:
        return None, "fora_do_alvo", f"nome: {palavra}"
    return padrao, "sem_confirmacao", None
