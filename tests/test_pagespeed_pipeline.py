"""D-046: PageSpeed no pipeline, só para o site próprio no ar dos leads mais bem colocados. Alimenta a "reforma do
site" e não mexe na nota. Negócios, sites e números fictícios; a API é simulada (nenhuma chamada de verdade)."""

from __future__ import annotations

import httpx

from radar_leads.db.repo import Repo
from radar_leads.http import HttpClient
from radar_leads.ingest import ingest
from radar_leads.inspection.pagespeed import alvos, medir_topo
from radar_leads.models import InspectionResult, RawBusiness, ScoreResult
from radar_leads.quota import QuotaGuard, QuotaLedger
from radar_leads.report.builder import selecionar
from radar_leads.report.oportunidades import analisar, classificar

ENDPOINT_HOST = "pagespeedonline.googleapis.com"


def _psi(nota=0.34, lcp=6100.0, cls=0.31, tbt=900.0):
    return {"id": "https://x.exemplo/", "lighthouseResult": {
        "finalDisplayedUrl": "https://x.exemplo/", "configSettings": {"formFactor": "mobile"},
        "categories": {"performance": {"score": nota}, "accessibility": {"score": 0.9},
                       "best-practices": {"score": 0.8}, "seo": {"score": 0.9}},
        "audits": {"largest-contentful-paint": {"displayValue": "x", "numericValue": lcp},
                   "cumulative-layout-shift": {"displayValue": "x", "numericValue": cls},
                   "total-blocking-time": {"displayValue": "x", "numericValue": tbt}}},
        "loadingExperience": {}}


def _http(chamadas, *, resposta=None, bloqueado=None):
    def h(req):
        if req.url.path == "/robots.txt":
            if bloqueado and req.url.host == bloqueado:
                return httpx.Response(200, text="User-agent: *\nDisallow: /")
            return httpx.Response(404)
        assert req.url.host == ENDPOINT_HOST, "só a API do PageSpeed pode ser chamada"
        chamadas.append(req.url.params["url"])
        return resposta(req) if resposta else httpx.Response(200, json=_psi())

    return HttpClient("radar-leads/0.1 (teste)", transport=httpx.MockTransport(h), sleep=lambda s: None, tentativas=1)


NOMES = {1: "Cantina Bela Vista", 2: "Lanches do Zeca", 3: "Pastelaria Sol Nascente", 4: "Burger da Praça"}


def _lead(repo, cfg, n, *, classe="site_real", score=30.0):
    site = f"https://lanches{n}.exemplo/"
    bid = ingest(repo, RawBusiness(fonte="apify", id_externo=f"lugar{n}", nome=NOMES[n],
                                   categoria="hamburgueria", cidade="Rio Bonito", regiao="RJ",
                                   telefones=[f"(21) 2000-10{n:02d}"], site_url=site, avaliacao=4.0,
                                   num_avaliacoes=10), cfg.dedupe).business_id
    repo.add_inspection(bid, InspectionResult(classe_site=classe, url_testada=site,
                                              url_final=site if classe == "site_real" else None,
                                              ssl=True, mobile=True, tempo_ms=800))
    repo.add_score(bid, ScoreResult(score=score, breakdown={"categoria_alvo": score}, versao="v"), None)
    return bid


def _lead_de(con, cfg, bid):
    return next(x for x in selecionar(con, cfg, incluir_reportados=True, limite=1000).leads if x["id"] == bid)


def test_fila_so_com_site_proprio_no_ar_na_ordem_do_relatorio(cfg, con):
    repo = Repo(con)
    _lead(repo, cfg, 1, classe="sem_site", score=90)
    b = _lead(repo, cfg, 2, score=30)
    c = _lead(repo, cfg, 3, score=20)
    _lead(repo, cfg, 4, classe="site_quebrado", score=25)
    fila = alvos(con, cfg, 30)
    assert [(a.business_id, a.posicao, a.url) for a in fila] == [(b, 2, "https://lanches2.exemplo/"),
                                                                (c, 4, "https://lanches3.exemplo/")]
    assert [a.business_id for a in alvos(con, cfg, 1)] == [b]
    repo.add_pagespeed(b, "https://lanches2.exemplo/", None, erro="robots")  # medido (com erro) há pouco: espera
    res = medir_topo(con, cfg, _http([]), QuotaGuard(QuotaLedger(con), cfg.cotas), dry_run=True)
    assert [a.business_id for a in res.com_site] == [b, c] and [a.business_id for a in res.fila] == [c]


