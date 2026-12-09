"""Categoria a conferir (D-055): selo sem tirar da tabela e sem mudar a nota, motivo no detalhe, dica de comércio de
outro ramo, MEI/EI só pelo nome público, opção de ocultar e o campo `cnaes_secundarios` do CNPJ (gravado na
descoberta e completado pelo recorte local). Sem rede; nomes, CNPJs, telefones e domínios fictícios."""

from __future__ import annotations

import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from test_mei_publico import _cnpj_mei, _http, _maps
from test_sources import zips_cnpj  # noqa: F401  (fixture)
from typer.testing import CliRunner

from radar_leads.config import DedupeCfg
from radar_leads.db import apply_migrations, connect
from radar_leads.db.repo import Repo
from radar_leads.ingest import ingest
from radar_leads.models import InspectionResult, RawBusiness, ScoreResult
from radar_leads.painel.app import criar_app
from radar_leads.painel.seguranca import HOST
from radar_leads.report.builder import gerar_relatorio, selecionar
from radar_leads.report.categoria import conferir_categoria, secundarios_do_texto
from radar_leads.sources.cnpj_receita.secundarios import completar_secundarios
from radar_leads.sources.cnpj_receita.sync import sincronizar

BASE = "http://127.0.0.1:8765"
DESC = {"5611203": "Lanchonetes, casas de chá, de sucos e similares",
        "6619302": "Correspondentes de instituições financeiras",
        "4781400": "Comércio varejista de artigos do vestuário e acessórios"}


@pytest.fixture(autouse=True)
def _socket_so_local(socket_enabled):
    from pytest_socket import socket_allow_hosts

    socket_allow_hosts([HOST])


@pytest.fixture
def ccfg(cfg):
    for nome in list(cfg.fontes):
        if nome != "site_inspector":
            cfg.fontes[nome]["enabled"] = False
    cfg.relatorio.mei_canal_publico = True
    return cfg


@pytest.fixture
def ccon(ccfg):
    c = connect(ccfg.db_path)
    apply_migrations(c)
    yield c
    c.close()


def _cnpj(principal="5611201", secundarios=None):
    p = {"cnae_principal": principal}
    if secundarios is not None:
        p["cnaes_secundarios"] = secundarios
    return {"cnpj_receita": p}


# ---- a regra -----------------------------------------------------------------------------------------------------

def test_secundarios_do_texto():
    assert secundarios_do_texto("4723700,6619302, 4723700,0000000,") == ["4723700", "6619302"]
    assert secundarios_do_texto(None) == [] and secundarios_do_texto("") == []


def test_cnae_principal_fora_da_categoria_da_selo_com_motivo(cfg):
    c = conferir_categoria("Cantina Exemplo", "restaurante", _cnpj("5611203"), cfg, DESC)
    assert c.selo and c.motivos == (
        "CNAE principal 5611203 (Lanchonetes, casas de chá, de sucos e similares) não é de Restaurante",)
    assert not conferir_categoria("Cantina Exemplo", "restaurante", _cnpj("5611201"), cfg).selo
    # CNAE compatível (dedupe.cnaes_compativeis) conta como da categoria
    assert not conferir_categoria("Studio Exemplo", "salao_beleza", _cnpj("9602502"), cfg).selo
    # sem descrição, só o código
    sem_descricao = conferir_categoria("X", "restaurante", _cnpj("5611203"), cfg).motivos[0]
    assert sem_descricao.startswith("CNAE principal 5611203 não")


def test_nome_de_outra_atividade(cfg):
    c = conferir_categoria("Mercadinho e Lanches Exemplo", "hamburgueria", {}, cfg)
    assert c.motivos == ('nome com palavra de comércio ("mercad")',)
    c = conferir_categoria("Lotérica Sorte Exemplo", "restaurante", {}, cfg)
    assert c.motivos == ('nome com palavra de serviço financeiro ("loteri")',)
    # começo de palavra: "Clubeirinho" casa "clube"; "Bar do Paclube" não
    assert conferir_categoria("Lanches do Clubeirinho", "hamburgueria", {}, cfg).selo
    assert not conferir_categoria("Bar do Paclube", "restaurante", {}, cfg).selo
    assert not conferir_categoria("Burger Exemplo", "hamburgueria", {}, cfg).selo


def test_secundario_financeiro_ou_de_lazer_da_selo_e_holding_nao(cfg):
    c = conferir_categoria("Burger Exemplo", "hamburgueria", _cnpj("5611203", ["6619302", "9329899"]), cfg, DESC)
    assert c.motivos == (
        "CNAE secundário de serviço financeiro: 6619302 (Correspondentes de instituições financeiras)",
        "CNAE secundário de lazer: 9329899")
    assert not conferir_categoria("Burger Exemplo", "hamburgueria", _cnpj("5611203", ["6462000"]), cfg).selo


