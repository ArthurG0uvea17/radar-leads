from __future__ import annotations

import httpx
import pytest

from radar_leads.http import HttpClient, RobotsBlocked, classificar_erro


class FakeTime:
    def __init__(self) -> None:
        self.t = 1000.0
        self.dormiu: list[float] = []

    def mono(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.dormiu.append(s)
        self.t += s


def make(handler, **kw):
    ft = FakeTime()
    c = HttpClient("radar-leads/0.1 (teste)", transport=httpx.MockTransport(handler),
                   sleep=ft.sleep, monotonic=ft.mono, **kw)
    return c, ft


def test_user_agent_identificavel():
    vistos = []

    def h(req):
        vistos.append(req.headers["user-agent"])
        return httpx.Response(200, text="User-agent: *\nAllow: /" if req.url.path == "/robots.txt" else "ok")

    c, _ = make(h)
    c.request("GET", "https://api.exemplo.com/x")
    assert all(v.startswith("radar-leads/") for v in vistos)


def test_robots_disallow_bloqueia_fetch_e_request():
    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /privado\n")
        return httpx.Response(200, text="<html>ok</html>")

    c, _ = make(h)
    assert c.fetch("https://site.com/privado/x").erro == "robots"
    assert c.fetch("https://site.com/publico").ok
    with pytest.raises(RobotsBlocked):
        c.request("GET", "https://site.com/privado/api")
    # API com robots desligado por política da fonte
    assert c.request("GET", "https://site.com/privado/api", respeitar_robots=False).status_code == 200


def test_robots_especifico_para_nosso_agente():
    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: radar-leads\nDisallow: /\n\nUser-agent: *\nAllow: /\n")
        return httpx.Response(200, text="ok")

    c, _ = make(h)
    assert c.fetch("https://site.com/").erro == "robots"


@pytest.mark.parametrize(("status", "permite"), [(404, True), (403, True), (500, False), (503, False)])
def test_robots_status(status, permite):
    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(status)
        return httpx.Response(200, text="ok")

    c, _ = make(h)
    assert c.robots_permite("https://site.com/pagina") is permite


def test_robots_inacessivel_bloqueia():
    def h(req):
        raise httpx.ConnectError("[Errno 11001] getaddrinfo failed")

    c, _ = make(h)
    assert c.robots_permite("https://naoexiste.com.br/") is False


def test_rate_limit_por_dominio():
    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="ok")

    c, ft = make(h, intervalo_por_dominio=2.0)
    c.fetch("https://a.com/1")
    c.fetch("https://a.com/2")
    assert ft.dormiu == [pytest.approx(2.0), pytest.approx(2.0)]  # robots->/1 e /1->/2 em a.com
    c.fetch("https://b.com/1")  # outro domínio: 1º acesso (robots) não espera; /1 espera o intervalo
    assert len(ft.dormiu) == 3


def test_retry_em_503_respeita_retry_after():
    chamadas = {"n": 0}

    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        chamadas["n"] += 1
        if chamadas["n"] < 3:
            return httpx.Response(503, headers={"Retry-After": "7"})
        return httpx.Response(200, text="ok")

    c, ft = make(h, tentativas=3)
    r = c.request("POST", "https://api.com/x", data={"q": "1"})
    assert r.status_code == 200 and chamadas["n"] == 3
    assert ft.dormiu.count(7.0) == 2


def test_retry_esgotado_devolve_ultima_resposta():
    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(429)

    c, _ = make(h, tentativas=2)
    assert c.request("GET", "https://api.com/x").status_code == 429
    assert c.fetch("https://api.com/y").status == 429


def test_erros_classificados_sem_excecao():
    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.host == "dns.com":
            raise httpx.ConnectError("[Errno 11001] getaddrinfo failed")
        if req.url.host == "ssl.com":
            raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
        raise httpx.ReadTimeout("timed out")

    c, _ = make(h, tentativas=2)
    # robots de dns.com/ssl.com falham -> bloqueio conservador; testamos a classificação direto
    assert classificar_erro(httpx.ConnectError("getaddrinfo failed")) == "dns"
    assert classificar_erro(httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED]")) == "ssl"
    assert classificar_erro(httpx.ReadTimeout("x")) == "timeout"
    assert classificar_erro(httpx.ConnectError("connection refused")) == "conexao"
    assert c.fetch("https://lento.com/").erro == "timeout"


def test_limite_de_bytes_e_charset():
    grande = "<html><body>" + ("á" * 5000) + "</body></html>"

    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.path == "/latin":
            return httpx.Response(200, content="<html><meta charset='iso-8859-1'>São</html>".encode("latin-1"))
        return httpx.Response(200, content=grande.encode("utf-8"), headers={"content-type": "text/html; charset=utf-8"})

    c, _ = make(h, max_bytes=1000)
    r = c.fetch("https://x.com/")
    assert r.ok and len(r.text.encode("utf-8")) <= 1100
    assert "São" in c.fetch("https://x.com/latin").text
