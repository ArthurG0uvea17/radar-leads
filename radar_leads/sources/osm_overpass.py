"""OpenStreetMap via Overpass API: POIs por categoria (tags) e município.

- Cota própria e conservadora no ledger (requisições/dia) + cache local com TTL.
- Telefone/site ausentes = "desconhecido", nunca "não tem" (o site_inspector trata a confiança).
- robots.txt do overpass-api.de: ver D-007 (`respeitar_robots_txt`).
- Servidor ocupado (429/502/503/504, "at capacity"): nova tentativa com espera exponencial (30 s, 60 s, 120 s;
  Retry-After quando vier), como o próprio Overpass pede. Cada tentativa conta 1 requisição no ledger (D-049).
- Fora do Brasil (D-048): o município é procurado dentro da área do país (ISO3166-1) e em mais níveis
  administrativos; com mais de um lugar com o mesmo nome, vale o de nível mais local.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from radar_leads.categorias import categorias_por_tags, escolher_categoria, tags_osm
from radar_leads.models import RawBusiness, SearchQuery
from radar_leads.normalize.address import montar_endereco, normalizar_cidade
from radar_leads.paises import normalizar_pais
from radar_leads.sources.base import CostModel, QuotaSpec, Source, register

log = logging.getLogger(__name__)

# Prefixo IBGE por UF (2 primeiros dígitos do código de município).
UF_IBGE = {
    "RO": "11", "AC": "12", "AM": "13", "RR": "14", "PA": "15", "AP": "16", "TO": "17", "MA": "21", "PI": "22",
    "CE": "23", "RN": "24", "PB": "25", "PE": "26", "AL": "27", "SE": "28", "BA": "29", "MG": "31", "ES": "32",
    "RJ": "33", "SP": "35", "PR": "41", "SC": "42", "RS": "43", "MS": "50", "MT": "51", "GO": "52", "DF": "53",
}
OCUPADO = frozenset({429, 502, 503, 504})  # servidor sem vaga ou fila cheia: vale tentar de novo, devagar
_TAGS_PAYLOAD = ("name", "amenity", "shop", "craft", "office", "cuisine", "hairdresser", "beauty",
                 "opening_hours", "website", "contact:website", "brand")


class OverpassError(RuntimeError):
    pass


class MunicipioNaoEncontrado(RuntimeError):
    pass


def _retry_after(resp: Any) -> float | None:
    try:
        return float(resp.headers.get("Retry-After"))
    except (TypeError, ValueError):
        return None


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def query_municipio(nome: str, admin_levels: list[str], pais: str | None = None) -> str:
    """Relação administrativa do município pelo nome. No Brasil, a consulta de sempre (o desempate é pelo IBGE);
    em outro país, só dentro da área do país (D-048)."""
    levels = "|".join(admin_levels)
    filtro = f'rel["boundary"="administrative"]["admin_level"~"^({levels})$"]["name"="{_esc(nome)}"];\n'
    if pais and pais.upper() != "BR":
        area = f'area["ISO3166-1"="{_esc(pais.upper())}"]["admin_level"="2"]->.pais;\n'
        filtro = area + filtro.replace("rel[", "rel(area.pais)[", 1)
    return "[out:json][timeout:60];\n" + filtro + "out tags center;"


def query_pois(area_id: int, tags: list[tuple[str, str]], timeout: int) -> str:
    linhas = "\n".join(f'  nwr["{_esc(k)}"="{_esc(v)}"](area.a);' for k, v in tags)
    return f"[out:json][timeout:{timeout}];\narea({area_id})->.a;\n(\n{linhas}\n);\nout tags center;"


def _nivel(r: dict[str, Any]) -> int:
    try:
        return int((r.get("tags") or {}).get("admin_level") or 0)
    except ValueError:
        return 0


LUGAR_MUNICIPIO = frozenset({"city", "town", "village", "municipality"})


def _com_sinal_de_municipio(rels: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fora do Brasil (D-049): primeiro as relações que se dizem lugar (`place=city|town|village|municipality`),
    depois as que têm `wikidata`; sem nenhum dos dois sinais, todas. Um limite sem sinal nenhum (ex.: a antiga cidade
    de Toronto, nível 8, sem área de busca) não ganha do município de verdade (nível 6, place=city)."""
    for sinal in (lambda t: t.get("place") in LUGAR_MUNICIPIO, lambda t: bool(t.get("wikidata"))):
        com = [r for r in rels if sinal(r.get("tags") or {})]
        if com:
            return com
    return rels


