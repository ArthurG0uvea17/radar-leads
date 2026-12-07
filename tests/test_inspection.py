from __future__ import annotations

import httpx
import pytest

from radar_leads.config import CotasCfg
from radar_leads.http import HttpClient
from radar_leads.inspection.classify import Evidencia, classificar, pagina_estacionada, rede_do_host
from radar_leads.inspection.crawler import SiteInspector
from radar_leads.inspection.extractors import extrair, rede_de_url
from radar_leads.inspection.tech import construtor_por_host, detectar
from radar_leads.inspection.whatsapp import NullNumberChecker, sinal_whatsapp
from radar_leads.quota import QuotaGuard, QuotaLedger


def _html(fixtures_dir, nome):
    return (fixtures_dir / "sites" / nome).read_text(encoding="utf-8")


# ---- extratores --------------------------------------------------------------


def test_extrai_site_moderno(fixtures_dir):
    ex = extrair(_html(fixtures_dir, "site_real_moderno.html"), "https://navalhadeouro.com.br/")
    assert ex.viewport_mobile
    assert ex.form_contato
    assert set(ex.analytics) >= {"ga4_gtag", "meta_pixel"}
    assert ex.whatsapp == ["5521900000024"]
    assert "+552120000002" in ex.telefones
    assert ex.emails == ["contato@navalhadeouro.com.br"]
    assert ex.redes == {"instagram": "https://instagram.com/navalhadeouro",
                        "facebook": "https://facebook.com/navalhadeouro"}
    # internos: contato/serviços priorizados; imagem e âncora fora
    assert ex.links_internos[0] == "https://navalhadeouro.com.br/contato"
    assert "https://navalhadeouro.com.br/servicos" in ex.links_internos[:2]
    assert not any(u.endswith(".jpg") for u in ex.links_internos)
    assert ex.titulo.startswith("Barbearia Navalha")


def test_extrai_contato_texto(fixtures_dir):
    ex = extrair(_html(fixtures_dir, "contato.html"), "https://navalhadeouro.com.br/contato")
    assert set(ex.telefones) == {"+552120000007", "+5521900000007"}
    assert ex.emails == ["agenda@navalhadeouro.com.br"]  # sem logo@2x.png e example.com
    assert ex.whatsapp == ["5521900000007"]
    assert ex.redes["tiktok"] == "https://tiktok.com/@navalhadeouro"


def test_form_de_busca_nao_conta_e_embed_conta():
    assert not extrair("<form role=search><input type=search name=q></form>", "https://x.com/").form_contato
    assert extrair('<iframe src="https://docs.google.com/forms/d/x"></iframe>', "https://x.com/").form_contato
    assert extrair("<form><input name='seu_email'></form>", "https://x.com/").form_contato


def test_html_vazio():
    ex = extrair("", "https://x.com/")
    assert ex.texto_len == 0 and not ex.viewport_mobile


@pytest.mark.parametrize(
    ("url", "esperado"),
    [
        ("https://www.instagram.com/barbearia.ze/", ("instagram", "https://instagram.com/barbearia.ze")),
        ("https://instagram.com/p/ABC123/", None),
        ("https://m.facebook.com/barbeariaze", ("facebook", "https://facebook.com/barbeariaze")),
        ("https://www.facebook.com/sharer.php?u=x", None),
        ("https://www.linkedin.com/company/acme/", ("linkedin", "https://linkedin.com/company/acme")),
        ("https://x.com/intent/tweet", None),
        ("https://site.com/instagram", None),
    ],
)
def test_rede_de_url(url, esperado):
    assert rede_de_url(url) == esperado


# ---- tecnologia --------------------------------------------------------------


def test_construtor_por_subdominio():
    assert construtor_por_host("belladonna.wixsite.com") == "wix"
    assert construtor_por_host("linktr.ee") == "linktree"
    assert construtor_por_host("sites.google.com") == "google_sites"
    assert construtor_por_host("padaria.com.br") is None
    assert construtor_por_host(None) is None


def test_detectar(fixtures_dir):
    wix = _html(fixtures_dir, "wix.html")
    assert detectar("bella.wixsite.com", wix) == detectar("bella.wixsite.com", "")  # host basta
    t = detectar("salaobelladonna.com.br", wix)
    assert t.nome == "wix" and t.construtor and not t.gratuito
    wp = detectar("oficinasaojose.com.br", _html(fixtures_dir, "wordpress_antigo.html"))
    assert wp.nome == "wordpress" and not wp.construtor
    assert detectar("x.com.br", "<html>nada</html>").nome is None
    assert detectar("x.com.br", "", {"x-wix-request-id": "1"}).nome == "wix"


