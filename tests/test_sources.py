from __future__ import annotations

import json
import zipfile
from urllib.parse import unquote_plus

import httpx
import pytest

from radar_leads.config import CotasCfg
from radar_leads.http import HttpClient, RobotsBlocked
from radar_leads.models import SearchQuery
from radar_leads.quota import QuotaExceeded, QuotaGuard, QuotaLedger
from radar_leads.sources.base import SourceContext, build_sources
from radar_leads.sources.cnpj_receita.source import CnpjReceitaSource
from radar_leads.sources.cnpj_receita.sync import (
    ArquivosFaltando,
    LayoutMudou,
    inferir_versao,
    recorte_mais_recente,
    sincronizar,
)
from radar_leads.sources.osm_overpass import (
    MunicipioNaoEncontrado,
    OsmOverpassSource,
    OverpassError,
    elemento_para_raw,
    escolher_relacao,
    query_municipio,
    query_pois,
)

Q = SearchQuery(cidade="Rio Bonito", regiao="RJ", categorias=["barbearia", "salao_beleza", "restaurante",
                                                               "hamburgueria", "oficina_mecanica", "clinica_estetica"])


def _ctx(cfg, con, handler, clock=None, limite=200):
    cotas = CotasCfg.model_validate({"margem": 0.1, "fontes": {
        "osm_overpass": [{"unidade": "requisicoes", "periodo": "dia", "limite": limite}]}})
    http = HttpClient("radar-leads/0.1 (teste)", transport=httpx.MockTransport(handler), sleep=lambda s: None,
                      tentativas=1)
    return SourceContext(cfg=cfg, http=http, guard=QuotaGuard(QuotaLedger(con, clock=clock) if clock
                                                              else QuotaLedger(con), cotas))


# ---- OSM ----------------------------------------------------------------------

REL = {"elements": [
    {"type": "relation", "id": 111, "tags": {"name": "Rio Bonito", "IBGE:GEOCODIGO": "4121000"}},
    {"type": "relation", "id": 222, "tags": {"name": "Rio Bonito", "IBGE:GEOCODIGO": "3304300"}},
]}
POIS = {"elements": [
    {"type": "node", "id": 1, "lat": -22.7, "lon": -42.6, "tags": {
        "name": "Barbearia do Zé", "shop": "hairdresser", "hairdresser": "barber", "phone": "+55 21 2000-0002",
        "contact:whatsapp": "+55 21 90000-0024", "contact:instagram": "@barbeariadoze",
        "addr:street": "Rua Dr. Matta", "addr:housenumber": "10", "addr:city": "Rio Bonito"}},
    {"type": "way", "id": 2, "center": {"lat": -22.71, "lon": -42.61}, "tags": {
        "name": "Studio Bella", "shop": "hairdresser", "website": "https://studiobella.com.br"}},
    {"type": "node", "id": 3, "lat": -22.7, "lon": -42.6, "tags": {"name": "Estética Pele Exemplo", "shop": "beauty"}},
    {"type": "node", "id": 4, "lat": -22.7, "lon": -42.6, "tags": {"amenity": "restaurant"}},  # sem nome
    {"type": "node", "id": 5, "lat": -22.7, "lon": -42.6, "tags": {"name": "Brasa Burger", "amenity": "fast_food",
                                                                    "cuisine": "burger"}},
]}


def test_queries_overpass():
    q = query_municipio('Rio "Bonito"', ["8"])
    assert '["name"="Rio \\"Bonito\\""]' in q and '"admin_level"~"^(8)$"' in q
    p = query_pois(3600000222, [("shop", "hairdresser"), ("amenity", "restaurant")], 90)
    assert "area(3600000222)->.a;" in p and 'nwr["shop"="hairdresser"](area.a);' in p


def test_escolher_relacao_por_uf():
    assert escolher_relacao(REL["elements"], "RJ")["id"] == 222
    assert escolher_relacao(REL["elements"][:1], "RJ")["id"] == 111  # único candidato
    with pytest.raises(MunicipioNaoEncontrado):
        escolher_relacao(REL["elements"], None)
    with pytest.raises(MunicipioNaoEncontrado):
        escolher_relacao([], "RJ")


