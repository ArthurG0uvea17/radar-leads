"""Completa os CNAEs secundários (`cnaes_secundarios`) dos registros do CNPJ já gravados (D-055).

Lê só o recorte local dos dados abertos da Receita (estabelecimentos), sem rede e sem custo. Registros gravados
depois do D-055 já vêm com o campo. Só grava a chave nova no payload: nada mais do registro muda.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from radar_leads.report.categoria import secundarios_do_texto
from radar_leads.sources.cnpj_receita.sync import recorte_mais_recente


@dataclass
class Completados:
    sem_campo: int = 0  # registros do CNPJ sem `cnaes_secundarios`
    achados: int = 0  # achados no recorte (os que seriam ou foram gravados)
    com_secundario: int = 0  # achados com pelo menos um CNAE secundário
    nao_achados: int = 0  # fora do recorte (outra UF, recorte mais novo sem o CNPJ): ficam sem o campo
    recorte: str | None = None


def completar_secundarios(con: sqlite3.Connection, data_dir: Path, *, dry_run: bool = False) -> Completados:
    res = Completados()
    alvo = con.execute("SELECT id, id_externo, payload_resumido FROM source_records WHERE fonte = 'cnpj_receita'"
                       " AND json_type(payload_resumido, '$.cnaes_secundarios') IS NULL").fetchall()
    res.sem_campo = len(alvo)
    if not alvo:
        return res
    achado = recorte_mais_recente(data_dir)
    if achado is None:
        raise FileNotFoundError("nenhum recorte local do CNPJ; rode `radar cnpj sync --origem <pasta-dos-zips>`")
    pasta, manifest = achado
    res.recorte = manifest.versao
    arqs = sorted((pasta / "recorte").glob("estabelecimentos_*.parquet"))
    if not arqs:
        raise FileNotFoundError(f"o recorte {manifest.versao} não tem estabelecimentos")
    glob = str(pasta / "recorte" / "estabelecimentos_*.parquet").replace("'", "''")

    import duckdb

    duck = duckdb.connect()
    try:
        duck.execute("CREATE TEMP TABLE alvo (cnpj VARCHAR)")
        duck.executemany("INSERT INTO alvo VALUES (?)", [[r[1]] for r in alvo])
        texto = dict(duck.execute(
            "SELECT e.cnpj_basico || e.cnpj_ordem || e.cnpj_dv AS cnpj, e.cnae_fiscal_secundaria "
            f"FROM read_parquet('{glob}') e JOIN alvo a ON a.cnpj = e.cnpj_basico || e.cnpj_ordem || e.cnpj_dv"
        ).fetchall())
    finally:
        duck.close()

    mudancas = []
    for rid, cnpj, payload in alvo:
        if cnpj not in texto:
            res.nao_achados += 1
            continue
        cods = secundarios_do_texto(texto[cnpj])
        res.achados += 1
        res.com_secundario += bool(cods)
        p = json.loads(payload or "{}")
        p["cnaes_secundarios"] = cods
        mudancas.append((json.dumps(p, ensure_ascii=False), rid))
    if not dry_run and mudancas:
        with con:
            con.executemany("UPDATE source_records SET payload_resumido = ? WHERE id = ?", mudancas)
    return res
