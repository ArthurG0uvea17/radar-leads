"""Painel local (D-051), etapa A: só 127.0.0.1, Host e CSRF, telas Início e Leads só de leitura, privacidade de
MEI/EI na tela e nenhum envio de mensagem. Nomes, telefones e domínios são fictícios."""

from __future__ import annotations

import ast
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi import Depends
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from test_mei_publico import CNPJ, MAPS_TEL, _cnpj_mei, _http, _maps, _vazou
from typer.testing import CliRunner

import radar_leads
from radar_leads.config import DedupeCfg
from radar_leads.db import apply_migrations, connect
from radar_leads.db.repo import Repo
from radar_leads.ingest import ingest
from radar_leads.models import InspectionResult, RawBusiness, ScoreResult
from radar_leads.painel.app import PASTA, criar_app, exigir_csrf, leitura
from radar_leads.painel.seguranca import (
    CABECALHOS,
    HOST,
    EnderecoNaoLocal,
    TokenCSRF,
    exigir_local,
    host_permitido,
    origem_local,
)
from radar_leads.painel.servidor import montar_servidor

BASE = "http://127.0.0.1:8765"


@pytest.fixture(autouse=True)
def _socket_so_local(socket_enabled):
    """No Windows o laço do asyncio (usado pelo TestClient) abre um par de sockets em 127.0.0.1. Só esse endereço é
    liberado: qualquer conexão para fora continua bloqueada."""
    from pytest_socket import socket_allow_hosts

    socket_allow_hosts([HOST])


@pytest.fixture
def pcfg(cfg):
    for nome in list(cfg.fontes):
        if nome != "site_inspector":
            cfg.fontes[nome]["enabled"] = False
    cfg.relatorio.mei_canal_publico = True
    return cfg


@pytest.fixture
def pcon(pcfg):
    c = connect(pcfg.db_path)
    apply_migrations(c)
    yield c
    c.close()


def _cliente(cfg, csrf: TokenCSRF | None = None, base: str = BASE) -> TestClient:
    return TestClient(criar_app(cfg, csrf=csrf), base_url=base)


def _lead(repo, nome, idx, *, cidade="Rio Bonito", categoria="barbearia", score=50.0, tel="+55 21 90000-0024",
          whats="+5521900000024", email=None, classe="sem_site"):
    r = ingest(repo, RawBusiness(fonte="osm_overpass", id_externo=f"node/{idx}", nome=nome, cidade=cidade,
                                 regiao="RJ", categoria=categoria, telefones=[tel] if tel else [],
                                 emails=[email] if email else []), DedupeCfg())
    repo.add_inspection(r.business_id, InspectionResult(classe_site=classe, confianca="media", whatsapp=whats,
                                                        whatsapp_origem="celular_br" if whats else None))
    repo.add_score(r.business_id, ScoreResult(score=score, breakdown={"sem_site": score}, versao="v"), None)
    return r.business_id


def _nomes_na_tabela(html: str) -> list[str]:
    corpo = html.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    return [re.sub(r"<[^>]+>|MEI/EI", "", c).strip()
            for c in re.findall(r"<tr>\s*<td>(.*?)</td>", corpo, flags=re.S)]


# ---- só 127.0.0.1 --------------------------------------------------------------

def test_servidor_so_escuta_em_127(pcfg):
    servidor = montar_servidor(pcfg, 8765)
    assert servidor.config.host == "127.0.0.1" and servidor.config.port == 8765
    for host in ("0.0.0.0", "::", "192.168.0.10", "localhost", ""):
        with pytest.raises(EnderecoNaoLocal):
            exigir_local(host)
        with pytest.raises(EnderecoNaoLocal):
            montar_servidor(pcfg, 8765, host=host)


def test_testes_do_painel_continuam_sem_rede_externa():
    import socket

    from pytest_socket import SocketConnectBlockedError

    with pytest.raises(SocketConnectBlockedError):
        socket.create_connection(("192.0.2.1", 80), timeout=0.1)  # endereço de documentação (TEST-NET-1)