def test_elemento_para_raw(cfg):
    raws = [elemento_para_raw(e, Q, cfg) for e in POIS["elements"]]
    ze, bella, estetica, sem_nome, burger = raws
    assert sem_nome is None
    assert ze.categoria == "barbearia" and ze.id_externo == "node/1"
    assert ze.telefones == ["+55 21 2000-0002"] and ze.whatsapp == ["+55 21 90000-0024"]
    assert ze.redes == {"instagram": "https://instagram.com/barbeariadoze"}
    assert ze.site_url is None  # ausência = desconhecido
    assert ze.endereco.startswith("Rua Dr. Matta 10")
    assert bella.categoria == "salao_beleza" and bella.lat == -22.71
    assert estetica.categoria == "clinica_estetica"
    assert burger.categoria == "hamburgueria"


def test_discover_overpass_com_cache_e_cota(cfg, con, clock):
    chamadas = []

    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        body = unquote_plus(req.content.decode())
        chamadas.append(body)
        return httpx.Response(200, json=REL if "admin_level" in body else POIS)

    src = OsmOverpassSource(_ctx(cfg, con, h, clock))
    r1 = list(src.discover(Q))
    assert len(r1) == 4 and len(chamadas) == 2
    r2 = list(src.discover(Q))  # tudo do cache
    assert len(r2) == 4 and len(chamadas) == 2
    assert con.execute("SELECT SUM(quantidade) FROM quota_events WHERE fonte='osm_overpass'").fetchone()[0] == 2
    assert "area(3600000222)" in chamadas[1]  # escolheu a relação do RJ


def test_overpass_bloqueado_por_robots(cfg, con):
    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /api/\n")
        raise AssertionError("não deveria consultar a API")

    with pytest.raises(RobotsBlocked):
        list(OsmOverpassSource(_ctx(cfg, con, h)).discover(Q))


def test_overpass_robots_liberado_por_config(cfg, con):
    cfg.fontes["osm_overpass"]["respeitar_robots_txt"] = False

    def h(req):
        if req.url.path == "/robots.txt":
            raise AssertionError("com respeitar_robots_txt=false o robots não é consultado")
        return httpx.Response(200, json=REL if "admin_level" in req.content.decode() else POIS)

    assert len(list(OsmOverpassSource(_ctx(cfg, con, h)).discover(Q))) == 4


def test_overpass_respeita_cota(cfg, con):
    def h(req):
        return httpx.Response(404) if req.url.path == "/robots.txt" else httpx.Response(200, json=REL)

    with pytest.raises(QuotaExceeded):
        list(OsmOverpassSource(_ctx(cfg, con, h, limite=1)).discover(Q))  # teto 0.9


def test_overpass_ocupado_espera_e_tenta_de_novo_contando_cada_requisicao(cfg, con):
    """D-049: 502 "at capacity" -> espera exponencial (30 s, 60 s), Retry-After quando vier; cada tentativa conta."""
    respostas = {"rel": [httpx.Response(502, text="at capacity"), httpx.Response(200, json=REL)],
                 "pois": [httpx.Response(504), httpx.Response(429, headers={"Retry-After": "7"}),
                          httpx.Response(200, json=POIS)]}

    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return respostas["rel" if "admin_level" in unquote_plus(req.content.decode()) else "pois"].pop(0)

    esperas: list[float] = []
    src = OsmOverpassSource(_ctx(cfg, con, h), sleep=esperas.append)
    assert len(list(src.discover(Q))) == 4
    assert esperas == [30.0, 30.0, 7.0]  # cada consulta recomeça em 30 s; o Retry-After manda quando vem
    assert con.execute("SELECT SUM(quantidade) FROM quota_events WHERE fonte='osm_overpass'").fetchone()[0] == 5


