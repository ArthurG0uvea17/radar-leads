"""D-044: MEI/EI só com o canal público do negócio. Nada do cadastro do CNPJ sai do sistema.

Dono, CPF, CNPJ, e-mail, telefones e endereço são fictícios. Cada teste procura esses valores, em várias grafias,
em tudo que o sistema gera: HTML, Markdown, CSV, rascunhos (que vão dentro do HTML e do link do WhatsApp) e as
telas de candidatos.
"""

from __future__ import annotations

import csv
import json
import re
from datetime import datetime
from urllib.parse import unquote

import httpx
import pytest

from radar_leads.db.repo import Repo
from radar_leads.http import HttpClient
from radar_leads.ingest import ingest
from radar_leads.models import InspectionResult, RawBusiness, ScoreResult
from radar_leads.report.builder import gerar_relatorio, selecionar
from radar_leads.report.export import exportar_csv
from radar_leads.report.publico import AVISO_MEI, canais_publicos

CNPJ = "11222333000181"
CADASTRO = {  # nada disto pode sair do sistema
    "dono": ["Fulana", "Beltrana", "Sicrana", "FULANA"],
    "cpf": ["12345678909", "123.456.789-09"],
    "cnpj": [CNPJ, "11.222.333/0001-81", "11222333"],
    "email": ["fulana.sicrana@gmail.com", "fulana.sicrana"],
    "telefone": ["20000010", "2000-0010", "552120000010", "900000005", "90000-0005", "99000-0000"],
    "endereco": ["ACACIAS", "Acácias", "Acacias", "FUNDOS", "45"],
    "abertura": ["10/03/2025", "2025-03-10"],
}
MAPS_TEL = "(21) 90000-0023"
INSTAGRAM = "https://instagram.com/studiobelaflor"


def _vazou(texto: str) -> list[str]:
    """Valores do cadastro presentes no texto (sem diferença de caixa; números também sem pontuação)."""
    t = unquote(texto)
    so_digitos = re.sub(r"\D", "", t)
    achados = []
    for campo, valores in CADASTRO.items():
        for v in valores:
            if campo == "endereco" and v == "45":
                if re.search(r"(?<![\d.,])45(?![\d.,])", t):  # o número da casa, não "4,5" nem "245"
                    achados.append(f"{campo}:{v}")
            elif v.lower() in t.lower() or (v.isdigit() and len(v) >= 8 and v in so_digitos):
                achados.append(f"{campo}:{v}")
    return achados


def _cnpj_mei(repo, cfg, **kw):
    dados = dict(fonte="cnpj_receita", id_externo=CNPJ, cnpj=CNPJ, nome="FULANA BELTRANA SICRANA 12345678909",
                 razao_social="FULANA BELTRANA SICRANA 12345678909", tipo_pessoa="mei",
                 categoria="salao_beleza", cidade="Rio Bonito", regiao="RJ",
                 endereco="RUA DAS ACACIAS, 45, FUNDOS, CENTRO, CEP 28800-000",
                 telefones=["(21) 2000-0010", "(21) 90000-0005"], emails=["fulana.sicrana@gmail.com"],
                 data_abertura="2025-03-10",
                 payload_resumido={"cnae_principal": "9602501", "nome_origem": "razao_social"})
    dados.update(kw)
    return ingest(repo, RawBusiness(**dados), cfg.dedupe).business_id


def _maps(**kw):
    dados = dict(fonte="apify", id_externo="lugar-flor", nome="Studio Bela Flor | Salão de Beleza em Rio Bonito",
                 categoria="salao_beleza", cidade="Rio Bonito", regiao="RJ",
                 endereco="R. das Acácias, 45 - Centro, Rio Bonito - RJ, 28800-000, Brasil", telefones=[MAPS_TEL],
                 redes={"instagram": INSTAGRAM}, avaliacao=4.8, num_avaliacoes=60)
    dados.update(kw)
    return RawBusiness(**dados)