def test_comercio_de_outro_ramo_e_so_dica(cfg):
    c = conferir_categoria("Cantina Exemplo", "restaurante", _cnpj("5611201", ["4781400", "4723700", "4729699"]),
                           cfg, DESC)
    assert not c.selo
    assert c.dicas == ("CNAE secundário de comércio de outro ramo: 4781400 (Comércio varejista de artigos do "
                       "vestuário e acessórios)",)  # bebidas e alimentos são do ramo do restaurante
    oficina = conferir_categoria("Oficina Exemplo", "oficina_mecanica", _cnpj("4520001", ["4530703", "4732600"]), cfg)
    assert not oficina.selo and not oficina.dicas  # peças e lubrificantes são do ramo da oficina


# ---- relatório, painel e opção de ocultar ------------------------------------------------------------------------

def _lead_cnpj(repo, cfg, cnpj, nome, categoria, principal, secundarios, *, score=50.0, idx=1):
    bid = ingest(repo, RawBusiness(fonte="cnpj_receita", id_externo=cnpj, cnpj=cnpj, nome=nome, categoria=categoria,
                                   cidade="Rio Bonito", regiao="RJ", tipo_pessoa="pj",
                                   emails=[f"contato{idx}@negocio-ficticio.example"],
                                   payload_resumido={"cnae_principal": principal,
                                                     "cnaes_secundarios": secundarios}), cfg.dedupe).business_id
    repo.add_inspection(bid, InspectionResult(classe_site="sem_site", confianca="baixa"))
    repo.add_score(bid, ScoreResult(score=score, breakdown={"sem_site": score}, versao="v"), None)
    return bid


def _dois_leads(con, cfg):
    repo = Repo(con)
    com = _lead_cnpj(repo, cfg, "11222333000181", "Cantina Exemplo", "restaurante", "5611203", ["4781400"],
                     score=60.0, idx=1)
    sem = _lead_cnpj(repo, cfg, "11444777000161", "Burger Exemplo", "hamburgueria", "5611203", ["4781400"],
                     score=40.0, idx=2)
    con.commit()
    return com, sem


def test_selo_no_relatorio_sem_mudar_a_nota_nem_tirar_da_tabela(ccfg, ccon):
    com, sem = _dois_leads(ccon, ccfg)
    sel = selecionar(ccon, ccfg, incluir_reportados=True)
    leads = {x["id"]: x for x in sel.leads}
    assert set(leads) == {com, sem}
    assert leads[com]["categoria_a_conferir"] and leads[com]["score"] == 60.0  # a nota não muda
    assert leads[com]["categoria_motivos"][0].startswith("CNAE principal 5611203")
    assert not leads[sem]["categoria_a_conferir"]  # 5611203 é o CNAE da hamburgueria
    assert leads[sem]["categoria_dicas"][0].startswith("CNAE secundário de comércio de outro ramo: 4781400")
    html, md, _ = gerar_relatorio(ccon, ccfg, marcar=False, incluir_reportados=True,
                                  agora=datetime(2026, 12, 9, 9, 0))
    textos = {"html": html.read_text(encoding="utf-8"), "md": md.read_text(encoding="utf-8")}
    for nome, t in textos.items():
        assert "1</b> com categoria a conferir" in t or "1 com categoria a conferir" in t, nome
        assert "Categoria a conferir (Restaurante): CNAE principal 5611203" in t, nome
        assert "ocultos" not in t, nome  # ocultar desligado por padrão
    assert "Cantina Exemplo · score 60 · não verificado · categoria a conferir" in textos["md"]


def test_ocultar_tira_da_tabela_e_conta(ccfg, ccon):
    _com, sem = _dois_leads(ccon, ccfg)
    ccfg.categoria_a_conferir.ocultar = True
    sel = selecionar(ccon, ccfg, incluir_reportados=True)
    assert [x["id"] for x in sel.leads] == [sem] and sel.categoria_a_conferir_ocultos == 1
    assert "categoria a conferir (ocultos pelo config): <strong>1</strong>" in \
        TestClient(criar_app(ccfg), base_url=BASE).get("/").text


def test_painel_mostra_selo_filtro_e_motivo_no_detalhe(ccfg, ccon):
    com, sem = _dois_leads(ccon, ccfg)
    c = TestClient(criar_app(ccfg), base_url=BASE)
    tabela = c.get("/leads").text
    assert tabela.count('class="etiqueta conferir"') == 1 and 'name="conferir"' in tabela
    so_com = c.get("/leads?conferir=sim").text
    assert "Cantina Exemplo" in so_com and "Burger Exemplo" not in so_com
    assert "Burger Exemplo" in c.get("/leads?conferir=nao").text
    assert 'href="/leads?conferir=sim"><strong>1</strong><span>com categoria a conferir' in c.get("/").text
    detalhe = c.get(f"/leads/{com}").text
    assert "<b>Categoria a conferir</b>" in detalhe and "<li>CNAE principal 5611203" in detalhe
    assert "A nota não muda e o lead segue na tabela." in detalhe
    outro = c.get(f"/leads/{sem}").text
    assert "<b>Categoria a conferir</b>" not in outro
    assert "<b>Dica sobre a categoria</b> (sem selo): CNAE secundário de comércio de outro ramo: 4781400" in outro