def test_osm_fora_do_brasil_prefere_quem_se_diz_municipio():
    """D-049, com as tags reais do OSM: o nível mais local só vale entre os candidatos com sinal de município."""
    toronto = {"type": "relation", "id": 324211, "tags": {"name": "Toronto", "admin_level": "6", "place": "city",
                                                          "wikidata": "Q172"}}
    antiga = {"type": "relation", "id": 12030531, "tags": {"name": "Toronto", "admin_level": "8"}}
    assert escolher_relacao([toronto, antiga], "ON", "CA")["id"] == 324211
    distrito = {"type": "relation", "id": 2897141, "tags": {"name": "Lisboa", "admin_level": "6",
                                                            "border_type": "distrito", "wikidata": "Q207199"}}
    municipio = {"type": "relation", "id": 5400890, "tags": {"name": "Lisboa", "admin_level": "7", "place": "city",
                                                             "border_type": "município", "wikidata": "Q597"}}
    assert escolher_relacao([distrito, municipio], None, "PT")["id"] == 5400890
    # sem place em nenhum, o wikidata separa; com os dois sinais iguais, o mais local
    com_wd = {"type": "relation", "id": 7, "tags": {"name": "X", "admin_level": "6", "wikidata": "Q1"}}
    sem_wd = {"type": "relation", "id": 8, "tags": {"name": "X", "admin_level": "8"}}
    assert escolher_relacao([com_wd, sem_wd], None, "FR")["id"] == 7


def test_overpass_area_sem_nenhum_lugar_avisa(cfg, con, caplog):
    """D-049: a relação errada (sem área de busca) devolve zero lugares; o run avisa em vez de passar calado."""
    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        rel = "admin_level" in unquote_plus(req.content.decode())
        return httpx.Response(200, json=REL if rel else {"elements": []})

    assert list(OsmOverpassSource(_ctx(cfg, con, h), sleep=lambda s: None).discover(Q)) == []
    assert any("nenhum lugar na área da relação 222" in r.getMessage() for r in caplog.records)


def test_overpass_ocupado_desiste_depois_das_tentativas(cfg, con):
    cfg.fontes["osm_overpass"]["tentativas_ocupado"] = 3

    def h(req):
        return httpx.Response(404) if req.url.path == "/robots.txt" else httpx.Response(502, text="at capacity")

    esperas: list[float] = []
    with pytest.raises(OverpassError, match="502"):
        list(OsmOverpassSource(_ctx(cfg, con, h), sleep=esperas.append).discover(Q))
    assert esperas == [30.0, 60.0]  # 3 tentativas, 2 esperas, sem esperar depois da última
    assert con.execute("SELECT SUM(quantidade) FROM quota_events WHERE fonte='osm_overpass'").fetchone()[0] == 3


# ---- CNPJ -----------------------------------------------------------------------

def _estab(basico, ordem, dv, fantasia, sit, uf, mun, cnae, ddd1, tel1, email, inicio="20250310", secundaria=""):
    cols = [basico, ordem, dv, "1", fantasia, sit, "20200101", "00", "", "", inicio, cnae, secundaria, "RUA",
            "DR MATTA", "100", "LOJA 2", "CENTRO", "28800000", uf, mun, ddd1, tel1, "", "", "", "", email, "", ""]
    assert len(cols) == 30
    return cols


def _csv(linhas):
    return "\n".join(";".join(f'"{c}"' for c in linha) for linha in linhas).encode("latin-1")


def _zip(path, nome_interno, conteudo):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(nome_interno, conteudo)


