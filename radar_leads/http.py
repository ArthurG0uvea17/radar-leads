"""Cliente HTTP único: UA identificável, robots.txt, rate limit por domínio, retry (tenacity).

- `request()`: chamadas de API (Overpass etc.). Robots opcional, conforme a política da fonte.
- `fetch()`: páginas web (site_inspector). Robots sempre checado, corpo limitado a `max_bytes`,
  erros classificados (dns, timeout, ssl, conexao, robots) em vez de exceção.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from tenacity import RetryCallState, Retrying, retry_if_exception, stop_after_attempt

log = logging.getLogger(__name__)

AGENTE_ROBOTS = "radar-leads"
_RETRY_STATUS = {429, 500, 502, 503, 504}
_CHARSET_META = re.compile(rb"<meta[^>]+charset=[\"']?([a-zA-Z0-9_\-]+)", re.I)


class RobotsBlocked(RuntimeError):
    pass


class _RetryableStatus(Exception):
    def __init__(self, resp: httpx.Response) -> None:
        super().__init__(f"HTTP {resp.status_code}")
        self.resp = resp
        ra = resp.headers.get("Retry-After", "")
        self.retry_after = float(ra) if ra.strip().isdigit() else None


@dataclass
class FetchResult:
    url: str
    url_final: str | None = None
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    text: str = ""
    elapsed_ms: int | None = None
    erro: str | None = None  # dns | timeout | ssl | conexao | robots | redirecionamento

    @property
    def ok(self) -> bool:
        return self.erro is None and self.status is not None and self.status < 400


def classificar_erro(exc: Exception) -> str:
    msg = str(exc).lower()
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.TooManyRedirects):
        return "redirecionamento"
    if "certificate" in msg or "ssl" in msg or "tls" in msg:
        return "ssl"
    if any(s in msg for s in ("getaddrinfo", "name or service not known", "nodename nor servname",
                              "11001", "no address associated", "name resolution")):
        return "dns"
    return "conexao"


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, _RetryableStatus):
        return True
    if isinstance(exc, httpx.TimeoutException):
        return True
    if isinstance(exc, httpx.TransportError):
        return classificar_erro(exc) == "conexao"
    return False


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


class HttpClient:
    def __init__(
        self,
        user_agent: str,
        *,
        timeout: float = 20,
        tentativas: int = 3,
        intervalo_por_dominio: float = 0.0,
        max_bytes: int = 1_500_000,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.user_agent = user_agent
        self.tentativas = max(1, tentativas)
        self.intervalo_padrao = intervalo_por_dominio
        self.max_bytes = max_bytes
        self._sleep = sleep
        self._mono = monotonic
        self._last: dict[str, float] = {}
        self._intervalos: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser] = {}
        headers = {
            "User-Agent": user_agent,
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        }
        self._client = httpx.Client(headers=headers, timeout=timeout, follow_redirects=True,
                                    transport=transport)
        self._insecure = httpx.Client(headers=headers, timeout=timeout, follow_redirects=True,
                                      transport=transport, verify=False)

    def close(self) -> None:
        self._client.close()
        self._insecure.close()

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *a: object) -> None:
        self.close()

    # ---- rate limit -------------------------------------------------------
    def set_intervalo(self, host: str, segundos: float) -> None:
        self._intervalos[host.lower()] = segundos

    def _throttle(self, url: str, intervalo: float | None) -> None:
        host = _host(url)
        gap = intervalo if intervalo is not None else self._intervalos.get(host, self.intervalo_padrao)
        last = self._last.get(host)
        if last is not None and gap > 0:
            espera = gap - (self._mono() - last)
            if espera > 0:
                self._sleep(espera)
        self._last[host] = self._mono()

    # ---- robots.txt -------------------------------------------------------
    def _robots_check(self, url: str, *, inseguro: bool = False) -> tuple[bool, str | None]:
        """(permitido, erro_de_rede). Com erro de rede, permitido=False e o erro vem classificado.

        Falhas de rede não são cacheadas (permite nova tentativa, por exemplo sem verificação SSL).
        """
        parts = urlsplit(url)
        origem = f"{parts.scheme}://{parts.netloc}"
        rp = self._robots.get(origem)
        if rp is None:
            rp = RobotFileParser()
            robots_url = origem + "/robots.txt"
            client = self._insecure if inseguro else self._client
            try:
                self._throttle(robots_url, None)
                resp = client.get(robots_url)
            except httpx.HTTPError as e:
                return False, classificar_erro(e)
            if resp.status_code >= 500:
                rp.disallow_all = True  # RFC 9309: erro do servidor = tudo bloqueado
            elif resp.status_code >= 400:
                rp.allow_all = True
            else:
                rp.parse(resp.text.splitlines())
            rp.modified()
            self._robots[origem] = rp
        return rp.can_fetch(AGENTE_ROBOTS, url), None

    def robots_permite(self, url: str) -> bool:
        """Conservador: robots inacessível por falha de rede = não permitido."""
        permitido, _ = self._robots_check(url)
        return permitido

    # ---- APIs -------------------------------------------------------------
    def request(
        self,
        method: str,
        url: str,
        *,
        respeitar_robots: bool = True,
        intervalo: float | None = None,
        tentativas: int | None = None,
        **kwargs: object,
    ) -> httpx.Response:
        """`tentativas=1` para chamadas pagas: um retry automático poderia cobrar duas vezes."""
        if respeitar_robots and not self.robots_permite(url):
            raise RobotsBlocked(f"robots.txt não permite {url}")

        def _do() -> httpx.Response:
            self._throttle(url, intervalo)
            resp = self._client.request(method, url, **kwargs)  # type: ignore[arg-type]
            if resp.status_code in _RETRY_STATUS:
                raise _RetryableStatus(resp)
            return resp

        try:
            return self._retrying(tentativas)(_do)
        except _RetryableStatus as e:
            return e.resp

    def _retrying(self, tentativas: int | None = None) -> Retrying:
        def _wait(state: RetryCallState) -> float:
            exc = state.outcome.exception() if state.outcome else None
            if isinstance(exc, _RetryableStatus) and exc.retry_after is not None:
                return min(exc.retry_after, 120.0)
            return min(2.0 ** state.attempt_number, 30.0)

        return Retrying(
            stop=stop_after_attempt(max(1, tentativas) if tentativas is not None else self.tentativas),
            wait=_wait,
            retry=retry_if_exception(_retryable),
            sleep=self._sleep,
            reraise=True,
        )

    # ---- páginas web --------------------------------------------------------
    def fetch(self, url: str, *, inseguro: bool = False, intervalo: float | None = None) -> FetchResult:
        """GET de página HTML com robots, throttle, retry e limite de bytes. Nunca levanta exceção HTTP."""
        res = FetchResult(url=url)
        permitido, erro_rede = self._robots_check(url, inseguro=inseguro)
        if erro_rede:
            res.erro = erro_rede  # host inacessível: o site também está
            return res
        if not permitido:
            res.erro = "robots"
            return res
        client = self._insecure if inseguro else self._client

        def _do() -> FetchResult:
            self._throttle(url, intervalo)
            t0 = self._mono()
            with client.stream("GET", url) as resp:
                if resp.status_code in _RETRY_STATUS:
                    resp.read()
                    raise _RetryableStatus(resp)
                body = bytearray()
                for chunk in resp.iter_bytes():
                    body.extend(chunk)
                    if len(body) >= self.max_bytes:
                        del body[self.max_bytes:]
                        break
                return FetchResult(
                    url=url,
                    url_final=str(resp.url),
                    status=resp.status_code,
                    headers={k.lower(): v for k, v in resp.headers.items()},
                    text=_decode(bytes(body), resp.charset_encoding),
                    elapsed_ms=int((self._mono() - t0) * 1000),
                )

        try:
            return self._retrying()(_do)
        except _RetryableStatus as e:
            res.status = e.resp.status_code
            res.url_final = str(e.resp.url)
            return res
        except httpx.HTTPError as e:
            res.erro = classificar_erro(e)
            return res


def _decode(body: bytes, charset: str | None) -> str:
    enc = charset
    if not enc:
        m = _CHARSET_META.search(body[:4096])
        enc = m.group(1).decode("ascii", "ignore") if m else "utf-8"
    try:
        return body.decode(enc, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")