# ---- classificação (função pura) --------------------------------------------


@pytest.mark.parametrize(
    ("ev", "classe", "conf"),
    [
        (Evidencia(), "sem_site", "baixa"),
        (Evidencia(fontes={"google_places"}), "sem_site", "alta"),
        (Evidencia(tem_redes=True), "so_rede_social", "baixa"),
        (Evidencia(url="https://instagram.com/x", rede_social="instagram"), "so_rede_social", "media"),
        (Evidencia(url="https://x.wixsite.com/a", status=200, texto_len=500, html_len=9000,
                   construtor_gratuito=True), "construtor_gratuito", "alta"),
        (Evidencia(url="https://a.com/", status=200, texto_len=500, html_len=9000), "site_real", "alta"),
        (Evidencia(url="https://a.com/", status=500), "site_quebrado", "alta"),
        (Evidencia(url="https://a.com/", erro="dns"), "site_quebrado", "alta"),
        (Evidencia(url="https://a.com/", erro="timeout"), "site_quebrado", "alta"),
        (Evidencia(url="https://a.com/", status=200, texto_len=40, html_len=300, estacionado=True),
         "site_quebrado", "alta"),
        (Evidencia(url="https://a.com/", status=200, texto_len=5, html_len=100), "site_quebrado", "alta"),
        (Evidencia(url="https://a.com/", origem_url="dominio_email", erro="dns"), "sem_site", "media"),
        (Evidencia(url="https://a.com/", origem_url="dominio_email", erro="dns", tem_redes=True),
         "so_rede_social", "media"),
        (Evidencia(url="https://a.com/", erro="robots"), "site_real", "baixa"),
    ],
)
def test_classificar(ev, classe, conf):
    assert classificar(ev) == (classe, conf)


def test_estacionado_e_redes(fixtures_dir):
    assert pagina_estacionada("This domain is for sale! Contact us")
    assert pagina_estacionada("Site em construção")
    assert not pagina_estacionada("Pizzaria. Em breve novos sabores! " + "x" * 500)
    assert rede_do_host("https://wa.me/5521900000024") == "whatsapp"
    assert rede_do_host("https://www.instagram.com/x") == "instagram"
    assert rede_do_host("https://padaria.com.br") is None


def test_sinal_whatsapp():
    assert sinal_whatsapp(["5521900000024"], []) == ("+5521900000024", "wa_me")
    assert sinal_whatsapp([], ["+552120000002", "+5521900000007"]) == ("+5521900000007", "celular_br")
    assert sinal_whatsapp([], ["+552120000002"]) == (None, None)
    assert NullNumberChecker().existe("+5521900000024") is None


# ---- crawler com rede mockada --------------------------------------------------


@pytest.fixture
def web(fixtures_dir):
    """Mini-internet: host -> {path: (status, html)}; robots padrão 404 (sem restrição)."""
    sites = {
        "navalhadeouro.com.br": {
            "/": (200, _html(fixtures_dir, "site_real_moderno.html")),
            "/contato": (200, _html(fixtures_dir, "contato.html")),
            "/servicos": (200, "<html><body><p>Corte R$ 40</p></body></html>"),
            "/blog/post-1": (200, "<html><body>post</body></html>"),
        },
        "bella.wixsite.com": {"/salao": (200, _html(fixtures_dir, "wix.html"))},
        "oficinasaojose.com.br": {"/": (200, _html(fixtures_dir, "wordpress_antigo.html"))},
        "pizzariabella.com.br": {"/": (200, _html(fixtures_dir, "estacionado.html"))},
        "fora.com.br": {"/": (500, "erro")},
        "privado.com.br": {"/robots.txt": (200, "User-agent: *\nDisallow: /"), "/": (200, "x")},
        "semssl.com.br": {"/": (200, _html(fixtures_dir, "wordpress_antigo.html"))},
    }
    log: list[str] = []
    n_ssl = [0]

    def handler(req: httpx.Request) -> httpx.Response:
        log.append(str(req.url))
        h, p = req.url.host, req.url.path
        if h in ("instagram.com", "www.instagram.com", "facebook.com", "www.facebook.com"):
            raise AssertionError("o inspector nunca deve acessar redes sociais")
        if h == "naoexiste.com.br":
            raise httpx.ConnectError("[Errno 11001] getaddrinfo failed")
        if h == "semssl.com.br" and req.url.scheme == "https":
            raise httpx.ConnectError("connection refused")
        if h == "certruim.com.br":
            n_ssl[0] += 1
            if n_ssl[0] == 1:  # 1ª conexão (cliente com verificação) falha no certificado
                raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
            return httpx.Response(404 if p == "/robots.txt" else 200, text=_html(fixtures_dir, "wix.html"))
        site = sites.get(h, {})
        if p == "/robots.txt" and p not in site:
            return httpx.Response(404)
        status, body = site.get(p, (404, "nao encontrado"))
        return httpx.Response(status, text=body, headers={"content-type": "text/html; charset=utf-8"})

    http = HttpClient("radar-leads/0.1 (teste)", transport=httpx.MockTransport(handler),
                      sleep=lambda s: None, tentativas=1)
    return http, log