@pytest.fixture
def zips_cnpj(tmp_path):
    origem = tmp_path / "downloads" / "2026-11"
    origem.mkdir(parents=True)
    _zip(origem / "Estabelecimentos0.zip", "K3241.K03200Y0.D61108.ESTABELE", _csv([
        _estab("11222333", "0001", "81", "BARBEARIA NAVALHA", "02", "RJ", "5865", "9602501", "21", "20000002",
               "contato@navalha.com.br"),
        _estab("22333444", "0001", "90", "", "02", "RJ", "5865", "9602501", "21", "900000024",
               "maria.exemplo@gmail.com"),
        _estab("33444555", "0001", "01", "OFICINA SÃO JOSÉ", "02", "RJ", "5865", "4520001", "21", "20000008", ""),
        _estab("44555666", "0001", "12", "PADARIA", "02", "RJ", "5865", "1091102", "21", "20000012", ""),  # CNAE fora
        _estab("55666777", "0001", "23", "BAR FECHADO", "08", "RJ", "5865", "5611201", "21", "20000013", ""),  # baixada
        _estab("66777888", "0001", "34", "RESTAURANTE SP", "02", "SP", "7107", "5611201", "11", "30000000", ""),
    ]))
    _zip(origem / "Estabelecimentos1.zip", "K3241.K03200Y1.D61108.ESTABELE", _csv([
        _estab("77888999", "0001", "45", "BRASA BURGER", "02", "RJ", "5865", "5611203", "21", "900000007", "",
               secundaria="4723700,6619302"),
    ]))
    _zip(origem / "Empresas0.zip", "K3241.K03200Y0.D61108.EMPRECSV", _csv([
        ["11222333", "NAVALHA BARBEARIA LTDA", "2062", "49", "1000,00", "01", ""],
        ["22333444", "MARIA DA SILVA 12345678901", "2135", "50", "0,00", "01", ""],
        ["33444555", "JOSE OFICINA LTDA", "2062", "49", "1000,00", "03", ""],
        ["77888999", "BRASA LANCHES LTDA", "2062", "49", "1000,00", "01", ""],
        ["99999999", "OUTRA EMPRESA", "2062", "49", "1,00", "05", ""],
    ]))
    _zip(origem / "Simples.zip", "F.K03200$W.SIMPLES.CSV.D61108", _csv([
        ["22333444", "S", "20200101", "00000000", "S", "20200101", "00000000"],
        ["11222333", "S", "20200101", "00000000", "N", "00000000", "00000000"],
    ]))
    _zip(origem / "Municipios.zip", "F.K03200$Z.D61108.MUNICCSV", _csv([["5865", "RIO BONITO"], ["7107", "SAO PAULO"]]))
    _zip(origem / "Cnaes.zip", "F.K03200$Z.D61108.CNAECSV", _csv([["9602501", "Cabeleireiros, manicure e pedicure"]]))
    return origem


def test_cnpj_sync_e_discover(cfg, con, zips_cnpj):
    msgs = []
    with pytest.raises(ArquivosFaltando, match=r"faltam 17 partes \(Empresas1\.zip.*Estabelecimentos9\.zip\)"):
        sincronizar(zips_cnpj, cfg.data_dir, ufs=["RJ"], progresso=msgs.append)  # fixture tem só 3 das 20
    assert not (cfg.data_dir / "cnpj" / "2026-11").exists()  # recusou antes de copiar ou gerar algo
    m = sincronizar(zips_cnpj, cfg.data_dir, ufs=["RJ"], exigir_completo=False, progresso=msgs.append)
    assert "Empresas9.zip" in m.partes_faltando and "Estabelecimentos0.zip" not in m.partes_faltando
    assert any("recorte parcial" in s for s in msgs)
    assert m.versao == "2026-11"
    assert m.contagens["estabelecimentos"] == 5  # RJ e ativas (baixada e SP fora)
    assert m.contagens["empresas"] == 4 and m.contagens["simples"] == 2
    assert (cfg.data_dir / "cnpj" / "2026-11" / "raw" / "Empresas0.zip").exists()  # zips mantidos
    assert recorte_mais_recente(cfg.data_dir, "RJ")[1].versao == "2026-11"
    assert recorte_mais_recente(cfg.data_dir, "SP") is None

    src = CnpjReceitaSource(_ctx(cfg, con, lambda r: httpx.Response(404)))
    assert src.disponivel() == (True, None)
    raws = {r.cnpj: r for r in src.discover(Q)}
    assert set(raws) == {"11222333000181", "22333444000190", "33444555000101", "77888999000145"}
    nav = raws["11222333000181"]
    assert nav.nome == "BARBEARIA NAVALHA" and nav.categoria == "barbearia" and nav.tipo_pessoa == "pj"
    assert nav.telefones == ["2120000002"] and nav.emails == ["contato@navalha.com.br"]
    assert nav.endereco == "RUA DR MATTA, 100, LOJA 2, CENTRO, CEP 28800-000"
    assert nav.data_abertura == "2025-03-10"
    maria = raws["22333444000190"]
    assert maria.tipo_pessoa == "mei"
    assert maria.nome == "MARIA DA SILVA" and maria.razao_social == "MARIA DA SILVA"  # CPF removido
    assert maria.payload_resumido["nome_origem"] == "razao_social"
    assert maria.categoria == "salao_beleza"  # fallback do CNAE compartilhado
    assert raws["33444555000101"].nome == "OFICINA SÃO JOSÉ"  # latin-1 preservado
    assert raws["77888999000145"].categoria == "hamburgueria"


