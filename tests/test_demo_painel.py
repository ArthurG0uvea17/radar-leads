"""Demonstração do painel (D-051, etapa E): `scripts/demo_painel.py` só com dados fictícios e sem rede. A captura de
tela (Edge) não roda aqui; o banco, as telas, a Nova busca e a decisão de candidato da demonstração, sim."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from radar_leads.db import connect
from radar_leads.db.repo import Repo
from radar_leads.painel.app import criar_app
from radar_leads.painel.execucao import Execucoes
from radar_leads.painel.seguranca import HOST, TokenCSRF
from radar_leads.trava import Trava

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "demo_painel.py"
BASE = "http://127.0.0.1:8766"
TOKEN = "token-de-teste"
FONES_FICTICIOS = re.compile(r"^\+55219000000\d{2}$|^\+1\d{3}55501\d{2}$|^\+442079460\d{3}$")
NOMES_FICTICIOS = re.compile(r"Exemplo|Fict[ií]ci[oa]|Example|Ejemplo|Teste")
CNPJS_DE_EXEMPLO = {"11222333000181", "11444777000161"}


@pytest.fixture(autouse=True)
def _socket_so_local(socket_enabled):
    from pytest_socket import socket_allow_hosts

    socket_allow_hosts([HOST])


@pytest.fixture(scope="module")
def demo():
    spec = importlib.util.spec_from_file_location("demo_painel", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["demo_painel"] = mod
    spec.loader.exec_module(mod)
    yield mod
    sys.modules.pop("demo_painel", None)


@pytest.fixture
def demo_cfg(demo, tmp_path):
    return demo.montar_banco(tmp_path)


def _cliente(demo, cfg) -> tuple[TestClient, Execucoes]:
    ex = Execucoes(plano_fn=demo.plano_demo, executar_fn=demo.busca_demo)
    return TestClient(criar_app(cfg, csrf=TokenCSRF(TOKEN), execucoes=ex, decisor=demo.decisor_demo),
                      base_url=BASE), ex


def test_demo_so_tem_dados_ficticios_e_apify_desligado(demo_cfg, tmp_path):
    assert Path(demo_cfg.db_path).parent == tmp_path  # nunca o banco de verdade
    assert not demo_cfg.fontes["apify"]["enabled"] and not demo_cfg.fontes["pagespeed"]["enabled"]
    assert demo_cfg.remetente.email.endswith(".example")
    con = connect(demo_cfg.db_path)
    try:
        nomes = [r[0] for r in con.execute("SELECT nome FROM businesses")]
        contatos = con.execute("SELECT tipo, valor FROM business_contacts").fetchall()
        cnpjs = {r[0] for r in con.execute("SELECT cnpj FROM businesses WHERE cnpj IS NOT NULL")}
        candidatos = Repo(con).candidatos("pendente")
    finally:
        con.close()
    assert len(nomes) == 11 and all(NOMES_FICTICIOS.search(n) for n in nomes)
    assert cnpjs == CNPJS_DE_EXEMPLO
    assert len(candidatos) == 2
    for tipo, valor in contatos:
        if tipo in ("telefone", "whatsapp"):
            assert FONES_FICTICIOS.match(valor), valor
        elif tipo == "email":
            assert valor.endswith(".example"), valor
        elif tipo == "site":
            assert ".example" in valor, valor
        else:
            pytest.fail(f"contato inesperado na demonstração: {tipo}")


def test_demo_abre_todas_as_telas(demo, demo_cfg):
    c, _ = _cliente(demo, demo_cfg)
    for pagina in ("/", "/leads", "/leads/1", "/busca", "/candidatos", "/historico", "/historico/1", "/historico/2",
                   "/cotas"):
        assert c.get(pagina).status_code == 200, pagina
    leads = c.get("/leads").text
    assert "Studio Teste Beleza" in leads and "11 de 11" in leads
    assert leads.count('class="etiqueta conferir"') == 1  # o restaurante com CNAE de lanchonete (D-055)
    assert "burgerdovale.example" not in c.get("/cotas").text  # URL da nota de cota fica oculta


def test_demo_nova_busca_e_candidato_sem_rede(demo, demo_cfg):
    c, ex = _cliente(demo, demo_cfg)
    pedido = {"csrf": TOKEN, "pais": "BR", "cidade": "Cidade Exemplo", "regiao": "RJ",
              "categorias": ["barbearia", "restaurante"], "fontes": ["osm_overpass"]}
    plano = c.post("/busca/plano", data=pedido)
    token = re.search(r'name="plano" value="([^"]+)"', plano.text)
    assert plano.status_code == 200 and token
    r = c.post("/busca/executar", data={"csrf": TOKEN, "plano": token.group(1)}, follow_redirects=False)
    assert r.status_code == 303
    ex.esperar(30)
    assert c.get("/busca/andamento.json").json()["estado"] == "concluida"
    assert Trava(demo_cfg.data_dir).ocupante() is None

    con = connect(demo_cfg.db_path)
    try:
        novos = [r[0] for r in con.execute("SELECT nome FROM businesses WHERE nome LIKE 'Negócio Fictício%'")]
        runs = con.execute("SELECT count(*) FROM runs").fetchone()[0]
        cid = Repo(con).candidatos("pendente")[0]["id"]
    finally:
        con.close()
    assert len(novos) == 2 and runs == 3

    r = c.post(f"/candidatos/{cid}/confirmar", data={"csrf": TOKEN}, follow_redirects=False)
    assert r.status_code == 303
    con = connect(demo_cfg.db_path)
    try:
        assert Repo(con).candidato(cid)["status"] == "confirmado"
    finally:
        con.close()
