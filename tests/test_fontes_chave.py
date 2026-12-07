"""Foursquare, Apify e PageSpeed: chave só em header, só campos Pro, custo estimado antes, consumo no ledger."""

from __future__ import annotations

import json

import httpx
import pytest

from radar_leads.http import HttpClient, RobotsBlocked
from radar_leads.inspection.pagespeed import PageSpeedClient
from radar_leads.models import SearchQuery
from radar_leads.quota import QuotaGuard, QuotaLedger
from radar_leads.sources.apify_gmaps import ApifyGoogleMapsSource, estimar, eventos_de_preco, item_para_raw
from radar_leads.sources.base import SourceContext
from radar_leads.sources.erros import ApiError, classificar
from radar_leads.sources.foursquare import CAMPOS_PREMIUM, FoursquareSource, distribuir


def _http(handler) -> HttpClient:
    return HttpClient("radar-leads/0.1 (teste)", transport=httpx.MockTransport(handler), sleep=lambda s: None,
                      tentativas=3)


def _guard(con, cfg) -> QuotaGuard:
    return QuotaGuard(QuotaLedger(con), cfg.cotas)


def test_http_tentativas_1_nao_repete_chamada_paga():
    chamadas = []

    def h(req):
        chamadas.append(req)
        return httpx.Response(503)

    resp = _http(h).request("POST", "https://api.exemplo.com/x", respeitar_robots=False, tentativas=1)
    assert resp.status_code == 503 and len(chamadas) == 1


def test_classificar_erros():
    assert classificar(401, "") == "chave"
    assert classificar(402, "") == "cobranca"
    assert classificar(429, "") == "cota"
    assert classificar(400, '{"error": {"message": "API key not valid. Please pass a valid API key."}}') == "chave"
    assert classificar(403, '{"error": {"status": "PERMISSION_DENIED", "reason": "BILLING_DISABLED"}}') == "cobranca"
    assert classificar(403, '{"error": {"type": "not-enough-usage-to-run-paid-actor"}}') == "cobranca"
    assert classificar(500, "boom") == "outro"


# ---- Foursquare -------------------------------------------------------------------

def test_distribuir():
    assert distribuir(20, 6) == [4, 4, 3, 3, 3, 3]
    assert distribuir(5, 3) == [2, 2, 1]
    assert distribuir(2, 6) == [1, 1, 0, 0, 0, 0]


def test_foursquare_bearer_campos_pro_e_ledger(cfg, con, monkeypatch):
    monkeypatch.setenv("FOURSQUARE_API_KEY", "fsq_TESTE_SEGREDO")
    vistos = []

    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        vistos.append(req)
        termo = req.url.params["query"]
        return httpx.Response(200, json={"results": [{
            "fsq_place_id": f"id-{termo}", "name": f"{termo.title()} do Zé",
            "categories": [{"name": "Barbershop"}],
            "location": {"locality": "Rio Bonito", "region": "RJ", "country": "BR",
                         "formatted_address": "Rua X, 10, Rio Bonito"},
            "tel": "(21) 2000-0002", "website": "https://zebarbearia.com.br",
            "social_media": {"instagram": "zebarbearia"}, "chains": [],
        }]})

    guard = _guard(con, cfg)
    src = FoursquareSource(SourceContext(cfg, _http(h), guard))
    q = SearchQuery(cidade="Rio Bonito", regiao="RJ", categorias=["barbearia", "restaurante", "oficina_mecanica"])
    raws = list(src.discover(q, max_resultados=5))

    assert [int(r.url.params["limit"]) for r in vistos] == [2, 2, 1]
    r0 = vistos[0]
    assert r0.headers["authorization"] == "Bearer fsq_TESTE_SEGREDO"
    assert r0.headers["x-places-api-version"] == "2025-06-17"
    assert "SEGREDO" not in str(r0.url)
    campos = set(r0.url.params["fields"].split(","))
    assert {"tel", "website", "email"} <= campos and not campos & CAMPOS_PREMIUM
    assert r0.url.params["near"] == "Rio Bonito, RJ, Brasil" and r0.url.params["query"] == "barbearia"
    assert guard.ledger.consumed("foursquare", "requisicoes", "mes") == 3
    assert raws[0].categoria == "barbearia" and raws[0].telefones == ["(21) 2000-0002"]
    assert raws[0].redes["instagram"] == "https://instagram.com/zebarbearia"
    assert raws[0].payload_resumido["fora_da_cidade"] is False