def test_comando_painel_nao_tem_opcao_de_host():
    from radar_leads.cli import app

    ajuda = CliRunner().invoke(app, ["painel", "--help"], env={"COLUMNS": "200"}).output
    assert "--porta" in ajuda and "--sem-navegador" in ajuda
    assert "--host" not in ajuda and "0.0.0.0" not in ajuda


def test_host_de_fora_e_recusado(pcfg, pcon):
    assert host_permitido("127.0.0.1:8765") and host_permitido("localhost:8765") and host_permitido("127.0.0.1")
    for h in (None, "", "evil.example", "127.0.0.1.evil.example", "192.168.0.10:8765", "evil.example:8765"):
        assert not host_permitido(h)
    fora = _cliente(pcfg, base="http://evil.example").get("/")  # DNS rebinding
    assert fora.status_code == 400 and fora.headers["x-frame-options"] == "DENY"
    assert _cliente(pcfg, base="http://localhost:8765").get("/").status_code == 200
    r = _cliente(pcfg).get("/leads")
    assert r.status_code == 200
    for k, v in CABECALHOS.items():
        assert r.headers[k] == v
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


# ---- CSRF ----------------------------------------------------------------------

def test_csrf_exige_token_e_origem_local(pcfg, pcon):
    csrf = TokenCSRF("token-de-teste")
    app = criar_app(pcfg, csrf=csrf)

    @app.post("/_acao_de_teste", dependencies=[Depends(exigir_csrf)])
    def _acao() -> dict[str, bool]:
        return {"ok": True}

    c = TestClient(app, base_url=BASE)
    assert c.post("/_acao_de_teste").status_code == 403
    assert c.post("/_acao_de_teste", data={"csrf": "errado"}).status_code == 403
    assert c.post("/_acao_de_teste", data={"csrf": "token-de-teste"}).status_code == 200
    assert c.post("/_acao_de_teste", headers={"X-CSRF-Token": "token-de-teste"}).status_code == 200
    # token certo vindo de outra origem: recusado
    for origem in ("https://evil.example", "null", "http://192.168.0.10:8765"):
        r = c.post("/_acao_de_teste", data={"csrf": "token-de-teste"}, headers={"Origin": origem})
        assert r.status_code == 403, origem
    r = c.post("/_acao_de_teste", data={"csrf": "token-de-teste"}, headers={"Origin": "http://127.0.0.1:8765"})
    assert r.status_code == 200
    assert origem_local(None) and origem_local("http://localhost:8765/leads") and not origem_local("null")
    # o token está em toda página, para os formulários
    assert 'content="token-de-teste"' in c.get("/").text


def test_toda_rota_que_altera_dados_exige_csrf(pcfg):
    app = criar_app(pcfg)
    for rota in app.routes:
        if isinstance(rota, APIRoute) and rota.methods - {"GET", "HEAD"}:
            assert exigir_csrf in [d.dependency for d in rota.dependencies], rota.path


def test_paginas_abrem_o_banco_so_para_leitura(pcfg, pcon):
    with leitura(pcfg) as con, pytest.raises(sqlite3.OperationalError):
        con.execute("INSERT INTO suppression (tipo, valor, criado_em) VALUES ('email', 'x@y.example', 'agora')")


# ---- telas ---------------------------------------------------------------------

def test_inicio_mostra_resumo_e_cotas(pcfg, pcon):
    repo = Repo(pcon)
    _lead(repo, "Barbearia Alfa", 1, score=80)
    _lead(repo, "Barbearia Beta", 2, cidade="Silva Jardim", score=60, tel=None, whats=None)
    html = _cliente(pcfg).get("/").text
    assert "Leads por cidade" in html and "Rio Bonito/RJ" in html and "Silva Jardim/RJ" in html
    assert "Oportunidades por tipo" in html and "Site novo" in html
    assert "Apify (Google Maps)" in html and "PageSpeed" in html and "Overpass (OpenStreetMap)" in html
    assert re.search(r"<strong>2</strong><span>leads na tabela", html)
    assert re.search(r"<strong>1</strong><span>com canal para abordar", html)