def _http():
    def h(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        raise httpx.ConnectError("getaddrinfo failed")

    return HttpClient("radar-leads/0.1 (teste)", transport=httpx.MockTransport(h), sleep=lambda s: None, tentativas=1)


@pytest.fixture
def mcfg(cfg):
    for nome in list(cfg.fontes):
        if nome != "site_inspector":
            cfg.fontes[nome]["enabled"] = False
    cfg.relatorio.mei_canal_publico = True
    return cfg


def _saidas(con, cfg, tmp_path) -> dict[str, str]:
    html, md, _ = gerar_relatorio(con, cfg, marcar=False, incluir_reportados=True, agora=datetime(2026, 12, 4, 9, 0))
    destino = tmp_path / "leads.csv"
    exportar_csv(con, cfg, destino)
    return {"html": html.read_text(encoding="utf-8"), "md": md.read_text(encoding="utf-8"),
            "csv": destino.read_text(encoding="utf-8-sig")}


def test_candidato_confirmado_de_mei_sai_so_com_o_canal_publico(mcfg, tmp_path):
    from radar_leads.candidatos import confirmar, listar
    from radar_leads.db import apply_migrations, connect

    con = connect(mcfg.db_path)
    apply_migrations(con)
    repo = Repo(con)
    mei = _cnpj_mei(repo, mcfg)
    r = ingest(repo, _maps(), mcfg.dedupe)
    assert r.candidato and r.camada == "candidato_endereco" and r.business_id == mei
    (cand,) = listar(con)
    # a listagem de candidatos mostra o endereço (é com ele que o usuário decide o par); o resto do cadastro, não
    assert [x for x in _vazou(str(cand)) if not x.startswith("endereco")] == [] and cand["tipo_cnpj"] == "MEI"

    http = _http()
    try:
        res = confirmar(mcfg, cand["id"], http=http, con=con, out=lambda s: None)
    finally:
        http.close()
    assert res["business_id"] == mei and res["nome"] == "Studio Bela Flor" and not _vazou(str(res))
    assert [x for x in _vazou(str(listar(con, None))) if not x.startswith("endereco")] == []

    sel = selecionar(con, mcfg, incluir_reportados=True)
    (lead,) = [x for x in sel.leads if x["id"] == mei]
    assert sel.mei_com_canal_publico == 1
    assert lead["nome"] == "Studio Bela Flor" and lead["telefone"] == MAPS_TEL
    assert lead["redes"] == {"instagram": INSTAGRAM} and lead["avisos"] == [AVISO_MEI]
    assert lead["email"] is None and lead["endereco"] is None and lead["abertura"] is None
    assert lead["whatsapp"] == MAPS_TEL and lead["whatsapp_origem"] == "celular_br"  # celular do Maps, não o do CNPJ
    assert "responder SAIR" in lead["rascunho"] and not _vazou(lead["rascunho"])
    assert not _vazou(str(lead))
    # a origem também é só a pública: o rascunho não cita o cadastro e a nota não conta o e-mail nem a abertura
    assert "Pesquisei Studio Bela Flor no Google" in lead["rascunho"]
    assert "Receita" not in lead["rascunho"] and "CNPJ" not in lead["rascunho"]
    assert lead["fontes"] == ["apify"]
    motivos = dict(lead["motivos"])
    assert "tem e-mail" not in motivos and "empresa aberta recentemente" not in motivos
    assert lead["score"] == pytest.approx(sum(motivos.values()))
    gravada = Repo(con).latest_score(mei)
    assert "email" in gravada["breakdown"] and lead["score"] < gravada["score"]  # a do banco segue com o cadastro

    saidas = _saidas(con, mcfg, tmp_path)
    for nome, texto in saidas.items():
        assert _vazou(texto) == [], nome
        assert "Studio Bela Flor" in texto, nome
        assert "cnpj_receita" not in texto and "Receita Federal" not in texto, nome
    assert "negócio individual: use só o canal público do negócio" in saidas["html"]
    assert "1 MEI/empresário individual com canal público" in saidas["md"]
    linha = {r["id"]: r for r in csv.DictReader(saidas["csv"].splitlines(), delimiter=";")}[str(mei)]
    assert linha["aviso"] == AVISO_MEI and linha["cnpj"] == "" and linha["email"] == ""
    assert linha["telefone"] == "+5521900000023" and linha["data_abertura"] == ""
    assert linha["fontes"] == "apify" and "email" not in json.loads(linha["motivos"])
    assert float(linha["score"]) == pytest.approx(lead["score"])
    con.close()


def test_nome_do_dono_nunca_sai_nem_com_a_chave_desligada(mcfg, con, tmp_path):
    repo = Repo(con)
    mei = _cnpj_mei(repo, mcfg)
    repo.add_inspection(mei, InspectionResult(classe_site="sem_site", confianca="baixa", whatsapp="+5521900000005",
                                              whatsapp_origem="celular_br"))
    repo.add_score(mei, ScoreResult(score=80.0, breakdown={"sem_site": 80.0}, versao="v"), None)
    for ligada in (True, False):
        mcfg.relatorio.mei_canal_publico = ligada
        # só o CNPJ: sem nome nem canal público, fica fora do relatório e sai mascarado no CSV
        assert mei not in {x["id"] for x in selecionar(con, mcfg, incluir_reportados=True).leads}
        saidas = _saidas(con, mcfg, tmp_path)
        assert {k: _vazou(v) for k, v in saidas.items()} == {"html": [], "md": [], "csv": []}
        linha = {r["id"]: r for r in csv.DictReader(saidas["csv"].splitlines(), delimiter=";")}[str(mei)]
        assert linha["nome"] == "" and linha["whatsapp"] == "" and linha["aviso"] == AVISO_MEI


def test_telefone_do_maps_igual_ao_do_cadastro_e_publico(mcfg, con):
    repo = Repo(con)
    mei = _cnpj_mei(repo, mcfg)
    # o lugar do Maps tem o celular do cadastro: casa pelo telefone e esse número passa a ser público
    r = ingest(repo, _maps(telefones=["(21) 90000-0005"], redes={}), mcfg.dedupe)
    assert r.business_id == mei and r.camada == "telefone"
    fontes = {c["valor"]: c["fontes"] for c in repo.contacts(mei) if c["tipo"] == "telefone"}
    assert fontes == {"+552120000010": "cnpj_receita", "+5521900000005": "cnpj_receita,apify"}
    canais = canais_publicos(repo, repo.get_business(mei), None, mcfg)
    assert canais.telefone == "+5521900000005" and canais.tipos() == ["telefone", "whatsapp"]  # o fixo não


def test_mei_sem_canal_publico_ou_com_nome_de_pessoa_continua_omitido(mcfg, con):
    repo = Repo(con)
    mei = _cnpj_mei(repo, mcfg)
    ingest(repo, _maps(telefones=[], redes={}, endereco=None, id_externo="sem-canal",
                       nome="Studio Bela Flor"), mcfg.dedupe, destino=mei)
    repo.add_score(mei, ScoreResult(score=80.0, breakdown={"sem_site": 80.0}, versao="v"), None)
    assert canais_publicos(repo, repo.get_business(mei), None, mcfg).tipos() == []
    sel = selecionar(con, mcfg, incluir_reportados=True)
    assert mei not in {x["id"] for x in sel.leads} and sel.omitidos_pessoa_fisica == 1

    outro = _cnpj_mei(repo, mcfg, id_externo="99888777000166", cnpj="99888777000166")
    ingest(repo, _maps(id_externo="dra", nome="Dra. Helena Exemplo", telefones=["(21) 90000-0025"]), mcfg.dedupe,
           destino=outro)
    repo.add_score(outro, ScoreResult(score=80.0, breakdown={"sem_site": 80.0}, versao="v"), None)
    assert canais_publicos(repo, repo.get_business(outro), None, mcfg).tem_canal
    sel = selecionar(con, mcfg, incluir_reportados=True)
    assert outro not in {x["id"] for x in sel.leads}  # "Dra." é nome de pessoa (D-039), com canal ou sem


def test_opt_out_vale_para_mei_com_canal_publico(mcfg, con, tmp_path):
    repo = Repo(con)
    mei = _cnpj_mei(repo, mcfg)
    ingest(repo, _maps(), mcfg.dedupe, destino=mei)
    repo.add_score(mei, ScoreResult(score=80.0, breakdown={"sem_site": 80.0}, versao="v"), None)
    assert mei in {x["id"] for x in selecionar(con, mcfg, incluir_reportados=True).leads}
    repo.add_suppression("cnpj", CNPJ, "pediu para sair")  # o pedido veio pelo cadastro: vale para o canal público
    sel = selecionar(con, mcfg, incluir_reportados=True)
    assert mei not in {x["id"] for x in sel.leads} and sel.suprimidos == 1
    linha = {r["id"]: r for r in csv.DictReader(_saidas(con, mcfg, tmp_path)["csv"].splitlines(), delimiter=";")}
    assert linha[str(mei)]["telefone"] == "" and linha[str(mei)]["suprimido"] == "sim"


def test_contato_do_cadastro_da_pj_que_tambem_e_de_mei_e_compartilhado(mcfg, con, tmp_path):
    """O e-mail e o telefone do cadastro de uma PJ que também são de um MEI/EI (mesmo dono, ou o contador dos dois)
    são tratados como compartilhados: não contam como contato da PJ, não viram principal, não somam pontos e não saem
    em lugar nenhum. O MEI/EI não muda: o cadastro dele continua só no banco."""
    from radar_leads.pipeline import _contatos_proprios
    from radar_leads.scoring import pontuar, sinais_de

    repo = Repo(con)
    mei = _cnpj_mei(repo, mcfg)
    pj = ingest(repo, RawBusiness(fonte="cnpj_receita", id_externo="44555666000177", cnpj="44555666000177",
                                  nome="Zeca's Lanches", razao_social="ZECAS LANCHES LTDA", tipo_pessoa="pj",
                                  categoria="hamburgueria", cidade="Rio Bonito", regiao="RJ",
                                  telefones=["(21) 2000-0010", "(21) 2000-0011"],
                                  emails=["fulana.sicrana@gmail.com"]), mcfg.dedupe).business_id
    assert pj != mei  # CNPJs diferentes não se fundem pelo telefone
    min_comp = mcfg.dedupe.telefone_compartilhado_min
    assert repo.contact_usage("telefone", "+552120000010") == 2 < min_comp  # pela contagem, não seria compartilhado
    assert repo.contato_compartilhado("telefone", "+552120000010", pj, min_comp)
    assert repo.contato_compartilhado("email", "fulana.sicrana@gmail.com", pj, min_comp)
    assert not repo.contato_compartilhado("telefone", "+552120000011", pj, min_comp)
    assert not repo.contato_compartilhado("telefone", "+552120000010", mei, min_comp)  # vale só para quem não é MEI

    repo.recompute_primary_contacts(min_comp)
    b = repo.get_business(pj)
    assert b["telefone_e164"] == "+552120000011" and b["email"] is None  # o principal é o próprio da PJ
    assert repo.get_business(mei)["email"] == "fulana.sicrana@gmail.com"  # o do MEI fica no banco, como antes
    assert _contatos_proprios(repo, pj, min_comp) == ([], ["+552120000011"])  # nem a inspeção recebe
    nota = pontuar(sinais_de(b, None, repo.source_payloads(pj)), mcfg)
    assert "email" not in nota.breakdown
    repo.add_score(pj, nota, None)

    sel = selecionar(con, mcfg, incluir_reportados=True)
    (lead,) = [x for x in sel.leads if x["id"] == pj]
    assert lead["telefone"] == "(21) 2000-0011" and lead["email"] is None and not _vazou(str(lead))
    saidas = _saidas(con, mcfg, tmp_path)
    assert {k: _vazou(v) for k, v in saidas.items()} == {"html": [], "md": [], "csv": []}
    linha = {r["id"]: r for r in csv.DictReader(saidas["csv"].splitlines(), delimiter=";")}[str(pj)]
    assert linha["telefone"] == "+552120000011" and linha["email"] == ""

    # sem telefone próprio, a PJ fica sem contato: o compartilhado não conta (sai do relatório por falta de contato)
    con.execute("DELETE FROM business_contacts WHERE business_id = ? AND valor = '+552120000011'", (pj,))
    repo.recompute_primary_contacts(min_comp)
    b = repo.get_business(pj)
    assert b["telefone_e164"] is None and b["email"] is None
    assert pj not in {x["id"] for x in selecionar(con, mcfg, incluir_reportados=True).leads}


def test_contato_guarda_todas_as_fontes(con):
    repo = Repo(con)
    bid = repo.insert_business({"nome": "X", "nome_normalizado": "x", "primeira_fonte": "teste"}, {})
    repo.add_contact(bid, "telefone", "+5521900000009", "cnpj_receita")
    repo.add_contact(bid, "telefone", "+5521900000009", "apify")
    repo.add_contact(bid, "telefone", "+5521900000009", "apify")
    (c,) = repo.contacts(bid)
    assert c["fonte"] == "cnpj_receita" and c["fontes"] == "cnpj_receita,apify"


def test_migracao_0005_marca_o_telefone_que_casou_com_o_maps(tmp_path):
    import json
    import shutil

    from radar_leads.config import PROJECT_ROOT
    from radar_leads.db import apply_migrations, connect

    ate_0004 = tmp_path / "m"
    ate_0004.mkdir()
    for f in sorted((PROJECT_ROOT / "migrations").glob("000[1-4]_*.sql")):
        shutil.copy(f, ate_0004)
    con = connect(tmp_path / "b.db")
    apply_migrations(con, ate_0004)
    for bid in (1, 2, 3):
        con.execute("INSERT INTO businesses (id, nome, nome_normalizado, primeira_fonte, criado_em, atualizado_em)"
                    f" VALUES ({bid}, 'X', 'x', 'cnpj_receita', 'a', 'a')")
    casou = json.dumps({"casamento": {"camada": "telefone", "similaridade": None}})
    por_nome = json.dumps({"casamento": {"camada": "nome_cidade", "similaridade": 100}})
    for bid, payload in ((1, casou), (2, casou), (3, por_nome)):
        con.execute("INSERT INTO source_records (business_id, fonte, id_externo, payload_resumido, coletado_em)"
                    f" VALUES ({bid}, 'apify', 'p{bid}', ?, 'a')", (payload,))
    tels = [(1, "+5521900000001"), (2, "+5521900000002"), (2, "+5521900000003"), (3, "+5521900000004")]
    for bid, tel in tels:
        con.execute("INSERT INTO business_contacts (business_id, tipo, valor, fonte, criado_em)"
                    f" VALUES ({bid}, 'telefone', ?, 'cnpj_receita', 'a')", (tel,))
    con.commit()
    assert apply_migrations(con) == [5, 6, 7]
    fontes = dict(con.execute("SELECT valor, fontes FROM business_contacts").fetchall())
    assert fontes == {"+5521900000001": "cnpj_receita,apify",  # um telefone só: foi por ele que casou
                      "+5521900000002": "cnpj_receita", "+5521900000003": "cnpj_receita",  # dois: não dá p/ saber
                      "+5521900000004": "cnpj_receita"}  # casou pelo nome


def test_mei_entra_na_ordem_pela_nota_publica(mcfg, con):
    """A nota pública do MEI/EI (sem o e-mail e a abertura do cadastro) pode ser menor que a gravada: a ordem e o
    corte do topo usam a pública, a mesma que o relatório mostra."""
    repo = Repo(con)
    mei = _cnpj_mei(repo, mcfg)
    ingest(repo, _maps(), mcfg.dedupe, destino=mei)
    repo.add_score(mei, ScoreResult(score=99.0, breakdown={"sem_site": 99.0}, versao="v"), None)
    (lead,) = selecionar(con, mcfg, incluir_reportados=True).leads
    assert lead["id"] == mei and lead["score"] < 98
    pj = ingest(repo, _maps(id_externo="lugar-pj", nome="Barbearia Pé de Moleque", telefones=["(21) 90000-0018"],
                            endereco="R. das Palmeiras, 10 - Centro, Rio Bonito - RJ, 28800-000, Brasil", redes={}),
                mcfg.dedupe).business_id
    acima = lead["score"] + 1  # acima da pública do MEI, abaixo da gravada
    repo.add_score(pj, ScoreResult(score=acima, breakdown={"sem_site": acima}, versao="v"), None)
    assert [x["id"] for x in selecionar(con, mcfg, incluir_reportados=True).leads] == [pj, mei]
    mcfg.relatorio.top_n = 1
    assert [x["id"] for x in selecionar(con, mcfg, incluir_reportados=True).leads] == [pj]


def test_detector_de_vazamento_acha_o_cadastro():
    """Controle: os testes acima só valem se o detector achar os valores quando eles aparecem."""
    assert _vazou("Fulana A. Sicrana") and _vazou("CNPJ 11.222.333/0001-81") and _vazou("ligue (21) 2000-0010")
    assert _vazou("https://wa.me/5521900000005?text=oi") and _vazou("Rua das Acacias 45")
    assert _vazou("aberta 10/03/2025")
    assert _vazou("fulana.sicrana%40gmail.com") and not _vazou("nota 4,5 e 245 avaliações, (21) 90000-0023")
