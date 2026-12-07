"""MEI e empresário individual: só o canal público do próprio negócio (D-044).

O CNPJ de MEI/EI é cadastro de pessoa física. Nome do dono, razão social, CNPJ, e-mail, telefone e endereço do
cadastro nunca saem no relatório, no CSV nem nos rascunhos. Aparece só o que o negócio publicou:
- nome: o do Google Maps ou do OSM;
- telefone: o que uma fonte do Maps ou o OSM trouxe (pode ser igual ao do cadastro: aí ele é público);
- WhatsApp: link do Maps, link wa.me no site público, ou celular público;
- redes sociais e site: os que o Maps ou o OSM trouxeram, e o que a inspeção achou no site público.
E-mail nunca aparece: o do CNPJ é cadastral e o do site não é canal da lista. Endereço e data de abertura também não.

Tudo que a inspeção achou fora do site público (ela recebe os telefones e e-mails do cadastro) fica de fora. A origem
também: as fontes mostradas, o "encontrei vocês ..." do rascunho, a oportunidade e a nota (com os motivos) usam só as
fontes públicas, então "tem e-mail" e "empresa aberta recentemente", que vêm do cadastro, não contam nem aparecem.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from radar_leads.config import Config
from radar_leads.db.repo import Repo
from radar_leads.inspection.classify import nao_e_site_proprio
from radar_leads.models import PESSOA_FISICA
from radar_leads.normalize.address import host
from radar_leads.normalize.names import limpar_nome_maps, nome_exibicao
from radar_leads.normalize.pessoa import parece_nome_de_pessoa
from radar_leads.normalize.phone import is_celular_br
from radar_leads.scoring import pontuar, sinais_de

AVISO_MEI = "negócio individual: use só o canal público do negócio"
ROTULO_TIPO_CNPJ = {"mei": "MEI", "empresario_individual": "empresário individual"}
_OUTRAS_FONTES_PUBLICAS = ("osm_overpass", "foursquare")
# Campos do negócio que vêm do cadastro e somem na visão pública.
_CADASTRAIS = ("razao_social", "cnpj", "email", "endereco", "lat", "lon", "data_abertura")


def nome_do_banco(nome: str | None, tipo: str | None, bid: int) -> str | None:
    """Nome do negócio do banco nas telas de candidatos e do recasar. MEI/EI: o nome do cadastro pode ser o do dono
    e não aparece (D-044)."""
    return f"({ROTULO_TIPO_CNPJ[tipo]} #{bid}, nome do cadastro oculto)" if tipo in ROTULO_TIPO_CNPJ else nome


def fontes_publicas(cfg: Config) -> frozenset[str]:
    """Fontes cujo dado o próprio negócio publicou: as do Google Maps e o OSM. CNPJ e inspeção não entram."""
    return frozenset(cfg.dedupe.fontes_mapa) | frozenset(_OUTRAS_FONTES_PUBLICAS)


def fontes_do_contato(c: dict[str, Any]) -> set[str]:
    return {f for f in (c.get("fontes") or c.get("fonte") or "").split(",") if f}


def e_pessoa_fisica(b: dict[str, Any]) -> bool:
    return b.get("tipo_pessoa") in PESSOA_FISICA


@dataclass(frozen=True)
class CanaisPublicos:
    nome: str | None = None
    nome_original: str | None = None  # como o Maps/OSM escreveu: o filtro de nome de pessoa olha este
    telefone: str | None = None
    whatsapp: str | None = None
    whatsapp_origem: str | None = None  # "wa_me" (link) ou "celular_br" (celular público)
    redes: dict[str, str] = field(default_factory=dict)
    site: str | None = None
    site_inspecionado: bool = False  # a última inspeção abriu o site público: o que ela achou lá é público

    def tipos(self) -> list[str]:
        """Canais por tipo: telefone, whatsapp, cada rede social e site."""
        return ([t for t, v in (("telefone", self.telefone), ("whatsapp", self.whatsapp)) if v]
                + sorted(self.redes) + (["site"] if self.site else []))

    @property
    def tem_canal(self) -> bool:
        return bool(self.tipos())


def nome_publico(repo: Repo, b: dict[str, Any], cfg: Config) -> tuple[str | None, str | None]:
    """(nome para exibir, nome como a fonte escreveu), só do Maps ou do OSM. Sem nenhum dos dois: (None, None)."""
    pub = fontes_publicas(cfg)
    payloads = repo.source_payloads(b["id"])
    nome_maps = next((str(p["nome_maps"]) for f, p in payloads.items() if f in pub and p.get("nome_maps")), None)
    nome_osm = next((str(p["tags"]["name"]) for f, p in payloads.items()
                     if f in pub and isinstance(p.get("tags"), dict) and p["tags"].get("name")), None)
    original = nome_maps or nome_osm
    origem = ((b.get("origem_campos") or {}).get("nome") or "").split(":")[0]
    if origem in pub and b.get("nome"):
        return str(b["nome"]), original or str(b["nome"])  # o nome gravado veio do Maps/OSM (sem a propaganda)
    if nome_maps:
        return nome_exibicao(limpar_nome_maps(nome_maps, b.get("cidade"))), nome_maps
    if nome_osm:
        return nome_exibicao(nome_osm), nome_osm
    return None, None


def canais_publicos(repo: Repo, b: dict[str, Any], insp: dict[str, Any] | None, cfg: Config) -> CanaisPublicos:
    insp = insp or {}
    pub = fontes_publicas(cfg)
    contatos = [c for c in repo.contacts(b["id"]) if fontes_do_contato(c) & pub]
    tels = [c["valor"] for c in contatos if c["tipo"] == "telefone"
            and repo.contact_usage("telefone", c["valor"]) < cfg.dedupe.telefone_compartilhado_min]  # contador
    sites = [c["valor"] for c in contatos if c["tipo"] == "site" and not nao_e_site_proprio(c["valor"])]
    site = b.get("site_url") if b.get("site_url") in sites else (sites[0] if sites else None)
    testada = insp.get("url_testada") or insp.get("url_final")
    inspecionado = bool(site and testada and host(testada) == host(site))
    redes: dict[str, str] = {}
    for c in contatos:
        if c["tipo"] == "rede" and ":" in c["valor"]:
            rede, _, url = c["valor"].partition(":")
            redes.setdefault(rede, url)
    if inspecionado:
        for rede, url in (insp.get("redes") or {}).items():
            if rede != "whatsapp" and url:
                redes.setdefault(rede, url)
    whats, origem = None, None
    links = [c["valor"] for c in contatos if c["tipo"] == "whatsapp"]
    if links:
        whats, origem = links[0], "wa_me"
    elif insp.get("whatsapp") and insp.get("whatsapp_origem") == "wa_me" and inspecionado:
        whats, origem = insp["whatsapp"], "wa_me"
    else:
        celular = next((t for t in tels if is_celular_br(t)), None)
        if celular:
            whats, origem = celular, "celular_br"
    nome, original = nome_publico(repo, b, cfg)
    return CanaisPublicos(nome=nome, nome_original=original,
                          telefone=b.get("telefone_e164") if b.get("telefone_e164") in tels else next(iter(tels), None),
                          whatsapp=whats, whatsapp_origem=origem, redes=redes, site=site,
                          site_inspecionado=inspecionado)


def visao_publica(b: dict[str, Any], insp: dict[str, Any] | None,
                  canais: CanaisPublicos) -> tuple[dict[str, Any], dict[str, Any]]:
    """O negócio e a inspeção só com o que é público. Tudo que sai do sistema sobre MEI/EI passa por aqui."""
    b_pub = {**b, **dict.fromkeys(_CADASTRAIS), "nome": canais.nome, "telefone_e164": canais.telefone,
             "site_url": canais.site, "redes": dict(canais.redes)}
    i_pub = dict(insp or {})
    if not canais.site_inspecionado:  # a inspeção não abriu o site público (ou ele não existe): o endereço some
        i_pub.update(url_testada=None, url_final=None)
    i_pub.update(whatsapp=canais.whatsapp, whatsapp_origem=canais.whatsapp_origem, redes=dict(canais.redes),
                 emails="[]", telefones="[]")
    return b_pub, i_pub


@dataclass(frozen=True)
class VisaoPublica:
    """Tudo que sai do sistema sobre um MEI/EI: negócio, inspeção, fontes e payloads só das fontes públicas."""

    negocio: dict[str, Any]
    inspecao: dict[str, Any]
    fontes: list[str]
    payloads: dict[str, dict[str, Any]]


def visao_publica_completa(repo: Repo, b: dict[str, Any], insp: dict[str, Any] | None, cfg: Config,
                           canais: CanaisPublicos | None = None) -> VisaoPublica:
    """A visão pública com a origem também separada: só as fontes públicas e a nota refeita só com o que é público
    (o e-mail e a data de abertura do cadastro não contam nem aparecem nos motivos)."""
    canais = canais or canais_publicos(repo, b, insp, cfg)
    b_pub, i_pub = visao_publica(b, insp, canais)
    pub = fontes_publicas(cfg)
    payloads = {f: p for f, p in repo.source_payloads(b["id"]).items() if f in pub}
    nota = pontuar(sinais_de(b_pub, i_pub, payloads), cfg)
    b_pub.update(score=nota.score, breakdown=nota.breakdown)
    return VisaoPublica(b_pub, i_pub, [f for f in repo.sources_of(b["id"]) if f in pub], payloads)


def lead_publico_de_mei(repo: Repo, b: dict[str, Any], cfg: Config) -> dict[str, Any] | None:
    """MEI/EI que pode entrar no relatório (D-044): chave ligada, nome do Maps/OSM, ao menos um canal público e nome
    que não parece de pessoa (D-039). Devolve o negócio na visão pública, com a nota pública; senão None (continua
    omitido)."""
    if not cfg.relatorio.mei_canal_publico:
        return None
    insp = repo.latest_inspection(b["id"])
    canais = canais_publicos(repo, b, insp, cfg)
    if not canais.nome or not canais.tem_canal:
        return None
    if any(parece_nome_de_pessoa(n, cfg.nome_de_pessoa) for n in {canais.nome, canais.nome_original} if n):
        return None
    return visao_publica_completa(repo, b, insp, cfg, canais).negocio