def test_leads_filtra_e_ordena(pcfg, pcon):
    repo = Repo(pcon)
    a = _lead(repo, "Barbearia Alfa", 1, score=80, tel="+55 21 90000-0010", whats="+5521900000010")
    _lead(repo, "Zeca Barbearia", 2, score=40, tel="+55 21 90000-0011", whats=None)
    _lead(repo, "Salão Gama", 3, categoria="salao_beleza", score=60, tel=None, whats=None,
          email="contato@salaogama.example")
    _lead(repo, "Barbearia Sem Canal", 4, cidade="Silva Jardim", score=70, tel=None, whats=None)
    repo.set_status(a, "contatado")
    c = _cliente(pcfg)

    html = c.get("/leads").text
    assert _nomes_na_tabela(html) == ["Barbearia Alfa", "Barbearia Sem Canal", "Salão Gama", "Zeca Barbearia"]
    assert "4 de 4" in html and "WhatsApp, Telefone" in html and "nenhum" in html and "Contatado" in html

    def nomes(q: str) -> list[str]:
        r = c.get(f"/leads?{q}")
        assert r.status_code == 200
        return _nomes_na_tabela(r.text) if "<tbody>" in r.text else []

    assert nomes("cidade=Silva+Jardim") == ["Barbearia Sem Canal"]
    assert nomes("categoria=salao_beleza") == ["Salão Gama"]
    assert nomes("canal=nao") == ["Barbearia Sem Canal"]
    assert nomes("canal=sim") == ["Barbearia Alfa", "Salão Gama", "Zeca Barbearia"]
    assert nomes("status=contatado") == ["Barbearia Alfa"]
    assert nomes("score_min=50&score_max=75") == ["Barbearia Sem Canal", "Salão Gama"]
    assert nomes("oportunidade=site_novo&ordem=nome&direcao=asc") == [
        "Barbearia Alfa", "Barbearia Sem Canal", "Salão Gama", "Zeca Barbearia"]
    assert nomes("ordem=score&direcao=asc")[0] == "Zeca Barbearia"
    # valores inválidos não derrubam a página: viram o padrão
    assert len(nomes("score_min=abc&ordem=senha&direcao=x&pagina=-3&canal=talvez")) == 4


def test_nome_com_html_sai_escapado(pcfg, pcon):
    _lead(Repo(pcon), "Bar <script>alert(1)</script> Central", 1)
    html = _cliente(pcfg).get("/leads").text
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html


def test_mei_na_tela_so_pela_visao_publica(pcfg, pcon):
    from radar_leads.candidatos import confirmar, listar

    repo = Repo(pcon)
    mei = _cnpj_mei(repo, pcfg)
    c = _cliente(pcfg)
    # só o cadastro do CNPJ (sem canal público): o MEI não aparece em nenhuma tela
    for pagina in ("/", "/leads", "/leads?cidade=Rio+Bonito&canal=sim"):
        html = c.get(pagina).text
        assert _vazou(html) == [], pagina
    assert "FULANA" not in c.get("/leads").text.upper()

    ingest(repo, _maps(), pcfg.dedupe)
    (cand,) = listar(pcon)
    http = _http()
    try:
        confirmar(pcfg, cand["id"], http=http, con=pcon, out=lambda s: None)
    finally:
        http.close()
    # com o canal público do Maps: aparece só pelo nome público, marcado como MEI/EI, sem nada do cadastro
    for pagina in ("/", "/leads", "/leads?ordem=nome", "/leads?canal=sim"):
        html = c.get(pagina).text
        assert _vazou(html) == [], pagina
        assert "cnpj_receita" not in html and "Receita Federal" not in html
    html = c.get("/leads").text
    assert _nomes_na_tabela(html) == ["Studio Bela Flor"] and ">MEI/EI<" in html
    assert "WhatsApp, Telefone, Instagram" in html
    assert re.search(r"<strong>1</strong><span>MEI/EI só com o canal público", c.get("/").text)
    assert mei


