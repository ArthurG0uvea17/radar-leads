"""`radar cnpj sync`: importa os zips do CNPJ baixados manualmente e gera o recorte local (parquet).

Nada é baixado automaticamente: o robots.txt do servidor da Receita bloqueia robôs (D-004).
Processamento em streaming: um zip por vez, CSV extraído para disco temporário, DuckDB filtra e
grava parquet, CSV apagado. Nunca carrega a carga inteira em memória.
"""

from __future__ import annotations

import csv
import json
import logging
import re
import shutil
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from radar_leads.sources.cnpj_receita.layout import LAYOUT, OBRIGATORIOS, PADROES_ZIP, SITUACAO_ATIVA

log = logging.getLogger(__name__)
URL_MANUAL = "https://arquivos.receitafederal.gov.br/index.php/s/gn672Ad4CF8N6TK"


class LayoutMudou(RuntimeError):
    pass


class ArquivosFaltando(RuntimeError):
    pass


@dataclass
class Manifest:
    versao: str
    ufs: list[str]
    apenas_ativas: bool
    criado_em: str
    arquivos: dict[str, list[str]] = field(default_factory=dict)
    contagens: dict[str, int] = field(default_factory=dict)
    partes_faltando: list[str] = field(default_factory=list)  # não vazio = recorte parcial (--parcial)
    linhas_rejeitadas: dict[str, int] = field(default_factory=dict)  # linhas que o leitor CSV não conseguiu ler

    def salvar(self, pasta: Path) -> None:
        (pasta / "manifest.json").write_text(json.dumps(self.__dict__, ensure_ascii=False, indent=2),
                                             encoding="utf-8")

    @classmethod
    def ler(cls, pasta: Path) -> Manifest | None:
        p = pasta / "manifest.json"
        if not p.exists():
            return None
        return cls(**json.loads(p.read_text(encoding="utf-8")))


def classificar_zips(origem: Path) -> dict[str, list[Path]]:
    achados: dict[str, list[Path]] = {k: [] for k in PADROES_ZIP}
    for p in sorted(origem.rglob("*.zip")):
        for tipo, pad in PADROES_ZIP.items():
            if pad.match(p.name):
                achados[tipo].append(p)
                break
    return achados


PARTES = 10  # a Receita publica Empresas0..9 e Estabelecimentos0..9


def partes_faltando(zips: dict[str, list[Path]], partes: int = PARTES) -> list[str]:
    """['Empresas1.zip', ...] para cada parte numerada que não veio. Os arquivos não são divididos por UF:
    sem uma parte, o recorte perde empresas de todas as cidades, sem aviso."""
    out = []
    for tipo, rotulo in (("empresas", "Empresas"), ("estabelecimentos", "Estabelecimentos")):
        nums = {int(m.group(1)) for p in zips.get(tipo, []) if (m := re.search(r"(\d+)\.zip$", p.name, re.I))}
        out += [f"{rotulo}{i}.zip" for i in range(partes) if i not in nums]
    return out


def inferir_versao(origem: Path) -> str | None:
    for parte in [origem.name, *[p.name for p in origem.parents]]:
        m = re.search(r"(20\d{2})[-_.]?(0[1-9]|1[0-2])", parte)
        if m:
            return f"{m.group(1)}-{m.group(2)}"
    return None


def _extrair_unico(zip_path: Path, destino: Path) -> Path:
    with zipfile.ZipFile(zip_path) as zf:
        membros = [m for m in zf.infolist() if not m.is_dir()]
        if len(membros) != 1:
            raise LayoutMudou(f"{zip_path.name}: esperado 1 arquivo dentro do zip, achei {len(membros)}")
        alvo = destino / "dados.csv"
        # Transcodifica latin-1 -> UTF-8 na extração. O decodificador latin-1 do DuckDB recusa bytes 0x80-0x9F
        # (o Estabelecimentos8 de 2026-11 tem dois 0x8F); em Python o latin-1 mapeia todo byte, sem perda (D-027).
        with zf.open(membros[0]) as src, alvo.open("wb") as dst:
            while bloco := src.read(16 * 1024 * 1024):
                dst.write(bloco.decode("latin-1").encode("utf-8"))
    return alvo


