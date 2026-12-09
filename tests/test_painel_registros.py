"""Painel local (D-051), etapa D: candidatos a duplicata (confirmar e recusar pela mesma lógica do comando, dentro da
trava de busca), histórico de buscas e cotas. Sem rede: o HTTP é falso. Nomes, CNPJs, telefones e domínios são
fictícios."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from test_mei_publico import _cnpj_mei, _http, _maps, _vazou
from typer.testing import CliRunner

from radar_leads.candidatos import CandidatoInvalido, confirmar, recusar
from radar_leads.db import apply_migrations, connect
from radar_leads.db.repo import Repo
from radar_leads.http import HttpClient
from radar_leads.ingest import ingest
from radar_leads.models import RawBusiness
from radar_leads.painel import registros
from radar_leads.painel.app import criar_app
from radar_leads.painel.seguranca import HOST, TokenCSRF
from radar_leads.quota import QuotaGuard, QuotaLedger
from radar_leads.trava import Trava

BASE = "http://127.0.0.1:8765"
TOKEN = "token-de-teste"
CNPJ_FICTICIO = "11222333000181"


@pytest.fixture(autouse=True)
def _socket_so_local(socket_enabled):
    from pytest_socket import socket_allow_hosts

    socket_allow_hosts([HOST])


@pytest.fixture
def dcfg(cfg):
    for nome in list(cfg.fontes):
        if nome != "site_inspector":
            cfg.fontes[nome]["enabled"] = False
    cfg.relatorio.mei_canal_publico = True
    return cfg


@pytest.fixture
def dcon(dcfg):
    c = connect(dcfg.db_path)
    apply_migrations(c)
    yield c
    c.close()


def _http_falso() -> HttpClient:
    """Site fictício que responde; qualquer outro endereço falha como DNS inexistente."""
    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.host == "site-ficticio.example":
            return httpx.Response(200, text="<html><head><meta name='viewport' content='width=device-width'></head>"
                                            "<body><h1>Restaurante Exemplo</h1><form></form></body></html>")
        raise httpx.ConnectError("getaddrinfo failed")

    return HttpClient("radar-leads/0.1 (teste)", transport=httpx.MockTransport(h), sleep=lambda s: None, tentativas=1)


class Decisor:
    """A decisão de verdade (`candidatos.confirmar`/`recusar`), com o HTTP falso; anota quem chamou."""

    def __init__(self, http_fn=_http_falso) -> None:
        self.chamadas: list[tuple[int, bool]] = []
        self.http_fn = http_fn
        self.trava_durante: list[dict | None] = []

    def __call__(self, cfg, cid, confirmar_par):
        self.chamadas.append((cid, confirmar_par))
        self.trava_durante.append(Trava(cfg.data_dir).ocupante())
        http = self.http_fn()
        try:
            return (confirmar if confirmar_par else recusar)(cfg, cid, http=http, out=lambda s: None)
        finally:
            http.close()


def _cliente(cfg, *, decisor=None, execucoes=None) -> TestClient:
    return TestClient(criar_app(cfg, csrf=TokenCSRF(TOKEN), decisor=decisor, execucoes=execucoes), base_url=BASE)


def _post(cliente: TestClient, url: str, **kw):
    return cliente.post(url, data={"csrf": TOKEN}, headers={"origin": BASE}, follow_redirects=False, **kw)


def _dois_candidatos(repo, cfg) -> tuple[int, int, dict[str, int]]:
    """Dois pares duvidosos: mesmo nome com endereço diferente, e nome contido no outro."""
    def cnpj(n, nome, cat, end):
        c = f"{n}" * 8 + f"000{n}{n}"
        return ingest(repo, RawBusiness(fonte="cnpj_receita", id_externo=c, cnpj=c, nome=nome, cidade="Cidade Exemplo",
                                        regiao="RJ", categoria=cat, endereco=end), cfg.dedupe).business_id

    def maps(pid, nome, cat, end, tel, site=None):
        return RawBusiness(fonte="apify", id_externo=pid, nome=nome, cidade="Cidade Exemplo", regiao="RJ",
                           categoria=cat, endereco=end, telefones=[tel], site_url=site, avaliacao=4.8,
                           num_avaliacoes=50)

    rest = cnpj(1, "Restaurante Exemplo", "restaurante", "Avenida Ficticia, 900, Bairro Um")
    ofic = cnpj(2, "Xy Oficina Ficticia", "oficina_mecanica", "Rua Y, 50, Centro")
    r1 = ingest(repo, maps("p1", "Restaurante Exemplo", "restaurante", "R. Inventada, 15 - Centro, Cidade Exemplo",
                           "(21) 90000-0031", "https://site-ficticio.example/"), cfg.dedupe)
    r2 = ingest(repo, maps("p2", "Oficina Ficticia Exemplo", "oficina_mecanica", "R. Três, 3 - Centro, Cidade Exemplo",
                           "(21) 90000-0032"), cfg.dedupe)
    assert r1.candidato and r2.candidato
    ids = {c["nome_fonte"]: c["id"] for c in repo.candidatos("pendente")}
    return rest, ofic, ids


# ---- candidatos ----------------------------------------------------------------------------------------------------

def test_candidatos_lista_os_pares_com_abas_e_nada_aplicado(dcfg, dcon):
    rest, ofic, ids = _dois_candidatos(Repo(dcon), dcfg)
    total = dcon.execute("SELECT COUNT(*) FROM businesses").fetchone()[0]
    cliente = _cliente(dcfg, decisor=Decisor())
    html = cliente.get("/candidatos").text
    assert "Restaurante Exemplo" in html and "Oficina Ficticia Exemplo" in html
    assert "endereço diferente" in html and "Avenida Ficticia, 900" in html and "R. Inventada, 15" in html
    assert f'href="/leads/{rest}"' in html and f'href="/leads/{ofic}"' in html
    assert f'action="/candidatos/{ids["Restaurante Exemplo"]}/confirmar"' in html
    assert f'action="/candidatos/{ids["Restaurante Exemplo"]}/recusar"' in html
    assert re.search(r'aria-current="page">Pendentes <span class="contagem">2</span>', html)
    assert "Nenhum candidato confirmado." in cliente.get("/candidatos?status=confirmado").text
    assert "Nenhum candidato recusado." in cliente.get("/candidatos?status=recusado").text
    # status inválido volta para os pendentes; olhar não aplica nada
    assert "Oficina Ficticia Exemplo" in cliente.get("/candidatos?status=xyz").text
    assert dcon.execute("SELECT COUNT(*) FROM businesses").fetchone()[0] == total
    assert {c["status"] for c in Repo(dcon).candidatos(None)} == {"pendente"}
    # o menu e o início levam até eles
    inicio = cliente.get("/").text
    assert 'href="/candidatos"' in inicio and re.search(r"<strong>2</strong><span>candidatos a duplicata", inicio)


def test_confirmar_e_recusar_pelo_painel_usam_a_logica_do_comando(dcfg, dcon):
    rest, ofic, ids = _dois_candidatos(Repo(dcon), dcfg)
    decisor = Decisor()
    cliente = _cliente(dcfg, decisor=decisor)

    r = _post(cliente, f"/candidatos/{ids['Restaurante Exemplo']}/confirmar")
    assert r.status_code == 303 and r.headers["location"] == f"/candidatos?feito={ids['Restaurante Exemplo']}"
    repo = Repo(dcon)
    assert set(repo.sources_of(rest)) == {"cnpj_receita", "apify"}
    assert repo.get_business(rest)["site_url"] == "https://site-ficticio.example/"
    html = cliente.get(r.headers["location"]).text
    assert f"Candidato #{ids['Restaurante Exemplo']} (Restaurante Exemplo)" in html
    assert "confirmado: juntado ao" in html and f'<a href="/leads/{rest}">lead #{rest}</a>' in html
    assert re.search(r"nota \d", html)

    r = _post(cliente, f"/candidatos/{ids['Oficina Ficticia Exemplo']}/recusar")
    assert r.status_code == 303
    novo = dcon.execute("SELECT business_id FROM source_records WHERE fonte = 'apify' AND id_externo = 'p2'"
                        ).fetchone()[0]
    assert novo != ofic and repo.sources_of(novo) == ["apify"] and repo.contacts(ofic) == []
    html = cliente.get(r.headers["location"]).text
    assert "recusado: entrou como negócio próprio" in html and f"lead #{novo}" in html

    # a decisão rodou dentro da trava, que já foi solta; o run ficou com a origem do comando
    assert decisor.chamadas == [(ids["Restaurante Exemplo"], True), (ids["Oficina Ficticia Exemplo"], False)]
    assert all(t and t["origem"].startswith("painel: candidato #") for t in decisor.trava_durante)
    assert Trava(dcfg.data_dir).ocupante() is None
    origens = [json.loads(p)["origem"] for (p,) in dcon.execute("SELECT parametros FROM runs ORDER BY id")]
    assert origens == ["candidato_confirmado", "candidato_recusado"]
    assert "Nenhum candidato pendente." in cliente.get("/candidatos").text
    assert re.search(r'Confirmados <span class="contagem">1</span>', cliente.get("/candidatos").text)

    # decidir de novo: erro claro, nada muda
    r = _post(cliente, f"/candidatos/{ids['Restaurante Exemplo']}/confirmar")
    assert r.status_code == 409 and "já está confirmado" in r.text
    r = _post(cliente, "/candidatos/9999/recusar")
    assert r.status_code == 409 and "candidato 9999 não existe" in r.text
    assert _post(cliente, f"/candidatos/{ids['Restaurante Exemplo']}/apagar").status_code == 404


def test_decisao_de_candidato_exige_csrf_e_origem_local(dcfg, dcon):
    _, _, ids = _dois_candidatos(Repo(dcon), dcfg)
    decisor = Decisor()
    cliente = _cliente(dcfg, decisor=decisor)
    url = f"/candidatos/{ids['Restaurante Exemplo']}/confirmar"
    assert cliente.post(url, headers={"origin": BASE}, follow_redirects=False).status_code == 403
    assert cliente.post(url, data={"csrf": "outro"}, headers={"origin": BASE}).status_code == 403
    assert cliente.post(url, data={"csrf": TOKEN}, headers={"origin": "https://evil.example"}).status_code == 403
    assert decisor.chamadas == [] and {c["status"] for c in Repo(dcon).candidatos(None)} == {"pendente"}


def test_decisao_de_candidato_espera_a_busca_que_esta_rodando(dcfg, dcon, monkeypatch):
    _, _, ids = _dois_candidatos(Repo(dcon), dcfg)
    decisor = Decisor()
    url = f"/candidatos/{ids['Restaurante Exemplo']}/confirmar"

    # um comando (rotina diária, run...) com a trava: o painel recusa e diz quem está rodando
    outro = Trava(dcfg.data_dir)
    outro.adquirir("comando diario")
    try:
        cliente = _cliente(dcfg, decisor=decisor)
        pagina = cliente.get("/candidatos").text
        assert "Há uma busca rodando (comando diario)" in pagina and "disabled" in pagina
        r = _post(cliente, url)
        assert r.status_code == 409 and "já há uma busca rodando (comando diario" in r.text
    finally:
        outro.liberar()

    # uma Nova busca do próprio painel rodando
    rodando = SimpleNamespace(rodando=True, atual=None)
    r = _post(_cliente(dcfg, decisor=decisor, execucoes=rodando), url)
    assert r.status_code == 409 and "já há uma busca rodando no painel" in r.text
    assert decisor.chamadas == [] and {c["status"] for c in Repo(dcon).candidatos(None)} == {"pendente"}


def test_trava_e_solta_mesmo_quando_a_decisao_falha(dcfg, dcon):
    _, _, ids = _dois_candidatos(Repo(dcon), dcfg)

    def falha(cfg, cid, confirmar_par):
        assert Trava(cfg.data_dir).ocupante()["origem"] == f"painel: candidato #{cid}"
        raise CandidatoInvalido(f"candidato {cid} já está recusado")

    r = _post(_cliente(dcfg, decisor=falha), f"/candidatos/{ids['Restaurante Exemplo']}/confirmar")
    assert r.status_code == 409 and "já está recusado" in r.text
    assert Trava(dcfg.data_dir).ocupante() is None


def test_candidatos_de_mei_sem_nome_nem_endereco_do_cadastro(dcfg, dcon):
    """D-044: o par com MEI mostra o nome e o endereço do Maps (públicos), nunca o nome, o endereço, o CNPJ, o
    e-mail ou o telefone do cadastro. Nem depois de confirmar."""
    repo = Repo(dcon)
    mei = _cnpj_mei(repo, dcfg)
    assert ingest(repo, _maps(), dcfg.dedupe).candidato
    cliente = _cliente(dcfg, decisor=Decisor(http_fn=_http))
    html = cliente.get("/candidatos").text
    assert "Studio Bela Flor" in html and f"(MEI #{mei}, nome do cadastro oculto)" in html
    assert "endereço do cadastro oculto (negócio individual)" in html
    assert "MEI: se confirmar, entra só com o canal público do negócio" in html
    # o endereço do Maps é público e pode coincidir com o do cadastro; o do cadastro ("FUNDOS") não aparece
    assert "fundos" not in html.lower()
    assert [x for x in _vazou(html) if not x.startswith("endereco")] == []

    (cand,) = repo.candidatos("pendente")
    r = _post(cliente, f"/candidatos/{cand['id']}/confirmar")
    assert r.status_code == 303
    depois = cliente.get(r.headers["location"]).text + cliente.get("/candidatos?status=todos").text
    assert "confirmado: juntado ao" in depois and "fundos" not in depois.lower()
    assert [x for x in _vazou(depois) if not x.startswith("endereco")] == []


def test_comando_candidatos_respeita_a_trava(dcfg, dcon, monkeypatch):
    from radar_leads import cli

    _, _, ids = _dois_candidatos(Repo(dcon), dcfg)
    monkeypatch.setattr(cli, "_cfg", lambda *a, **k: dcfg)
    outro = Trava(dcfg.data_dir)
    outro.adquirir("painel")
    try:
        r = CliRunner().invoke(cli.app, ["candidatos", "confirmar", str(ids["Restaurante Exemplo"])])
    finally:
        outro.liberar()
    assert r.exit_code == 1 and "já há uma busca rodando (painel" in r.output
    assert {c["status"] for c in Repo(dcon).candidatos(None)} == {"pendente"}


# ---- histórico -----------------------------------------------------------------------------------------------------

def _run(repo, parametros, resultado=None, erros=None, *, terminar=True) -> int:
    rid = repo.start_run(parametros)
    if terminar:
        repo.finish_run(rid, resultado or {}, erros or [])
    return rid


def test_historico_lista_as_buscas_com_origem_resultado_e_consumo(dcfg, dcon):
    repo = Repo(dcon)
    a = _run(repo, {"cidade": "Cidade Exemplo", "uf": "RJ", "pais": "BR", "categorias": ["barbearia", "restaurante"],
                    "fonte": "osm_overpass,apify", "dry_run": False, "origem": "painel"},
             {"novos": 3, "atualizados": 2, "inspecionados": 5, "pontuados": 5,
              "por_fonte": {"osm_overpass": {"lidos": 4, "novos": 2, "mesclados": 1, "candidatos": 0}}},
             [{"etapa": "discover", "alvo": "osm_overpass", "tipo": "OverpassError", "msg": "servidor ocupado"}])
    b = _run(repo, {"cidade": "Vila Ficticia", "pais": "PT"}, {"novos": 0, "atualizados": 0})
    c = _run(repo, {"modo": "inspecionar_pendentes", "limite": 150}, {"inspecionados": 7, "pontuados": 7})
    d = _run(repo, {"origem": "diario", "cidade": "Cidade Exemplo"}, terminar=False)
    guard = QuotaGuard(QuotaLedger(dcon), dcfg.cotas, run_id=a)
    with guard.spend("apify", "usd", 0.12, custo_estimado=0.12, nota="ator buscas=1 local=Cidade Exemplo"):
        pass
    for _ in range(3):
        with guard.spend("osm_overpass", "requisicoes", 1):
            pass

    html = _cliente(dcfg).get("/historico").text
    assert html.index(f">#{d}<") < html.index(f">#{c}<") < html.index(f">#{b}<") < html.index(f">#{a}<")
    assert "Nova busca (painel)" in html and "Busca pelo terminal (radar run)" in html
    assert "Inspecionar pendentes" in html and "Rotina diária" in html and "sem fim gravado" in html
    assert "Cidade Exemplo/RJ" in html and "Vila Ficticia (PT)" in html and "Barbearia, Restaurante" in html
    assert "Apify (Google Maps): US$ 0.12" in html and "Overpass (OpenStreetMap): 3 requisições" in html
    assert f'href="/historico/{a}#erros"' in html
    assert re.search(r"\d{2}/\d{2}/\d{4} \d{2}:\d{2}", html)
    assert "/historico" in _cliente(dcfg).get("/").text


def test_detalhe_da_busca_esconde_cnpj_e_email_e_tira_url_das_notas(dcfg, dcon):
    repo = Repo(dcon)
    rid = _run(repo, {"cidade": "Cidade Exemplo", "uf": "RJ", "categoria": "barbearia", "fonte": "cnpj_receita",
                      "origem": "painel", "gerar_relatorio": False},
               {"novos": 1, "atualizados": 0, "pagespeed": 1, "relatorio": "C:/pasta/data/relatorios/leads_x.html",
                "por_fonte": {"cnpj_receita": {"lidos": 2, "novos": 1, "mesclados": 0, "candidatos": 0}}},
               [{"etapa": "ingest", "alvo": f"cnpj_receita:{CNPJ_FICTICIO}", "tipo": "ValueError",
                 "msg": f"registro {CNPJ_FICTICIO} com e-mail fulana.ficticia@exemplo.example invalido"},
                {"etapa": "inspect", "alvo": "42", "tipo": "Timeout", "msg": "https://site-ficticio.example/ demorou"}])
    guard = QuotaGuard(QuotaLedger(dcon), dcfg.cotas, run_id=rid)
    with guard.spend("pagespeed", "requisicoes", 1, nota="mobile https://site-ficticio.example/"):
        pass

    cliente = _cliente(dcfg)
    html = cliente.get(f"/historico/{rid}").text
    assert "Busca #" in html and "Nova busca (painel)" in html and "Cidade Exemplo" in html
    assert "Barbearia" in html and "leads_x.html" in html and "C:/pasta" not in html
    assert "Sites no PageSpeed" in html and "<dt>Fontes</dt><dd>CNPJ (Receita)</dd>" in html
    assert "cnpj_receita: (registro oculto)" in html and "(CNPJ oculto)" in html and "(e-mail oculto)" in html
    assert CNPJ_FICTICIO not in html and "fulana.ficticia" not in html
    assert '<a href="/leads/42">lead #42</a>' in html
    assert "mobile (endereço do site)" in html and "PageSpeed: <strong>1 requisição</strong>" in html
    assert 'href="/leads?cidade=Cidade%20Exemplo"' in html
    nao = cliente.get("/historico/9999")
    assert nao.status_code == 404 and "Não há busca #9999 no histórico." in nao.text


def test_historico_pagina(dcfg, dcon, monkeypatch):
    monkeypatch.setattr(registros, "POR_PAGINA", 2)
    repo = Repo(dcon)
    ids = [_run(repo, {"cidade": f"Cidade {n}"}, {"novos": n}) for n in range(5)]
    cliente = _cliente(dcfg)
    p1, p3 = cliente.get("/historico").text, cliente.get("/historico?pagina=3").text
    assert f">#{ids[4]}<" in p1 and f">#{ids[0]}<" not in p1 and "página 1 de 3" in p1
    assert f">#{ids[0]}<" in p3 and "página 3 de 3" in p3
    assert "página 3 de 3" in cliente.get("/historico?pagina=99").text
    assert "página 1 de 3" in cliente.get("/historico?pagina=abc").text


# ---- cotas ---------------------------------------------------------------------------------------------------------

def test_cotas_mostra_todas_as_fontes_por_mes_e_os_ultimos_registros(dcfg, dcon):
    ledger = QuotaLedger(dcon)
    guard = QuotaGuard(ledger, dcfg.cotas, run_id=7)
    with guard.spend("apify", "usd", 0.20, custo_estimado=0.20, nota="ator buscas=2 | execucao=abc"):
        pass
    with guard.spend("pagespeed", "requisicoes", 1, nota="mobile https://site-ficticio.example/pagina"):
        pass
    with guard.spend("site_inspector", "paginas", 12):
        pass

    html = _cliente(dcfg).get("/cotas").text
    for rotulo in ("Apify (Google Maps)", "PageSpeed", "Overpass (OpenStreetMap)", "Inspeção de sites",
                   "Foursquare", "Google Places", "Outscraper"):
        assert rotulo in html, rotulo
    assert "margem de\nsegurança (10%)" in html or "segurança (10%)" in html
    assert "US$ 0.20" in html and "12 páginas" in html and "ligada" in html and "desligada" in html
    assert "Gasto no mês: <strong>US$ 0.20</strong>" in html and "US$ 0.50" in html and "US$ 3.60" in html
    assert "mobile (endereço do site)" in html and "site-ficticio.example" not in html
    assert '<a href="/historico/7">#7</a>' in html and "Consumo por mês" in html
    assert 'href="/cotas"' in _cliente(dcfg).get("/").text


def test_paginas_da_etapa_d_so_leem(dcfg, dcon):
    _dois_candidatos(Repo(dcon), dcfg)
    _run(Repo(dcon), {"cidade": "Cidade Exemplo"}, {"novos": 1})
    antes = [dcon.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
             for t in ("runs", "businesses", "candidatos_casamento", "quota_events", "scores")]
    cliente = _cliente(dcfg, decisor=Decisor())
    for url in ("/candidatos", "/candidatos?status=todos", "/historico", "/historico/1", "/cotas"):
        assert cliente.get(url).status_code == 200, url
    depois = [dcon.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("runs", "businesses", "candidatos_casamento", "quota_events", "scores")]
    assert antes == depois


def test_mensagens_seguras():
    assert registros.mensagem_segura("a 11.222.333/0001-81 b x@y.example") == "a (CNPJ oculto) b (e-mail oculto)"
    assert registros.alvo_seguro("cnpj_receita:11222333000181")["texto"] == "cnpj_receita: (registro oculto)"
    assert registros.alvo_seguro("17") == {"texto": "lead #17", "lead": 17}
    assert registros.alvo_seguro("apify:lugar-1")["texto"] == "apify:lugar-1"
    assert registros.nota_segura("mobile https://site-ficticio.example/x?y=1") == "mobile (endereço do site)"
    assert registros.nota_segura(None) == "-"
    assert registros.duracao("2026-12-01T10:00:00+00:00", "2026-12-01T10:02:05+00:00") == "2 min 05 s"
    assert registros.duracao("2026-12-01T10:00:00+00:00", "2026-12-01T12:30:00+00:00") == "2 h 30 min"
    assert registros.data_local(None) == "-" and registros.data_local("xyz") == "xyz"


def test_ultimos_registros_juntam_por_busca_e_fonte(dcfg, dcon):
    """Uma linha por busca e fonte (não uma por página inspecionada); registro sem busca junta por dia."""
    repo = Repo(dcon)
    rid = _run(repo, {"cidade": "Cidade Exemplo", "uf": "RJ", "origem": "painel"}, {"novos": 1})
    guard = QuotaGuard(QuotaLedger(dcon), dcfg.cotas, run_id=rid)
    for _ in range(40):
        with guard.spend("site_inspector", "paginas", 1):
            pass
    for n in range(5):
        with guard.spend("pagespeed", "requisicoes", 1, nota=f"mobile https://site-ficticio-{n}.example/"):
            pass
    sem_busca = QuotaGuard(QuotaLedger(dcon), dcfg.cotas)
    for n in range(3):
        with sem_busca.spend("foursquare", "requisicoes", 1, nota=f"search near=Cidade Exemplo query=termo{n}"):
            pass

    grupos = registros.consumo_agrupado(dcon, dcfg)
    assert [(g["fonte"], g["registros"], g["texto"]) for g in grupos] == [
        ("foursquare", 3, "3 requisições"), ("pagespeed", 5, "5 requisições"), ("site_inspector", 40, "40 páginas")]
    assert grupos[1]["notas"] == ["mobile (endereço do site)"] and grupos[1]["busca"]["origem"] == "Nova busca (painel)"
    assert grupos[0]["run_id"] is None and len(grupos[0]["notas"]) == 3 and grupos[0]["mais_notas"] == 0

    html = _cliente(dcfg).get("/cotas").text
    corpo = html.split("<h2>Últimos registros</h2>", 1)[1]
    assert corpo.count("<tr>") == 1 + 3  # cabeçalho + 3 grupos
    assert f'<a href="/historico/{rid}">#{rid}</a> · Nova busca (painel)' in corpo and "fora de uma busca" in corpo
    assert "40 páginas" in corpo and "site-ficticio-" not in html
    detalhe = _cliente(dcfg).get(f"/historico/{rid}").text.split("Registros de cota desta busca", 1)[1]
    assert detalhe.count("<tr>") == 1 + 2 and "Foursquare" not in detalhe