def test_mede_guarda_e_vira_reforma_do_site_sem_mexer_na_nota(cfg, con, monkeypatch):
    monkeypatch.setenv("PAGESPEED_API_KEY", "AIzaTESTE")
    repo = Repo(con)
    bid = _lead(repo, cfg, 2, score=30)
    antes = _lead_de(con, cfg, bid)
    assert antes["oportunidade_principal"] == "nenhuma" and antes["score"] == 30

    chamadas: list[str] = []
    guard = QuotaGuard(QuotaLedger(con), cfg.cotas)
    res = medir_topo(con, cfg, _http(chamadas), guard)
    assert chamadas == ["https://lanches2.exemplo/"] and res.chamadas == 1 and len(res.medidos) == 1
    assert guard.ledger.consumed("pagespeed", "requisicoes", "dia") == 1
    ps = repo.latest_pagespeed(bid)
    assert (ps["nota_desempenho"], ps["lcp_ms"], ps["cls"], ps["tbt_ms"], ps["erro"]) == (34, 6100, 0.31, 900, None)

    depois = _lead_de(con, cfg, bid)
    assert depois["score"] == antes["score"]  # a nota não muda
    assert depois["oportunidade_principal"] == "reforma_site"
    assert depois["oportunidade_motivo"] == (
        "site no ar, mas nota 34/100 de desempenho no celular (PageSpeed), conteúdo principal em 6,1 s no celular, "
        "página muda de lugar ao carregar (CLS 0,31) e 0,9 s sem responder ao carregar")
    r = depois["rascunho"]
    assert "Pesquisei Lanches do Zeca no Google e vi que o site demora para abrir no celular. Eu faço ajustes" in r
    assert "nota 34" not in r and "CLS" not in r and r.endswith("responder SAIR.")

    # medido há pouco: o próximo run não chama de novo
    assert medir_topo(con, cfg, _http(chamadas), guard).fila == [] and len(chamadas) == 1


def test_para_no_teto_por_run_e_na_cobranca_e_respeita_robots(cfg, con, monkeypatch):
    monkeypatch.setenv("PAGESPEED_API_KEY", "AIzaTESTE")
    repo = Repo(con)
    ids = [_lead(repo, cfg, n, score=40 - n) for n in (1, 2, 3, 4)]
    cfg.fontes["pagespeed"]["max_por_run"] = 2
    chamadas: list[str] = []
    guard = QuotaGuard(QuotaLedger(con), cfg.cotas)
    res = medir_topo(con, cfg, _http(chamadas, bloqueado="lanches1.exemplo"), guard)
    # o 1º bloqueia no robots.txt (sem chamar a API nem gastar cota), o 2º e o 3º são medidos, o 4º fica para depois
    assert [a.business_id for a, _ in res.falhas] == [ids[0]] and repo.latest_pagespeed(ids[0])["erro"] == "robots"
    assert [a.business_id for a in res.medidos] == ids[1:3] and res.chamadas == 2 and "teto de 2" in res.parou
    assert guard.ledger.consumed("pagespeed", "requisicoes", "dia") == 2

    def cobranca(req):
        return httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED",
                                                   "details": [{"reason": "BILLING_DISABLED"}]}})

    res = medir_topo(con, cfg, _http(chamadas, resposta=cobranca), guard)
    assert "cobrança" in res.parou and res.medidos == [] and repo.latest_pagespeed(ids[3]) is None