def _validar_colunas(csv_path: Path, tipo: str) -> None:
    with csv_path.open("r", encoding="utf-8", newline="") as f:  # já transcodificado por _extrair_unico
        primeira = next(csv.reader(f, delimiter=";", quotechar='"'), None)
    esperado = len(LAYOUT[tipo])
    if primeira is None:
        return  # arquivo vazio: aceitável (ex.: shard sem linhas)
    if len(primeira) != esperado:
        raise LayoutMudou(f"{tipo}: esperava {esperado} colunas, a 1ª linha tem {len(primeira)}. "
                          "O layout da RFB mudou? Ver docs/decisions.md D-006.")


def _read_csv_sql(csv_path: Path, tipo: str) -> str:
    cols = ", ".join(f"'{c}': 'VARCHAR'" for c in LAYOUT[tipo])
    p = str(csv_path).replace("'", "''")
    # parallel=false: o leitor paralelo do DuckDB não aceita null_padding com quebra de linha dentro de aspas, e
    # o Estabelecimentos tem endereços assim. store_rejects: linha ilegível não some calada (vai para a contagem).
    return (f"read_csv('{p}', delim=';', quote='\"', header=false, encoding='utf-8', "
            f"columns={{{cols}}}, auto_detect=false, ignore_errors=true, null_padding=true, parallel=false, "
            "store_rejects=true)")


def _rejeitadas(con: Any) -> int:
    """Total acumulado de linhas rejeitadas na conexão (a tabela só existe depois da 1ª leitura)."""
    try:
        return int(con.execute("SELECT count(*) FROM reject_errors").fetchone()[0])
    except Exception:  # tabela ainda não existe
        return 0


def _q(p: Path) -> str:
    return str(p).replace("'", "''")