def escolher_relacao(elements: list[dict[str, Any]], uf: str | None, pais: str = "BR") -> dict[str, Any]:
    rels = [e for e in elements if e.get("type") == "relation"]
    if not rels:
        raise MunicipioNaoEncontrado("nenhuma relação administrativa com esse nome")
    if pais.upper() != "BR" and len(rels) > 1:  # D-048: distrito e município com o mesmo nome -> o mais local
        rels = _com_sinal_de_municipio(rels)
        mais_local = max(_nivel(r) for r in rels)
        rels = [r for r in rels if _nivel(r) == mais_local]
    if pais.upper() == "BR" and uf and uf.upper() in UF_IBGE:
        pref = UF_IBGE[uf.upper()]
        for r in rels:
            for k, v in (r.get("tags") or {}).items():
                if "ibge" in k.lower() and "geocod" in k.lower() and str(v).startswith(pref):
                    return r
    if len(rels) == 1:
        return rels[0]
    nomes = [f"{r['id']} ({(r.get('tags') or {}).get('name')})" for r in rels]
    raise MunicipioNaoEncontrado(
        "município ambíguo no OSM; defina osm_relation_id na cidade (busca.cidades ou agendamento.cidades). "
        "Candidatos: " + ", ".join(nomes)
    )


def _rede_url(rede: str, valor: str | None) -> str | None:
    if not valor:
        return None
    v = valor.strip()
    if v.startswith("http"):
        return v
    v = v.lstrip("@").strip("/")
    return f"https://{rede}.com/{v}" if v else None


def elemento_para_raw(el: dict[str, Any], query: SearchQuery, cfg: Any) -> RawBusiness | None:
    tags: dict[str, str] = el.get("tags") or {}
    nome = tags.get("name") or tags.get("brand")
    if not nome:
        return None
    centro = el.get("center") or {}
    lat = el.get("lat", centro.get("lat"))
    lon = el.get("lon", centro.get("lon"))
    telefones = [tags[k] for k in ("phone", "contact:phone", "mobile", "contact:mobile") if tags.get(k)]
    whatsapp = [tags[k] for k in ("contact:whatsapp", "whatsapp") if tags.get(k)]
    emails = [tags[k] for k in ("email", "contact:email") if tags.get(k)]
    site = tags.get("website") or tags.get("contact:website") or tags.get("url")
    redes = {
        "instagram": _rede_url("instagram", tags.get("contact:instagram") or tags.get("instagram")),
        "facebook": _rede_url("facebook", tags.get("contact:facebook") or tags.get("facebook")),
    }
    rua = " ".join(x for x in (tags.get("addr:street"), tags.get("addr:housenumber")) if x)
    endereco = montar_endereco(rua, tags.get("addr:suburb"), tags.get("addr:postcode"))
    candidatas = categorias_por_tags(tags, query.categorias, cfg)
    texto = " ".join([nome, tags.get("cuisine", ""), tags.get("hairdresser", ""), tags.get("beauty", ""),
                      tags.get("healthcare", "")])
    cidade_tag = tags.get("addr:city")
    cidade = cidade_tag if cidade_tag and normalizar_cidade(cidade_tag) == normalizar_cidade(query.cidade) \
        else query.cidade
    return RawBusiness(
        fonte="osm_overpass",
        id_externo=f"{el.get('type')}/{el.get('id')}",
        nome=nome,
        categoria=escolher_categoria(candidatas, texto, cfg),
        cidade=cidade,
        regiao=query.regiao,
        pais=query.pais,
        endereco=endereco,
        lat=lat,
        lon=lon,
        telefones=telefones,
        whatsapp=whatsapp,
        emails=emails,
        site_url=site,
        redes={k: v for k, v in redes.items() if v},
        payload_resumido={"tags": {k: tags[k] for k in _TAGS_PAYLOAD if k in tags}},
    )