def test_so_conta_a_medicao_sem_erro_do_proprio_site_e_dentro_dos_limites_nao_e_problema(cfg):
    b = {"id": 1, "site_url": "https://lanches2.exemplo/"}
    insp = {"classe_site": "site_real", "url_final": "https://lanches2.exemplo/", "ssl": 1, "mobile": 1,
            "tempo_ms": 800}
    ruim = {"url": "https://lanches2.exemplo/", "nota_desempenho": 34, "lcp_ms": 6100.0, "cls": 0.31,
            "tbt_ms": 900.0, "erro": None}
    assert analisar(b, insp, {}, cfg, ruim).principal.tipo == "reforma_site"
    assert analisar(b, insp, {}, cfg, {**ruim, "url": "https://outro.exemplo/"}).fatos.nota_celular is None
    assert analisar(b, insp, {}, cfg, {**ruim, "erro": "NO_FCP"}).fatos.nota_celular is None
    bom = {**ruim, "nota_desempenho": 50, "lcp_ms": 4000.0, "cls": 0.25, "tbt_ms": 600.0}  # no limite: não é problema
    a = analisar(b, insp, {}, cfg, bom)
    assert a.fatos.nota_celular == 50 and a.principal.tipo == "nenhuma"
    cfg.oportunidades.reforma_site.pagespeed_nota_min = 60  # o limite vem do config
    assert classificar(analisar(b, insp, {}, cfg, bom).fatos, cfg).principal.tipo == "reforma_site"
    assert analisar(b, insp, {}, cfg, bom).fatos.nota_celular_baixa


def test_rascunho_em_ingles_cita_o_teste_e_o_stop(cfg):
    from radar_leads.report.drafts import rascunho_en

    b = {"id": 1, "site_url": "https://lanches2.exemplo/"}
    insp = {"classe_site": "site_real", "url_final": "https://lanches2.exemplo/", "ssl": 1, "mobile": 1}
    ps = {"url": "https://lanches2.exemplo/", "nota_desempenho": 34, "lcp_ms": 3000.0, "cls": 0.0, "tbt_ms": 0.0}
    texto = rascunho_en({"nome": "Exemplo Diner", "categoria": "hamburgueria"}, analisar(b, insp, {}, cfg, ps),
                        ["apify"], cfg.remetente)
    assert ("and saw that the website scored 34 out of 100 on Google's speed test on mobile."
            in texto and texto.endswith("just reply STOP."))
    # com HTTPS faltando também, o rascunho cita um fato só (D-052): o HTTPS vem antes da nota
    sem_https = rascunho_en({"nome": "Exemplo Diner", "categoria": "hamburgueria"},
                            analisar(b, {**insp, "ssl": 0}, {}, cfg, ps), ["apify"], cfg.remetente)
    assert "and saw that the website doesn't have the security padlock (HTTPS)." in sem_https
    assert "scored 34" not in sem_https


def test_pipeline_mede_depois_da_nota(cfg, con, monkeypatch):
    from radar_leads.pipeline import RunOptions, executar

    monkeypatch.setenv("PAGESPEED_API_KEY", "AIzaTESTE")
    cfg.fontes["site_inspector"]["enabled"] = False
    repo = Repo(con)
    bid = _lead(repo, cfg, 2, score=30)
    msgs: list[str] = []
    chamadas: list[str] = []
    res = executar(cfg, RunOptions(cidade="Rio Bonito", uf="RJ", gerar_relatorio=False), http=_http(chamadas),
                   con=con, out=msgs.append, fontes=lambda ctx: [])
    assert res.pagespeed == 1 and chamadas == ["https://lanches2.exemplo/"]
    assert any(m.startswith("PageSpeed: 1 leads do topo") for m in msgs)
    nota = repo.latest_score(bid)
    assert "pagespeed" not in str(nota["breakdown"]).lower()  # a nota não usa o PageSpeed


def test_desligado_nao_mede(cfg, con, monkeypatch):
    from radar_leads.pipeline import RunOptions, executar

    monkeypatch.setenv("PAGESPEED_API_KEY", "AIzaTESTE")
    cfg.fontes["site_inspector"]["enabled"] = False
    cfg.fontes["pagespeed"]["enabled"] = False
    _lead(Repo(con), cfg, 2)
    chamadas: list[str] = []
    res = executar(cfg, RunOptions(cidade="Rio Bonito", uf="RJ", gerar_relatorio=False), http=_http(chamadas),
                   con=con, out=lambda s: None, fontes=lambda ctx: [])
    assert res.pagespeed == 0 and chamadas == []
