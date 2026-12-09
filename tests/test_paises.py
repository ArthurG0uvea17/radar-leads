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
from radar_leads.report.drafts import VARIANTES, _juntar, rascunho, variante_do_rascunho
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

def test_variante_do_rascunho_por_pais_e_queda_para_o_ingles():
    casos = {("pt", "BR"): "pt-BR", ("pt", "PT"): "pt-PT", ("en", "US"): "en-US", ("en", "CA"): "en-CA",
             ("en", "GB"): "en-GB", ("en", "IE"): "en", ("es", "ES"): "es-ES", ("es", "MX"): "es-ES",
             ("fr", "FR"): "en", ("de", "DE"): "en", ("fr", "CA"): "en-CA", ("it", "IT"): "en", (None, None): "en"}
    for (idioma, pais), esperada in casos.items():
        assert variante_do_rascunho(idioma, pais) == esperada, (idioma, pais)
    for codigo, v in VARIANTES.items():
        assert v.codigo == codigo and v.fechamento.endswith(f"{v.optout}."), codigo  # opt-out no fim, em todas


def _sem_site(cfg, nome, pais):
    lead = {"id": 1, "nome": nome, "categoria": "barbearia", "pais": pais}
    return lead, analisar(lead, {"classe_site": "sem_site", "confianca": "alta"}, {}, cfg)


def test_rascunho_fora_do_brasil_sem_a_cidade_do_remetente_e_no_idioma_do_pais(cfg):
    lead, a = _sem_site(cfg, "Barbearia Exemplo Lisboa", "PT")
    usado, texto = rascunho("pt", lead, a, ["apify"], REM)
    assert usado == "pt-PT"
    assert texto == ("Olá, tudo bem? Sou o Fulano. Pesquisei Barbearia Exemplo Lisboa no Google e não encontrei um "
                     "site. Faço sites simples, com marcações online e botão de contacto. Posso mostrar-vos uma ideia "
                     "rápida? Se preferirem não receber mensagens minhas, basta responder SAIR.")

    lead, a = _sem_site(cfg, "Barbería Ejemplo", "ES")
    usado, texto = rascunho("es", lead, a, ["apify"], REM)
    assert usado == "es-ES"
    assert texto == ("Hola, ¿qué tal? Soy Fulano. Busqué Barbería Ejemplo en Google y no encontré una página web. "
                     "Me dedico a hacer webs sencillas, con reserva de citas online y botón de contacto. ¿Puedo "
                     "enseñarles una idea rápida? Si prefieren no recibir mensajes míos, basta con responder BAJA.")

    lead, a = _sem_site(cfg, "Barber Example", "CA")
    usado, texto = rascunho("en", lead, a, ["osm_overpass"], REM)
    assert usado == "en-CA"
    assert texto == ("Hi, how are you? This is Fulano. I came across Barber Example on OpenStreetMap and couldn't "
                     "find a website. I build simple websites, with online booking. Could I show you a quick idea? "
                     "If you'd rather not get messages from me, just reply STOP.")
    lead, a = _sem_site(cfg, "Barber Example", "GB")
    assert rascunho("en", lead, a, ["apify"], REM)[1].startswith("Hi, hope you're well. This is Fulano. I looked up")
    lead, a = _sem_site(cfg, "Barber Example", "US")
    assert rascunho("en", lead, a, ["apify"], REM)[0] == "en-US"

    lead, a = _sem_site(cfg, "Barbier Exemple", "FR")  # francês ainda sem texto: inglês, sem a cidade do remetente
    usado, texto = rascunho("fr", lead, a, ["apify"], REM)
    assert usado == "en" and texto.startswith("Hi, how are you? This is Fulano. I looked up Barbier Exemple")

    lead, a = _sem_site(cfg, "Barbearia Exemplo Rio", "BR")  # no Brasil, a cidade do remetente continua
    usado, texto = rascunho("pt", lead, a, ["apify"], REM)
    assert usado == "pt-BR" and texto.startswith("Oi, tudo bem? Aqui é o Fulano, de Rio Bonito. Pesquisei")
    assert texto.endswith("é só responder SAIR.")


def test_localidade_do_remetente_no_exterior_vem_da_config_e_pode_ficar_vazia(cfg):
    com_exterior = RemetenteCfg(nome="Fulano", cidade="Rio Bonito", cidade_exterior="Niterói")
    lead, a = _sem_site(cfg, "Barbearia Exemplo Lisboa", "PT")
    assert rascunho("pt", lead, a, [], com_exterior)[1].startswith("Olá, tudo bem? Sou o Fulano, de Niterói. ")
    lead, a = _sem_site(cfg, "Barber Example", "CA")
    assert rascunho("en", lead, a, [], com_exterior)[1].startswith("Hi, how are you? This is Fulano, from Niterói. ")
    lead, a = _sem_site(cfg, "Barbearia Exemplo Rio", "BR")
    assert "de Rio Bonito." in rascunho("pt", lead, a, [], com_exterior)[1]
    # remetente de Portugal: a cidade entra nos rascunhos de Portugal e some nos do Brasil
    portugues = RemetenteCfg(nome="Fulano", cidade="Porto", pais="PT")
    lead, a = _sem_site(cfg, "Barbearia Exemplo Lisboa", "PT")
    assert rascunho("pt", lead, a, [], portugues)[1].startswith("Olá, tudo bem? Sou o Fulano, de Porto. ")
    lead, a = _sem_site(cfg, "Barbearia Exemplo Rio", "BR")
    assert rascunho("pt", lead, a, [], portugues)[1].startswith("Oi, tudo bem? Aqui é o Fulano. ")