def test_mei_usa_so_o_nome_publico(ccfg):
    """D-044: num MEI/EI nada do cadastro chega ao lead, nem os CNAEs. Só o nome do Maps pode dar o selo."""
    from radar_leads.candidatos import confirmar, listar

    con = connect(ccfg.db_path)
    apply_migrations(con)
    repo = Repo(con)
    mei = _cnpj_mei(repo, ccfg, payload_resumido={"cnae_principal": "6619302", "nome_origem": "razao_social",
                                                  "cnaes_secundarios": ["6619302", "4781400"]})
    ingest(repo, _maps(), ccfg.dedupe)
    (cand,) = listar(con)
    http = _http()
    try:
        confirmar(ccfg, cand["id"], http=http, con=con, out=lambda s: None)
    finally:
        http.close()
    (lead,) = [x for x in selecionar(con, ccfg, incluir_reportados=True).leads if x["id"] == mei]
    assert not lead["categoria_a_conferir"] and lead["categoria_dicas"] == []
    ccfg.categoria_a_conferir.ocultar = True  # a regra de ocultar também só olha o público
    assert mei in [x["id"] for x in selecionar(con, ccfg, incluir_reportados=True).leads]
    con.close()


# ---- o campo cnaes_secundarios -----------------------------------------------------------------------------------

def test_descoberta_grava_cnaes_secundarios(cfg, con, zips_cnpj):  # noqa: F811
    from test_sources import Q, _ctx

    from radar_leads.sources.cnpj_receita.source import CnpjReceitaSource

    sincronizar(zips_cnpj, cfg.data_dir, ufs=["RJ"], exigir_completo=False, progresso=lambda s: None)
    raws = {r.cnpj: r for r in CnpjReceitaSource(_ctx(cfg, con, None)).discover(Q)}
    assert raws["77888999000145"].payload_resumido["cnaes_secundarios"] == ["4723700", "6619302"]
    assert raws["11222333000181"].payload_resumido["cnaes_secundarios"] == []


def test_completar_secundarios_pelo_recorte_local(cfg, zips_cnpj):  # noqa: F811
    sincronizar(zips_cnpj, cfg.data_dir, ufs=["RJ"], exigir_completo=False, progresso=lambda s: None)
    con = connect(cfg.db_path)
    apply_migrations(con)
    repo = Repo(con)
    antigos = {"77888999000145": "Brasa Exemplo", "11222333000181": "Navalha Exemplo", "99999999000199": "Fora"}
    for i, (cnpj, nome) in enumerate(antigos.items()):  # registros de antes do D-055: sem o campo
        ingest(repo, RawBusiness(fonte="cnpj_receita", id_externo=cnpj, cnpj=cnpj, nome=nome, categoria="barbearia",
                                 cidade="Rio Bonito", regiao="RJ", tipo_pessoa="pj",
                                 endereco=f"Rua Exemplo, {i + 1}",
                                 payload_resumido={"cnae_principal": "9602501", "nome_origem": "fantasia"}),
               DedupeCfg())
    con.commit()

    previa = completar_secundarios(con, cfg.data_dir, dry_run=True)
    assert (previa.sem_campo, previa.achados, previa.com_secundario, previa.nao_achados) == (3, 2, 1, 1)
    assert con.execute("SELECT COUNT(*) FROM source_records WHERE payload_resumido LIKE '%cnaes_secundarios%'"
                       ).fetchone()[0] == 0  # o dry-run não grava

    r = completar_secundarios(con, cfg.data_dir)
    assert (r.achados, r.nao_achados, r.recorte) == (2, 1, "2026-11")
    payloads = {i: json.loads(p) for i, p in con.execute(
        "SELECT id_externo, payload_resumido FROM source_records WHERE fonte = 'cnpj_receita'")}
    assert payloads["77888999000145"] == {"cnae_principal": "9602501", "nome_origem": "fantasia",
                                          "cnaes_secundarios": ["4723700", "6619302"]}
    assert payloads["11222333000181"]["cnaes_secundarios"] == []
    assert "cnaes_secundarios" not in payloads["99999999000199"]  # fora do recorte: fica sem o campo
    assert completar_secundarios(con, cfg.data_dir).sem_campo == 1  # rodar de novo só olha o que falta
    con.close()


def test_comando_cnpj_secundarios(cfg, zips_cnpj, monkeypatch):  # noqa: F811
    from radar_leads import cli

    sincronizar(zips_cnpj, cfg.data_dir, ufs=["RJ"], exigir_completo=False, progresso=lambda s: None)
    monkeypatch.setattr(cli, "_cfg", lambda: cfg)
    r = CliRunner().invoke(cli.app, ["cnpj", "secundarios", "--dry-run"])
    assert r.exit_code == 0, r.output
    assert "registros do CNPJ sem o campo: 0" in r.output