def test_cnpj_aberta_desde_filtra_pela_data_de_abertura(cfg, con, zips_cnpj):
    from datetime import date

    sincronizar(zips_cnpj, cfg.data_dir, ufs=["RJ"], exigir_completo=False, progresso=lambda s: None)
    src = CnpjReceitaSource(_ctx(cfg, con, lambda r: httpx.Response(404)))
    assert len(list(src.discover(Q))) == 4  # sem filtro: todas (a fixture abre todas em 2025-03-10)
    no_dia = Q.model_copy(update={"aberta_desde": date(2025, 3, 10)})
    depois = Q.model_copy(update={"aberta_desde": date(2025, 3, 11)})
    assert len(list(src.discover(no_dia))) == 4 and list(src.discover(depois)) == []
    cfg.fontes["cnpj_receita"]["aberta_desde"] = "2025-03-11"  # pelo config, quando o run não informa
    assert list(src.discover(Q)) == [] and src.plano(Q)["aberta_desde"] == "2025-03-11"
    assert len(list(src.discover(no_dia))) == 4  # --aberta-desde do run vale por cima do config


def test_resolver_aberta_desde():
    from datetime import date

    from radar_leads.models import resolver_aberta_desde

    hoje = date(2026, 3, 31)
    assert resolver_aberta_desde("12 meses", hoje) == date(2025, 3, 31)
    assert resolver_aberta_desde("1 mês", hoje) == date(2026, 2, 28)  # fevereiro não tem dia 31
    assert resolver_aberta_desde("3m", hoje) == date(2025, 12, 31)
    assert resolver_aberta_desde("2025-06-01", hoje) == date(2025, 6, 1)
    assert resolver_aberta_desde(date(2025, 6, 1), hoje) == date(2025, 6, 1)  # o YAML já entrega data
    assert resolver_aberta_desde(None, hoje) is None and resolver_aberta_desde("", hoje) is None
    with pytest.raises(ValueError, match="aberta_desde inválido"):
        resolver_aberta_desde("ontem", hoje)


def test_cnpj_sync_quebra_de_linha_e_linhas_ilegiveis(cfg, zips_cnpj):
    com_quebra = _estab("88999000", "0001", "56", "SALAO DA RUA", "02", "RJ", "5865", "9602501", "21", "20000007", "")
    com_quebra[16] = "LOJA 3\nFUNDOS"  # complemento com quebra de linha dentro das aspas (visto no arquivo real)
    com_quebra[4] = "SALAO\x8f DA RUA"  # byte 0x8F: o decodificador latin-1 do DuckDB recusava o arquivo inteiro
    torta = [*_estab("12121212", "0001", "67", "TORTA", "02", "RJ", "5865", "9602501", "21", "20000014", ""), "x"]
    _zip(zips_cnpj / "Estabelecimentos1.zip", "K3241.K03200Y1.D61108.ESTABELE", _csv([
        _estab("77888999", "0001", "45", "BRASA BURGER", "02", "RJ", "5865", "5611203", "21", "900000007", ""),
        com_quebra, torta,
    ]))
    msgs = []
    m = sincronizar(zips_cnpj, cfg.data_dir, ufs=["RJ"], exigir_completo=False, progresso=msgs.append)
    assert m.contagens["estabelecimentos"] == 6  # 5 da fixture + a da quebra de linha; a de 31 colunas fica fora
    assert m.linhas_rejeitadas == {"estabelecimentos": 1}
    assert any("Estabelecimentos1.zip: 1 linhas ilegíveis" in s for s in msgs)