# ---- nenhum envio --------------------------------------------------------------

REDE = {"smtplib", "httpx", "requests", "urllib.request", "http.client", "socket", "aiohttp", "radar_leads.http"}


def _imports(arquivo: Path) -> set[str]:
    nomes = set()
    for no in ast.walk(ast.parse(arquivo.read_text(encoding="utf-8"))):
        if isinstance(no, ast.Import):
            nomes |= {a.name for a in no.names}
        elif isinstance(no, ast.ImportFrom) and no.module:
            nomes.add(no.module)
    return nomes


def test_painel_nao_tem_como_enviar_mensagem():
    for arq in PASTA.glob("*.py"):
        assert not (_imports(arq) & REDE), arq.name  # o painel não abre conexão nenhuma por conta própria
    js = (PASTA / "static" / "painel.js").read_text(encoding="utf-8")
    assert "sendBeacon" not in js and not re.search(r"https?://", js)
    # nem o painel nem o resto do sistema têm código de envio (e-mail, WhatsApp Business, SMS). "api.whatsapp.com"
    # aparece no inspetor de sites só como link de conversa que o negócio publica (igual ao wa.me), não como API.
    proibidos = re.compile(r"smtplib|send_message|sendmail|graph\.facebook\.com|twilio|messages\.create|/messages\b",
                           re.I)
    for arq in Path(radar_leads.__file__).parent.rglob("*.py"):
        assert not proibidos.search(arq.read_text(encoding="utf-8")), arq.name


# ---- etapa B: detalhe do lead, status e SAIR --------------------------------------

def _csrf(cfg) -> tuple[TestClient, str]:
    token = "token-de-teste"
    return _cliente(cfg, csrf=TokenCSRF(token)), token


def test_tabela_mostra_principal_tambem_e_nao_verificado_e_o_filtro_olha_as_duas(pcfg, pcon):
    """D-052: principal e "também" na tabela e no Início; o filtro de oportunidade acha as duas; "não verificado"
    marca o lead sem medição do site."""
    repo = Repo(pcon)
    _lead(repo, "Barbearia Alfa", 1, score=80)  # só o OSM conhece: site não verificado; automação em "também"
    beta = ingest(repo, RawBusiness(fonte="osm_overpass", id_externo="node/2", nome="Barbearia Beta",
                                    cidade="Rio Bonito", regiao="RJ", categoria="barbearia",
                                    telefones=["+55 21 90000-0025"], site_url="https://beta.example/"), DedupeCfg())
    repo.add_inspection(beta.business_id, InspectionResult(
        classe_site="site_real", confianca="alta", url_testada="https://beta.example/",
        url_final="https://beta.example/", http_status=200, ssl=True, mobile=True, tempo_ms=800, form_contato=True))
    repo.add_score(beta.business_id, ScoreResult(score=60, breakdown={"categoria_alvo": 60}, versao="v"), None)
    gama = ingest(repo, RawBusiness(fonte="osm_overpass", id_externo="node/3", nome="Salão Gama", cidade="Rio Bonito",
                                    regiao="RJ", categoria="salao_beleza", telefones=["+55 21 90000-0026"]),
                  DedupeCfg())  # nunca inspecionado
    repo.add_score(gama.business_id, ScoreResult(score=40, breakdown={"categoria_alvo": 40}, versao="v"), None)
    c = _cliente(pcfg)

    html = c.get("/leads").text
    assert _nomes_na_tabela(html) == ["Barbearia Alfa", "Barbearia Beta", "Salão Gama"]
    corpo = html.split("<tbody>", 1)[1]
    assert corpo.count(">não verificado</span>") == 2  # Alfa (só OSM) e Gama (não inspecionado)
    assert corpo.count("também: Automação de atendimento") == 2
    assert "Automação de atendimento" in html and '<option value="nenhuma"' in html

    def nomes(q: str) -> list[str]:
        r = c.get(f"/leads?{q}")
        return _nomes_na_tabela(r.text) if "<tbody>" in r.text else []

    assert nomes("oportunidade=automacao_atendimento") == ["Barbearia Alfa", "Barbearia Beta", "Salão Gama"]
    assert nomes("oportunidade=site_novo") == ["Barbearia Alfa"]
    assert nomes("oportunidade=nenhuma") == ["Salão Gama"]

    inicio = c.get("/").text
    assert re.search(r'Automação de atendimento</a></td><td class="num">1</td><td class="num">2</td>', inicio)
    assert re.search(r'Site novo</a></td><td class="num">1</td><td class="num">0</td>', inicio)
    assert "2 leads com o site <b>não verificado</b>" in inicio

    det = c.get(f"/leads/{gama.business_id}").text
    assert ">não verificado</span>" in det and "o site ainda não foi inspecionado" in det
    assert "Também: Automação de atendimento" in det
    det_beta = c.get(f"/leads/{beta.business_id}").text
    assert ">não verificado</span>" not in det_beta and "<strong>Automação de atendimento</strong>" in det_beta