def _insp(http, con=None, clock=None, limite=3000, paginas_internas=3):
    guard = None
    if con is not None:
        cotas = CotasCfg.model_validate({"margem": 0.1, "fontes": {"site_inspector": [
            {"unidade": "paginas", "periodo": "dia", "limite": limite}]}})
        guard = QuotaGuard(QuotaLedger(con, clock=clock), cotas)
    return SiteInspector(http, {"paginas_internas": paginas_internas, "intervalo_por_dominio_s": 0}, guard=guard)


def test_crawler_site_real(web, con, clock):
    http, _ = web
    r = _insp(http, con, clock).inspecionar(site_url="https://navalhadeouro.com.br/", fontes={"osm_overpass"})
    assert r.classe_site == "site_real" and r.confianca == "alta"
    assert r.ssl is True and r.mobile is True and r.form_contato is True
    assert r.whatsapp == "+5521900000024" and r.whatsapp_origem == "wa_me"
    assert {"contato@navalhadeouro.com.br", "agenda@navalhadeouro.com.br"} <= set(r.emails)
    assert {"instagram", "facebook", "tiktok"} <= set(r.redes)
    assert r.paginas == 4  # home + 3 internas
    assert con.execute("SELECT SUM(quantidade) FROM quota_events WHERE fonte='site_inspector'").fetchone()[0] == 4


def test_crawler_limite_de_paginas_internas(web):
    http, log = web
    r = _insp(http, paginas_internas=1).inspecionar(site_url="https://navalhadeouro.com.br/")
    assert r.paginas == 2
    assert "https://navalhadeouro.com.br/contato" in log


def test_crawler_construtor_gratuito(web):
    http, _ = web
    r = _insp(http).inspecionar(site_url="https://bella.wixsite.com/salao")
    assert r.classe_site == "construtor_gratuito" and r.tecnologia == "wix" and r.construtor
    assert r.whatsapp == "+5521900000008" and r.whatsapp_origem == "celular_br"


def test_crawler_wordpress_sem_mobile(web):
    http, _ = web
    r = _insp(http).inspecionar(site_url="https://oficinasaojose.com.br/")
    assert r.classe_site == "site_real" and r.tecnologia == "wordpress"
    assert r.mobile is False and r.form_contato is False


def test_crawler_site_estacionado_e_500_e_dns(web):
    http, _ = web
    assert _insp(http).inspecionar(site_url="https://pizzariabella.com.br/").classe_site == "site_quebrado"
    r500 = _insp(http).inspecionar(site_url="https://fora.com.br/")
    assert r500.classe_site == "site_quebrado" and r500.http_status == 500
    rdns = _insp(http).inspecionar(site_url="https://naoexiste.com.br/")
    assert rdns.classe_site == "site_quebrado"


def test_crawler_fallback_http_sem_ssl(web):
    http, _ = web
    r = _insp(http).inspecionar(site_url="https://semssl.com.br/")
    assert r.classe_site == "site_real" and r.ssl is False
    assert r.url_final.startswith("http://")


def test_crawler_certificado_invalido_inspeciona_sem_verificar(web):
    http, _ = web
    r = _insp(http).inspecionar(site_url="https://certruim.com.br/")
    assert r.classe_site == "site_real" and r.ssl is False and r.tecnologia == "wix"
    assert r.paginas == 2