def sincronizar(
    origem: Path,
    data_dir: Path,
    *,
    ufs: list[str],
    versao: str | None = None,
    apenas_ativas: bool = True,
    manter_zips: bool = True,
    exigir_completo: bool = True,
    progresso: Callable[[str], None] = print,
) -> Manifest:
    origem = Path(origem)
    zips = classificar_zips(origem)
    faltando = [t for t in OBRIGATORIOS if not zips[t]]
    if faltando:
        raise ArquivosFaltando(
            f"faltam zips em {origem}: {', '.join(faltando)}. Baixe pelo navegador em {URL_MANUAL} "
            "(pasta Dados/, mês mais recente)."
        )
    versao = versao or inferir_versao(origem) or datetime.now(UTC).strftime("%Y-%m")
    ufs = [u.strip().upper() for u in ufs]
    invalidas = [u for u in ufs if not re.fullmatch(r"[A-Z]{2}", u)]
    if invalidas or not ufs:
        raise ValueError(f"UF inválida: {', '.join(invalidas) or '(vazia)'}; use siglas como RJ,SP")
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", versao):
        raise ValueError(f"versão inválida: {versao}; use AAAA-MM")
    incompletos = partes_faltando(zips)
    if incompletos and exigir_completo:
        raise ArquivosFaltando(
            f"conjunto incompleto em {origem}: faltam {len(incompletos)} partes ({', '.join(incompletos)}). "
            f"Sem elas o recorte perde empresas de todas as cidades. Baixe em {URL_MANUAL} ou rode com "
            "--parcial (o manifesto registra o que faltou)."
        )
    if incompletos:
        progresso(f"AVISO: recorte parcial, faltam {', '.join(incompletos)}")
    base = data_dir / "cnpj" / versao
    raw_dir, recorte = base / "raw", base / "recorte"
    raw_dir.mkdir(parents=True, exist_ok=True)
    if recorte.exists():
        shutil.rmtree(recorte)
    recorte.mkdir(parents=True)

    # copia para data/cnpj/<versao>/raw (os arquivos originais do usuário nunca são alterados)
    locais: dict[str, list[Path]] = {}
    for tipo, lista in zips.items():
        locais[tipo] = []
        for z in lista:
            dst = raw_dir / z.name
            if z.resolve() != dst.resolve() and not (dst.exists() and dst.stat().st_size == z.stat().st_size):
                progresso(f"copiando {z.name} -> {dst.parent}")
                shutil.copy2(z, dst)
            locais[tipo].append(dst)

    manifest = Manifest(versao=versao, ufs=ufs, apenas_ativas=apenas_ativas,
                        criado_em=datetime.now(UTC).isoformat(timespec="seconds"),
                        arquivos={t: [p.name for p in v] for t, v in locais.items() if v},
                        partes_faltando=incompletos)
    import duckdb  # importado aqui: se o Windows bloquear a DLL, só o sync falha (D-029)

    con = duckdb.connect()
    tmp_root = Path(tempfile.mkdtemp(prefix="radar_cnpj_", dir=data_dir))
    con.execute(f"SET temp_directory='{_q(tmp_root)}'")
    con.execute("SET memory_limit='2GB'")

    def copiar(select_sql: str, destino: Path, tipo: str, nome_zip: str) -> None:
        antes = _rejeitadas(con)
        con.execute(f"COPY ({select_sql}) TO '{_q(destino)}' (FORMAT parquet)")
        n = _rejeitadas(con) - antes
        if n:
            manifest.linhas_rejeitadas[tipo] = manifest.linhas_rejeitadas.get(tipo, 0) + n
            tipos = con.execute("SELECT error_type, count(*) FROM reject_errors WHERE scan_id = "
                                "(SELECT max(scan_id) FROM reject_errors) GROUP BY 1 ORDER BY 2 DESC").fetchall()
            progresso(f"  AVISO: {nome_zip}: {n} linhas ilegíveis ficaram de fora "
                      f"({', '.join(f'{t}: {c}' for t, c in tipos)})")

    try:
        # tabelas pequenas
        for tipo in ("municipios", "cnaes", "naturezas"):
            for i, z in enumerate(locais.get(tipo, [])):
                progresso(f"processando {z.name}")
                with tempfile.TemporaryDirectory(dir=tmp_root) as td:
                    csv_path = _extrair_unico(z, Path(td))
                    _validar_colunas(csv_path, tipo)
                    copiar(f"SELECT * FROM {_read_csv_sql(csv_path, tipo)}", recorte / f"{tipo}_{i}.parquet",
                           tipo, z.name)

        # estabelecimentos filtrados por UF (+ ativas)
        lista_ufs = ", ".join(f"'{u}'" for u in ufs)
        filtro = f"uf IN ({lista_ufs})" + (f" AND situacao_cadastral = '{SITUACAO_ATIVA}'" if apenas_ativas else "")
        for i, z in enumerate(locais["estabelecimentos"]):
            progresso(f"processando {z.name} (filtro: {', '.join(ufs)}{', ativas' if apenas_ativas else ''})")
            with tempfile.TemporaryDirectory(dir=tmp_root) as td:
                csv_path = _extrair_unico(z, Path(td))
                _validar_colunas(csv_path, "estabelecimentos")
                copiar(f"SELECT * FROM {_read_csv_sql(csv_path, 'estabelecimentos')} WHERE {filtro}",
                       recorte / f"estabelecimentos_{i}.parquet", "estabelecimentos", z.name)

        estab_glob = _q(recorte / "estabelecimentos_*.parquet")
        con.execute(f"CREATE TEMP TABLE basicos AS SELECT DISTINCT cnpj_basico FROM read_parquet('{estab_glob}')")
        manifest.contagens["estabelecimentos"] = con.execute(
            f"SELECT count(*) FROM read_parquet('{estab_glob}')").fetchone()[0]

        # empresas e simples: só os CNPJs básicos do recorte
        for tipo in ("empresas", "simples"):
            for i, z in enumerate(locais.get(tipo, [])):
                progresso(f"processando {z.name}")
                with tempfile.TemporaryDirectory(dir=tmp_root) as td:
                    csv_path = _extrair_unico(z, Path(td))
                    _validar_colunas(csv_path, tipo)
                    copiar(f"SELECT * FROM {_read_csv_sql(csv_path, tipo)} "
                           "WHERE cnpj_basico IN (SELECT cnpj_basico FROM basicos)",
                           recorte / f"{tipo}_{i}.parquet", tipo, z.name)
            if locais.get(tipo):
                manifest.contagens[tipo] = con.execute(
                    f"SELECT count(*) FROM read_parquet('{_q(recorte / f'{tipo}_*.parquet')}')").fetchone()[0]
    finally:
        con.close()
        shutil.rmtree(tmp_root, ignore_errors=True)

    if not manter_zips:
        shutil.rmtree(raw_dir, ignore_errors=True)
    manifest.salvar(base)
    progresso(f"recorte pronto: {base} ({manifest.contagens.get('estabelecimentos', 0)} estabelecimentos)")
    return manifest


def recorte_mais_recente(data_dir: Path, uf: str | None = None) -> tuple[Path, Manifest] | None:
    raiz = data_dir / "cnpj"
    if not raiz.exists():
        return None
    for pasta in sorted((p for p in raiz.iterdir() if p.is_dir()), reverse=True):
        m = Manifest.ler(pasta)
        if m and (uf is None or uf.upper() in m.ufs):
            return pasta, m
    return None