def test_detalhe_mostra_fatos_motivos_rascunho_e_link_que_voce_abre(pcfg, pcon):
    bid = _lead(Repo(pcon), "Barbearia Alfa", 1, score=80)
    c = _cliente(pcfg)
    html = c.get("/leads").text
    assert f'href="/leads/{bid}"' in html  # o nome na tabela leva ao detalhe
    r = c.get(f"/leads/{bid}")
    assert r.status_code == 200
    html = r.text
    assert "Barbearia Alfa" in html and "Site novo" in html and "Fatos medidos" in html
    assert "celular (provável WhatsApp, não confirmado)" in html  # fato medido, dito como foi medido
    assert "Motivos do score" in html and "+80" in html
    rascunho = re.search(r'<textarea id="rascunho"[^>]*>(.*?)</textarea>', html, re.S).group(1)
    assert "SAIR" in rascunho  # opt-out no fim do rascunho (D-047)
    assert 'data-copiar="rascunho"' in html
    link = re.search(r'<a class="botao" href="([^"]+)"([^>]*)>', html)
    assert link.group(1).startswith("https://wa.me/5521900000024?text=")
    assert 'target="_blank"' in link.group(2) and 'rel="noopener noreferrer"' in link.group(2)
    assert "Nada é enviado pelo painel" in html
    # status e SAIR são formulários do próprio painel, com o token
    assert f'action="/leads/{bid}/status"' in html and f'action="/leads/{bid}/sair"' in html
    assert html.count('type="hidden" name="csrf"') == 2
    assert 'value="descartado"' not in html  # descartado só pelo SAIR


def test_detalhe_de_lead_de_fora_mostra_o_aviso_do_pais(pcfg, pcon):
    repo = Repo(pcon)
    r = ingest(repo, RawBusiness(fonte="osm_overpass", id_externo="node/9", nome="Barbearia Lisboa Teste",
                                 cidade="Lisboa", pais="PT", categoria="barbearia", telefones=["+351 910 000 001"]),
               pcfg.dedupe)
    repo.add_inspection(r.business_id, InspectionResult(classe_site="sem_site", confianca="media"))
    repo.add_score(r.business_id, ScoreResult(score=40.0, breakdown={"sem_site": 40.0}, versao="v"), None)
    html = _cliente(pcfg).get(f"/leads/{r.business_id}").text
    _, perfil = pcfg.perfil_privacidade("PT")
    assert perfil.rotulo in html and "não aconselhamento jurídico" in html


def test_detalhe_nao_vira_link_de_script(pcfg, pcon):
    repo = Repo(pcon)
    bid = _lead(repo, "Barbearia Alfa", 1)
    repo.add_inspection(bid, InspectionResult(classe_site="so_rede_social", confianca="media",
                                              redes={"instagram": "javascript:alert(1)"}))
    html = _cliente(pcfg).get(f"/leads/{bid}").text
    assert 'href="javascript:' not in html and "javascript:alert(1)" in html  # aparece como texto, não como link