@register
class OsmOverpassSource(Source):
    name = "osm_overpass"
    cost_model = CostModel.FREE_RATE_LIMITED
    requires_keys = ()
    free_quota = QuotaSpec("requisicoes", "dia", 200, "cota própria conservadora (política de uso do Overpass)")

    def __init__(self, ctx: Any, *, sleep: Callable[[float], None] = time.sleep) -> None:
        super().__init__(ctx)
        self._sleep = sleep
        self.tentativas_ocupado = max(1, int(self.opts.get("tentativas_ocupado", 4)))
        self.espera_ocupado_s = float(self.opts.get("espera_ocupado_s", 30))
        self.endpoint: str = self.opts.get("endpoint", "https://overpass-api.de/api/interpreter")
        self.respeitar_robots: bool = bool(self.opts.get("respeitar_robots_txt", True))
        self.timeout = int(self.opts.get("timeout_consulta_s", 90))
        self.pausa = float(self.opts.get("pausa_entre_consultas_s", 5))
        self.ttl_h = float(self.opts.get("cache_ttl_horas", 168))
        self.ttl_mun_h = float(self.opts.get("cache_municipio_ttl_horas", 720))
        self.admin_levels = [str(x) for x in self.opts.get("admin_levels", ["8"])]
        self.admin_levels_fora = [str(x) for x in self.opts.get("admin_levels_fora_do_br", ["4", "5", "6", "7", "8"])]
        self.cache_dir: Path = self.cfg.data_dir / "cache" / "overpass"

    # ---- cache --------------------------------------------------------------
    def _cache_path(self, q: str) -> Path:
        return self.cache_dir / (hashlib.sha256((self.endpoint + "\n" + q).encode()).hexdigest()[:32] + ".json")

    def _cache_get(self, q: str, ttl_h: float) -> dict[str, Any] | None:
        p = self._cache_path(q)
        if not p.exists():
            return None
        try:
            blob = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if time.time() - blob.get("ts", 0) > ttl_h * 3600:
            return None
        return blob["data"]

    def _cache_put(self, q: str, data: dict[str, Any]) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._cache_path(q).write_text(json.dumps({"ts": time.time(), "data": data}, ensure_ascii=False),
                                       encoding="utf-8")

    def _consultar(self, q: str, ttl_h: float) -> dict[str, Any]:
        cached = self._cache_get(q, ttl_h)
        if cached is not None:
            log.info("overpass: cache", extra={"fonte": self.name})
            return cached
        espera = self.espera_ocupado_s
        for tentativa in range(1, self.tentativas_ocupado + 1):
            with self.ctx.guard.spend(self.name, "requisicoes", 1):  # cada tentativa é uma requisição (D-049)
                resp = self.ctx.http.request(
                    "POST", self.endpoint, data={"data": q}, respeitar_robots=self.respeitar_robots,
                    intervalo=self.pausa, timeout=self.timeout + 30, tentativas=1,
                )
            if resp.status_code not in OCUPADO or tentativa == self.tentativas_ocupado:
                break
            pedida = _retry_after(resp)
            pausa = min(pedida if pedida is not None else espera, 600.0)
            log.warning("overpass ocupado (HTTP %s); tentativa %s de %s em %.0f s", resp.status_code, tentativa + 1,
                        self.tentativas_ocupado, pausa, extra={"fonte": self.name})
            self._sleep(pausa)
            espera *= 2
        if resp.status_code != 200:
            raise OverpassError(f"Overpass HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        if data.get("remark") and "error" in str(data.get("remark")).lower():
            raise OverpassError(f"Overpass: {data['remark'][:200]}")
        self._cache_put(q, data)
        return data

    # ---- interface ----------------------------------------------------------
    def niveis(self, pais: str) -> list[str]:
        """Níveis administrativos do município: `paises.<XX>.admin_levels`; senão, os do Brasil ou os de fora."""
        proprios = [str(x) for x in self.cfg.pais(pais).admin_levels]
        return proprios or (self.admin_levels if pais == "BR" else self.admin_levels_fora)

    def consulta_municipio(self, query: SearchQuery) -> str:
        return query_municipio(query.cidade, self.niveis(query.pais), query.pais)

    def area_id(self, query: SearchQuery) -> int:
        forcada = next((c.osm_relation_id for c in self.cfg.cidades_conhecidas
                        if normalizar_cidade(c.nome) == normalizar_cidade(query.cidade) and c.osm_relation_id
                        and normalizar_pais(c.pais, self.cfg.busca.pais) == query.pais), None)
        if forcada:
            return 3_600_000_000 + int(forcada)
        data = self._consultar(self.consulta_municipio(query), self.ttl_mun_h)
        rel = escolher_relacao(data.get("elements", []), query.regiao, query.pais)
        log.info("overpass: município resolvido", extra={"cidade": query.cidade, "relation": rel["id"]})
        return 3_600_000_000 + int(rel["id"])

    def discover(self, query: SearchQuery) -> Iterator[RawBusiness]:
        tags = tags_osm(query.categorias, self.cfg)
        if not tags:
            return
        area = self.area_id(query)
        data = self._consultar(query_pois(area, tags, self.timeout), self.ttl_h)
        if not data.get("elements"):  # D-049: área sem nenhum lugar quase sempre é o limite errado
            log.warning("overpass: nenhum lugar na área da relação %s (%s); confira o município ou fixe "
                        "osm_relation_id na cidade", area - 3_600_000_000, query.cidade, extra={"fonte": self.name})
        for el in data.get("elements", []):
            raw = elemento_para_raw(el, query, self.cfg)
            if raw:
                yield raw

    def plano(self, query: SearchQuery) -> dict[str, Any]:
        req = 0
        if not self._cache_get(self.consulta_municipio(query), self.ttl_mun_h):
            req += 1
        req += 1  # POIs (pode estar em cache, mas depende do area_id)
        return {"requisicoes_max": req, "unidade": "requisicoes"}