def test_cnpj_sync_layout_mudou(cfg, tmp_path):
    origem = tmp_path / "z"
    origem.mkdir()
    _zip(origem / "Estabelecimentos0.zip", "x", _csv([["1", "2", "3"]]))
    _zip(origem / "Empresas0.zip", "x", _csv([["1"] * 7]))
    _zip(origem / "Municipios.zip", "x", _csv([["1", "A"]]))
    with pytest.raises(LayoutMudou):
        sincronizar(origem, cfg.data_dir, ufs=["RJ"], versao="2026-11", exigir_completo=False,
                    progresso=lambda s: None)
    # UF e versão entram no SQL/caminho: só formatos estritos são aceitos
    with pytest.raises(ValueError, match="UF inválida"):
        sincronizar(origem, cfg.data_dir, ufs=["RJ'); DROP"], versao="2026-11", progresso=lambda s: None)
    with pytest.raises(ValueError, match="versão inválida"):
        sincronizar(origem, cfg.data_dir, ufs=["RJ"], versao="../x", progresso=lambda s: None)


def test_cnpj_sync_sem_arquivos(cfg, tmp_path):
    with pytest.raises(ArquivosFaltando, match=r"arquivos\.receitafederal\.gov\.br"):
        sincronizar(tmp_path, cfg.data_dir, ufs=["RJ"], progresso=lambda s: None)


def test_inferir_versao(tmp_path):
    assert inferir_versao(tmp_path / "2026-11") == "2026-11"
    assert inferir_versao(tmp_path / "dados_202610" / "x") == "2026-10"


def test_build_sources_desativa_sem_recorte_e_sem_chave(cfg, con, caplog, monkeypatch):
    monkeypatch.delenv("APIFY_TOKEN", raising=False)
    ctx = _ctx(cfg, con, lambda r: httpx.Response(404))
    cfg.fontes["apify"]["enabled"] = True          # implementada, mas sem chave no ambiente
    cfg.fontes["google_places"] = {"enabled": True}  # habilitada mas ainda não implementada
    nomes = [s.name for s in build_sources(ctx)]
    assert nomes == ["osm_overpass"]  # cnpj sem recorte -> desativada com aviso
    assert any("recorte" in r.getMessage() for r in caplog.records)
    assert any("não implementada" in r.getMessage() for r in caplog.records)
    assert any("chave ausente" in r.getMessage() and getattr(r, "fonte", "") == "apify" for r in caplog.records)


def test_payload_json_serializavel(cfg):
    raw = elemento_para_raw(POIS["elements"][0], Q, cfg)
    json.dumps(raw.payload_resumido)


def test_escolher_categoria_casa_so_no_inicio_da_palavra(cfg):
    from radar_leads.categorias import escolher_categoria

    todas = list(cfg.busca.categorias)
    # "unha" (salão) não pode casar dentro de "Cunhado"; "restaurante" decide.
    assert escolher_categoria(todas, "Restaurante do Cunhado Restaurante", cfg) == "restaurante"
    assert escolher_categoria(todas, "Espaço Unhas da Ana", cfg) == "salao_beleza"
    # prefixo continua valendo: "cabeleireir" casa "Cabeleireira".
    assert escolher_categoria(["barbearia", "salao_beleza"], "Maria Cabeleireira", cfg) == "salao_beleza"
    assert escolher_categoria(["barbearia", "salao_beleza"], "Barbearia do Zé", cfg) == "barbearia"


