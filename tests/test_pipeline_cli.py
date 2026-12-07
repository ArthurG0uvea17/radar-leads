from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from radar_leads.config import PROJECT_ROOT
from radar_leads.http import HttpClient
from radar_leads.models import RawBusiness, SearchQuery
from radar_leads.pipeline import RunOptions, executar, montar_queries
from radar_leads.sources.base import REGISTRY, CostModel, Source


class FakeOk(Source):
    name = "fake_ok"
    cost_model = CostModel.FREE

    def discover(self, query: SearchQuery) -> Iterator[RawBusiness]:
        yield RawBusiness(fonte=self.name, id_externo="1", nome="Barbearia Navalha de Ouro", cidade=query.cidade,
                          regiao=query.regiao, categoria="barbearia", site_url="https://navalhadeouro.com.br",
                          telefones=["(21) 2000-0002"])
        yield RawBusiness(fonte=self.name, id_externo="2", nome="Lanchonete Sem Site", cidade=query.cidade,
                          regiao=query.regiao, categoria="hamburgueria", telefones=["(21) 90000-0007"])
        yield RawBusiness(fonte=self.name, id_externo="3", nome="Maria Unhas", cidade=query.cidade,
                          regiao=query.regiao, categoria="salao_beleza", telefones=["(21) 90000-0006"],
                          tipo_pessoa="mei")


class FakeFalha(Source):
    name = "fake_falha"
    cost_model = CostModel.FREE

    def discover(self, query: SearchQuery) -> Iterator[RawBusiness]:
        raise RuntimeError("API fora do ar")
        yield  # pragma: no cover


class FakePaga(Source):
    name = "fake_paga"
    cost_model = CostModel.USD
    requires_keys = ("FAKE_PAGA_KEY",)

    def discover(self, query):  # pragma: no cover - nunca deve rodar sem chave
        raise AssertionError("não deveria rodar")


@pytest.fixture
def fake_cfg(cfg):
    REGISTRY.update({"fake_ok": FakeOk, "fake_falha": FakeFalha, "fake_paga": FakePaga})
    for nome in list(cfg.fontes):
        if nome != "site_inspector":
            cfg.fontes[nome]["enabled"] = False
    cfg.fontes.update({"fake_ok": {"enabled": True}, "fake_falha": {"enabled": True},
                       "fake_paga": {"enabled": True}})
    cfg.cotas.fontes["fake_paga"] = []
    yield cfg
    for k in ("fake_ok", "fake_falha", "fake_paga"):
        REGISTRY.pop(k, None)


@pytest.fixture
def http_mock(fixtures_dir):
    html = (fixtures_dir / "sites" / "site_real_moderno.html").read_text(encoding="utf-8")

    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.host == "navalhadeouro.com.br":
            return httpx.Response(200, text=html if req.url.path == "/" else "<html><body>ok</body></html>")
        raise httpx.ConnectError("getaddrinfo failed")

    return HttpClient("radar-leads/0.1 (teste)", transport=httpx.MockTransport(h), sleep=lambda s: None,
                      tentativas=1)


def test_montar_queries(cfg):
    qs = montar_queries(cfg, RunOptions())
    assert [q.cidade for q, _ in qs] == ["Rio Bonito"] and qs[0][1].ddd == "21"
    q2 = montar_queries(cfg, RunOptions(cidade="Niterói", uf="RJ", categoria="barbearia"))
    assert q2[0][0].cidade == "Niterói" and q2[0][0].categorias == ["barbearia"]
    with pytest.raises(ValueError):
        montar_queries(cfg, RunOptions(categoria="padaria"))
    assert montar_queries(cfg, RunOptions())[0][0].aberta_desde is None
    q3 = montar_queries(cfg, RunOptions(aberta_desde="2025-12-01"))
    assert str(q3[0][0].aberta_desde) == "2025-12-01"
    with pytest.raises(ValueError, match="aberta_desde inválido"):  # para antes de qualquer consulta
        montar_queries(cfg, RunOptions(aberta_desde="semana passada"))


