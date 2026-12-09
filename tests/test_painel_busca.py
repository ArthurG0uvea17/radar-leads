"""Painel local (D-051), etapa C: Nova busca com plano (dry-run), execução em segundo plano, progresso e a trava de
uma busca por vez. Sem rede: o plano e a busca são falsos, e o Apify nunca roda. Cidades e nomes são fictícios."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from radar_leads.db import apply_migrations, connect
from radar_leads.diario import rodar_diario
from radar_leads.painel import execucao
from radar_leads.painel.app import criar_app
from radar_leads.painel.execucao import Execucoes, Pedido, cfg_da_busca, ler_pedido
from radar_leads.painel.seguranca import HOST, TokenCSRF
from radar_leads.pipeline import RunOptions, RunResult, montar_queries
from radar_leads.trava import BuscaEmAndamento, Trava

BASE = "http://127.0.0.1:8765"
TOKEN = "token-de-teste"


@pytest.fixture(autouse=True)
def _socket_so_local(socket_enabled):
    from pytest_socket import socket_allow_hosts

    socket_allow_hosts([HOST])


@pytest.fixture
def bcfg(cfg, monkeypatch):
    """OSM e CNPJ ligados; Apify ligado com uma chave falsa (só para aparecer na tela: a busca de verdade não roda)."""
    for nome in list(cfg.fontes):
        cfg.fontes[nome]["enabled"] = nome in {"site_inspector", "osm_overpass", "cnpj_receita", "apify"}
    cfg.fontes.setdefault("pagespeed", {})["enabled"] = True
    cfg.busca.categorias = ["barbearia", "restaurante"]
    monkeypatch.setenv("APIFY_TOKEN", "chave-falsa-de-teste")
    return cfg


@pytest.fixture
def bcon(bcfg):
    c = connect(bcfg.db_path)
    apply_migrations(c)
    yield c
    c.close()


class PlanoFalso:
    """No lugar de `pipeline.plano`: guarda o config e as opções e devolve a estimativa do Apify dada."""

    def __init__(self, estimativa: float | None = 0.12, **apify: Any) -> None:
        self.chamadas: list[tuple[Any, RunOptions]] = []
        self.estimativa = estimativa
        self.apify = apify

    def __call__(self, cfg, opts, out) -> dict[str, Any]:
        self.chamadas.append((cfg, opts))
        out(f"DRY-RUN: plano falso para {opts.cidade}")
        fontes: dict[str, Any] = {f: [{}] for f in (opts.fonte or "").split(",") if f}
        if "apify" in fontes:
            teto = cfg.fonte("apify")["max_usd_por_execucao"]
            pl = {"buscas": ["barbearia @ Cidade Exemplo"], "lugares_por_busca": 10, "lugares_max": 20,
                  "teto_execucao_usd": teto, "aprovacao_acima_usd": 0.50, "calculo": "conta falsa",
                  "precisa_aprovacao": False}
            if self.estimativa is not None:
                pl["estimativa_usd"] = self.estimativa
            pl.update(self.apify)
            fontes["apify"] = [pl]
        return {"queries": [], "fontes": fontes}


class BuscaFalsa:
    """No lugar de `pipeline.executar`: escreve o progresso e devolve um resultado; pode esperar um sinal."""

    def __init__(self, *, esperar: threading.Event | None = None, falhar: bool = False) -> None:
        self.chamadas: list[tuple[Any, RunOptions]] = []
        self.esperar = esperar
        self.falhar = falhar
        self.comecou = threading.Event()

    def __call__(self, cfg, opts, *, out) -> RunResult:
        self.chamadas.append((cfg, opts))
        out(f"osm_overpass: buscando em {opts.cidade}...")
        self.comecou.set()
        if self.esperar is not None:
            assert self.esperar.wait(10), "o teste esqueceu de soltar a busca"
        if self.falhar:
            raise RuntimeError("fonte fora do ar")
        out("osm_overpass em Cidade Exemplo: 7 lidos, 3 novos, 2 juntados")
        return RunResult(run_id=41, novos=3, atualizados=2, inspecionados=4, pontuados=5,
                         por_fonte={"osm_overpass": {"lidos": 7, "novos": 3, "mesclados": 2, "candidatos": 1}},
                         erros=[{"etapa": "inspecao", "alvo": "https://site-ficticio.example", "tipo": "timeout",
                                 "msg": "demorou"}])


def _cliente(cfg, plano_fn=None, executar_fn=None) -> tuple[TestClient, Execucoes]:
    ex = Execucoes(plano_fn=plano_fn or PlanoFalso(), executar_fn=executar_fn or BuscaFalsa())
    return TestClient(criar_app(cfg, csrf=TokenCSRF(TOKEN), execucoes=ex), base_url=BASE), ex


def _pedido(**extra: Any) -> dict[str, Any]:
    dados: dict[str, Any] = {"csrf": TOKEN, "pais": "BR", "cidade": "Cidade Exemplo", "regiao": "RJ",
                             "categorias": ["barbearia"], "fontes": ["osm_overpass"]}
    dados.update(extra)
    return dados


def _token_do_plano(html: str) -> str:
    import re

    m = re.search(r'name="plano" value="([^"]+)"', html)
    assert m, "a página do plano não tem o botão de executar"
    return m.group(1)


def _gastar_apify(con, usd: float) -> None:
    con.execute("INSERT INTO quota_events (fonte, unidade, quantidade, ts) VALUES ('apify', 'usd', ?, ?)",
                (usd, datetime.now(UTC).isoformat(timespec="seconds")))


# ---- trava -----------------------------------------------------------------------

def test_trava_uma_busca_por_vez_com_mensagem_clara(tmp_path):
    a, b = Trava(tmp_path), Trava(tmp_path)
    assert a.ocupante() is None
    a.adquirir("painel")
    with pytest.raises(BuscaEmAndamento, match=r"já há uma busca rodando \(painel, iniciada em .* acompanhe no painel"):
        b.adquirir("comando diario")
    with pytest.raises(BuscaEmAndamento):
        a.adquirir("painel")  # a mesma trava também não entra duas vezes
    assert b.ocupante()["origem"] == "painel" and a.info()["origem"] == "painel"
    a.liberar()
    assert b.ocupante() is None and not (tmp_path / "busca.lock").exists()
    b.adquirir("comando diario")  # solta, a próxima entra
    assert a.ocupante()["origem"] == "comando diario"
    b.liberar()


def test_diario_nao_roda_com_outra_busca_em_andamento(bcfg, bcon):
    from radar_leads.config import CidadeCfg

    bcfg.agendamento.cidades = [CidadeCfg(nome="Cidade Exemplo", uf="RJ")]
    chamadas: list[Any] = []
    linhas: list[str] = []
    outra = Trava(bcfg.data_dir)
    outra.adquirir("painel")
    try:
        res = rodar_diario(bcfg, out=linhas.append, executar_fn=lambda *a, **k: chamadas.append(a), con=bcon)
    finally:
        outra.liberar()
    assert not chamadas
    assert any("rotina diária não rodou: já há uma busca rodando (painel" in linha for linha in linhas)
    assert res.falhas


def test_comando_run_nao_roda_com_outra_busca_em_andamento(bcfg, monkeypatch):
    from radar_leads import cli, pipeline

    monkeypatch.setattr(cli, "_cfg", lambda *a, **k: bcfg)
    monkeypatch.setattr(pipeline, "executar", lambda *a, **k: pytest.fail("rodou com a trava ocupada"))
    outra = Trava(bcfg.data_dir)
    outra.adquirir("painel")
    try:
        r = CliRunner().invoke(cli.app, ["run", "--cidade", "Cidade Exemplo"])
    finally:
        outra.liberar()
    assert r.exit_code == 1 and "já há uma busca rodando (painel" in r.output


# ---- formulário e validação ---------------------------------------------------------

def test_formulario_tem_apify_desmarcado_cnpj_so_no_brasil_e_cidades_usadas(bcfg, bcon):
    from radar_leads.db.repo import Repo
    from radar_leads.ingest import ingest
    from radar_leads.models import RawBusiness

    ingest(Repo(bcon), RawBusiness(fonte="osm_overpass", id_externo="node/1", nome="Barbearia Exemplo",
                                   cidade="Vila Ficticia", regiao="MG", categoria="barbearia"), bcfg.dedupe)
    c, _ = _cliente(bcfg)
    html = c.get("/busca").text
    assert 'value="apify"' in html and not _marcada(html, "apify")
    assert _marcada(html, "osm_overpass") and _marcada(html, "cnpj_receita")
    assert 'value="cnpj_receita" data-so-brasil' in html
    assert 'name="pagespeed" value="sim">' in html  # PageSpeed começa desmarcado
    assert 'option value="Vila Ficticia" data-regiao="MG" data-pais="BR"' in html
    assert 'aria-current="page">Nova busca' in html
    assert 'href="/busca"' in c.get("/").text  # botão na tela inicial


def _marcada(html: str, fonte: str) -> bool:
    import re

    m = re.search(rf'<input type="checkbox" name="fontes" value="{fonte}"[^>]*>', html)
    assert m, fonte
    return " checked" in m.group(0)


def test_apify_sem_chave_ou_desligado_nao_e_oferecido(bcfg, monkeypatch):
    monkeypatch.delenv("APIFY_TOKEN")
    tela = {f["nome"]: f for f in execucao.fontes_para_tela(bcfg)}
    assert not tela["apify"]["disponivel"] and tela["apify"]["motivo"] == "sem APIFY_TOKEN no .env"
    bcfg.fontes["cnpj_receita"]["enabled"] = False
    tela = {f["nome"]: f for f in execucao.fontes_para_tela(bcfg)}
    assert tela["cnpj_receita"]["motivo"] == "desligada no config"
    with pytest.raises(execucao.BuscaInvalida, match="sem APIFY_TOKEN"):
        ler_pedido({"cidade": ["Cidade Exemplo"], "categorias": ["barbearia"], "fontes": ["apify"]}, bcfg)


def test_validacao_do_pedido(bcfg):
    ok = ler_pedido({"pais": ["pt"], "cidade": ["  Vila   Ficticia "], "categorias": ["restaurante", "barbearia"],
                     "fontes": ["osm_overpass"], "pagespeed": ["sim"]}, bcfg)
    assert ok.pais == "PT" and ok.cidade == "Vila Ficticia" and ok.categorias == ("barbearia", "restaurante")
    assert ok.fontes == ("osm_overpass",) and ok.pagespeed and not ok.com_apify
    erros = [
        ({"cidade": [""], "categorias": ["barbearia"], "fontes": ["osm_overpass"]}, "informe a cidade"),
        ({"cidade": ["X"], "categorias": [], "fontes": ["osm_overpass"]}, "ao menos uma categoria"),
        ({"cidade": ["X"], "categorias": ["inventada"], "fontes": ["osm_overpass"]}, "categoria desconhecida"),
        ({"cidade": ["X"], "categorias": ["barbearia"], "fontes": []}, "ao menos uma fonte"),
        ({"cidade": ["X"], "categorias": ["barbearia"], "fontes": ["google_places"]}, "que o painel não usa"),
        ({"pais": ["PT"], "cidade": ["X"], "categorias": ["barbearia"], "fontes": ["cnpj_receita"]},
         "só existe no Brasil"),
        ({"pais": ["Portugal"], "cidade": ["X"], "categorias": ["barbearia"], "fontes": ["osm_overpass"]}, "país"),
    ]
    for campos, msg in erros:
        with pytest.raises(execucao.BuscaInvalida, match=msg):
            ler_pedido(campos, bcfg)


def test_plano_e_execucao_exigem_csrf(bcfg, bcon):
    c, ex = _cliente(bcfg)
    sem_token = {k: v for k, v in _pedido().items() if k != "csrf"}
    assert c.post("/busca/plano", data=sem_token).status_code == 403
    assert c.post("/busca/plano", data=_pedido(), headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/busca/executar", data={"plano": "x"}).status_code == 403
    assert ex.atual is None and not ex._plano.chamadas


def test_cnpj_fora_do_brasil_e_recusado_na_tela(bcfg, bcon):
    c, ex = _cliente(bcfg)
    r = c.post("/busca/plano", data=_pedido(pais="ES", fontes=["cnpj_receita", "osm_overpass"]))
    assert r.status_code == 400 and "só existe no Brasil" in r.text
    assert 'value="Cidade Exemplo"' in r.text  # o que foi digitado volta no formulário
    assert not ex._plano.chamadas


# ---- plano (dry-run) -------------------------------------------------------------------

def test_plano_sem_apify_mostra_o_dry_run_e_o_botao_de_executar(bcfg, bcon):
    c, ex = _cliente(bcfg)
    r = c.post("/busca/plano", data=_pedido(categorias=["barbearia", "restaurante"]))
    assert r.status_code == 200
    assert "DRY-RUN: plano falso para Cidade Exemplo" in r.text and "Custo do Apify" not in r.text
    assert "confirmo_apify" not in r.text and _token_do_plano(r.text)
    cfg_plano, opts = ex._plano.chamadas[0]
    assert opts.dry_run and opts.cidade == "Cidade Exemplo" and opts.uf == "RJ" and opts.pais == "BR"
    assert opts.categorias == ["barbearia", "restaurante"] and opts.fonte == "osm_overpass"
    assert opts.origem == "painel" and opts.gerar_relatorio is False
    assert cfg_plano.fonte_ligada("pagespeed") is False and bcfg.fonte_ligada("pagespeed")  # desmarcado: fora


def test_plano_com_apify_mostra_custo_e_pede_confirmacao(bcfg, bcon):
    _gastar_apify(bcon, 1.00)
    c, ex = _cliente(bcfg, plano_fn=PlanoFalso(0.12))
    r = c.post("/busca/plano", data=_pedido(fontes=["osm_overpass", "apify"]))
    assert r.status_code == 200
    assert "US$ 0.1200" in r.text and "Teto desta busca" in r.text and "US$ 1.00 de US$ 3.60" in r.text
    assert 'name="confirmo_apify" value="sim" required' in r.text
    cfg_plano, _ = ex._plano.chamadas[0]
    assert cfg_plano.fonte("apify")["max_usd_por_execucao"] == 0.50
    assert bcfg.fonte("apify")["max_usd_por_execucao"] == 0.50  # o config original não muda


def test_teto_do_apify_por_busca_e_no_mes(bcfg):
    pedido = Pedido(pais="BR", cidade="Cidade Exemplo", regiao="", categorias=("barbearia",),
                    fontes=("apify",))
    bcfg.fontes["apify"]["max_usd_por_execucao"] = 2.00  # o config permitindo mais não passa do teto do painel
    assert cfg_da_busca(bcfg, pedido, 0.0)[1] == 0.50
    assert cfg_da_busca(bcfg, pedido, 3.40)[1] == pytest.approx(0.20)
    assert cfg_da_busca(bcfg, pedido, 3.60)[1] == 0.0
    assert cfg_da_busca(bcfg, pedido, 9.00)[1] == 0.0
    bcfg.fontes["apify"]["max_usd_por_execucao"] = 0.10
    assert cfg_da_busca(bcfg, pedido, 0.0)[1] == 0.10
    copia, teto = cfg_da_busca(bcfg, pedido, 3.40)
    assert copia.fonte("apify")["max_usd_por_execucao"] == teto == 0.10


@pytest.mark.parametrize(("gasto", "plano", "motivo"), [
    (3.40, PlanoFalso(0.25), "acima do teto desta busca (US$ 0.20)"),
    (3.60, PlanoFalso(0.01), "teto do Apify no mês (US$ 3.60) já foi usado"),
    (0.00, PlanoFalso(None, estimativa_erro="ConnectError: sem rede"), "sem estimativa de custo do Apify"),
    (0.00, PlanoFalso(0.30, precisa_aprovacao=True, aprovacao_acima_usd=0.25), "o painel não aprova acima disso"),
])
def test_plano_do_apify_bloqueado_nao_tem_botao_de_executar(bcfg, bcon, gasto, plano, motivo):
    if gasto:
        _gastar_apify(bcon, gasto)
    busca = BuscaFalsa()
    c, _ = _cliente(bcfg, plano_fn=plano, executar_fn=busca)
    r = c.post("/busca/plano", data=_pedido(fontes=["apify"]))
    assert r.status_code == 200 and "Esta busca não pode rodar" in r.text and motivo in r.text
    assert 'name="plano"' not in r.text
    assert not busca.chamadas


def test_apify_fora_do_plano_bloqueia(bcfg, bcon):
    c, _ = _cliente(bcfg, plano_fn=lambda cfg, opts, out: {"fontes": {}})
    r = c.post("/busca/plano", data=_pedido(fontes=["apify"]))
    assert "o Apify ficou fora do plano" in r.text and 'name="plano"' not in r.text


def test_plano_que_falha_mostra_o_erro(bcfg, bcon):
    def quebra(cfg, opts, out):
        raise RuntimeError("tabela de preços indisponível")

    c, _ = _cliente(bcfg, plano_fn=quebra)
    r = c.post("/busca/plano", data=_pedido())
    assert "o plano falhou: RuntimeError: tabela de preços indisponível" in r.text and 'name="plano"' not in r.text


# ---- execução em segundo plano -----------------------------------------------------------

def test_execucao_exige_o_plano_e_roda_em_segundo_plano_com_resultado(bcfg, bcon):
    busca = BuscaFalsa()
    c, ex = _cliente(bcfg, executar_fn=busca)
    assert c.post("/busca/executar", data={"csrf": TOKEN, "plano": "inventado"}).status_code == 409
    assert not busca.chamadas
    token = _token_do_plano(c.post("/busca/plano", data=_pedido()).text)
    r = c.post("/busca/executar", data={"csrf": TOKEN, "plano": token}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/busca/andamento"
    ex.esperar(10)
    _, opts = busca.chamadas[0]
    assert not opts.dry_run and opts.fonte == "osm_overpass" and opts.origem == "painel"
    pagina = c.get("/busca/andamento").text
    assert "Concluída" in pagina and "<strong>3</strong><span>novos" in pagina
    assert "<strong>2</strong><span>juntados" in pagina and "<strong>1</strong><span>erros" in pagina
    assert "1 candidatos a casamento para revisar (nenhum é aplicado sozinho)" in pagina
    assert "osm_overpass em Cidade Exemplo: 7 lidos, 3 novos, 2 juntados" in pagina
    assert "/leads?cidade=Cidade%20Exemplo" in pagina
    dados = c.get("/busca/andamento.json").json()
    assert dados["estado"] == "concluida" and dados["resultado"]["novos"] == 3 and dados["erro"] is None
    assert c.get("/busca/andamento.json?desde=2").json()["linhas"] == dados["linhas"][2:]
    # o plano é de uso único
    r2 = c.post("/busca/executar", data={"csrf": TOKEN, "plano": token})
    assert r2.status_code == 409 and "expirou ou já foi usado" in r2.text and len(busca.chamadas) == 1
    assert Trava(bcfg.data_dir).ocupante() is None  # terminou: trava solta


def test_apify_so_roda_com_a_confirmacao_e_com_o_teto(bcfg, bcon):
    busca = BuscaFalsa()
    c, ex = _cliente(bcfg, plano_fn=PlanoFalso(0.12), executar_fn=busca)
    token = _token_do_plano(c.post("/busca/plano", data=_pedido(fontes=["osm_overpass", "apify"])).text)
    r = c.post("/busca/executar", data={"csrf": TOKEN, "plano": token})
    assert r.status_code == 409 and "marque a confirmação do custo do Apify" in r.text
    assert 'name="plano" value="' + token in r.text  # o plano continua valendo para confirmar
    assert not busca.chamadas
    r = c.post("/busca/executar", data={"csrf": TOKEN, "plano": token, "confirmo_apify": "sim"},
               follow_redirects=False)
    assert r.status_code == 303
    ex.esperar(10)
    cfg_run, opts = busca.chamadas[0]
    assert opts.fonte == "osm_overpass,apify" and cfg_run.fonte("apify")["max_usd_por_execucao"] == 0.50


def test_saldo_do_apify_que_mudou_depois_do_plano_bloqueia(bcfg, bcon):
    busca = BuscaFalsa()
    c, _ = _cliente(bcfg, plano_fn=PlanoFalso(0.30), executar_fn=busca)
    token = _token_do_plano(c.post("/busca/plano", data=_pedido(fontes=["apify"])).text)
    _gastar_apify(bcon, 3.40)  # outra busca gastou no meio do caminho: sobram US$ 0,20
    r = c.post("/busca/executar", data={"csrf": TOKEN, "plano": token, "confirmo_apify": "sim"})
    assert r.status_code == 409 and "o saldo do Apify mudou desde o plano" in r.text
    assert not busca.chamadas and Trava(bcfg.data_dir).ocupante() is None


def test_segunda_busca_espera_a_primeira_e_a_trava_vale_para_os_comandos(bcfg, bcon):
    solta = threading.Event()
    busca = BuscaFalsa(esperar=solta)
    c, ex = _cliente(bcfg, executar_fn=busca)
    try:
        token = _token_do_plano(c.post("/busca/plano", data=_pedido()).text)
        assert c.post("/busca/executar", data={"csrf": TOKEN, "plano": token},
                      follow_redirects=False).status_code == 303
        assert busca.comecou.wait(10)
        andamento = c.get("/busca/andamento").text
        assert 'data-estado="rodando"' in andamento and "osm_overpass: buscando em Cidade Exemplo" in andamento
        assert c.get("/busca/andamento.json").json()["estado"] == "rodando"
        assert "Há uma busca rodando no painel" in c.get("/busca").text
        # a segunda busca pelo painel e o comando diario ficam de fora, com mensagem clara
        token2 = _token_do_plano(c.post("/busca/plano", data=_pedido(cidade="Vila Ficticia")).text)
        r = c.post("/busca/executar", data={"csrf": TOKEN, "plano": token2})
        assert r.status_code == 409 and "já há uma busca rodando no painel" in r.text
        assert Trava(bcfg.data_dir).ocupante()["origem"] == "painel"
        with pytest.raises(BuscaEmAndamento, match=r"\(painel, iniciada em"):
            Trava(bcfg.data_dir).adquirir("comando diario")
    finally:
        solta.set()
        ex.esperar(10)
    assert len(busca.chamadas) == 1 and Trava(bcfg.data_dir).ocupante() is None


def test_busca_de_um_comando_bloqueia_o_painel(bcfg, bcon):
    busca = BuscaFalsa()
    c, _ = _cliente(bcfg, executar_fn=busca)
    token = _token_do_plano(c.post("/busca/plano", data=_pedido()).text)
    outra = Trava(bcfg.data_dir)
    outra.adquirir("comando diario")
    try:
        assert "Já há uma busca rodando (comando diario" in c.get("/busca").text
        r = c.post("/busca/executar", data={"csrf": TOKEN, "plano": token})
        assert r.status_code == 409 and "já há uma busca rodando (comando diario" in r.text
    finally:
        outra.liberar()
    assert not busca.chamadas
    assert c.post("/busca/executar", data={"csrf": TOKEN, "plano": token},
                  follow_redirects=False).status_code == 303  # livre de novo: o mesmo plano roda


def test_busca_que_falha_mostra_o_erro_e_solta_a_trava(bcfg, bcon):
    c, ex = _cliente(bcfg, executar_fn=BuscaFalsa(falhar=True))
    token = _token_do_plano(c.post("/busca/plano", data=_pedido()).text)
    c.post("/busca/executar", data={"csrf": TOKEN, "plano": token})
    ex.esperar(10)
    pagina = c.get("/busca/andamento").text
    assert "Falhou" in pagina and "RuntimeError: fonte fora do ar" in pagina
    assert Trava(bcfg.data_dir).ocupante() is None


def test_andamento_sem_busca(bcfg, bcon):
    c, _ = _cliente(bcfg)
    assert "Nenhuma busca rodou neste painel" in c.get("/busca/andamento").text
    assert c.get("/busca/andamento.json").json() == {"estado": "nenhuma"}


def test_varias_categorias_viram_uma_consulta_por_cidade(bcfg):
    q = montar_queries(bcfg, RunOptions(cidade="Cidade Exemplo", uf="RJ", categorias=["restaurante", "barbearia"]))
    assert len(q) == 1 and q[0][0].categorias == ["restaurante", "barbearia"]


def test_paises_em_portugues_na_nova_busca(bcfg, bcon):
    """O nome em português (`paises.*.rotulo`) é só da tela: o local da busca do Apify segue com o `nome`."""
    opcoes = dict(execucao.paises_para_tela(bcfg))
    assert opcoes["BR"] == "Brasil (BR)" and opcoes["ES"] == "Espanha (ES)" and opcoes["GB"] == "Reino Unido (GB)"
    assert opcoes["DE"] == "Alemanha (DE)" and opcoes["US"] == "Estados Unidos (US)" and opcoes["CA"] == "Canadá (CA)"
    assert list(opcoes)[:3] == ["BR", "DE", "AT"]  # o país padrão primeiro, os outros pelo nome em português
    assert bcfg.pais("ES").nome == "Spain"
    html = _cliente(bcfg)[0].get("/busca").text
    assert '<option value="ES">Espanha (ES)</option>' in html and "Spain" not in html
