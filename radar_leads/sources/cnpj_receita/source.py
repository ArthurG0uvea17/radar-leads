"""cnpj_receita: candidatos a partir do recorte local dos dados abertos da Receita.

Não contém celular de decisor: só telefone e e-mail cadastrais (frequentemente do contador; D-010).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

from radar_leads.categorias import categorias_por_cnae, escolher_categoria
from radar_leads.models import RawBusiness, SearchQuery, resolver_aberta_desde
from radar_leads.normalize.address import montar_endereco, normalizar_cidade
from radar_leads.normalize.names import remover_cpf
from radar_leads.normalize.phone import telefone_de_partes
from radar_leads.report.categoria import secundarios_do_texto
from radar_leads.sources.base import CostModel, Source, register
from radar_leads.sources.cnpj_receita.layout import NATUREZA_EMPRESARIO_INDIVIDUAL
from radar_leads.sources.cnpj_receita.sync import recorte_mais_recente

log = logging.getLogger(__name__)


def _duckdb() -> Any:
    """Importa o DuckDB só quando usado: se a DLL não carregar (ex.: bloqueio do Windows), a fonte fica desligada
    com aviso e o resto do pipeline roda (D-029)."""
    import duckdb

    return duckdb


def _glob(pasta: Path, tipo: str) -> str | None:
    arqs = sorted(pasta.glob(f"{tipo}_*.parquet"))
    return str(pasta / f"{tipo}_*.parquet").replace("'", "''") if arqs else None


def _data(s: str | None) -> str | None:
    s = (s or "").strip()
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 and s.isdigit() and s != "00000000" else None


def _cep(s: str | None) -> str | None:
    d = "".join(ch for ch in (s or "") if ch.isdigit())
    return f"CEP {d[:5]}-{d[5:]}" if len(d) == 8 else None


def linha_para_raw(r: dict[str, Any], query: SearchQuery, cfg: Any) -> RawBusiness:
    cnpj = f"{r['cnpj_basico']}{r['cnpj_ordem']}{r['cnpj_dv']}"
    fantasia = (r.get("nome_fantasia") or "").strip()
    razao = remover_cpf((r.get("razao_social") or "").strip()) or None
    nome = fantasia or razao or cnpj
    if (r.get("opcao_mei") or "").upper() == "S":
        tipo = "mei"
    elif (r.get("natureza_juridica") or "") == NATUREZA_EMPRESARIO_INDIVIDUAL:
        tipo = "empresario_individual"
    else:
        tipo = "pj"
    logradouro = " ".join(x for x in ((r.get("tipo_logradouro") or "").strip(), (r.get("logradouro") or "").strip())
                          if x)
    endereco = montar_endereco(logradouro, (r.get("numero") or "").strip(), (r.get("complemento") or "").strip(),
                               (r.get("bairro") or "").strip(), _cep(r.get("cep")))
    telefones = [t for t in (telefone_de_partes(r.get("ddd_1"), r.get("telefone_1")),
                             telefone_de_partes(r.get("ddd_2"), r.get("telefone_2"))) if t]
    email = (r.get("correio_eletronico") or "").strip()
    cnae = (r.get("cnae_fiscal_principal") or "").strip()
    candidatas = categorias_por_cnae(cnae, query.categorias, cfg)
    return RawBusiness(
        fonte="cnpj_receita",
        id_externo=cnpj,
        nome=nome,
        razao_social=razao,
        categoria=escolher_categoria(candidatas, nome, cfg),
        cidade=query.cidade,
        regiao=(r.get("uf") or query.regiao),
        pais="BR",
        endereco=endereco,
        telefones=telefones,
        emails=[email] if email else [],
        cnpj=cnpj,
        tipo_pessoa=tipo,  # type: ignore[arg-type]
        data_abertura=_data(r.get("data_inicio_atividade")),
        payload_resumido={
            "nome_origem": "fantasia" if fantasia else "razao_social",
            "cnae_principal": cnae,
            # dado público da Receita; serve só para o selo "categoria a conferir" (D-055)
            "cnaes_secundarios": secundarios_do_texto(r.get("cnae_fiscal_secundaria")),
            "natureza_juridica": r.get("natureza_juridica"),
            "porte": r.get("porte_empresa"),
            "matriz_filial": r.get("identificador_matriz_filial"),
            "data_inicio_atividade": _data(r.get("data_inicio_atividade")),
        },
    )


@register
class CnpjReceitaSource(Source):
    name = "cnpj_receita"
    cost_model = CostModel.FREE
    requires_keys = ()
    free_quota = None

    def disponivel(self) -> tuple[bool, str | None]:
        if recorte_mais_recente(self.cfg.data_dir) is None:
            return False, "nenhum recorte local do CNPJ; rode `radar cnpj sync --origem <pasta-dos-zips>`"
        try:
            _duckdb()
        except ImportError as e:
            return False, f"o DuckDB não carregou ({e}); a fonte CNPJ fica desligada"
        return True, None

    def municipios(self, pasta: Path, cidade: str) -> list[str]:
        g = _glob(pasta, "municipios")
        if not g:
            return []
        alvo = normalizar_cidade(cidade)
        con = _duckdb().connect()
        try:
            rows = con.execute(f"SELECT codigo, descricao FROM read_parquet('{g}')").fetchall()
        finally:
            con.close()
        return [str(c).strip() for c, d in rows if normalizar_cidade(d) == alvo]

    def discover(self, query: SearchQuery) -> Iterator[RawBusiness]:
        if query.pais != "BR":
            return
        achado = recorte_mais_recente(self.cfg.data_dir, query.regiao)
        if achado is None:
            log.warning("sem recorte do CNPJ para a UF", extra={"uf": query.regiao})
            return
        base, manifest = achado
        pasta = base / "recorte"
        codigos = self.municipios(pasta, query.cidade)
        if not codigos:
            log.warning("município não encontrado na tabela da RFB", extra={"cidade": query.cidade})
            return
        cnaes = sorted({c for cat in query.categorias for c in self.cfg.categorias[cat].cnae})
        if not cnaes:
            return
        estab = _glob(pasta, "estabelecimentos")
        emp = _glob(pasta, "empresas")
        simp = _glob(pasta, "simples")
        sel = ["e.*"]
        joins = []
        if emp:
            sel += ["emp.razao_social", "emp.natureza_juridica", "emp.porte_empresa"]
            joins.append(f"LEFT JOIN read_parquet('{emp}') emp ON emp.cnpj_basico = e.cnpj_basico")
        if simp:
            sel.append("s.opcao_mei")
            joins.append(f"LEFT JOIN read_parquet('{simp}') s ON s.cnpj_basico = e.cnpj_basico")
        cnae_ph = ", ".join("?" for _ in cnaes)
        mun_ph = ", ".join("?" for _ in codigos)
        cond_cnae = f"e.cnae_fiscal_principal IN ({cnae_ph})"
        params: list[Any] = [*cnaes]
        if self.opts.get("incluir_cnae_secundario"):
            cond_cnae = f"({cond_cnae} OR " + " OR ".join(
                "e.cnae_fiscal_secundaria LIKE ?" for _ in cnaes) + ")"
            params += [f"%{c}%" for c in cnaes]
        desde = self.aberta_desde(query)
        if desde:  # data_inicio_atividade vem como texto AAAAMMDD: a comparação de texto respeita a ordem (D-022)
            cond_cnae += " AND e.data_inicio_atividade >= ?"
            params.append(desde.strftime("%Y%m%d"))
        sql = (
            f"SELECT {', '.join(sel)} FROM read_parquet('{estab}') e {' '.join(joins)} "
            f"WHERE e.uf = ? AND e.municipio IN ({mun_ph}) AND {cond_cnae} "
            "ORDER BY e.data_inicio_atividade DESC"
        )
        params = [(query.regiao or "").upper(), *codigos, *params]
        con = _duckdb().connect()
        try:
            cur = con.execute(sql, params)
            cols = [d[0] for d in cur.description]
            log.info("cnpj: consultando recorte", extra={"versao": manifest.versao, "cidade": query.cidade})
            while True:
                lote = cur.fetchmany(500)
                if not lote:
                    break
                for row in lote:
                    yield linha_para_raw(dict(zip(cols, row, strict=True)), query, self.cfg)
        finally:
            con.close()

    def aberta_desde(self, query: SearchQuery) -> date | None:
        """`--aberta-desde` do run; sem ele, `fontes.cnpj_receita.aberta_desde` do config (D-022)."""
        return query.aberta_desde or resolver_aberta_desde(self.opts.get("aberta_desde"))

    def plano(self, query: SearchQuery) -> dict[str, Any]:
        achado = recorte_mais_recente(self.cfg.data_dir, query.regiao)
        desde = self.aberta_desde(query)
        return {"recorte": achado[1].versao if achado else None, "custo": 0,
                "aberta_desde": desde.isoformat() if desde else "todas as datas"}