def test_run_ponta_a_ponta_isola_falhas(fake_cfg, http_mock, caplog):
    msgs: list[str] = []
    res = executar(fake_cfg, RunOptions(), http=http_mock, out=msgs.append)
    assert res.novos == 3 and res.inspecionados == 3 and res.pontuados == 3
    assert res.por_fonte["fake_ok"]["novos"] == 3
    assert [e["alvo"] for e in res.erros] == ["fake_falha"]  # falhou isolada, run seguiu
    assert any("chave ausente" in r.getMessage() for r in caplog.records)  # fake_paga desativada
    assert res.relatorio and res.relatorio.endswith(".html")
    html = Path(res.relatorio).read_text(encoding="utf-8")
    assert "Lanchonete Sem Site" in html and "Maria Unhas" not in html  # MEI fora do topo

    from radar_leads.db import connect

    con = connect(fake_cfg.db_path)
    run = con.execute("SELECT * FROM runs").fetchone()
    assert run["fim"] and "fake_falha" in run["erros"]
    insp = con.execute("SELECT classe_site, whatsapp FROM inspections i JOIN businesses b ON b.id = i.business_id"
                       " WHERE b.nome LIKE 'Barbearia%'").fetchone()
    assert insp["classe_site"] == "site_real" and insp["whatsapp"] == "+5521900000024"
    # contatos descobertos no site viram contatos do negócio
    assert con.execute("SELECT count(*) FROM business_contacts WHERE fonte = 'site_inspector'").fetchone()[0] > 0
    con.close()

    # 2º run: idempotente, sem novos, sem re-inspeção, sem scores duplicados
    res2 = executar(fake_cfg, RunOptions(gerar_relatorio=False), http=http_mock, out=msgs.append)
    assert res2.novos == 0 and res2.atualizados == 3 and res2.inspecionados == 0 and res2.pontuados == 0


def test_dry_run_sem_rede_e_sem_escrita(fake_cfg):
    def h(req):
        raise AssertionError("dry-run não pode acessar a rede")

    msgs: list[str] = []
    res = executar(fake_cfg, RunOptions(dry_run=True), http=HttpClient("x", transport=httpx.MockTransport(h)),
                   out=msgs.append)
    assert res.plano is not None and "fake_ok" in res.plano["fontes"]
    assert not fake_cfg.db_path.exists()
    assert any("DRY-RUN" in m for m in msgs)


def test_limite_de_novos_por_run(fake_cfg, http_mock):
    fake_cfg.app.max_novos_por_run = 2
    res = executar(fake_cfg, RunOptions(gerar_relatorio=False), http=http_mock, out=lambda s: None)
    assert res.novos == 2


class FakeTypo(Source):
    name = "fake_typo"
    cost_model = CostModel.FREE

    def discover(self, query: SearchQuery) -> Iterator[RawBusiness]:
        yield RawBusiness(fonte=self.name, id_externo="t1", nome="Bar Typo", cidade=query.cidade,
                          regiao=query.regiao, categoria="restaurante", emails=["dono@gmil.com"],
                          telefones=["(21) 2000-0009"])


def test_reinspeciona_site_adivinhado_que_a_regra_atual_descarta(fake_cfg):
    from radar_leads.db import connect
    from radar_leads.db.repo import Repo
    from radar_leads.models import InspectionResult

    REGISTRY["fake_typo"] = FakeTypo
    fake_cfg.fontes = {"site_inspector": fake_cfg.fontes["site_inspector"], "fake_typo": {"enabled": True}}
    hosts: list[str] = []

    def h(req):
        hosts.append(req.url.host)
        raise httpx.ConnectError("getaddrinfo failed")

    http = HttpClient("radar-leads/0.1 (teste)", transport=httpx.MockTransport(h), sleep=lambda s: None, tentativas=1)
    try:
        executar(fake_cfg, RunOptions(gerar_relatorio=False), http=http, out=lambda s: None)
        assert "gmil.com" not in hosts  # domínio digitado errado não vira palpite de site
        con = connect(fake_cfg.db_path)
        bid = con.execute("SELECT id FROM businesses").fetchone()[0]
        # estado de antes da correção: inspeção que testou https://gmil.com/ e deu "sem site, confiança média"
        Repo(con).add_inspection(bid, InspectionResult(classe_site="sem_site", confianca="media",
                                                       url_testada="https://gmil.com/", erro="conexao"))
        con.commit()
        con.close()
        msgs: list[str] = []
        res = executar(fake_cfg, RunOptions(gerar_relatorio=False), http=http, out=msgs.append)
        assert res.inspecionados == 1 and any("reinspecionando 1" in m for m in msgs)
        assert "gmil.com" not in hosts
        con = connect(fake_cfg.db_path)
        ult = Repo(con).latest_inspection(bid)
        assert ult["url_testada"] is None and ult["confianca"] == "baixa"
        con.close()
        assert executar(fake_cfg, RunOptions(gerar_relatorio=False), http=http,
                        out=lambda s: None).inspecionados == 0  # não fica reinspecionando
    finally:
        REGISTRY.pop("fake_typo", None)

