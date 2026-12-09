"""Categoria a conferir (D-055): sinais de que a categoria do lead parece errada.

Só marca: não tira o lead da tabela (a não ser com `categoria_a_conferir.ocultar`) e não muda a nota. Sinal forte,
que dá o selo:
- CNAE principal do CNPJ fora dos CNAEs da categoria (e dos `dedupe.cnaes_compativeis` dela);
- palavra de outra atividade no nome (`categoria_a_conferir.nome`);
- CNAE secundário de serviço financeiro ou de lazer (`divisoes_secundarias`, menos `exceto_cnae`).
CNAE secundário de comércio fora do ramo da categoria é só uma dica no detalhe, sem selo.

Quem chama passa os payloads que o lead pode usar: num MEI/EI, só os das fontes públicas (D-044), então nada do
cadastro entra e só o nome conta.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from radar_leads.config import Config
from radar_leads.normalize.names import remover_acentos

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConferenciaCategoria:
    motivos: tuple[str, ...] = field(default_factory=tuple)  # sinais fortes: cada um vira uma linha do selo
    dicas: tuple[str, ...] = field(default_factory=tuple)  # comércio de outro ramo: só no detalhe

    @property
    def selo(self) -> bool:
        return bool(self.motivos)


def secundarios_do_texto(texto: str | None) -> list[str]:
    """'4723700,6619302' (coluna `cnae_fiscal_secundaria` da Receita) -> ['4723700', '6619302']. '0000000' e vazios
    saem."""
    cods = []
    for parte in (texto or "").split(","):
        c = "".join(ch for ch in parte if ch.isdigit())
        if len(c) == 7 and c != "0000000" and c not in cods:
            cods.append(c)
    return cods


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", remover_acentos(s or "").lower()).split())


def _palavra_no_nome(nome_norm: str, palavras: list[str]) -> str | None:
    for p in palavras:
        alvo = _norm(p)
        if alvo and re.search(r"(?<![a-z0-9])" + re.escape(alvo), nome_norm):
            return p
    return None


def _cnae(c: str, descricoes: Mapping[str, str]) -> str:
    d = descricoes.get(c)
    return f"{c} ({d})" if d else c


def conferir_categoria(nome: str | None, categoria: str | None, payloads: Mapping[str, Mapping[str, Any]],
                       cfg: Config, descricoes: Mapping[str, str] | None = None) -> ConferenciaCategoria:
    regra = cfg.categoria_a_conferir
    descricoes = descricoes or {}
    motivos: list[str] = []
    dicas: list[str] = []
    rotulo = cfg.categorias[categoria].rotulo if categoria in cfg.categorias else (categoria or "-")

    cnpj = payloads.get("cnpj_receita") or {}
    principal = str(cnpj.get("cnae_principal") or "").strip()
    if principal and categoria in cfg.categorias:
        da_categoria = set(cfg.categorias[categoria].cnae) | set(cfg.dedupe.cnaes_compativeis.get(categoria, []))
        if principal not in da_categoria:
            motivos.append(f"CNAE principal {_cnae(principal, descricoes)} não é de {rotulo}")

    nome_norm = _norm(nome or "")
    for atividade, palavras in regra.nome.items():
        achada = _palavra_no_nome(nome_norm, palavras)
        if achada:
            motivos.append(f'nome com palavra de {atividade} ("{achada}")')

    excecoes = set(regra.exceto_cnae)
    ramo = tuple(regra.ramo.get(categoria or "", []))
    for c in cnpj.get("cnaes_secundarios") or []:
        c = str(c)
        if c in excecoes:
            continue
        atividade = next((a for a, divs in regra.divisoes_secundarias.items() if c[:2] in divs), None)
        if atividade:
            motivos.append(f"CNAE secundário de {atividade}: {_cnae(c, descricoes)}")
        elif c[:2] in regra.divisoes_comercio and not (ramo and c.startswith(ramo)):
            dicas.append(f"CNAE secundário de comércio de outro ramo: {_cnae(c, descricoes)}")
    return ConferenciaCategoria(tuple(motivos), tuple(dicas))


@lru_cache(maxsize=4)
def _descricoes_do_recorte(pasta: str) -> dict[str, str]:
    try:
        import duckdb

        glob = str(Path(pasta) / "cnaes_*.parquet").replace("'", "''")
        con = duckdb.connect()
        try:
            linhas = con.execute(f"SELECT codigo, descricao FROM read_parquet('{glob}')").fetchall()
        finally:
            con.close()
    except Exception as e:  # sem DuckDB ou sem a tabela: os motivos saem só com o código
        log.info("descrições de CNAE indisponíveis", extra={"erro": f"{type(e).__name__}: {e}"})
        return {}
    return {str(c).strip(): str(d).strip() for c, d in linhas if c and d}


def descricoes_cnae(data_dir: Path) -> dict[str, str]:
    """Descrição de cada CNAE pela tabela pública do recorte local mais recente ({} se não houver)."""
    from radar_leads.sources.cnpj_receita.sync import recorte_mais_recente

    achado = recorte_mais_recente(data_dir)
    if achado is None or not any((achado[0] / "recorte").glob("cnaes_*.parquet")):
        return {}
    return _descricoes_do_recorte(str(achado[0] / "recorte"))
