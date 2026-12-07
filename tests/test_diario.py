"""Rotina diária (D-050): plano de cotas, tetos do Apify, log e dry-run. Sem rede: o pipeline é falso."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from radar_leads.config import CidadeCfg
from radar_leads.diario import apify_ja_buscou, arquivo_de_log, cfg_apify_do_dia, escolher_buscas_apify, rodar_diario
from radar_leads.pipeline import RunResult

AGORA = datetime(2026, 12, 4, 10, 30, tzinfo=UTC)


class PipelineFalso:
    """Registra cada chamada; a busca no Apify grava no ledger o custo dado, como o Apify de verdade faria."""

    def __init__(self, custo_apify: float = 0.0, falhar_em: str | None = None) -> None:
        self.chamadas: list[dict[str, Any]] = []
        self.custo_apify = custo_apify
        self.falhar_em = falhar_em

    def __call__(self, cfg, opts, *, con, out) -> RunResult:
        self.chamadas.append({"cidade": opts.cidade, "pais": opts.pais, "fonte": opts.fonte,
                              "categoria": opts.categoria, "dry_run": opts.dry_run, "origem": opts.origem,
                              "gerar_relatorio": opts.gerar_relatorio,
                              "teto": cfg.fonte("apify").get("max_usd_por_execucao"),
                              "lugares": cfg.fonte("apify").get("max_lugares_por_busca")})
        if self.falhar_em and opts.cidade == self.falhar_em:
            raise RuntimeError("fonte fora do ar")
        if opts.fonte == "apify" and not opts.dry_run:
            con.execute("INSERT INTO quota_events (fonte, unidade, quantidade, ts) VALUES ('apify', 'usd', ?, ?)",
                        (self.custo_apify, datetime.now(UTC).isoformat(timespec="seconds")))
        return RunResult(run_id=len(self.chamadas), novos=2, atualizados=1)


def _cfg_rotina(cfg, *cidades: dict[str, Any], apify: bool = False, **apify_opts: Any):
    cfg.agendamento.cidades = [CidadeCfg(**c) for c in cidades]
    cfg.agendamento.apify.ligado = apify
    for k, v in apify_opts.items():
        setattr(cfg.agendamento.apify, k, v)
    cfg.fontes.setdefault("apify", {})["enabled"] = apify
    cfg.fontes.setdefault("pagespeed", {})["enabled"] = False
    cfg.busca.categorias = ["barbearia", "hamburgueria", "restaurante"]
    return cfg


def _run_apify(con, *, cidade: str | None, categoria: str | None, inicio: datetime, pais: str | None = None,
               dry_run: bool = False) -> None:
    p = {k: v for k, v in {"cidade": cidade, "categoria": categoria, "pais": pais, "dry_run": dry_run,
                           "fonte": "apify"}.items() if v is not None}
    con.execute("INSERT INTO runs (inicio, parametros, resultado) VALUES (?, ?, ?)",
                (inicio.isoformat(timespec="seconds"), json.dumps(p), json.dumps({"por_fonte": {"apify": {}}})))


def test_fontes_gratis_todo_dia_e_cnpj_so_no_brasil(cfg, con):
    _cfg_rotina(cfg, {"nome": "Cidade Exemplo", "uf": "RJ"}, {"nome": "Lisboa", "pais": "PT"})
    cfg.fontes["cnpj_receita"]["enabled"] = True
    cfg.fontes["osm_overpass"]["enabled"] = True
    falso = PipelineFalso()
    linhas: list[str] = []
    res = rodar_diario(cfg, out=linhas.append, agora=AGORA, executar_fn=falso, con=con)
    assert [(c["cidade"], c["fonte"]) for c in falso.chamadas] == [
        ("Cidade Exemplo", "cnpj_receita,osm_overpass"), ("Lisboa", "osm_overpass")]
    assert all(c["origem"] == "diario" and c["gerar_relatorio"] is False for c in falso.chamadas)
    assert res.cidades == 2 and res.novos == 4 and res.atualizados == 2 and not res.buscas_apify
    assert any("Apify fora da rotina" in linha for linha in linhas)
    assert res.relatorio and res.relatorio.endswith(".html")  # relatório novo no fim
    assert arquivo_de_log(cfg).is_relative_to(cfg.data_dir)  # nunca no data/ do projeto durante os testes
    log = arquivo_de_log(cfg).read_text(encoding="utf-8")
    assert "Lisboa" in log and "fim: 4 novos" in log


def test_dry_run_nao_grava_log_nem_relatorio_e_nao_cobra(cfg, con):
    _cfg_rotina(cfg, {"nome": "Cidade Exemplo", "uf": "RJ"}, apify=True)
    falso = PipelineFalso(custo_apify=0.04)
    res = rodar_diario(cfg, dry_run=True, out=lambda s: None, agora=AGORA, executar_fn=falso, con=con)
    assert falso.chamadas and all(c["dry_run"] for c in falso.chamadas)
    assert res.relatorio is None and not arquivo_de_log(cfg).exists()
    assert con.execute("SELECT COUNT(*) FROM quota_events").fetchone()[0] == 0


def test_sem_cidades_na_rotina_para_com_erro(cfg, con):
    with pytest.raises(ValueError, match=r"agendamento\.cidades"):
        rodar_diario(cfg, out=lambda s: None, agora=AGORA, executar_fn=PipelineFalso(), con=con)


def test_apify_uma_busca_por_dia_com_poucos_lugares_e_teto_do_dia(cfg, con):
    _cfg_rotina(cfg, {"nome": "Cidade Exemplo", "uf": "RJ"}, apify=True, buscas_por_dia=1, lugares_por_busca=10,
                max_usd_por_dia=0.10)
    falso = PipelineFalso(custo_apify=0.04)
    res = rodar_diario(cfg, out=lambda s: None, agora=AGORA, executar_fn=falso, con=con)
    apify = [c for c in falso.chamadas if c["fonte"] == "apify"]
    assert [(c["cidade"], c["categoria"], c["teto"], c["lugares"]) for c in apify] == [
        ("Cidade Exemplo", "barbearia", 0.10, 10)]
    assert res.buscas_apify == ["barbearia em Cidade Exemplo/RJ (BR)"]
    assert cfg.fonte("apify")["max_usd_por_execucao"] == 0.50  # o config original não muda


def test_apify_desconta_o_gasto_do_dia_e_para_no_teto(cfg, con):
    _cfg_rotina(cfg, {"nome": "Cidade Exemplo", "uf": "RJ"}, apify=True, buscas_por_dia=3, max_usd_por_dia=0.10)
    falso = PipelineFalso(custo_apify=0.06)
    res = rodar_diario(cfg, out=lambda s: None, agora=AGORA, executar_fn=falso, con=con)
    tetos = [c["teto"] for c in falso.chamadas if c["fonte"] == "apify"]
    assert tetos == [0.10, 0.04]  # a segunda busca só tem o que sobrou; depois dela o teto acabou
    assert len(res.buscas_apify) == 2


def test_apify_nao_roda_com_teto_do_dia_ja_gasto(cfg, con):
    _cfg_rotina(cfg, {"nome": "Cidade Exemplo", "uf": "RJ"}, apify=True, max_usd_por_dia=0.10)
    con.execute("INSERT INTO quota_events (fonte, unidade, quantidade, ts) VALUES ('apify', 'usd', 0.10, ?)",
                (datetime.now(UTC).isoformat(timespec="seconds"),))
    falso = PipelineFalso(custo_apify=0.04)
    linhas: list[str] = []
    res = rodar_diario(cfg, out=linhas.append, agora=AGORA, executar_fn=falso, con=con)
    assert not [c for c in falso.chamadas if c["fonte"] == "apify"] and not res.buscas_apify
    assert any("teto do dia atingido" in linha for linha in linhas)


def test_teto_da_execucao_nunca_passa_do_teto_normal(cfg):
    cfg.agendamento.apify.max_usd_por_dia = 5.0
    copia, teto = cfg_apify_do_dia(cfg, 0.0)
    assert teto == 0.50 and copia.fonte("apify")["max_usd_por_execucao"] == 0.50
    _, teto = cfg_apify_do_dia(cfg, 4.99)
    assert teto == pytest.approx(0.01)
    _, teto = cfg_apify_do_dia(cfg, 7.0)
    assert teto == 0.0


def test_categoria_buscada_ha_pouco_espera_refazer_apos_dias(cfg, con):
    _cfg_rotina(cfg, {"nome": "Cidade Exemplo", "uf": "RJ"}, apify=True, buscas_por_dia=2, refazer_apos_dias=30)
    _run_apify(con, cidade="Cidade Exemplo", categoria="barbearia", inicio=AGORA - timedelta(days=3))
    _run_apify(con, cidade="Cidade Exemplo", categoria="hamburgueria", inicio=AGORA - timedelta(days=45))
    _run_apify(con, cidade="Cidade Exemplo", categoria="restaurante", inicio=AGORA - timedelta(days=1), dry_run=True)
    escolhidas = escolher_buscas_apify(con, cfg, AGORA)
    assert [cat for _, cat in escolhidas] == ["hamburgueria", "restaurante"]  # dry-run não conta


def test_run_sem_categoria_ou_sem_cidade_conta_como_busca(cfg, con):
    cfg.busca.cidades = [CidadeCfg(nome="Cidade Exemplo", uf="RJ")]
    alvo = CidadeCfg(nome="Cidade Exemplo", uf="RJ")
    desde = AGORA - timedelta(days=30)
    assert not apify_ja_buscou(con, cfg, alvo, "barbearia", desde)
    _run_apify(con, cidade=None, categoria=None, inicio=AGORA - timedelta(days=2))  # todas, nas cidades padrão
    assert apify_ja_buscou(con, cfg, alvo, "barbearia", desde)
    assert not apify_ja_buscou(con, cfg, CidadeCfg(nome="Lisboa", pais="PT"), "barbearia", desde)


def test_mesmo_nome_em_outro_pais_nao_conta(cfg, con):
    _run_apify(con, cidade="Valencia", categoria="barbearia", pais="ES", inicio=AGORA - timedelta(days=2))
    desde = AGORA - timedelta(days=30)
    assert apify_ja_buscou(con, cfg, CidadeCfg(nome="Valencia", pais="ES"), "barbearia", desde)
    assert not apify_ja_buscou(con, cfg, CidadeCfg(nome="Valencia", pais="VE"), "barbearia", desde)


def test_cidade_que_falha_nao_para_as_outras(cfg, con):
    _cfg_rotina(cfg, {"nome": "Cidade Exemplo", "uf": "RJ"}, {"nome": "Lisboa", "pais": "PT"})
    falso = PipelineFalso(falhar_em="Cidade Exemplo")
    res = rodar_diario(cfg, out=lambda s: None, agora=AGORA, executar_fn=falso, con=con)
    assert [c["cidade"] for c in falso.chamadas] == ["Cidade Exemplo", "Lisboa"]
    assert len(res.falhas) == 1 and "fonte fora do ar" in res.falhas[0] and res.novos == 2


def test_cidade_da_rotina_usa_o_proprio_osm_relation_id(cfg):
    from radar_leads.pipeline import RunOptions, montar_queries

    cfg.agendamento.cidades = [CidadeCfg(nome="Lisboa", pais="PT", osm_relation_id=123)]
    [(q, c)] = montar_queries(cfg, RunOptions(cidade="Lisboa", pais="PT"))
    assert c.osm_relation_id == 123 and q.pais == "PT"