class FakeCnpj(Source):
    name = "cnpj_receita"
    cost_model = CostModel.FREE

    def discover(self, query: SearchQuery) -> Iterator[RawBusiness]:
        for i, (nome, cat, tel) in enumerate([("Auto Center Ponte Ltda", "oficina_mecanica", "(21) 2000-0005"),
                                              ("Cafe Positivo Ltda", "restaurante", None),
                                              ("Salao Agenda Ltda", "salao_beleza", None),
                                              ("Oficina Sem Site Ltda", "oficina_mecanica", "(21) 2000-0006")], 1):
            cnpj = f"1111111100{i:02d}{i:02d}"
            yield RawBusiness(fonte=self.name, id_externo=cnpj, cnpj=cnpj, nome=nome, cidade=query.cidade,
                              regiao=query.regiao, categoria=cat, telefones=[tel] if tel else [],
                              endereco=f"Rua Teste, {i}0, Centro")


class FakeMaps(Source):
    """Itens no formato do Google Maps Scraper, convertidos pela função real do Apify."""
    name = "apify"
    cost_model = CostModel.FREE

    ITENS = (
        {"title": "Auto Center Ponte", "phone": "(21) 2000-0005", "placeId": "p1", "city": "Rio Bonito",
         "website": "https://www.instagram.com/autocenterponte/?utm_source=gmb"},
        {"title": "Café Positivo", "phone": None, "placeId": "p2", "city": "Rio Bonito",
         "website": "https://cafepositivo.com.br/", "address": "R. Teste, 20 - Centro, Rio Bonito - RJ"},
        {"title": "Salão Agenda", "phone": "(21) 90000-0022", "placeId": "p3", "city": "Rio Bonito",
         "website": "https://agendeonline.salonsoft.com.br/salaoagenda",
         "address": "R. Teste, 30 - Centro, Rio Bonito - RJ"},
        {"title": "Oficina Sem Site", "phone": "(21) 2000-0006", "placeId": "p4", "city": "Rio Bonito"},
    )

    def discover(self, query: SearchQuery) -> Iterator[RawBusiness]:
        from radar_leads.sources.apify_gmaps import item_para_raw

        for it in self.ITENS:
            raw = item_para_raw(it, query, None, self.cfg)
            assert raw is not None
            yield raw