def test_crawler_respeita_robots(web):
    http, log = web
    r = _insp(http).inspecionar(site_url="https://privado.com.br/")
    assert r.classe_site == "site_real" and r.confianca == "baixa" and r.erro == "robots"
    assert "https://privado.com.br/" not in log


def test_crawler_rede_social_nunca_acessada(web):
    http, log = web
    r = _insp(http).inspecionar(site_url="https://www.instagram.com/barbearia.ze/")
    assert r.classe_site == "so_rede_social"
    assert r.redes["instagram"] == "https://instagram.com/barbearia.ze"
    assert r.paginas == 0 and not log
    wa = _insp(http).inspecionar(site_url="https://wa.me/5521900000024")
    assert wa.whatsapp == "+5521900000024" and wa.classe_site == "so_rede_social"


def test_linktree_e_agenda_online_nunca_sao_site_proprio(web):
    from radar_leads.inspection.classify import nao_e_site_proprio, plataforma_do_host

    # D-033: classificação pura
    assert rede_do_host("https://linktr.ee/navalhadeouro") == "linktree"
    assert plataforma_do_host("https://agendeonline.salonsoft.com.br/navalha") == "salonsoft.com.br"
    assert plataforma_do_host("https://www.appbarber.com.br/download") == "appbarber.com.br"
    assert plataforma_do_host("https://salonsoftware.com.br/") is None  # só o domínio ou subdomínio dele
    assert classificar(Evidencia(url="https://booksy.com/x", plataforma="booksy.com")) == ("plataforma_agendamento",
                                                                                         "media")
    for url in ("https://instagram.com/navalha", "https://linktr.ee/navalha", "https://wa.me/5521900000024",
                "https://cashbarber.com.br/Navalha", "https://www.trinks.com/navalha"):
        assert nao_e_site_proprio(url), url
    assert not nao_e_site_proprio("https://navalhadeouro.com.br/") and not nao_e_site_proprio(None)

    # crawler: nada disso é visitado
    http, log = web
    r = _insp(http).inspecionar(site_url="https://cashbarber.com.br/Navalha")
    assert r.classe_site == "plataforma_agendamento" and r.redes["agendamento"] == "https://cashbarber.com.br/Navalha"
    lt = _insp(http).inspecionar(site_url="https://linktr.ee/navalhadeouro")
    assert lt.classe_site == "so_rede_social"
    assert r.paginas == 0 and lt.paginas == 0 and not log
    # agenda já conhecida e nenhum site: segue "plataforma", não "só rede social" nem "sem site"
    sem = _insp(http).inspecionar(site_url=None, redes={"agendamento": "https://booksy.com/navalha",
                                                        "instagram": "https://instagram.com/navalha"})
    assert sem.classe_site == "plataforma_agendamento"
    # e-mail no domínio de uma plataforma não vira palpite de site
    mail = _insp(http).inspecionar(site_url=None, emails=["navalha@appbarber.com.br"])
    assert mail.classe_site == "sem_site" and mail.url_testada is None and not log


def test_crawler_sem_url_usa_dominio_do_email(web):
    http, _ = web
    r = _insp(http).inspecionar(site_url=None, emails=["ze.exemplo@gmail.com", "contato@oficinasaojose.com.br"])
    assert r.classe_site == "site_real" and r.url_testada == "https://oficinasaojose.com.br/"
    r2 = _insp(http).inspecionar(site_url=None, emails=["contato@naoexiste.com.br"])
    assert (r2.classe_site, r2.confianca) == ("sem_site", "media")
    r3 = _insp(http).inspecionar(site_url=None, emails=["ze.exemplo@gmail.com"], telefones=["+5521900000024"])
    assert (r3.classe_site, r3.confianca) == ("sem_site", "baixa")
    assert r3.whatsapp_origem == "celular_br"


def test_crawler_para_quando_cota_de_paginas_acaba(web, con, clock):
    http, _ = web
    # limite 3 -> teto 2.7: home (1) + 1 interna (2); a 2ª interna estouraria
    r = _insp(http, con, clock, limite=3).inspecionar(site_url="https://navalhadeouro.com.br/")
    assert r.paginas == 2 and r.classe_site == "site_real"