def test_todas_as_variantes_seguem_as_regras_do_rascunho(cfg):
    """Um fato medido no máximo, opt-out no fim, WhatsApp só com link wa.me, nada de chave sem preencher."""
    cenarios = [
        {"classe_site": "sem_site", "confianca": "alta"},
        {"classe_site": "so_rede_social", "confianca": "alta",
         "redes": {"facebook": "https://facebook.com/x", "instagram": "https://instagram.com/x"}},
        {"classe_site": "site_quebrado", "confianca": "alta", "url_testada": "https://exemplo-quebrado.test",
         "erro": "dns"},
        {"classe_site": "site_quebrado", "confianca": "baixa", "url_testada": "https://exemplo-403.test",
         "http_status": 403},
        {"classe_site": "construtor_gratuito", "confianca": "alta", "url_testada": "https://x.wixsite.com/exemplo"},
        {"classe_site": "site_real", "confianca": "alta", "url_testada": "https://exemplo.test", "ssl": 0,
         "mobile": 1, "tempo_ms": 900},
        {"classe_site": "site_real", "confianca": "alta", "url_testada": "https://exemplo.test", "ssl": 1,
         "mobile": 1, "tempo_ms": 900, "whatsapp": "+351910000003", "whatsapp_origem": "wa_me", "form_contato": 0},
    ]
    for codigo, v in VARIANTES.items():
        for insp in cenarios:
            for cat in ("barbearia", "restaurante", "oficina_mecanica", None):
                lead = {"id": 1, "nome": "Negócio Exemplo", "categoria": cat, "pais": "PT",
                        "telefone_e164": "+351910000002"}
                a = analisar(lead, insp, {}, cfg)
                from radar_leads.report.drafts import montar_rascunho

                t = montar_rascunho(v, lead, a, ["apify"], REM)
                assert t.endswith(f"{v.optout}."), (codigo, insp, t)
                assert "{" not in t and "}" not in t and "Rio Bonito" not in t, (codigo, t)
                if insp.get("whatsapp_origem") != "wa_me":
                    assert "WhatsApp" not in t, (codigo, insp, t)
                assert "exemplo-403" not in t  # 403: nada sobre o site
                if insp.get("erro") == "dns":
                    assert "exemplo-quebrado.test" in t, (codigo, t)


def test_espanhol_troca_y_por_e_antes_de_som_de_i():
    assert _juntar(["Facebook", "Instagram"], "y") == "Facebook e Instagram"
    assert _juntar(["Instagram", "Facebook"], "y") == "Instagram y Facebook"
    assert _juntar(["Facebook", "hielo"], "y") == "Facebook y hielo"
    assert _juntar(["Facebook", "Instagram"], "and") == "Facebook and Instagram"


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
    assert por_id[pt]["privacidade"] == "ue" and por_id[pt]["idioma"] == "pt-PT"
    assert por_id[pt]["checar"] == ["email", "whatsapp", "telefone"]
    assert not por_id[pt]["tipo_nao_verificado"] and not por_id[pt]["avisos"]  # sem CNPJ fora do Brasil: sem aviso
    assert por_id[es]["idioma"] == "es-ES" and por_id[es]["idioma_sem_traducao"] is None
    assert por_id[br]["idioma"] == "pt-BR"
    assert por_id[br]["privacidade"] == "br" and por_id[br]["checar"] == []

    html, md, _ = gerar_relatorio(con, cfg, agora=datetime(2026, 12, 4, 9, 0))
    texto_md = md.read_text(encoding="utf-8")
    assert AVISO_JURIDICO in texto_md and "União Europeia · GDPR e ePrivacy" in texto_md
    assert "Brasil · LGPD" in texto_md
    assert f"- E-mail: ola@barbearia-exemplo.pt · ⚠ {CHECAR_REGRA_LOCAL}\n" in texto_md
    assert f"- Telefone: +351 910 000 001 · ⚠ {CHECAR_REGRA_LOCAL}\n" in texto_md
    assert "- Telefone: (21) 2000-0002\n" in texto_md  # Brasil: nenhum canal marcado
    assert "Rascunho (espanhol da Espanha):" in texto_md and "Rascunho (português de Portugal):" in texto_md
    assert "Rascunho (português do Brasil):" in texto_md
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