def test_maps_casa_por_telefone_e_nome_e_atualiza_site_rede_agenda_e_whatsapp(fake_cfg, fixtures_dir):
    from radar_leads.db import connect
    from radar_leads.db.repo import Repo

    originais = {k: REGISTRY.get(k) for k in ("cnpj_receita", "apify")}
    REGISTRY.update({"cnpj_receita": FakeCnpj, "apify": FakeMaps})
    fake_cfg.fontes = {"site_inspector": fake_cfg.fontes["site_inspector"],
                       "cnpj_receita": {"enabled": True}, "apify": {"enabled": True}}
    html = (fixtures_dir / "sites" / "site_real_moderno.html").read_text(encoding="utf-8")
    hosts: list[str] = []

    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        hosts.append(req.url.host)
        if req.url.host == "cafepositivo.com.br":
            return httpx.Response(200, text=html if req.url.path == "/" else "<html><body>ok</body></html>")
        raise httpx.ConnectError("getaddrinfo failed")

    http = HttpClient("radar-leads/0.1 (teste)", transport=httpx.MockTransport(h), sleep=lambda s: None, tentativas=1)
    try:
        r1 = executar(fake_cfg, RunOptions(fonte="cnpj_receita", gerar_relatorio=False), http=http, out=lambda s: None)
        assert r1.novos == 4 and r1.inspecionados == 4
        con = connect(fake_cfg.db_path)
        repo = Repo(con)
        ids = {b["nome"]: b["id"] for b in map(dict, con.execute("SELECT id, nome FROM businesses"))}
        oficina = ids["Oficina Sem Site Ltda"]
        assert "site_nao_verificado" in repo.latest_score(oficina)["breakdown"]  # só CNPJ (D-031)
        con.close()

        msgs: list[str] = []
        r2 = executar(fake_cfg, RunOptions(fonte="apify", gerar_relatorio=False), http=http, out=msgs.append)
        # casou os 4 (telefone primeiro, depois nome com rapidfuzz) e reinspecionou só eles
        assert r2.novos == 0 and r2.atualizados == 4 and r2.inspecionados == 4
        assert r2.por_fonte["apify"]["por_telefone"] == 2 and r2.por_fonte["apify"]["por_nome"] == 2
        assert any("dados novos do Google Maps" in m for m in msgs)
        assert not {"instagram.com", "www.instagram.com", "agendeonline.salonsoft.com.br"} & set(hosts)
        con = connect(fake_cfg.db_path)
        repo = Repo(con)
        auto = repo.get_business(ids["Auto Center Ponte Ltda"])
        assert auto["site_url"] is None and auto["redes"]["instagram"] == "https://instagram.com/autocenterponte"
        assert repo.latest_inspection(auto["id"])["classe_site"] == "so_rede_social"
        cafe = repo.get_business(ids["Cafe Positivo Ltda"])
        assert cafe["site_url"] == "https://cafepositivo.com.br/"
        assert repo.latest_inspection(cafe["id"])["classe_site"] == "site_real"
        salao = repo.get_business(ids["Salao Agenda Ltda"])
        insp = repo.latest_inspection(salao["id"])
        assert salao["site_url"] is None and insp["classe_site"] == "plataforma_agendamento"
        assert salao["redes"]["agendamento"].startswith("https://agendeonline.salonsoft.com.br/")
        assert salao["telefone_e164"] == "+5521900000022" and insp["whatsapp"] == "+5521900000022"
        # no Maps e sem site: ausência confiável, sai do "site não verificado"
        assert repo.latest_inspection(oficina)["confianca"] == "alta"
        bd = repo.latest_score(oficina)["breakdown"]
        assert bd["sem_site"] == fake_cfg.scoring.pesos["sem_site"] and "site_nao_verificado" not in bd
        con.close()
    finally:
        for k, v in originais.items():
            if v is None:
                REGISTRY.pop(k, None)
            else:
                REGISTRY[k] = v


def test_cnpj_desligada_com_aviso_se_duckdb_nao_carrega(cfg, monkeypatch, caplog):
    import sys

    from radar_leads.quota import QuotaGuard, QuotaLedger
    from radar_leads.sources.base import SourceContext, build_sources

    monkeypatch.setitem(sys.modules, "duckdb", None)  # simula a DLL bloqueada: "import duckdb" falha
    from radar_leads.db import apply_migrations, connect

    recorte = cfg.data_dir / "cnpj" / "2026-11"  # há recorte; só o DuckDB não carrega
    recorte.mkdir(parents=True)
    (recorte / "manifest.json").write_text('{"versao": "2026-11", "ufs": ["RJ"], "apenas_ativas": true, '
                                           '"criado_em": "2026-12-02T00:00:00+00:00"}', encoding="utf-8")

    con = connect(cfg.db_path)
    apply_migrations(con)
    ctx = SourceContext(cfg=cfg, http=HttpClient("x", transport=httpx.MockTransport(lambda r: httpx.Response(404))),
                        guard=QuotaGuard(QuotaLedger(con), cfg.cotas))
    assert [s.name for s in build_sources(ctx, somente="cnpj_receita,osm_overpass")] == ["osm_overpass"]
    assert any("DuckDB não carregou" in r.getMessage() for r in caplog.records)
    con.close()

# ---- CLI ------------------------------------------------------------------------