def test_detalhe_esconde_o_mesmo_que_a_tabela(pcfg, pcon):
    c = _cliente(pcfg)
    assert c.get("/leads/9999").status_code == 404
    assert c.get("/leads/abc").status_code == 422
    mei = _cnpj_mei(Repo(pcon), pcfg)
    r = c.get(f"/leads/{mei}")  # MEI só com o cadastro do CNPJ: não aparece nem pelo endereço direto
    assert r.status_code == 404 and _vazou(r.text) == []


def test_status_pelo_painel_exige_csrf_e_aceita_os_novos(pcfg, pcon):
    bid = _lead(Repo(pcon), "Barbearia Alfa", 1)
    c, token = _csrf(pcfg)
    assert c.post(f"/leads/{bid}/status", data={"status": "respondeu"}).status_code == 403
    r = c.post(f"/leads/{bid}/status", data={"status": "respondeu", "csrf": token}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/leads/{bid}?aviso=status"
    assert pcon.execute("SELECT status FROM leads_status WHERE business_id = ?", (bid,)).fetchone()[0] == "respondeu"
    html = c.get(r.headers["location"]).text
    assert "Status atualizado." in html and "Respondeu" in html
    for s in ("sem_interesse", "ignorado", "novo"):
        assert c.post(f"/leads/{bid}/status", data={"status": s, "csrf": token}).status_code == 200
    for ruim in ("descartado", "xyz", ""):
        assert c.post(f"/leads/{bid}/status", data={"status": ruim, "csrf": token}).status_code in (400, 422)
    assert c.post("/leads/9999/status", data={"status": "revisado", "csrf": token}).status_code == 404
    assert c.get("/leads?status=sem_interesse").status_code == 200


def test_sair_registra_opt_out_e_o_lead_some(pcfg, pcon):
    repo = Repo(pcon)
    bid = _lead(repo, "Barbearia Alfa", 1, tel="+55 21 90000-0010", whats="+5521900000010",
                email="contato@alfa.example")
    outro = _lead(repo, "Barbearia Beta", 2, tel="+55 21 90000-0011", whats=None)
    c, token = _csrf(pcfg)
    assert c.post(f"/leads/{bid}/sair", data={"confirmo": "sim"}).status_code == 403  # sem token
    assert c.post(f"/leads/{bid}/sair", data={"csrf": token}).status_code == 400  # sem confirmar
    r = c.post(f"/leads/{bid}/sair", data={"csrf": token, "confirmo": "sim"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/leads?aviso=sair"
    sup = {(t, v) for t, v in pcon.execute("SELECT tipo, valor FROM suppression")}
    assert sup == {("telefone", "+5521900000010"), ("email", "contato@alfa.example")}
    html = c.get(r.headers["location"]).text
    assert "Opt-out registrado" in html and _nomes_na_tabela(html) == ["Barbearia Beta"]
    assert c.get(f"/leads/{bid}").status_code == 404
    assert c.get(f"/leads/{outro}").status_code == 200


def test_mei_no_detalhe_e_no_sair_so_pela_visao_publica(pcfg, pcon):
    from radar_leads.candidatos import confirmar, listar
    from radar_leads.normalize.phone import normalizar_telefone

    repo = Repo(pcon)
    mei = _cnpj_mei(repo, pcfg)
    ingest(repo, _maps(), pcfg.dedupe)
    (cand,) = listar(pcon)
    http = _http()
    try:
        confirmar(pcfg, cand["id"], http=http, con=pcon, out=lambda s: None)
    finally:
        http.close()
    c, token = _csrf(pcfg)
    html = c.get(f"/leads/{mei}").text
    assert "Studio Bela Flor" in html and ">MEI/EI<" in html
    assert _vazou(html) == [] and "cnpj_receita" not in html  # rascunho, link do WhatsApp e fatos: só o público
    r = c.post(f"/leads/{mei}/sair", data={"csrf": token, "confirmo": "sim"})
    assert r.status_code == 200 and _vazou(r.text) == []  # a confirmação não mostra o que foi registrado
    sup = {(t, v) for t, v in pcon.execute("SELECT tipo, valor FROM suppression")}
    # o canal público e o CNPJ (que fica só no banco, para o negócio não voltar por outra fonte)
    assert sup == {("telefone", normalizar_telefone(MAPS_TEL, "BR").e164), ("cnpj", CNPJ)}
    assert mei


def test_site_com_403_mostra_a_etiqueta_com_o_porque_na_tabela_e_no_detalhe(pcfg, pcon):
    """D-052: site que respondeu 403 (ou página quase vazia) ao robô é "não verificado", com o porquê."""
    repo = Repo(pcon)
    r = ingest(repo, RawBusiness(fonte="osm_overpass", id_externo="node/9", nome="Barbearia Delta",
                                 cidade="Rio Bonito", regiao="RJ", categoria="barbearia",
                                 telefones=["+55 21 90000-0027"], site_url="https://delta.example/"), DedupeCfg())
    repo.add_inspection(r.business_id, InspectionResult(
        classe_site="site_quebrado", confianca="baixa", url_testada="https://delta.example/",
        url_final="https://delta.example/", http_status=403))
    repo.add_score(r.business_id, ScoreResult(score=18, breakdown={"site_quebrado_nao_verificado": 18}, versao="v"),
                   None)
    c = _cliente(pcfg)
    etiqueta = "não verificado: pode estar bloqueando robôs ou depender de JavaScript"
    assert f">{etiqueta}</span>" in c.get("/leads").text
    det = c.get(f"/leads/{r.business_id}").text
    assert f">{etiqueta}</span>" in det and "respondeu 403 ou uma página quase vazia ao robô" in det
    assert "Site não verificado (pode estar bloqueando robôs ou depender de JavaScript)" in det
    assert "não abre" not in det.split("Rascunho", 1)[-1]


# ---- ajustes do teste do painel (D-053) ------------------------------------------------------------------------

def _com_site_morto(repo, nome, idx, *, email, site, tel=None):
    """Negócio cujo site falhou no DNS (domínio inexistente). Domínios .example, fictícios."""
    r = ingest(repo, RawBusiness(fonte="osm_overpass", id_externo=f"node/{idx}", nome=nome, cidade="Rio Bonito",
                                 regiao="RJ", categoria="barbearia", telefones=[tel] if tel else [],
                                 emails=[email], site_url=site), DedupeCfg())
    repo.add_inspection(r.business_id, InspectionResult(classe_site="site_quebrado", confianca="alta",
                                                        url_testada=site, erro="dns"))
    repo.add_score(r.business_id, ScoreResult(score=40, breakdown={"site_quebrado": 30}, versao="v"), None)
    return r.business_id


def test_email_de_dominio_inexistente_nao_e_canal_nem_conta_como_canal(pcfg, pcon):
    from radar_leads.report.builder import email_dominio_inexistente, selecionar

    repo = Repo(pcon)
    morto = _com_site_morto(repo, "Barbearia Epsilon", 31, email="contato@epsilon-morto.example",
                            site="https://www.epsilon-morto.example/")
    outro = _com_site_morto(repo, "Barbearia Zeta", 32, email="zeta@caixa-postal.example",
                            site="https://zeta-morto.example/")
    c = _cliente(pcfg)
    tabela = c.get("/leads").text
    linha = tabela.split(f'href="/leads/{morto}"', 1)[1].split("</tr>", 1)[0]
    assert ">nenhum<" in linha and "E-mail" not in linha
    assert "Barbearia Epsilon" not in _nomes_na_tabela(c.get("/leads?canal=sim").text)
    assert "Barbearia Zeta" in _nomes_na_tabela(c.get("/leads?canal=sim").text)  # e-mail de outro domínio vale
    assert re.search(r"<strong>1</strong><span>com canal para abordar", c.get("/").text)

    det = c.get(f"/leads/{morto}").text
    assert "<s>contato@epsilon-morto.example</s>" in det and ">domínio inexistente</span>" in det
    assert "nenhum canal público encontrado" in det
    assert "domínio inexistente" not in c.get(f"/leads/{outro}").text

    # o relatório que exige contato não conta o e-mail morto
    sel = selecionar(pcon, pcfg, incluir_reportados=True, exigir_contato=True)
    assert [lead["id"] for lead in sel.leads] == [outro] and sel.sem_contato == 1

    def insp(url: str, erro: str | None = "dns") -> dict[str, str | None]:
        return {"url_testada": url, "erro": erro}

    assert email_dominio_inexistente("a@loja.morto.example", insp("https://morto.example/"))  # subdomínio
    assert not email_dominio_inexistente("a@vivo.example", insp("https://loja.vivo.example/"))  # domínio de cima
    assert not email_dominio_inexistente("a@morto.example", insp("https://morto.example/", "ssl"))
    assert not email_dominio_inexistente(None, insp("https://morto.example/"))


def test_busca_por_nome_sem_maiusculas_nem_acentos_e_com_os_filtros(pcfg, pcon):
    repo = Repo(pcon)
    _lead(repo, "Café Ângelo", 41, categoria="restaurante", score=70, tel="+55 21 90000-0041", whats=None)
    _lead(repo, "Barbearia Ângela", 42, score=60, tel="+55 21 90000-0042", whats=None)
    _lead(repo, "Oficina Zeta", 43, categoria="oficina_mecanica", score=50, tel="+55 21 90000-0043", whats=None)
    c = _cliente(pcfg)
    assert _nomes_na_tabela(c.get("/leads?busca=angel").text) == ["Café Ângelo", "Barbearia Ângela"]
    assert _nomes_na_tabela(c.get("/leads?busca=ANGELO").text) == ["Café Ângelo"]
    assert _nomes_na_tabela(c.get("/leads?busca=cafe%20%20angelo").text) == ["Café Ângelo"]
    assert _nomes_na_tabela(c.get("/leads?busca=angel&categoria=barbearia").text) == ["Barbearia Ângela"]
    html = c.get("/leads?busca=angel&ordem=nome&direcao=asc").text
    assert _nomes_na_tabela(html) == ["Barbearia Ângela", "Café Ângelo"]
    assert 'name="busca" value="angel"' in html and "busca=angel" in html  # a busca segue na ordenação
    assert "Nenhum lead com esses filtros" in c.get("/leads?busca=inexistente").text
    escapado = c.get('/leads?busca="><script>').text
    assert '"><script>' not in escapado and "&#34;&gt;&lt;script&gt;" in escapado


def test_titulo_do_rascunho_mostra_a_variante_real(pcfg, pcon):
    repo = Repo(pcon)
    pt = ingest(repo, RawBusiness(fonte="osm_overpass", id_externo="node/51", nome="Barbearia Lisboa Teste",
                                  cidade="Lisboa", pais="PT", categoria="barbearia", telefones=["+351 910 000 001"]),
                pcfg.dedupe).business_id
    fr = ingest(repo, RawBusiness(fonte="osm_overpass", id_externo="node/52", nome="Barbier Exemple",
                                  cidade="Lyon", pais="FR", categoria="barbearia", telefones=["+33 6 00 00 00 01"]),
                pcfg.dedupe).business_id
    br = _lead(repo, "Barbearia Alfa", 53)
    for bid in (pt, fr):
        repo.add_inspection(bid, InspectionResult(classe_site="sem_site", confianca="media"))
        repo.add_score(bid, ScoreResult(score=40.0, breakdown={"sem_site": 40.0}, versao="v"), None)
    pcfg.remetente.cidade = "Cidade Exemplo"
    c = _cliente(pcfg)
    det = c.get(f"/leads/{pt}").text
    assert "Rascunho <small>português de Portugal</small>" in det
    assert "Olá, tudo bem?" in det and "Cidade Exemplo" not in det and "Aqui é o" not in det
    det = c.get(f"/leads/{fr}").text
    assert "Rascunho <small>inglês; francês ainda sem tradução</small>" in det and "Cidade Exemplo" not in det
    det = c.get(f"/leads/{br}").text
    assert "Rascunho <small>português do Brasil</small>" in det and "de Cidade Exemplo." in det
