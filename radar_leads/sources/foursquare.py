"""foursquare: Places API nova (places-api.foursquare.com), só com campos "Pro" (D-023).

- Auth: `Authorization: Bearer <FOURSQUARE_API_KEY>` + `X-Places-Api-Version` (docs, 2025-06-17).
- tel, email e website são campos Pro. Campos Premium (rating, hours, photos...) tornam a chamada Premium,
  sem faixa grátis: são recusados aqui.
- Cada chamada passa pelo guard (unidade "requisicoes"), sem retry automático.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

from radar_leads.categorias import escolher_categoria
from radar_leads.http import RobotsBlocked
from radar_leads.models import RawBusiness, SearchQuery
from radar_leads.normalize.address import normalizar_cidade
from radar_leads.sources.base import CostModel, QuotaSpec, Source, register
from radar_leads.sources.erros import ApiError, classificar

log = logging.getLogger(__name__)

ENDPOINT = "https://places-api.foursquare.com/places/search"
VERSAO_API = "2025-06-17"
CAMPOS_PRO = ("fsq_place_id", "name", "categories", "location", "latitude", "longitude", "tel", "email",
              "website", "social_media", "chains", "date_closed")
CAMPOS_PREMIUM = frozenset({"attributes", "description", "hours", "hours_popular", "menu", "photos",
                            "place_actions", "popularity", "price", "rating", "stats", "tastes", "tips",
                            "veracity_rating"})


def distribuir(total: int, partes: int) -> list[int]:
    """Divide `total` resultados entre `partes` buscas: 20 em 6 -> [4, 4, 3, 3, 3, 3]."""
    if partes <= 0 or total <= 0:
        return [0] * max(partes, 0)
    base, resto = divmod(total, partes)
    return [base + (1 if i < resto else 0) for i in range(partes)]


def _rede(rede: str, valor: Any) -> str | None:
    if not valor or not isinstance(valor, str):
        return None
    v = valor.strip().lstrip("@")
    if v.startswith("http"):
        return v
    return {"instagram": f"https://instagram.com/{v}", "twitter": f"https://x.com/{v}"}.get(rede)


def resultado_para_raw(r: dict[str, Any], query: SearchQuery, categoria_busca: str | None,
                       cfg: Any) -> RawBusiness | None:
    nome = (r.get("name") or "").strip()
    pid = r.get("fsq_place_id") or r.get("fsq_id")
    if not nome or not pid:
        return None
    cats = [c.get("name") for c in (r.get("categories") or []) if c.get("name")]
    loc = r.get("location") or {}
    cidade = loc.get("locality") or query.cidade
    sm = r.get("social_media") or {}
    redes = {k: u for k, u in (("instagram", _rede("instagram", sm.get("instagram"))),
                               ("twitter", _rede("twitter", sm.get("twitter")))) if u}
    if sm.get("facebook_id"):
        redes["facebook"] = f"https://facebook.com/{sm['facebook_id']}"
    candidatas = [categoria_busca] if categoria_busca else list(query.categorias)
    return RawBusiness(
        fonte="foursquare",
        id_externo=str(pid),
        nome=nome,
        categoria=escolher_categoria(candidatas, " ".join([nome, *cats]), cfg),
        cidade=cidade,
        regiao=loc.get("region") or query.regiao,
        pais=(loc.get("country") or query.pais or "BR").upper(),
        endereco=loc.get("formatted_address") or loc.get("address"),
        lat=r.get("latitude"),
        lon=r.get("longitude"),
        telefones=[r["tel"]] if r.get("tel") else [],
        emails=[r["email"]] if r.get("email") else [],
        site_url=r.get("website"),
        redes=redes,
        payload_resumido={
            "categorias_fsq": cats,
            "redes_fsq": [c.get("name") for c in (r.get("chains") or []) if c.get("name")],
            "fora_da_cidade": normalizar_cidade(cidade) != normalizar_cidade(query.cidade),
            "fechado_em": r.get("date_closed"),
        },
    )


@register
class FoursquareSource(Source):
    name = "foursquare"
    cost_model = CostModel.PER_REQUEST
    requires_keys = ("FOURSQUARE_API_KEY",)
    free_quota = QuotaSpec("requisicoes", "mes", 500, "faixa grátis Pro: 500 pela tabela de preços (D-023)")

    def __init__(self, ctx: Any) -> None:
        super().__init__(ctx)
        self.endpoint: str = self.opts.get("endpoint", ENDPOINT)
        self.versao: str = str(self.opts.get("versao_api", VERSAO_API))
        self.respeitar_robots: bool = bool(self.opts.get("respeitar_robots_txt", True))
        self.pausa = float(self.opts.get("pausa_entre_consultas_s", 1))
        self.max_por_cidade = int(self.opts.get("max_resultados_por_cidade", 20))
        campos = [str(c) for c in self.opts.get("campos", CAMPOS_PRO)]
        premium = sorted(set(campos) & CAMPOS_PREMIUM)
        if premium:
            raise ValueError(f"foursquare: campos Premium não permitidos (cobrança sem faixa grátis): {premium}")
        self.campos = campos
        self.chamadas = 0

    def near(self, query: SearchQuery) -> str:
        partes = [query.cidade, query.regiao, self.cfg.pais(query.pais).nome or query.pais]  # D-048
        return ", ".join(p for p in partes if p)

    def buscar(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        if self.respeitar_robots and not self.ctx.http.robots_permite(self.endpoint):
            raise RobotsBlocked(f"robots.txt não permite {self.endpoint}")  # nada enviado, nada consumido
        key = self.secret("FOURSQUARE_API_KEY")
        nota = f"search near={params.get('near')} query={params.get('query')} limit={params.get('limit')}"
        with self.ctx.guard.spend(self.name, "requisicoes", 1, nota=nota):
            self.chamadas += 1
            resp = self.ctx.http.request(
                "GET", self.endpoint, params=params, respeitar_robots=False, intervalo=self.pausa, tentativas=1,
                headers={"Authorization": f"Bearer {key}", "X-Places-Api-Version": self.versao,
                         "Accept": "application/json"},
            )
        if resp.status_code != 200:
            raise ApiError(self.name, classificar(resp.status_code, resp.text), resp.text[:300],
                           status=resp.status_code)
        return list(resp.json().get("results") or [])

    def discover(self, query: SearchQuery, max_resultados: int | None = None) -> Iterator[RawBusiness]:
        total = max_resultados if max_resultados is not None else (query.limite or self.max_por_cidade)
        cats = list(query.categorias)
        for cat, n in zip(cats, distribuir(total, len(cats)), strict=True):
            if n <= 0:
                continue
            ccfg = self.cfg.categorias.get(cat)
            termo = (ccfg.palavras[0] if ccfg and ccfg.palavras else (ccfg.rotulo if ccfg else cat))
            if ccfg and query.pais != "BR":  # fora do Brasil, o termo no idioma do país (D-048)
                idioma = self.cfg.pais(query.pais).idioma
                termo = ccfg.termos.get(idioma) or ccfg.termos.get("en") or termo
            params = {"near": self.near(query), "query": termo, "limit": min(n, 50), "fields": ",".join(self.campos)}
            for r in self.buscar(params):
                raw = resultado_para_raw(r, query, cat, self.cfg)
                if raw:
                    yield raw

    def plano(self, query: SearchQuery) -> dict[str, Any]:
        n = sum(1 for x in distribuir(query.limite or self.max_por_cidade, len(query.categorias)) if x > 0)
        return {"requisicoes_max": n, "unidade": "requisicoes"}
