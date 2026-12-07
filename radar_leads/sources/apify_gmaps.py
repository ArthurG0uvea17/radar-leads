"""apify: actor Google Maps Scraper (compass~crawler-google-places), pay-per-event (D-024).

Fluxo de uma execução, sempre nesta ordem:
1. Lê a tabela de preços do actor (GET /acts/<actor>, grátis) e estima o custo. Preço em faixas por plano:
   usa o MAIOR preço (conservador), e o start conta `eventos_start_estimados` vezes (o spike cobrou 4 eventos de
   start numa execução: o start é cobrado por GB de memória). Se não reconhecer os eventos, não roda.
2. Estimativa acima de `aprovar_acima_usd` sem aprovação explícita: para (ApiError tipo "aprovacao").
3. Confere o uso do mês na conta (GET /users/me/limits) e o guard local (unidade "usd").
4. Dispara a execução com `maxTotalChargeUsd` (teto duro no Apify), sem retry automático.
5. Espera terminar, relê o custo real (`usageTotalUsd`) e registra no ledger.
Todos os extras pagos do actor (detalhes, reviews, imagens, contatos, redes, leads, concorrentes) ficam desligados.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from radar_leads.categorias import escolher_categoria, validar_pelo_maps
from radar_leads.http import RobotsBlocked
from radar_leads.models import RawBusiness, SearchQuery
from radar_leads.sources.base import CostModel, QuotaSpec, Source, register
from radar_leads.sources.erros import ApiError, classificar

log = logging.getLogger(__name__)

API_BASE = "https://api.apify.com/v2"
ACTOR = "compass~crawler-google-places"
TERMINAIS = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT", "TIMED_OUT"}

# Entrada mínima: só a listagem do Maps, sem nenhum add-on pago.
EXTRAS_DESLIGADOS: dict[str, Any] = {
    "scrapePlaceDetailPage": False,
    "maxReviews": 0,
    "maxImages": 0,
    "maxQuestions": 0,
    "scrapeContacts": False,
    "scrapeSocialMediaProfiles": {"facebooks": False, "instagrams": False, "youtubes": False, "tiktoks": False,
                                  "twitters": False},
    "maximumLeadsEnrichmentRecords": 0,
    "verifyLeadsEnrichmentEmails": False,
    "enableCompetitorAnalysis": False,
    "includeWebResults": False,
    "scrapeDirectories": False,
    "scrapeTableReservationProvider": False,
    "scrapeReviewsPersonalData": False,
}


@dataclass
class Estimativa:
    usd: float
    lugares: int
    preco_start: float
    preco_lugar: float
    evento_lugar: str
    eventos: dict[str, float] = field(default_factory=dict)  # todos os eventos (maior preço entre faixas)


@dataclass
class Execucao:
    run_id: str
    status: str
    custo_usd: float | None
    eventos_cobrados: dict[str, Any]
    itens: list[dict[str, Any]]
    estimativa: Estimativa


def _numeros(x: Any) -> list[float]:
    if isinstance(x, bool):
        return []
    if isinstance(x, int | float):
        return [float(x)]
    if isinstance(x, dict):
        return [n for v in x.values() for n in _numeros(v)]
    if isinstance(x, list):
        return [n for v in x for n in _numeros(v)]
    return []


def preco_evento(ev: dict[str, Any]) -> float | None:
    """Preço de um evento. Com faixas por plano, o maior (conservador)."""
    if isinstance(ev.get("eventPriceUsd"), int | float):
        return float(ev["eventPriceUsd"])
    tiers = ev.get("eventTieredPricingUsd")
    if tiers:
        nums = _numeros(tiers)
        return max(nums) if nums else None
    return None


def eventos_de_preco(actor: dict[str, Any]) -> dict[str, float]:
    infos = actor.get("pricingInfos") or []
    ppe = [i for i in infos if (i.get("pricingModel") or "").upper() == "PAY_PER_EVENT"]
    if not ppe:
        raise ApiError("apify", "outro", f"modelo de preço não reconhecido: {[i.get('pricingModel') for i in infos]}")
    atual = sorted(ppe, key=lambda i: str(i.get("startedAt") or ""))[-1]
    eventos = ((atual.get("pricingPerEvent") or {}).get("actorChargeEvents")) or {}
    out = {nome: p for nome, ev in eventos.items() if (p := preco_evento(ev or {})) is not None}
    if not out:
        raise ApiError("apify", "outro", "tabela de eventos de preço vazia ou em formato desconhecido")
    return out


def estimar(eventos: dict[str, float], lugares: int, starts: int = 1) -> Estimativa:
    start = next((k for k in eventos if "start" in k.lower()), None)
    lugar = next((k for k in eventos if "place" in k.lower() and "scraped" in k.lower()), None)
    if lugar is None:
        raise ApiError("apify", "outro", f"não identifiquei o evento por lugar entre {sorted(eventos)}; não rodei")
    p_start = eventos[start] if start else 0.0
    usd = round(max(1, starts) * p_start + lugares * eventos[lugar], 4)
    return Estimativa(usd=usd, lugares=lugares, preco_start=p_start, preco_lugar=eventos[lugar], evento_lugar=lugar,
                      eventos=eventos)


def item_para_raw(it: dict[str, Any], query: SearchQuery, categoria_busca: str | None, cfg: Any) -> RawBusiness | None:
    nome = (it.get("title") or it.get("name") or "").strip()
    pid = it.get("placeId") or it.get("cid") or it.get("url")
    if not nome or not pid:
        return None
    cats = [c for c in (it.get("categories") or []) if isinstance(c, str)]
    if it.get("categoryName") and it["categoryName"] not in cats:
        cats.insert(0, it["categoryName"])
    loc = it.get("location") or {}
    tel = it.get("phone") or it.get("phoneUnformatted")
    candidatas = [categoria_busca] if categoria_busca else list(query.categorias)
    padrao = escolher_categoria(candidatas, " ".join([nome, *cats]), cfg)
    categoria, decisao, base = validar_pelo_maps(cats, nome, padrao, cfg)  # D-038
    return RawBusiness(
        fonte="apify",
        id_externo=str(pid),
        nome=nome,
        categoria=categoria,
        cidade=it.get("city") or query.cidade,
        regiao=query.regiao,
        pais=(it.get("countryCode") or query.pais or "BR").upper(),
        endereco=it.get("address"),
        lat=loc.get("lat"),
        lon=loc.get("lng"),
        telefones=[tel] if tel else [],
        site_url=it.get("website"),
        avaliacao=it.get("totalScore"),
        num_avaliacoes=it.get("reviewsCount"),
        payload_resumido={"categorias_gmaps": cats, "fechado_permanente": it.get("permanentlyClosed"),
                          "fechado_temporario": it.get("temporarilyClosed"), "site_informado": it.get("website"),
                          "busca": it.get("searchString"), "nome_maps": nome,  # nome_maps: conferir casamentos
                          "categoria_maps": {"decisao": decisao, "base": base, "busca": padrao}},
    )


@register
class ApifyGoogleMapsSource(Source):
    name = "apify"
    cost_model = CostModel.USD
    requires_keys = ("APIFY_TOKEN",)
    free_quota = QuotaSpec("usd", "mes", 4.00, "teto definido pelo usuário (plano Free inclui US$ 5/mês)")

    def __init__(self, ctx: Any, *, sleep: Callable[[float], None] = time.sleep) -> None:
        super().__init__(ctx)
        self.base: str = str(self.opts.get("api_base", API_BASE)).rstrip("/")
        self.actor: str = str(self.opts.get("actor", ACTOR))
        self.respeitar_robots = bool(self.opts.get("respeitar_robots_txt", True))
        self.teto_execucao = float(self.opts.get("max_usd_por_execucao", 0.50))
        self.aprovar_acima = float(self.opts.get("aprovar_acima_usd", 0.50))
        self.idioma = str(self.opts.get("idioma", "pt-BR"))
        self.espera_max_s = float(self.opts.get("espera_max_s", 300))
        self.espera_custo_s = float(self.opts.get("espera_custo_estavel_s", 10))
        self.max_por_busca = int(self.opts.get("max_lugares_por_busca", 10))
        self.starts = int(self.opts.get("eventos_start_estimados", 4))
        self.ultima_execucao: str | None = None
        self._sleep = sleep

    # ---- HTTP -------------------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.secret('APIFY_TOKEN')}", "Accept": "application/json"}

    def _chamar(self, method: str, path: str, **kw: Any) -> Any:
        url = f"{self.base}/{path.lstrip('/')}"
        if self.respeitar_robots and not self.ctx.http.robots_permite(url):
            raise RobotsBlocked(f"robots.txt não permite {url}")
        resp = self.ctx.http.request(method, url, headers=self._headers(), respeitar_robots=False, tentativas=1,
                                     timeout=90, **kw)
        if resp.status_code >= 400:
            raise ApiError(self.name, classificar(resp.status_code, resp.text), resp.text[:400],
                           status=resp.status_code)
        return resp.json() if resp.content else {}

    # ---- consultas grátis ---------------------------------------------------------
    def eventos(self) -> dict[str, float]:
        return eventos_de_preco(self._chamar("GET", f"acts/{self.actor}").get("data") or {})

    def limites_conta(self) -> dict[str, Any]:
        d = self._chamar("GET", "users/me/limits").get("data") or {}
        return {"uso_mes_usd": (d.get("current") or {}).get("monthlyUsageUsd"),
                "max_mes_usd": (d.get("limits") or {}).get("maxMonthlyUsageUsd"),
                "ciclo": d.get("monthlyUsageCycle")}

    def estimar(self, lugares: int) -> Estimativa:
        return estimar(self.eventos(), lugares, self.starts)

    # ---- execução paga ------------------------------------------------------------
    def entrada(self, buscas: list[str], local: str, max_por_busca: int) -> dict[str, Any]:
        return {"searchStringsArray": buscas, "locationQuery": local, "maxCrawledPlacesPerSearch": max_por_busca,
                "language": self.idioma, **EXTRAS_DESLIGADOS}

    def executar(self, buscas: list[str], local: str, max_por_busca: int, *, aprovado: bool = False,
                 estimativa: Estimativa | None = None) -> Execucao:
        lugares = len(buscas) * max_por_busca
        est = estimativa or self.estimar(lugares)
        if est.usd > self.aprovar_acima and not aprovado:
            raise ApiError(self.name, "aprovacao",
                           f"custo estimado US$ {est.usd:.4f} > US$ {self.aprovar_acima:.2f}; precisa de OK explícito")
        teto = min(self.teto_execucao, self.ctx.guard.remaining(self.name, "usd"))
        if est.usd > teto:
            raise ApiError(self.name, "cota", f"estimativa US$ {est.usd:.4f} > saldo/teto da execução US$ {teto:.4f}")
        conta = self.limites_conta()
        if conta["uso_mes_usd"] is not None and conta["max_mes_usd"] is not None \
                and conta["uso_mes_usd"] + teto > conta["max_mes_usd"]:
            raise ApiError(self.name, "cobranca",
                           f"uso do mês na conta US$ {conta['uso_mes_usd']} + teto US$ {teto:.2f} "
                           f"> limite da conta US$ {conta['max_mes_usd']}")

        nota = f"{self.actor} buscas={buscas} local={local} max={max_por_busca} teto={teto:.2f}"
        with self.ctx.guard.spend(self.name, "usd", est.usd, custo_estimado=est.usd, nota=nota) as tx:
            try:
                run = self._chamar("POST", f"acts/{self.actor}/runs",
                                   params={"maxTotalChargeUsd": f"{teto:.2f}", "waitForFinish": 60},
                                   json=self.entrada(buscas, local, max_por_busca)).get("data") or {}
            except ApiError as e:
                if e.status is not None and 400 <= e.status < 500:
                    tx.cancel()  # recusado antes de criar a execução: nada foi cobrado
                raise
            run = self._aguardar(run)
            tx.nota_extra = f"execucao={run.get('id')}"
            self._sleep(self.espera_custo_s)  # o 1º custo após terminar pode ser preliminar (docs)
            run = self._chamar("GET", f"actor-runs/{run['id']}").get("data") or run
            custo = run.get("usageTotalUsd")
            tx.nota_extra = (f"execucao={run.get('id')} status={run.get('status')} "
                             f"eventos={run.get('chargedEventCounts') or {}}")
            if isinstance(custo, int | float):
                tx.set_real(float(custo), custo_real=float(custo))  # custo real cobrado, não a estimativa
        log.info("apify: execução terminada", extra={"execucao": run.get("id"), "status": run.get("status"),
                                                      "custo_usd": custo})
        self.ultima_execucao = run.get("id")
        itens: list[dict[str, Any]] = []
        if run.get("defaultDatasetId"):
            itens = self._chamar("GET", f"datasets/{run['defaultDatasetId']}/items",
                                 params={"clean": "true", "format": "json", "limit": lugares})
        return Execucao(run_id=str(run.get("id")), status=str(run.get("status")), custo_usd=custo,
                        eventos_cobrados=run.get("chargedEventCounts") or {}, itens=list(itens or []),
                        estimativa=est)

    def _aguardar(self, run: dict[str, Any]) -> dict[str, Any]:
        inicio = time.monotonic()
        while (run.get("status") or "").upper() not in TERMINAIS:
            if time.monotonic() - inicio > self.espera_max_s:
                log.warning("apify: execução passou do tempo máximo; abortando", extra={"run": run.get("id")})
                self._chamar("POST", f"actor-runs/{run['id']}/abort")
                run = self._chamar("GET", f"actor-runs/{run['id']}").get("data") or run
                break
            run = self._chamar("GET", f"actor-runs/{run['id']}", params={"waitForFinish": 60}).get("data") or run
        return run

    # ---- interface de fonte ---------------------------------------------------------
    def termo(self, categoria: str, idioma: str = "pt") -> str:
        """Termo da busca no Maps no idioma do país (`categorias.*.termos`, D-048); sem termo no idioma, o inglês;
        sem nenhum, a 1ª palavra da categoria."""
        cat = self.cfg.categorias[categoria]
        return cat.termos.get(idioma) or cat.termos.get("en") or (cat.palavras or [cat.rotulo])[0]

    def buscas(self, query: SearchQuery) -> tuple[list[str], list[str], str, int]:
        """(categorias, termos, local, lugares por termo): uma busca por categoria-alvo na cidade, com os termos no
        idioma do país e o país escrito como em `paises.*.nome` ("Rio Bonito, RJ, Brasil", "Lisboa, Portugal")."""
        cats = list(query.categorias)
        pais = self.cfg.pais(query.pais)
        local = ", ".join(p for p in (query.cidade, query.regiao, pais.nome or query.pais) if p)
        return cats, [self.termo(c, pais.idioma) for c in cats], local, query.limite or self.max_por_busca

    def discover(self, query: SearchQuery) -> Iterator[RawBusiness]:
        cats, termos, local, max_por = self.buscas(query)
        exe = self.executar(termos, local, max_por)
        por_termo = dict(zip(termos, cats, strict=True))
        for it in exe.itens:
            raw = item_para_raw(it, query, por_termo.get(it.get("searchString") or ""), self.cfg)
            if raw:
                yield raw

    def plano(self, query: SearchQuery) -> dict[str, Any]:
        """Dry-run: buscas, lugares e custo estimado. Só consultas grátis (tabela de preços e limites da conta);
        nada é executado nem cobrado."""
        _cats, termos, local, max_por = self.buscas(query)
        lugares = len(termos) * max_por
        saldo = self.ctx.guard.remaining(self.name, "usd")
        teto = min(self.teto_execucao, saldo)
        out: dict[str, Any] = {
            "buscas": [f"{t} @ {local}" for t in termos], "lugares_por_busca": max_por, "lugares_max": lugares,
            "teto_execucao_usd": round(teto, 4), "saldo_mes_ledger_usd": round(saldo, 4),
            "aprovacao_acima_usd": self.aprovar_acima,
        }
        try:
            est = self.estimar(lugares)
            out.update({
                "estimativa_usd": est.usd,
                "calculo": f"{self.starts} x start {est.preco_start:g} + {lugares} x {est.evento_lugar} "
                           f"{est.preco_lugar:g} (maior faixa)",
                "cabe_no_teto": est.usd <= teto, "precisa_aprovacao": est.usd > self.aprovar_acima,
            })
            conta = self.limites_conta()
            out["conta_apify"] = f"uso do mês US$ {conta['uso_mes_usd']} de US$ {conta['max_mes_usd']}"
        except Exception as e:  # sem estimativa: o run real também não roda (estimar falha antes do POST)
            out["estimativa_erro"] = f"{type(e).__name__}: {str(e)[:200]}"
        return out