def test_foursquare_chave_invalida_robots_e_premium(cfg, con, monkeypatch):
    monkeypatch.setenv("FOURSQUARE_API_KEY", "fsq_TESTE")
    guard = _guard(con, cfg)
    q = SearchQuery(cidade="Niterói", regiao="RJ", categorias=["barbearia"])

    def h401(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(401, json={"message": "Invalid request token."})

    with pytest.raises(ApiError) as e:
        list(FoursquareSource(SourceContext(cfg, _http(h401), guard)).discover(q, max_resultados=3))
    assert e.value.tipo == "chave" and e.value.status == 401
    assert guard.ledger.consumed("foursquare", "requisicoes", "mes") == 1  # conservador: a chamada saiu

    def hrobots(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /")
        raise AssertionError("não pode chamar a API bloqueada por robots")

    with pytest.raises(RobotsBlocked):
        list(FoursquareSource(SourceContext(cfg, _http(hrobots), guard)).discover(q, max_resultados=3))
    assert guard.ledger.consumed("foursquare", "requisicoes", "mes") == 1  # nada novo

    cfg.fontes["foursquare"]["campos"] = ["name", "tel", "rating"]
    with pytest.raises(ValueError, match="Premium"):
        FoursquareSource(SourceContext(cfg, _http(h401), guard))


# ---- Apify ------------------------------------------------------------------------

ACTOR_INFO = {"data": {"pricingInfos": [
    {"pricingModel": "PRICE_PER_DATASET_ITEM", "startedAt": "2024-01-01T00:00:00Z"},
    {"pricingModel": "PAY_PER_EVENT", "startedAt": "2025-03-01T00:00:00Z", "pricingPerEvent": {"actorChargeEvents": {
        "actor-start": {"eventTitle": "Actor start", "eventPriceUsd": 0.007},
        "place-scraped": {"eventTitle": "Place scraped", "eventTieredPricingUsd": {
            "FREE": {"tieredEventPriceUsd": 0.004}, "GOLD": {"tieredEventPriceUsd": 0.0021}}},
        "add-on-reviews": {"eventPriceUsd": 0.0005},
    }}},
]}}

ITENS = [
    {"title": "Barbearia do Zé", "categoryName": "Barbearia", "categories": ["Barbearia"], "phone": "(21) 90000-0024",
     "website": None, "address": "Rua X, 10 - Rio Bonito, RJ", "city": "Rio Bonito", "countryCode": "BR",
     "placeId": "ChIJ1", "totalScore": 4.8, "reviewsCount": 57, "location": {"lat": -22.7, "lng": -42.6},
     "searchString": "barbearia"},
    {"title": "Cantina da Vila", "categoryName": "Restaurante", "phone": None, "website": "https://cantina.com.br",
     "placeId": "ChIJ2", "city": "Rio Bonito", "searchString": "restaurante"},
]


def _apify_handler(registro, *, status_post=201, usage=0.046):
    def h(req):
        p = req.url.path
        if p == "/robots.txt":
            return httpx.Response(404)
        registro.append(req)
        if req.method == "GET" and p == "/v2/acts/compass~crawler-google-places":
            return httpx.Response(200, json=ACTOR_INFO)
        if p == "/v2/users/me/limits":
            return httpx.Response(200, json={"data": {"current": {"monthlyUsageUsd": 0.1},
                                                      "limits": {"maxMonthlyUsageUsd": 5}}})
        if req.method == "POST" and p.endswith("/runs"):
            if status_post >= 400:
                return httpx.Response(status_post, json={"error": {"type": "not-enough-usage-to-run-paid-actor"}})
            return httpx.Response(status_post, json={"data": {"id": "run1", "status": "RUNNING"}})
        if p == "/v2/actor-runs/run1":
            return httpx.Response(200, json={"data": {"id": "run1", "status": "SUCCEEDED", "usageTotalUsd": usage,
                                                      "defaultDatasetId": "ds1",
                                                      "chargedEventCounts": {"actor-start": 1, "place-scraped": 2}}})
        if p == "/v2/datasets/ds1/items":
            return httpx.Response(200, json=ITENS)
        return httpx.Response(404, json={"error": {"type": "record-not-found"}})
    return h


def test_apify_preco_conservador_e_estimativa():
    ev = eventos_de_preco(ACTOR_INFO["data"])
    assert ev["place-scraped"] == 0.004  # maior faixa (Free), não a do Gold
    est = estimar(ev, 10)
    assert est.usd == pytest.approx(0.047) and est.evento_lugar == "place-scraped"
    with pytest.raises(ApiError):
        estimar({"actor-start": 0.007, "outra-coisa": 0.1}, 10)


def test_apify_dry_run_mostra_buscas_lugares_e_custo_sem_executar(cfg, con, monkeypatch):
    monkeypatch.setenv("APIFY_TOKEN", "apify_api_TESTE")
    reqs: list[httpx.Request] = []
    src = ApifyGoogleMapsSource(SourceContext(cfg, _http(_apify_handler(reqs)), _guard(con, cfg)),
                                sleep=lambda s: None)
    q = SearchQuery(cidade="Rio Bonito", regiao="RJ", categorias=["barbearia", "hamburgueria", "oficina_mecanica"])
    pl = src.plano(q)
    assert pl["buscas"] == ["barbearia @ Rio Bonito, RJ, Brasil", "hamburgueria @ Rio Bonito, RJ, Brasil",
                            "oficina mecânica @ Rio Bonito, RJ, Brasil"]  # termos do config, uma busca por categoria
    assert pl["lugares_por_busca"] == 10 and pl["lugares_max"] == 30
    # conservador: maior faixa de preço e 4 eventos de start (o spike cobrou 4 numa execução)
    assert pl["estimativa_usd"] == pytest.approx(4 * 0.007 + 30 * 0.004)
    assert pl["teto_execucao_usd"] == 0.5 and pl["cabe_no_teto"] and not pl["precisa_aprovacao"]
    assert "conta_apify" in pl
    assert not any(r.method == "POST" for r in reqs)  # nada executado nem cobrado
    assert estimar(eventos_de_preco(ACTOR_INFO["data"]), 10, starts=4).usd == pytest.approx(0.068)


def test_site_da_fonte_que_e_rede_whatsapp_ou_agenda_nao_vira_site():
    from radar_leads.ingest import separar_site

    assert separar_site("https://instagram.com/navalha?utm_source=gmb") == \
        (None, {"instagram": "https://instagram.com/navalha"}, [])
    assert separar_site("https://linktr.ee/navalha")[0] is None
    assert separar_site("https://wa.me/5521900000024") == (None, {}, ["+5521900000024"])
    assert separar_site("https://agendeonline.salonsoft.com.br/navalha") == \
        (None, {"agendamento": "https://agendeonline.salonsoft.com.br/navalha"}, [])
    assert separar_site("https://navalha.com.br/") == ("https://navalha.com.br/", {}, [])
    assert separar_site(None) == (None, {}, [])


def test_apify_execucao_com_teto_custo_real_no_ledger(cfg, con, monkeypatch):
    monkeypatch.setenv("APIFY_TOKEN", "apify_api_TESTE_SEGREDO")
    reqs: list[httpx.Request] = []
    guard = _guard(con, cfg)
    src = ApifyGoogleMapsSource(SourceContext(cfg, _http(_apify_handler(reqs)), guard), sleep=lambda s: None)
    exe = src.executar(["barbearia", "restaurante"], "Rio Bonito, RJ, Brasil", 5)

    post = next(r for r in reqs if r.method == "POST")
    assert post.url.params["maxTotalChargeUsd"] == "0.50"
    entrada = json.loads(post.content)
    assert entrada["maxCrawledPlacesPerSearch"] == 5 and entrada["searchStringsArray"] == ["barbearia", "restaurante"]
    assert entrada["scrapePlaceDetailPage"] is False and entrada["maxReviews"] == 0
    assert entrada["scrapeContacts"] is False
    assert all(r.headers["authorization"] == "Bearer apify_api_TESTE_SEGREDO" for r in reqs)
    assert not any("SEGREDO" in str(r.url) for r in reqs)
    assert exe.custo_usd == 0.046 and exe.status == "SUCCEEDED" and len(exe.itens) == 2
    assert guard.ledger.consumed("apify", "usd", "mes") == pytest.approx(0.046)  # custo real, não o estimado
    ev = con.execute("SELECT custo_estimado, custo_real, nota FROM quota_events WHERE fonte = 'apify'").fetchone()
    assert ev["custo_real"] == pytest.approx(0.046) and ev["custo_estimado"] > 0
    assert "execucao=run1" in ev["nota"] and "status=SUCCEEDED" in ev["nota"]  # para conferir no painel
    assert src.ultima_execucao == "run1"

    q = SearchQuery(cidade="Rio Bonito", regiao="RJ", categorias=["barbearia", "restaurante"])
    raw = item_para_raw(ITENS[0], q, "barbearia", cfg)
    assert raw.categoria == "barbearia" and raw.avaliacao == 4.8 and raw.num_avaliacoes == 57


def test_apify_pede_aprovacao_e_cancela_quando_recusado(cfg, con, monkeypatch):
    monkeypatch.setenv("APIFY_TOKEN", "apify_api_TESTE")
    guard = _guard(con, cfg)

    reqs: list[httpx.Request] = []
    cfg.fontes["apify"]["aprovar_acima_usd"] = 0.01
    src = ApifyGoogleMapsSource(SourceContext(cfg, _http(_apify_handler(reqs)), guard), sleep=lambda s: None)
    with pytest.raises(ApiError) as e:
        src.executar(["barbearia"], "Rio Bonito, RJ, Brasil", 10)
    assert e.value.tipo == "aprovacao" and not any(r.method == "POST" for r in reqs)

    cfg.fontes["apify"]["aprovar_acima_usd"] = 0.50
    reqs2: list[httpx.Request] = []
    src2 = ApifyGoogleMapsSource(SourceContext(cfg, _http(_apify_handler(reqs2, status_post=402)), guard),
                                 sleep=lambda s: None)
    with pytest.raises(ApiError) as e2:
        src2.executar(["barbearia"], "Rio Bonito, RJ, Brasil", 10)
    assert e2.value.tipo == "cobranca"
    assert guard.ledger.consumed("apify", "usd", "mes") == 0  # recusado antes de rodar: nada cobrado


# ---- PageSpeed ----------------------------------------------------------------------

PSI_OK = {"id": "http://engenho.exemplo/", "lighthouseResult": {
    "finalDisplayedUrl": "http://engenho.exemplo/", "configSettings": {"formFactor": "mobile"},
    "categories": {"performance": {"score": 0.42}, "accessibility": {"score": 0.9},
                   "best-practices": {"score": 0.78}, "seo": {"score": 0.83}},
    "audits": {"largest-contentful-paint": {"displayValue": "6.1 s", "numericValue": 6100},
               "cumulative-layout-shift": {"displayValue": "0.02", "numericValue": 0.02}},
    "runWarnings": []}, "loadingExperience": {}}


def test_pagespeed_header_categorias_e_ledger(cfg, con, monkeypatch):
    monkeypatch.setenv("PAGESPEED_API_KEY", "AIzaTESTE_SEGREDO")
    vistos = []

    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        vistos.append(req)
        return httpx.Response(200, json=PSI_OK)

    guard = _guard(con, cfg)
    res = PageSpeedClient(_http(h), cfg, guard).analisar("http://engenho.exemplo/", "mobile")
    req = vistos[0]
    assert req.headers["x-goog-api-key"] == "AIzaTESTE_SEGREDO" and "SEGREDO" not in str(req.url)
    assert req.url.params["strategy"] == "MOBILE"
    assert req.url.params.get_list("category") == ["PERFORMANCE", "ACCESSIBILITY", "BEST_PRACTICES", "SEO"]
    assert res["notas"] == {"performance": 42, "accessibility": 90, "best-practices": 78, "seo": 83}
    assert res["metricas"]["largest-contentful-paint"]["valor"] == "6.1 s"
    assert guard.ledger.consumed("pagespeed", "requisicoes", "dia") == 1


@pytest.mark.parametrize(("status", "corpo", "tipo"), [
    (400, {"error": {"message": "API key not valid. Please pass a valid API key."}}, "chave"),
    (403, {"error": {"status": "PERMISSION_DENIED", "details": [{"reason": "BILLING_DISABLED"}]}}, "cobranca"),
    (429, {"error": {"status": "RESOURCE_EXHAUSTED"}}, "cota"),
])
def test_pagespeed_erros_classificados(cfg, con, monkeypatch, status, corpo, tipo):
    monkeypatch.setenv("PAGESPEED_API_KEY", "AIzaTESTE")

    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(status, json=corpo)

    with pytest.raises(ApiError) as e:
        PageSpeedClient(_http(h), cfg, _guard(con, cfg)).analisar("http://engenho.exemplo/")
    assert e.value.tipo == tipo


def test_pagespeed_respeita_robots_do_site(cfg, con, monkeypatch):
    monkeypatch.setenv("PAGESPEED_API_KEY", "AIzaTESTE")

    def h(req):
        if req.url.path == "/robots.txt":
            if req.url.host == "engenho.exemplo":
                return httpx.Response(200, text="User-agent: radar-leads\nDisallow: /")
            return httpx.Response(404)
        raise AssertionError("não pode chamar a API para um site que nos bloqueia")

    guard = _guard(con, cfg)
    with pytest.raises(RobotsBlocked):
        PageSpeedClient(_http(h), cfg, guard).analisar("http://engenho.exemplo/")
    assert guard.ledger.consumed("pagespeed", "requisicoes", "dia") == 0