@pytest.fixture
def home(tmp_path, monkeypatch):
    shutil.copy(PROJECT_ROOT / "config.yaml", tmp_path / "config.yaml")
    (tmp_path / ".env").write_text("APIFY_TOKEN=apify_api_SEGREDO_NAO_VAZAR\nFOURSQUARE_API_KEY=\n", encoding="utf-8")
    antes = dict(os.environ)
    monkeypatch.setenv("RADAR_HOME", str(tmp_path))
    for k in ("APIFY_TOKEN", "FOURSQUARE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    yield tmp_path
    os.environ.clear()
    os.environ.update(antes)
    import logging

    for h in list(logging.getLogger().handlers):
        h.close()
        logging.getLogger().removeHandler(h)


def test_cli_init_nao_expoe_segredos(home):
    from radar_leads.cli import app

    r = CliRunner().invoke(app, ["init"])
    assert r.exit_code == 0, r.output
    assert "SEGREDO_NAO_VAZAR" not in r.output
    assert "APIFY_TOKEN: presente" in r.output and "FOURSQUARE_API_KEY: ausente" in r.output
    assert (home / "config.local.yaml").exists() and (home / "data" / "radar.db").exists()
    log = (home / "data" / "logs" / "radar.log").read_text(encoding="utf-8")
    assert "SEGREDO_NAO_VAZAR" not in log


def test_cli_status_optout_quota_export_report(home):
    from radar_leads.cli import app, detectar_tipo_optout
    from radar_leads.config import DedupeCfg
    from radar_leads.db import apply_migrations, connect
    from radar_leads.db.repo import Repo
    from radar_leads.ingest import ingest

    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0
    con = connect(home / "data" / "radar.db")
    apply_migrations(con)
    raw = RawBusiness(fonte="t", id_externo="1", nome="Oficina X", cidade="Rio Bonito",
                      telefones=["(21) 90000-0024"], emails=["oi@oficinax.com.br"])
    bid = ingest(Repo(con), raw, DedupeCfg()).business_id
    con.close()

    r = runner.invoke(app, ["status", str(bid), "revisado", "--nota", "ligar terça"])
    assert r.exit_code == 0 and f"#{bid} -> revisado" in r.output
    assert runner.invoke(app, ["status", str(bid), "invalido"]).exit_code == 2
    assert runner.invoke(app, ["status", "9999", "novo"]).exit_code == 2

    r = runner.invoke(app, ["optout", "(21) 90000-0024"])
    assert r.exit_code == 0 and "telefone +5521900000024" in r.output and "1 lead(s)" in r.output
    assert "já existia" in runner.invoke(app, ["optout", "+55 21 90000-0024"]).output
    assert runner.invoke(app, ["optout", "???"]).exit_code == 2

    r = runner.invoke(app, ["quota"])
    assert r.exit_code == 0 and "osm_overpass" in r.output and "apify" in r.output

    r = runner.invoke(app, ["export", "--formato", "csv", "--saida", str(home / "x.csv")])
    assert r.exit_code == 0 and "1 leads exportados" in r.output
    assert runner.invoke(app, ["export", "--formato", "xlsx"]).exit_code == 2

    r = runner.invoke(app, ["report"])
    assert r.exit_code == 0 and "HTML:" in r.output

    assert detectar_tipo_optout("Contato@X.com") == ("email", "contato@x.com")
    assert detectar_tipo_optout("11.222.333/0001-81") == ("cnpj", "11222333000181")
    assert detectar_tipo_optout("https://www.padaria.com.br/x") == ("dominio", "padaria.com.br")


def test_cli_cnpj_sync_sem_arquivos(home):
    from radar_leads.cli import app

    vazio = home / "vazio"
    vazio.mkdir()
    r = CliRunner().invoke(app, ["cnpj", "sync", "--origem", str(vazio)])
    assert r.exit_code == 2 and "arquivos.receitafederal.gov.br" in r.output


def _maps_antigo(id_externo, nome, categoria, cats, endereco, telefone, busca):
    """Registro do Maps como foi gravado antes das regras D-036 a D-038 (nome com propaganda, categoria da busca)."""
    return RawBusiness(fonte="apify", id_externo=id_externo, nome=nome, cidade="Rio Bonito", regiao="RJ",
                       categoria=categoria, endereco=endereco, telefones=[telefone], avaliacao=4.9, num_avaliacoes=80,
                       payload_resumido={"categorias_gmaps": cats, "busca": busca, "site_informado": None})


def test_recasar_desfaz_duplicado_deixa_duvidoso_como_candidato_e_tira_dentista_do_alvo(fake_cfg):
    from radar_leads.db import apply_migrations, connect
    from radar_leads.db.repo import Repo
    from radar_leads.ingest import ingest
    from radar_leads.recasar import recasar
    from radar_leads.report.builder import selecionar

    con = connect(fake_cfg.db_path)
    apply_migrations(con)
    repo = Repo(con)
    antiga = fake_cfg.dedupe.model_copy(update={"fontes_mapa": []})  # como era antes: sem modo Maps
    beltrano = ingest(repo, RawBusiness(fonte="cnpj_receita", id_externo="11111111000111", cnpj="11111111000111",
                                       nome="Barbearia Beltrano Exemplo Ltda", cidade="Rio Bonito", regiao="RJ",
                                       categoria="barbearia", endereco="Rua Sete de Setembro, 100, Centro"),
                     antiga).business_id
    sabia = ingest(repo, RawBusiness(fonte="cnpj_receita", id_externo="22222222000122", cnpj="22222222000122",
                                      nome="Restaurante Sabia", cidade="Rio Bonito", regiao="RJ",
                                      categoria="restaurante",
                                      endereco="Avenida Quinze de Novembro, 900, Mangueirinha"),
                    antiga).business_id
    maps = [
        _maps_antigo("p1", "Barbearia Beltrano Exemplo - 1ª Barbearia por assinatura da Região - Barbearia em "
                     "Rio Bonito",
                     "barbearia", ["Barbearia"], "R. Sete de Setembro, 100 - Centro, Rio Bonito - RJ",
                     "(21) 90000-0014", "barbearia"),
        _maps_antigo("p2", "Restaurante Sabiá", "restaurante", ["Restaurante brasileiro"],
                     "R. Dr. Matos, 15 - Praça Cruzeiro, Rio Bonito - RJ", "(21) 90000-0015", "restaurante"),
        _maps_antigo("p3", "Sorriso Exemplo Odontologia e Saúde", "clinica_estetica",
                     ["Clínica odontológica", "Dentista"],
                     "R. Um, 1 - Centro, Rio Bonito - RJ", "(21) 90000-0016", "clínica de estética"),
        _maps_antigo("p4", "Studio Fulana Exemplo / Salão de Beleza em Rio Bonito", "salao_beleza", ["Salão de Beleza"],
                     "R. Dois, 2 - Centro, Rio Bonito - RJ", "(21) 90000-0017", "salão de beleza"),
    ]
    for r in maps:
        assert ingest(repo, r, antiga).novo  # o run antigo não casou nenhum
    total = con.execute("SELECT COUNT(*) FROM businesses").fetchone()[0]

    opts = RunOptions(cidade="Rio Bonito", uf="RJ")
    previa = recasar(fake_cfg, opts, dry_run=True, con=con, out=lambda s: None)
    assert [(i["banco"], i["similaridade"]) for i in previa["desfeitos"]] == [("Barbearia Beltrano Exemplo Ltda", 100)]
    assert [(i["maps"], i["motivo"]) for i in previa["candidatos"]] == [("Restaurante Sabiá", "endereço diferente")]
    assert previa["seguem_novos"] == 2 and previa["fora_do_alvo"][0][0] == "Sorriso Exemplo Odontologia e Saúde"
    # dry-run desfaz tudo
    assert con.execute("SELECT COUNT(*) FROM businesses").fetchone()[0] == total and repo.candidatos() == []

    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        raise httpx.ConnectError("getaddrinfo failed")

    http = HttpClient("radar-leads/0.1 (teste)", transport=httpx.MockTransport(h), sleep=lambda s: None, tentativas=1)
    try:
        rel = recasar(fake_cfg, opts, http=http, con=con, out=lambda s: None)
    finally:
        http.close()
    assert all(esperado == gravado for _, esperado, gravado in rel["conferencia"])
    assert con.execute("SELECT COUNT(*) FROM businesses").fetchone()[0] == total - 2
    # duplicado desfeito: o Maps foi mesclado no CNPJ, com o nome original guardado
    assert set(repo.sources_of(beltrano)) == {"cnpj_receita", "apify"}
    p = repo.source_payloads(beltrano)["apify"]
    assert p["casamento"]["camada"] == "nome_cidade" and p["nome_maps"].startswith("Barbearia Beltrano Exemplo - 1ª")
    assert "+5521900000014" in {c["valor"] for c in repo.contacts(beltrano)}
    # duvidoso: candidato, nada aplicado no Restaurante Sabia
    cand = repo.candidatos()
    assert [(c["business_id"], c["nome_fonte"], c["similaridade"]) for c in cand] == [
        (sabia, "Restaurante Sabiá", 100)]
    assert repo.contacts(sabia) == [] and repo.sources_of(sabia) == ["cnpj_receita"]
    # sem par: nome sem propaganda; dentista fora do alvo e fora do relatório
    nomes = {r["nome"]: r for r in map(dict, con.execute("SELECT nome, categoria FROM businesses"))}
    assert "Studio Fulana Exemplo" in nomes and nomes["Sorriso Exemplo Odontologia e Saúde"]["categoria"] is None
    sel = selecionar(con, fake_cfg, incluir_reportados=True)
    assert sel.fora_do_alvo == 1 and "Sorriso Exemplo Odontologia e Saúde" not in {lead["nome"] for lead in sel.leads}
    con.close()


def test_candidatos_listar_confirmar_e_recusar_sem_nada_aplicado_sozinho(fake_cfg, fixtures_dir):
    from radar_leads.candidatos import CandidatoInvalido, confirmar, listar, recusar
    from radar_leads.db import apply_migrations, connect
    from radar_leads.db.repo import Repo
    from radar_leads.ingest import ingest
    from radar_leads.recasar import recasar

    con = connect(fake_cfg.db_path)
    apply_migrations(con)
    repo = Repo(con)

    def cnpj(n, nome, cat, end):
        c = f"{n}" * 8 + f"000{n}{n}"
        return ingest(repo, RawBusiness(fonte="cnpj_receita", id_externo=c, cnpj=c, nome=nome, cidade="Rio Bonito",
                                        regiao="RJ", categoria=cat, endereco=end), fake_cfg.dedupe).business_id

    def maps(pid, nome, cat, end, tel, site=None):
        return RawBusiness(fonte="apify", id_externo=pid, nome=nome, cidade="Rio Bonito", regiao="RJ", categoria=cat,
                           endereco=end, telefones=[tel], site_url=site, avaliacao=4.8, num_avaliacoes=50)

    sabia = cnpj(1, "Restaurante Sabia", "restaurante", "Avenida Quinze de Novembro, 900, Mangueirinha")
    oficina = cnpj(2, "Xy Oficina Mecanica", "oficina_mecanica", "Rua Y, 50, Centro")
    r1 = maps("p1", "Restaurante Sabiá", "restaurante", "R. Dr. Matos, 15 - Praça Cruzeiro, Rio Bonito - RJ",
              "(21) 90000-0019", "https://restaurantesabia.com.br/")
    r2 = maps("p2", "Oficina Mecânica Exemplo", "oficina_mecanica", "R. Três, 3 - Centro, Rio Bonito - RJ",
              "(21) 90000-0020")
    assert ingest(repo, r1, fake_cfg.dedupe).candidato and ingest(repo, r2, fake_cfg.dedupe).candidato
    total = con.execute("SELECT COUNT(*) FROM businesses").fetchone()[0]

    itens = {c["nome_fonte"]: c for c in listar(con)}
    assert set(itens) == {"Restaurante Sabiá", "Oficina Mecânica Exemplo"}
    c1, c2 = itens["Restaurante Sabiá"], itens["Oficina Mecânica Exemplo"]
    assert c1["nome_banco"] == "Restaurante Sabia" and c1["similaridade"] == 100
    assert c1["motivo"] == "endereço diferente"
    assert c1["similaridade_endereco"] is not None and c1["endereco_banco"].startswith("Avenida Quinze")
    # listar não aplica nada
    assert repo.contacts(sabia) == [] and repo.contacts(oficina) == []

    html = (fixtures_dir / "sites" / "site_real_moderno.html").read_text(encoding="utf-8")

    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.host == "restaurantesabia.com.br":
            return httpx.Response(200, text=html if req.url.path == "/" else "<html><body>ok</body></html>")
        raise httpx.ConnectError("getaddrinfo failed")

    http = HttpClient("radar-leads/0.1 (teste)", transport=httpx.MockTransport(h), sleep=lambda s: None, tentativas=1)
    try:
        # confirmar: mescla no negócio do banco, reinspeciona e recalcula a nota
        r = confirmar(fake_cfg, c1["id"], http=http, con=con, out=lambda s: None)
        assert r["business_id"] == sabia and r["classe_site"] == "site_real" and r["score"] is not None
        b = repo.get_business(sabia)
        assert b["site_url"] == "https://restaurantesabia.com.br/" and set(repo.sources_of(sabia)) == {
            "cnpj_receita", "apify"}
        assert repo.source_payloads(sabia)["apify"]["casamento"] == {"camada": "confirmado", "similaridade": 100.0}
        assert "+5521900000019" in {c["valor"] for c in repo.contacts(sabia)}
        assert repo.latest_score(sabia)["run_id"] == r["run"]
        with pytest.raises(CandidatoInvalido, match="já está confirmado"):
            confirmar(fake_cfg, c1["id"], http=http, con=con, out=lambda s: None)

        # recusar: entra como negócio próprio, é inspecionado e pontuado; o do banco não muda
        r = recusar(fake_cfg, c2["id"], http=http, con=con, out=lambda s: None)
        novo = r["business_id"]
        assert novo != oficina and repo.sources_of(novo) == ["apify"] and r["classe_site"] == "sem_site"
        assert r["score"] is not None and repo.contacts(oficina) == []
        assert con.execute("SELECT COUNT(*) FROM businesses").fetchone()[0] == total + 1
    finally:
        http.close()

    # o par recusado não volta: nem na re-leitura, nem no recasar
    again = ingest(repo, r2, fake_cfg.dedupe)
    assert not again.candidato and again.business_id == novo
    previa = recasar(fake_cfg, RunOptions(cidade="Rio Bonito", uf="RJ"), dry_run=True, con=con, out=lambda s: None)
    assert previa["candidatos"] == [] and previa["desfeitos"] == []
    assert listar(con) == []
    assert {c["status"] for c in listar(con, None)} == {"confirmado", "recusado"}
    con.close()


def test_cli_optout_com_pais_le_telefone_local_e_vale_em_qualquer_pais(home):
    """D-048: o mesmo opt-out para o Brasil e fora dele; --pais só diz como ler um telefone sem DDI."""
    from radar_leads.cli import app
    from radar_leads.config import DedupeCfg
    from radar_leads.db import apply_migrations, connect
    from radar_leads.db.repo import Repo
    from radar_leads.ingest import ingest

    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0
    con = connect(home / "data" / "radar.db")
    apply_migrations(con)
    raw = RawBusiness(fonte="t", id_externo="1", nome="Barbearia Exemplo Lisboa", cidade="Lisboa", pais="PT",
                      telefones=["910 000 001"])
    bid = ingest(Repo(con), raw, DedupeCfg(), regiao_telefone="PT").business_id
    con.close()

    r = runner.invoke(app, ["optout", "910 000 001", "--pais", "PT"])
    assert r.exit_code == 0 and "telefone +351910000001" in r.output and "1 lead(s)" in r.output
    assert "já existia" in runner.invoke(app, ["optout", "+351 910 000 001"]).output  # com DDI, sem --pais
    assert runner.invoke(app, ["optout", "910 000 001", "--pais", "Portugal"]).exit_code == 2
    con = connect(home / "data" / "radar.db")
    assert Repo(con).get_business(bid) is not None
    status = con.execute("SELECT status FROM leads_status WHERE business_id = ?", (bid,)).fetchone()[0]
    con.close()
    assert status == "descartado"