def test_build_sources_aceita_lista_de_fontes(cfg, con, caplog, monkeypatch):
    monkeypatch.setenv("APIFY_TOKEN", "teste")
    monkeypatch.setenv("FOURSQUARE_API_KEY", "teste")
    ctx = _ctx(cfg, con, lambda r: httpx.Response(404))
    for nome in ("apify", "foursquare", "pagespeed"):
        cfg.fontes[nome]["enabled"] = True
    assert [s.name for s in build_sources(ctx, somente="osm_overpass")] == ["osm_overpass"]
    assert [s.name for s in build_sources(ctx, somente=" osm_overpass , foursquare")] == ["osm_overpass", "foursquare"]
    # pagespeed não é fonte de descoberta: nunca entra nem gera aviso de "não implementada"
    padrao = [s.name for s in build_sources(ctx)]
    assert "pagespeed" not in padrao
    # D-023: o Foursquare ligado fica fora do run padrão; só entra quando pedido pelo nome
    assert "foursquare" not in padrao and "apify" in padrao
    assert not any("não implementada" in r.getMessage() for r in caplog.records)
    build_sources(ctx, somente="osm_overpass,inexistente")
    assert any("não está ativa" in r.getMessage() and getattr(r, "fonte", "") == "inexistente"
               for r in caplog.records)


# ---- categoria conferida pelo Google Maps (D-038) ----------------------------------------------------------------


def test_categoria_do_maps_confirma_reclassifica_ou_tira_do_alvo(cfg):
    from radar_leads.categorias import validar_pelo_maps

    def v(cats, nome="Lugar", padrao="clinica_estetica"):
        return validar_pelo_maps(cats, nome, padrao, cfg)

    assert v(["Clínica odontológica", "Dentista"]) == (None, "fora_do_alvo", "Clínica odontológica")
    assert v(["Consultor de saúde"], "Vaccine Exemplo") == (None, "fora_do_alvo", "Consultor de saúde")
    assert v(["Dermatologista"])[1] == "fora_do_alvo" and v(["Fisioterapeuta"])[1] == "fora_do_alvo"
    # o Maps não decide: palavra no nome decide; sem ela, mantém a da busca
    assert v(["Clínica especializada"], "Clínica Derma Exemplo - Vaccine Exemplo") == (
        None, "fora_do_alvo", "nome: vaccine")
    assert v(["Clínica especializada"], "Clínica Exemplo") == ("clinica_estetica", "sem_confirmacao", None)
    # a categoria principal decide, mesmo com outras de saúde depois
    assert v(["Centro de saúde e beleza", "Esteticista", "Nutricionista"])[:2] == ("clinica_estetica", "confirmada")
    assert v(["Barbearia", "Salão de Beleza"], padrao="salao_beleza")[:2] == ("barbearia", "reclassificada")
    assert v(["Manicure"], padrao="salao_beleza")[:2] == ("salao_beleza", "confirmada")
    assert v(["Restaurante fast-food"], padrao="restaurante")[:2] == ("hamburgueria", "reclassificada")
    assert v(["Mecânico"], padrao="oficina_mecanica")[:2] == ("oficina_mecanica", "confirmada")


def test_item_do_maps_de_dentista_vem_fora_do_alvo_com_decisao_no_payload(cfg):
    from radar_leads.models import SearchQuery
    from radar_leads.sources.apify_gmaps import item_para_raw

    q = SearchQuery(cidade="Rio Bonito", regiao="RJ", pais="BR", categorias=["clinica_estetica"])
    raw = item_para_raw({"title": "Sorrisos Exemplo", "placeId": "x1", "city": "Rio Bonito",
                         "categoryName": "Clínica odontológica", "categories": ["Clínica odontológica", "Dentista"]},
                        q, "clinica_estetica", cfg)
    assert raw is not None and raw.categoria is None
    assert raw.payload_resumido["categoria_maps"] == {"decisao": "fora_do_alvo", "base": "Clínica odontológica",
                                                      "busca": "clinica_estetica"}
