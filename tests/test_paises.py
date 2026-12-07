"""País da busca (D-048): --pais, fontes por país, termos e rascunho por idioma, privacidade e opt-out global."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime

import httpx
import pytest

from radar_leads.cli import detectar_tipo_optout
from radar_leads.config import PerfilPrivacidadeCfg, RemetenteCfg
from radar_leads.db.repo import Repo
from radar_leads.http import HttpClient
from radar_leads.ingest import ingest
from radar_leads.models import InspectionResult, RawBusiness, ScoreResult, SearchQuery
from radar_leads.paises import fonte_roda_no_pais, normalizar_pais
from radar_leads.pipeline import RunOptions, executar, montar_queries
from radar_leads.quota import QuotaGuard, QuotaLedger
from radar_leads.recasar import _categoria_da_busca
from radar_leads.report.builder import AVISO_JURIDICO, CHECAR_REGRA_LOCAL, gerar_relatorio, selecionar
from radar_leads.report.drafts import IDIOMAS, idioma_do_rascunho, rascunho
from radar_leads.report.export import exportar_csv
from radar_leads.report.oportunidades import analisar
from radar_leads.sources.apify_gmaps import ApifyGoogleMapsSource
from radar_leads.sources.base import CostModel, Source, SourceContext
from radar_leads.sources.osm_overpass import MunicipioNaoEncontrado, escolher_relacao, query_municipio

REM = RemetenteCfg(nome="Fulano Sobrenome", cidade="Rio Bonito")


def _http() -> HttpClient:
    def h(req):
        raise httpx.ConnectError("sem rede nos testes")

    return HttpClient("radar-leads/0.1 (teste)", transport=httpx.MockTransport(h), sleep=lambda s: None,
                      tentativas=1)


# ---- país e consultas -------------------------------------------------------------------------------------------

def test_normalizar_pais():
    assert normalizar_pais("pt") == "PT" and normalizar_pais(" uk ") == "GB" and normalizar_pais(None) == "BR"
    for ruim in ("XX", "Portugal", "P"):
        with pytest.raises(ValueError, match="país desconhecido"):
            normalizar_pais(ruim)


def test_montar_queries_com_pais(cfg):
    (q, cid), = montar_queries(cfg, RunOptions(cidade="Lisboa", pais="pt"))
    assert (q.cidade, q.pais, q.regiao_telefone, cid.pais) == ("Lisboa", "PT", "PT", "PT")
    (q, _), = montar_queries(cfg, RunOptions(cidade="London", pais="UK"))
    assert q.pais == "GB" and q.regiao_telefone == "GB"
    (q, _), = montar_queries(cfg, RunOptions())  # sem --pais: o Brasil, como antes
    assert (q.cidade, q.pais, q.regiao_telefone) == ("Rio Bonito", "BR", "BR")
    with pytest.raises(ValueError, match="nenhuma cidade"):  # nenhuma cidade do config em PT
        montar_queries(cfg, RunOptions(pais="PT"))
    with pytest.raises(ValueError, match="país desconhecido"):
        montar_queries(cfg, RunOptions(cidade="Lisboa", pais="Portugal"))


def test_cnpj_nunca_roda_fora_do_brasil(cfg):
    with pytest.raises(ValueError, match="só roda no Brasil"):
        montar_queries(cfg, RunOptions(cidade="Lisboa", pais="PT", fonte="cnpj_receita"))
    fora = cfg.busca.fontes_fora_do_br
    assert fora == ["osm_overpass", "apify"]
    assert all(fonte_roda_no_pais(n, "BR", set(), fora) for n in ("cnpj_receita", "osm_overpass", "foursquare"))
    assert not fonte_roda_no_pais("cnpj_receita", "PT", set(), fora)
    assert not fonte_roda_no_pais("cnpj_receita", "PT", {"cnpj_receita", "osm_overpass"}, fora)
    assert fonte_roda_no_pais("osm_overpass", "PT", set(), fora) and fonte_roda_no_pais("apify", "US", set(), fora)
    assert not fonte_roda_no_pais("foursquare", "PT", set(), fora)  # fora do padrão de fora do Brasil
    assert fonte_roda_no_pais("foursquare", "PT", {"foursquare"}, fora)  # pedida pelo nome
    assert not fonte_roda_no_pais("apify", "PT", {"osm_overpass"}, fora)


class _FakeCnpj(Source):
    name = "cnpj_receita"
    cost_model = CostModel.FREE

    def discover(self, query: SearchQuery) -> Iterator[RawBusiness]:  # pragma: no cover - não pode rodar
        raise AssertionError("o cnpj_receita rodou fora do Brasil")


class _FakeOsm(Source):
    name = "osm_overpass"
    cost_model = CostModel.FREE

    def discover(self, query: SearchQuery) -> Iterator[RawBusiness]:
        yield RawBusiness(fonte=self.name, id_externo="node/1", nome="Barbearia Exemplo Lisboa", cidade=query.cidade,
                          pais=query.pais, categoria="barbearia", telefones=["910 000 001"])


def test_executar_fora_do_brasil_pula_o_cnpj_e_le_telefone_local(cfg, con):
    cfg.fontes["site_inspector"]["enabled"] = False
    cfg.fontes["pagespeed"]["enabled"] = False
    res = executar(cfg, RunOptions(cidade="Lisboa", pais="PT", gerar_relatorio=False), http=_http(), con=con,
                   out=lambda s: None, fontes=lambda ctx: [_FakeCnpj(ctx), _FakeOsm(ctx)])
    assert res.erros == [] and res.novos == 1 and "cnpj_receita" not in {k for k, v in res.por_fonte.items()
                                                                        if v["lidos"]}
    b = Repo(con).get_business(1)
    assert b["pais"] == "PT" and b["telefone_e164"] == "+351910000001"  # telefone local lido com a região de PT


def test_dry_run_fora_do_brasil_mostra_idioma_privacidade_e_fontes(cfg):
    linhas: list[str] = []
    executar(cfg, RunOptions(cidade="Lisboa", pais="PT", dry_run=True), out=linhas.append)
    texto = "\n".join(linhas)
    assert "Lisboa/- (PT) | idioma: pt | privacidade: União Europeia" in texto
    assert "fonte osm_overpass (Lisboa)" in texto and "fonte cnpj_receita" not in texto


# ---- termos por idioma e local da busca --------------------------------------------------------------------------

def test_todas_as_categorias_tem_termos_nos_cinco_idiomas(cfg):
    for nome, cat in cfg.categorias.items():
        assert set(cat.termos) >= {"pt", "en", "es", "fr", "de"}, nome


def test_apify_busca_no_idioma_e_com_o_nome_do_pais(cfg, con):
    src = ApifyGoogleMapsSource(SourceContext(cfg, _http(), QuotaGuard(QuotaLedger(con), cfg.cotas)),
                                sleep=lambda s: None)

    def busca(cidade, pais, regiao=None):
        _c, termos, local, _n = src.buscas(SearchQuery(cidade=cidade, regiao=regiao, pais=pais,
                                                       categorias=["barbearia", "oficina_mecanica"]))
        return termos, local

    assert busca("Rio Bonito", "BR", "RJ") == (["barbearia", "oficina mecânica"], "Rio Bonito, RJ, Brasil")
    assert busca("Lisboa", "PT") == (["barbearia", "oficina mecânica"], "Lisboa, Portugal")
    assert busca("Madrid", "ES") == (["barbería", "taller mecánico"], "Madrid, Spain")
    assert busca("Lyon", "FR") == (["barbier", "garage automobile"], "Lyon, France")
    assert busca("Berlin", "DE") == (["Barbier", "Autowerkstatt"], "Berlin, Germany")
    assert busca("Springfield", "US", "IL") == (["barber shop", "auto repair shop"], "Springfield, IL, United States")
    assert busca("Milano", "IT")[0] == ["barber shop", "auto repair shop"]  # sem termos em italiano: inglês
    assert busca("Tokyo", "JP")[1] == "Tokyo, JP"  # país fora da tabela: o próprio código


def test_recasar_acha_a_categoria_pelo_termo_em_qualquer_idioma(cfg):
    assert _categoria_da_busca(cfg, "apify", {"busca": "salão de beleza"}, None) == "salao_beleza"
    assert _categoria_da_busca(cfg, "apify", {"busca": "barber shop"}, None) == "barbearia"
    assert _categoria_da_busca(cfg, "apify", {"busca": "Autowerkstatt"}, None) == "oficina_mecanica"
    assert _categoria_da_busca(cfg, "apify", {"busca": "outra coisa"}, "restaurante") == "restaurante"


# ---- OSM fora do Brasil -----------------------------------------------------------------------------------------

def test_osm_procura_o_municipio_dentro_do_pais():
    br = query_municipio("Rio Bonito", ["8"], "BR")
    assert br == query_municipio("Rio Bonito", ["8"])  # Brasil: a mesma consulta de antes (mesmo cache)
    assert "area[" not in br
    pt = query_municipio("Lisboa", ["4", "5", "6", "7", "8"], "PT")
    assert 'area["ISO3166-1"="PT"]["admin_level"="2"]->.pais;' in pt
    assert 'rel(area.pais)["boundary"="administrative"]["admin_level"~"^(4|5|6|7|8)$"]["name"="Lisboa"]' in pt


def test_osm_fora_do_brasil_fica_com_o_nivel_mais_local():
    distrito = {"type": "relation", "id": 1, "tags": {"name": "Lisboa", "admin_level": "6"}}
    municipio = {"type": "relation", "id": 2, "tags": {"name": "Lisboa", "admin_level": "7"}}
    assert escolher_relacao([distrito, municipio], None, "PT")["id"] == 2
    outra = {"type": "relation", "id": 3, "tags": {"name": "Springfield", "admin_level": "8"}}
    mais_uma = {"type": "relation", "id": 4, "tags": {"name": "Springfield", "admin_level": "8"}}
    with pytest.raises(MunicipioNaoEncontrado, match="osm_relation_id"):
        escolher_relacao([outra, mais_uma], "IL", "US")  # mesmo nível: ambíguo, sem adivinhar


# ---- rascunho por idioma ----------------------------------------------------------------------------------------

def test_idiomas_do_rascunho_e_queda_para_o_ingles():
    assert {"pt", "en", "es", "fr", "de"} <= set(IDIOMAS)
    assert IDIOMAS["es"] is None and IDIOMAS["fr"] is None and IDIOMAS["de"] is None  # estrutura pronta, sem texto
    assert idioma_do_rascunho("pt") == "pt" and idioma_do_rascunho("en") == "en"
    for sem_texto in ("es", "fr", "de", "it", None):
        assert idioma_do_rascunho(sem_texto) == "en"
    for codigo, idioma in IDIOMAS.items():
        if idioma:
            assert idioma.fechamento.endswith(f"{idioma.optout}."), codigo  # opt-out no fim, em todo idioma


def test_rascunho_sem_traducao_sai_em_ingles(cfg):
    lead = {"id": 1, "nome": "Barbería Ejemplo", "categoria": "barbearia"}
    a = analisar(lead, {"classe_site": "sem_site", "confianca": "alta"}, {}, cfg)
    usado, texto = rascunho("es", lead, a, ["apify"], REM)
    assert usado == "en" and texto.startswith("Hi, how are you? This is Fulano, from Rio Bonito.")
    assert texto.endswith("just reply STOP.")
    usado, texto = rascunho("pt", lead, a, ["apify"], REM)
    assert usado == "pt" and texto.endswith("é só responder SAIR.")


# ---- privacidade por país ---------------------------------------------------------------------------------------

def test_perfil_de_privacidade_por_pais(cfg):
    perfis = {p: cfg.perfil_privacidade(p)[0] for p in ("BR", "PT", "ES", "FR", "DE", "IT", "GB", "UK", "US", "CA",
                                                          "JP", "CH")}
    assert perfis == {"BR": "br", "PT": "ue", "ES": "ue", "FR": "ue", "DE": "ue", "IT": "ue", "GB": "uk", "UK": "uk",
                      "US": "us", "CA": "ca", "JP": "outros", "CH": "outros"}
    assert cfg.perfil_privacidade("BR")[1].canais_checar == []
    assert "email" in cfg.perfil_privacidade("PT")[1].canais_checar
    assert "email" not in cfg.perfil_privacidade("US")[1].canais_checar  # CAN-SPAM: identificação e opt-out
    with pytest.raises(ValueError, match="canal desconhecido"):
        PerfilPrivacidadeCfg(rotulo="x", aviso="x", canais_checar=["fax"])


def _negocio(repo, nome, *, pais, cidade, tel, email=None, idx=1, score=60.0):
    r = ingest(repo, RawBusiness(fonte="osm_overpass", id_externo=f"node/{idx}", nome=nome, cidade=cidade, pais=pais,
                                 categoria="barbearia", telefones=[tel], emails=[email] if email else []),
               _dedupe(), regiao_telefone=pais)
    repo.add_inspection(r.business_id, InspectionResult(classe_site="sem_site", confianca="media"))
    repo.add_score(r.business_id, ScoreResult(score=score, breakdown={"sem_site": score}, versao="v"), None)
    return r.business_id


def _dedupe():
    from radar_leads.config import DedupeCfg

    return DedupeCfg()


def test_relatorio_mostra_aviso_do_pais_e_marca_os_canais(con, cfg, tmp_path):
    repo = Repo(con)
    pt = _negocio(repo, "Barbearia Exemplo Lisboa", pais="PT", cidade="Lisboa", tel="910 000 001",
                  email="ola@barbearia-exemplo.pt", idx=1, score=70)
    es = _negocio(repo, "Barbería Ejemplo", pais="ES", cidade="Madrid", tel="+34 600 000 001", idx=2, score=65)
    br = _negocio(repo, "Barbearia Exemplo Rio", pais="BR", cidade="Rio Bonito", tel="(21) 2000-0002", idx=3)
    sel = selecionar(con, cfg)
    por_id = {lead["id"]: lead for lead in sel.leads}
    assert set(por_id) == {pt, es, br}
    assert por_id[pt]["privacidade"] == "ue" and por_id[pt]["idioma"] == "pt"
    assert por_id[pt]["checar"] == ["email", "whatsapp", "telefone"]
    assert not por_id[pt]["tipo_nao_verificado"] and not por_id[pt]["avisos"]  # sem CNPJ fora do Brasil: sem aviso
    assert por_id[es]["idioma"] == "en" and por_id[es]["idioma_sem_traducao"] == "espanhol"
    assert por_id[br]["privacidade"] == "br" and por_id[br]["checar"] == []

    html, md, _ = gerar_relatorio(con, cfg, agora=datetime(2026, 12, 4, 9, 0))
    texto_md = md.read_text(encoding="utf-8")
    assert AVISO_JURIDICO in texto_md and "União Europeia · GDPR e ePrivacy" in texto_md
    assert "Brasil · LGPD" in texto_md
    assert f"- E-mail: ola@barbearia-exemplo.pt · ⚠ {CHECAR_REGRA_LOCAL}\n" in texto_md
    assert f"- Telefone: +351 910 000 001 · ⚠ {CHECAR_REGRA_LOCAL}\n" in texto_md
    assert "- Telefone: (21) 2000-0002\n" in texto_md  # Brasil: nenhum canal marcado
    assert "Rascunho (inglês; espanhol ainda sem tradução):" in texto_md
    texto_html = html.read_text(encoding="utf-8")
    assert texto_html.count(f'<span class="checar">{CHECAR_REGRA_LOCAL}</span>') == 3  # PT: e-mail, tel.; ES: tel.

    destino = tmp_path / "leads.csv"
    exportar_csv(con, cfg, destino)
    csv_txt = destino.read_text(encoding="utf-8-sig")
    assert "privacidade;checar_regra_local" in csv_txt.splitlines()[0]
    assert ";União Europeia · GDPR e ePrivacy;email,whatsapp,telefone" in csv_txt
    assert any(linha.endswith(";Brasil · LGPD;") for linha in csv_txt.splitlines())  # Brasil: nenhum canal


# ---- opt-out global ---------------------------------------------------------------------------------------------

def test_optout_vale_em_qualquer_pais(con, cfg):
    repo = Repo(con)
    _negocio(repo, "Barbearia Exemplo Lisboa", pais="PT", cidade="Lisboa", tel="910 000 001", idx=1)
    _negocio(repo, "Barber Example London", pais="GB", cidade="London", tel="020 7946 0018",
             email="hello@barber-example.co.uk", idx=2)
    _negocio(repo, "Barbearia Exemplo Rio", pais="BR", cidade="Rio Bonito", tel="(21) 2000-0002", idx=3)
    assert len(selecionar(con, cfg, incluir_reportados=True).leads) == 3

    assert detectar_tipo_optout("910 000 001", "PT") == ("telefone", "+351910000001")
    assert detectar_tipo_optout("+351 910 000 001") == ("telefone", "+351910000001")  # com DDI, sem --pais
    assert detectar_tipo_optout("12345678000190")[0] == "cnpj"  # 14 dígitos só viram CNPJ no Brasil
    with pytest.raises(ValueError):
        detectar_tipo_optout("12345678000190", "PT")
    repo.add_suppression(*detectar_tipo_optout("910 000 001", "PT"))
    repo.add_suppression(*detectar_tipo_optout("hello@barber-example.co.uk"))
    repo.add_suppression(*detectar_tipo_optout("(21) 2000-0002"))
    sel = selecionar(con, cfg, incluir_reportados=True)
    assert sel.leads == [] and sel.suprimidos == 3
