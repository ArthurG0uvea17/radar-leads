from __future__ import annotations

import csv
from datetime import datetime

import pytest

from radar_leads.config import RemetenteCfg
from radar_leads.db.repo import Repo
from radar_leads.ingest import ingest
from radar_leads.models import InspectionResult, RawBusiness, ScoreResult
from radar_leads.report.builder import gerar_relatorio, selecionar
from radar_leads.report.drafts import assinatura_completa, rascunho_en, rascunho_pt
from radar_leads.report.export import exportar_csv
from radar_leads.report.oportunidades import analisar

REM = RemetenteCfg(nome="Fulano Sobrenome", marca="Fulano Web", email="contato@fulano.example", site="https://fulano.example",
                   cidade="Rio Bonito")


def _rasc(cfg, lead, insp, fontes=(), idioma="pt", rem=REM):
    """Rascunho a partir da inspeção, pelo mesmo caminho do relatório: inspeção -> fatos -> oportunidade."""
    a = analisar({"id": 1, **lead}, insp, {}, cfg)
    return (rascunho_pt if idioma == "pt" else rascunho_en)(lead, a, list(fontes), rem)


def test_rascunho_pt_tem_remetente_origem_e_optout(cfg):
    t = _rasc(cfg, {"nome": "Barbearia do Zé", "categoria": "barbearia"}, {"classe_site": "sem_site"},
              ["osm_overpass"])
    assert t == ("Oi, tudo bem? Aqui é o Fulano, de Rio Bonito. Achei Barbearia do Zé no OpenStreetMap e não "
                 "encontrei um site. Eu faço sites simples, com agendamento online e botão de contato. "
                 "Posso te mostrar uma ideia rápida? Se preferir não receber mensagens minhas, é só responder SAIR.")


def test_rascunho_pt_por_classe(cfg):
    lead = {"nome": "X", "categoria": "restaurante"}
    so_insta = {"classe_site": "so_rede_social", "redes": {"instagram": "https://instagram.com/x"}}
    assert "e vi que vocês não têm site, só o Instagram." in _rasc(cfg, lead, so_insta)
    gratuito = {"classe_site": "construtor_gratuito", "url_testada": "https://x.wixsite.com/r"}
    assert "e vi que o site está num endereço gratuito (x.wixsite.com)." in _rasc(cfg, lead, gratuito)
    quebrado = {"classe_site": "site_quebrado", "url_testada": "https://x.com.br/", "erro": "dns"}
    t = _rasc(cfg, lead, quebrado, ["cnpj_receita"])
    assert "Achei X no cadastro público de CNPJ e vi que o endereço do site que encontrei não abre (x.com.br)." in t
    # 403 ou página quase vazia: o robô não viu o site; o rascunho não afirma nada sobre ele (D-052)
    for bloqueado in ({"http_status": 403}, {"http_status": 200, "erro": "pagina_vazia"}, {"http_status": 200}):
        t = _rasc(cfg, lead, {"classe_site": "site_quebrado", "url_testada": "https://x.com.br/", **bloqueado},
                  ["cnpj_receita"])
        assert "Achei X no cadastro público de CNPJ. Eu faço" in t, bloqueado
        assert "x.com.br" not in t and "não abre" not in t and "não têm site" not in t
    ruim = {"classe_site": "site_real", "url_testada": "https://x.com.br/", "mobile": False, "ssl": False}
    t = _rasc(cfg, lead, ruim)
    assert "e vi que o site não tem o cadeado de segurança (HTTPS)." in t  # um fato só (D-052)
    assert "adaptado para celular" not in t
    assert "numa pesquisa pública" in t and "Eu faço ajustes em sites, sem refazer tudo do zero." in t


def test_rascunho_en(cfg):
    t = _rasc(cfg, {"nome": "Joe's Barbers", "categoria": "barbearia"}, {"classe_site": "sem_site"},
              ["osm_overpass"], "en")
    assert t == ("Hi, how are you? This is Fulano, from Rio Bonito. I came across Joe's Barbers on OpenStreetMap "
                 "and couldn't find a website. I build simple websites, with online booking. Could I show you a "
                 "quick idea? If you'd rather not get messages from me, just reply STOP.")


@pytest.mark.parametrize(("insp", "trecho"), [
    ({"classe_site": "so_rede_social", "redes": {"facebook": "https://facebook.com/joe"}},
     "and couldn't find a website, just Facebook."),
    ({"classe_site": "construtor_gratuito", "url_testada": "https://joe.wixsite.com/b"}, "(joe.wixsite.com)"),
    ({"classe_site": "site_quebrado", "url_testada": "https://joe.co.uk/", "http_status": 404},
     "and noticed the website address I found doesn't open (joe.co.uk)"),
    ({"classe_site": "site_real", "url_testada": "https://joe.co.uk/", "mobile": False, "ssl": False,
      "tempo_ms": 5000}, "saw that the website doesn't have the security padlock (HTTPS). I fix up"),
    ({"classe_site": "site_real", "url_testada": "https://joe.co.uk/"},
     "I came across Joe in a public listing. I build websites"),
])
def test_rascunho_en_por_classe(cfg, insp, trecho):
    t = _rasc(cfg, {"nome": "Joe", "categoria": "padaria"}, insp, idioma="en")
    assert trecho in t and "in a public listing" in t and t.endswith("just reply STOP.")


def test_rascunho_le_booleanos_do_sqlite_como_0_e_1(cfg):
    """O SQLite devolve ssl/mobile como 0/1; None é "não medido" e não vira fato."""
    lead = {"nome": "X", "categoria": "restaurante"}
    sem_https = {"classe_site": "site_real", "url_testada": "https://x.com.br/", "ssl": 0, "mobile": 1}
    assert "HTTPS" in _rasc(cfg, lead, sem_https)
    sem_mobile = {"classe_site": "site_real", "url_testada": "https://x.com.br/", "ssl": 1, "mobile": 0}
    assert "adaptado para celular" in _rasc(cfg, lead, sem_mobile)
    assert "isn't mobile-friendly" in _rasc(cfg, lead, sem_mobile, idioma="en")
    bom = {"classe_site": "site_real", "ssl": 1, "mobile": 1, "form_contato": 1}
    nao_medido = {"classe_site": "site_real", "ssl": None, "mobile": None, "form_contato": None}
    for insp in (bom, nao_medido):
        t = _rasc(cfg, lead, insp)
        assert "HTTPS" not in t and "adaptado para celular" not in t and "vi que" not in t
        assert "saw" not in _rasc(cfg, lead, insp, idioma="en")


def test_primeira_mensagem_sem_sobrenome_link_nem_email_e_assinatura_da_segunda(cfg):
    mesmo = RemetenteCfg(nome="Fulano de Tal", marca="  fulano  de tal ", email="contato@exemplo.com",
                         site="https://exemplo.com")
    t = _rasc(cfg, {"nome": "X", "categoria": None}, {"classe_site": "sem_site"}, rem=mesmo)
    assert t.startswith("Oi, tudo bem? Aqui é o Fulano. Achei X numa pesquisa pública e não encontrei")  # sem cidade
    assert "de Tal" not in t and "exemplo.com" not in t and "@" not in t
    en = _rasc(cfg, {"nome": "X", "categoria": None}, {"classe_site": "sem_site"}, idioma="en", rem=mesmo)
    assert en.startswith("Hi, how are you? This is Fulano. I came across X") and "exemplo.com" not in en
    # a assinatura completa fica para a segunda mensagem; a marca igual ao nome não se repete
    assert assinatura_completa(mesmo) == "Fulano de Tal · https://exemplo.com · contato@exemplo.com"
    assert assinatura_completa(REM) == "Fulano Sobrenome · Fulano Web · https://fulano.example · contato@fulano.example"
    modelo = RemetenteCfg(nome="Fulano de Tal", email="contato@exemplo.com", whatsapp="+5521900000000",
                          assinatura_completa="{nome} · WhatsApp {whatsapp} · {email}")
    assert assinatura_completa(modelo) == "Fulano de Tal · WhatsApp +5521900000000 · contato@exemplo.com"


def _lead(repo, nome, *, tipo="pj", pais="BR", tel="+55 21 90000-0024", score=50.0, cnpj=None, idx=1,
          email=None, whats="+5521900000024"):
    r = ingest(repo, RawBusiness(fonte="osm_overpass", id_externo=f"node/{idx}", nome=nome, cidade="Rio Bonito",
                                 regiao="RJ", pais=pais, categoria="barbearia", telefones=[tel] if tel else [],
                                 emails=[email] if email else [], tipo_pessoa=tipo, cnpj=cnpj), repo_cfg())
    repo.add_inspection(r.business_id, InspectionResult(classe_site="sem_site", confianca="baixa",
                                                        whatsapp=whats if pais == "BR" else None,
                                                        whatsapp_origem="celular_br" if whats else None))
    repo.add_score(r.business_id, ScoreResult(score=score, breakdown={"sem_site": score}, versao="v"), None)
    return r.business_id


def repo_cfg():
    from radar_leads.config import DedupeCfg

    return DedupeCfg()


def test_relatorio_top_pessoa_fisica_optout_exterior_e_marcacao(con, cfg):
    repo = Repo(con)
    a = _lead(repo, "Barbearia Alfa", score=80, idx=1, tel="+55 21 90000-0010")
    _lead(repo, "Maria Cabeleireira", tipo="mei", score=90, idx=2, tel="+55 21 90000-0011")
    c = _lead(repo, "Salão Opt Out", score=70, idx=3, tel="+55 21 90000-0012")
    d = _lead(repo, "London Barbers", pais="GB", tel=None, score=60, idx=4, email="hello@londonbarbers.co.uk")
    repo.add_suppression("telefone", "+5521900000012")

    sel = selecionar(con, cfg)
    ids = [lead["id"] for lead in sel.leads]
    assert ids == [a, d]                       # ordenado por score, sem MEI e sem opt-out
    assert sel.omitidos_pessoa_fisica == 1 and sel.suprimidos == 1 and c not in ids
    ext = sel.leads[1]
    assert ext["exterior"] and ext["idioma"] == "en-GB" and ext["privacidade"] == "uk"  # D-048, D-053
    assert "PECR" in ext["privacidade_rotulo"] and "TPS" in ext["privacidade_aviso"]
    assert ext["checar"] == ["email", "whatsapp", "telefone"]
    assert sel.leads[0]["whatsapp_link"].startswith("https://wa.me/5521900000024?text=")

    html, md, _ = gerar_relatorio(con, cfg, agora=datetime(2026, 12, 1, 9, 30))
    assert html.name == "2026-12-01_0930.html" and md.exists()
    texto = html.read_text(encoding="utf-8")
    assert "Barbearia Alfa" in texto and "Maria Cabeleireira" not in texto and "Salão Opt Out" not in texto
    assert "placeholders" not in texto or cfg.remetente.nome == "SEU NOME"
    assert "London Barbers" in md.read_text(encoding="utf-8")
    assert "&amp;" not in md.read_text(encoding="utf-8")  # markdown sem escape HTML
    # marcados como reportados: o próximo relatório não repete
    assert selecionar(con, cfg).leads == []
    assert [x["id"] for x in selecionar(con, cfg, incluir_reportados=True).leads] == [a, d]


def test_optout_por_dominio_e_email_suprime(con, cfg):
    repo = Repo(con)
    a = _lead(repo, "Padaria Site", idx=1, tel="+55 21 90000-0010")
    repo.add_contact(a, "site", "https://www.padaria.com.br", "t")
    b = _lead(repo, "Oficina Mail", idx=2, tel="+55 21 90000-0011")
    repo.add_contact(b, "email", "oi@oficina.com.br", "t")
    assert len(selecionar(con, cfg).leads) == 2
    repo.add_suppression("dominio", "padaria.com.br")
    repo.add_suppression("email", "oi@oficina.com.br")
    sel = selecionar(con, cfg)
    assert sel.leads == [] and sel.suprimidos == 2


def test_relatorio_tira_quem_nao_tem_contato_mas_csv_mantem(con, cfg, tmp_path):
    repo = Repo(con)
    so_tel = _lead(repo, "Só Telefone", idx=1, tel="(21) 2000-0002", whats=None, score=40)
    so_mail = _lead(repo, "Só Email", idx=2, tel=None, whats=None, email="oi@soemail.com.br", score=30)
    so_whats = _lead(repo, "Só WhatsApp", idx=3, tel=None, whats="+5521900000013", score=20)
    _lead(repo, "Sem Contato", idx=4, tel=None, whats=None, score=90)
    sel = selecionar(con, cfg)
    assert [x["id"] for x in sel.leads] == [so_tel, so_mail, so_whats]
    assert sel.sem_contato == 1 and sel.candidatos == 4

    html, md, _ = gerar_relatorio(con, cfg, agora=datetime(2026, 12, 2, 8, 0))
    assert "Sem Contato" not in html.read_text(encoding="utf-8")
    assert "1 sem telefone, WhatsApp nem e-mail" in md.read_text(encoding="utf-8")
    # o lead sem contato não foi marcado como reportado e continua no banco e no CSV
    assert repo.get_status(_id_por_nome(con, "Sem Contato"))["reportado_em"] is None
    destino = tmp_path / "todos.csv"
    assert exportar_csv(con, cfg, destino) == 4
    assert "Sem Contato" in destino.read_text(encoding="utf-8-sig")

    cfg.relatorio.exigir_contato = False
    assert [x["nome"] for x in selecionar(con, cfg).leads] == ["Sem Contato"]


def _id_por_nome(con, nome):
    return con.execute("SELECT id FROM businesses WHERE nome = ?", (nome,)).fetchone()[0]


def test_flag_inclui_pessoa_fisica_no_topo(con, cfg):
    repo = Repo(con)
    m = _lead(repo, "Maria Cabeleireira", tipo="mei", score=90)
    cfg.relatorio.incluir_pessoa_fisica_no_topo = True
    assert [x["id"] for x in selecionar(con, cfg).leads] == [m]


def test_export_csv_oculta_contato_de_optout(con, cfg, tmp_path):
    repo = Repo(con)
    _lead(repo, "Barbearia Alfa", score=80, idx=1, tel="+55 21 90000-0010")
    _lead(repo, "Salão Opt Out", score=70, idx=2, tel="+55 21 90000-0012")
    repo.add_suppression("telefone", "+5521900000012")
    destino = tmp_path / "out.csv"
    assert exportar_csv(con, cfg, destino) == 2
    rows = list(csv.DictReader(destino.open(encoding="utf-8-sig"), delimiter=";"))
    alfa, opt = rows
    assert alfa["telefone"] == "+5521900000010" and alfa["status"] == "novo" and alfa["suprimido"] == ""
    assert opt["telefone"] == "" and opt["whatsapp"] == "" and opt["suprimido"] == "sim"


def test_desempate_de_nota_por_sinais_reais_de_contato(con, cfg, tmp_path):
    repo = Repo(con)
    # todos com a mesma nota; ids na ordem de criação
    so_mail = _lead(repo, "A Só E-mail", idx=1, tel=None, email="contato@asoemail.com.br", score=48)
    typo = _lead(repo, "B E-mail Errado", idx=2, tel=None, email="dono@gmil.com", score=48)
    completo = _lead(repo, "C Completo", idx=3, tel="(21) 2000-0001", email="oi@ccompleto.com.br", score=48)
    so_tel = _lead(repo, "D Só Telefone", idx=4, tel="(21) 2000-0003", score=48)
    maior = _lead(repo, "E Nota Maior", idx=5, tel=None, email="oi@enotamaior.com.br", score=49)
    # D-032: nota; depois telefone válido + e-mail do próprio negócio; depois id
    esperado = [maior, completo, so_mail, so_tel, typo]
    assert [x["id"] for x in selecionar(con, cfg).leads] == esperado
    destino = tmp_path / "ordem.csv"
    exportar_csv(con, cfg, destino)
    assert [int(r["id"]) for r in csv.DictReader(destino.open(encoding="utf-8-sig"), delimiter=";")] == esperado


def test_so_cnpj_aparece_como_site_nao_verificado(con, cfg):
    repo = Repo(con)
    r = ingest(repo, RawBusiness(fonte="cnpj_receita", id_externo="12345678000199", nome="Oficina Só Cnpj",
                                 cidade="Rio Bonito", regiao="RJ", categoria="oficina_mecanica",
                                 telefones=["(21) 2000-0004"], cnpj="12345678000199"), repo_cfg())
    repo.add_inspection(r.business_id, InspectionResult(classe_site="sem_site", confianca="media"))
    repo.add_score(r.business_id, ScoreResult(score=24, breakdown={"site_nao_verificado": 24}, versao="v"), None)
    lead = selecionar(con, cfg).leads[0]
    assert lead["classe_rotulo"] == "Site não verificado (só CNPJ)" and lead["confianca"] == "baixa"
    assert lead["motivos"] == [("site não verificado", 24)]
    assert lead["nao_verificado"] is True


def test_so_osm_aparece_como_site_nao_verificado_no_relatorio_e_no_csv(con, cfg, tmp_path):
    """D-052: o OpenStreetMap também não informa site; o lead sai com a etiqueta "não verificado"."""
    repo = Repo(con)
    r = ingest(repo, RawBusiness(fonte="osm_overpass", id_externo="node/77", nome="Oficina Só Osm",
                                 cidade="Rio Bonito", regiao="RJ", categoria="oficina_mecanica",
                                 telefones=["(21) 2000-0005"]), repo_cfg())
    repo.add_inspection(r.business_id, InspectionResult(classe_site="sem_site", confianca="media"))
    repo.add_score(r.business_id, ScoreResult(score=24, breakdown={"site_nao_verificado": 24}, versao="v"), None)
    lead = selecionar(con, cfg).leads[0]
    assert lead["classe_rotulo"] == "Site não verificado (só OpenStreetMap)" and lead["confianca"] == "baixa"
    assert lead["nao_verificado"] is True
    assert lead["oportunidade_motivo"] == "não encontrei site (só no OpenStreetMap; não conferido no Google Maps)"
    assert "não encontrei" not in lead["rascunho"] and "WhatsApp" not in lead["rascunho"]
    html, md, _ = gerar_relatorio(con, cfg, marcar=False, agora=datetime(2026, 12, 7, 9, 0))
    texto_md, texto_html = md.read_text(encoding="utf-8"), html.read_text(encoding="utf-8")
    assert "Oficina Só Osm · score 24 · não verificado" in texto_md
    assert "1 com site não verificado (sem medição do site)" in texto_md
    assert '<span class="nv" title="Sem medição do site">não verificado</span>' in texto_html
    destino = tmp_path / "nv.csv"
    exportar_csv(con, cfg, destino)
    linha = next(csv.DictReader(destino.open(encoding="utf-8-sig"), delimiter=";"))
    assert linha["nao_verificado"] == "sim" and linha["confianca"] == "baixa"


def test_relatorio_nao_mostra_rede_ou_agenda_como_site(cfg):
    from radar_leads.report.builder import site_exibido

    for url in ("https://instagram.com/x", "https://linktr.ee/x", "https://agendeonline.salonsoft.com.br/x"):
        assert site_exibido({"site_url": url}, {"classe_site": "so_rede_social"}) is None, url
    assert site_exibido({"site_url": "https://b.com.br"}, {}) == "https://b.com.br"
    lead = {"nome": "X", "categoria": "barbearia"}
    agenda = {"classe_site": "plataforma_agendamento"}
    assert "e vi que vocês usam uma agenda online, mas não encontrei um site próprio." in _rasc(cfg, lead, agenda)
    assert "and saw you use an online booking page" in _rasc(cfg, lead, agenda, idioma="en")


def test_relatorio_avisa_email_digitado_errado_e_de_contador_sem_site_de_palpite(con, cfg):
    from radar_leads.report.builder import site_exibido

    repo = Repo(con)
    typo = _lead(repo, "Bar Typo", idx=1, tel=None, whats=None, email="dono@gmil.com", score=60)
    cont = _lead(repo, "Restaurante Contador", idx=2, tel="(21) 2000-0002", whats=None,
                 email="sac@exemplocontabilidade.com.br", score=50)
    so_cont = _lead(repo, "Só Contador", idx=3, tel=None, whats=None, email="fiscal@escritoriocontabil.com.br")
    assert repo.get_business(cont)["email"] is None and repo.get_business(so_cont)["email"] is None
    sel = selecionar(con, cfg)
    leads = {x["id"]: x for x in sel.leads}
    assert set(leads) == {typo, cont}  # e-mail de contador não conta como contato: "Só Contador" fica de fora
    assert "gmil.com → gmail.com?" in leads[typo]["avisos"][0]
    assert "contabilidade" in leads[cont]["avisos"][0] and leads[cont]["email"] is None
    md = gerar_relatorio(con, cfg, agora=datetime(2026, 12, 2, 9, 0))[1].read_text(encoding="utf-8")
    assert "⚠ Atenção: o domínio do e-mail parece erro de digitação" in md
    # "Site:" só quando a inspeção achou site ou a fonte informou; palpite que falhou não aparece
    assert site_exibido({"site_url": None}, {"classe_site": "sem_site", "url_testada": "https://gmil.com/"}) is None
    assert site_exibido({"site_url": None}, {"classe_site": "site_real", "url_final": "https://a.com.br/"}) \
        == "https://a.com.br/"
    assert site_exibido({"site_url": "https://b.com.br"}, {"classe_site": "site_quebrado"}) == "https://b.com.br"


# ---- possível MEI/EI pelo nome, sem CNPJ (D-039) -----------------------------------------------------------------


def test_regras_de_nome_de_pessoa(cfg):
    from radar_leads.normalize.pessoa import parece_nome_de_pessoa

    regras = cfg.nome_de_pessoa
    assert parece_nome_de_pessoa("Dra. Fulana de Tal da Silva", regras) == "título"
    assert parece_nome_de_pessoa("Dra. Beltrana Exemplo | Mundo BE", regras) == "título"
    assert parece_nome_de_pessoa("Joana cabeleireira", regras) == "nome + profissão"
    assert parece_nome_de_pessoa("Pedro Mecânico", regras) == "nome + profissão"
    assert parece_nome_de_pessoa("Carla Exemplo Nail Designer", regras) == "nome + profissão"
    for negocio in ["Espaço Bia Exemplo", "Fulana lanches", "Salão de Beleza Rita Exemplo", "Mecânica Super Exemplo",
                    "Dra. Paula Exemplo - Clínica Exemplo", "Exemploburguer", "Garage Exemplo", "Fulano motocar",
                    "Oficina Sicrano", "Studio Beltrano", "Mecânico 24h"]:
        assert parece_nome_de_pessoa(negocio, regras) is None, negocio


def test_nome_de_pessoa_sem_cnpj_sai_do_relatorio_so_com_a_chave_ligada(con, cfg):
    repo = Repo(con)
    a = _lead(repo, "Barbearia Alfa", score=80, idx=1, tel="+55 21 90000-0010")
    b = _lead(repo, "Joana Cabeleireira", score=90, idx=2, tel="+55 21 90000-0011")
    c = _lead(repo, "Pedro Barbeiro", score=85, idx=3, tel="+55 21 90000-0012", cnpj="33333333000133")
    cfg.nome_de_pessoa.omitir_sem_cnpj = False
    assert [x["id"] for x in selecionar(con, cfg).leads] == [b, c, a]  # desligada: nada muda
    cfg.nome_de_pessoa.omitir_sem_cnpj = True
    sel = selecionar(con, cfg)
    # com CNPJ quem decide é a natureza jurídica, não o nome
    assert [x["id"] for x in sel.leads] == [c, a]
    assert sel.omitidos_pessoa_fisica == 1 and sel.omitidos_nome_de_pessoa == 1


# ---- lugares grandes e redes (D-021) -----------------------------------------------------------------------------


def _negocio(repo, nome, idx, *, endereco=None, score=50.0, avaliacoes=None, data_abertura=None, cnpj=None):
    from radar_leads.normalize.address import normalizar_cidade
    from radar_leads.normalize.names import normalizar_nome

    bid = repo.insert_business({
        "nome": nome, "nome_normalizado": normalizar_nome(nome), "categoria": "restaurante", "cidade": "Rio Bonito",
        "cidade_normalizada": normalizar_cidade("Rio Bonito"), "regiao": "RJ", "endereco": endereco,
        "telefone_e164": f"+5521900001{idx:03d}", "primeira_fonte": "apify" if avaliacoes is not None else "teste",
        "data_abertura": data_abertura, "cnpj": cnpj,
    }, {})
    if avaliacoes is not None:
        repo.upsert_source_record(bid, "apify", f"lugar{idx}", {"num_avaliacoes": avaliacoes, "avaliacao": 4.5})
    repo.add_inspection(bid, InspectionResult(classe_site="sem_site", confianca="media"))
    repo.add_score(bid, ScoreResult(score=score, breakdown={"sem_site": score}, versao="v"), None)
    return bid


def test_grandes_e_redes_sinais_limites_e_chave(con, cfg, tmp_path):
    from radar_leads.report.grandes import GrandesERedes

    repo = Repo(con)
    cfg.grandes_e_redes.redes = ["Bob's", "Pizza Hut"]
    cfg.grandes_e_redes.mesmo_nome_enderecos_min = 3
    cfg.grandes_e_redes.avaliacoes_min = 1000
    rede = _negocio(repo, "Bob's Lanches", 1, score=95)
    bar = _negocio(repo, "Bar do Bob", 2, score=94)                    # "bob" sozinho não é a rede
    cantina = [_negocio(repo, "Cantina Exemplo", 10 + i, endereco=f"Rua das Flores, {i}00", score=93 - i)
               for i in range(1, 4)]                                   # mesmo nome em 3 endereços
    generico = [_negocio(repo, "Restaurante", 20 + i, endereco=f"Avenida Sete, {i}0", score=80)
                for i in range(1, 4)]                                  # nome genérico: não conta como rede
    sabor = [_negocio(repo, "Sabor Fictício", 30, endereco="Rua Doutor Matta, 100, Centro", score=79),
             _negocio(repo, "Sabor Fictício", 31, endereco="R. Doutor Matta 100", score=78),  # mesmo lugar
             _negocio(repo, "Sabor Fictício", 32, endereco="Rua do Carmo, 5", score=77)]
    lotada = _negocio(repo, "Pizzaria Lotada", 40, avaliacoes=1500, score=76)
    cheia = _negocio(repo, "Pizzaria Cheia", 41, avaliacoes=999, score=75)

    g = GrandesERedes(con, cfg)
    motivos = {bid: g.motivo(repo, repo.get_business(bid)) for bid in [rede, bar, *cantina, *generico, *sabor,
                                                                       lotada, cheia]}
    assert motivos[rede] == "rede conhecida (Bob's)"
    assert motivos[cantina[0]] == "mesmo nome em 3 endereços no banco"
    assert motivos[lotada] == "1500 avaliações no Google Maps"
    assert {bid for bid, m in motivos.items() if m} == {rede, *cantina, lotada}
    assert g.enderecos["sabor ficticio"] == 2  # o mesmo endereço escrito de dois jeitos conta uma vez

    # desligada (padrão): nada sai do relatório
    cfg.grandes_e_redes.omitir_do_relatorio = False
    todos = selecionar(con, cfg)
    assert rede in [x["id"] for x in todos.leads] and todos.grandes_e_redes == []
    # ligada: sai do relatório com o motivo, e continua no CSV
    cfg.grandes_e_redes.omitir_do_relatorio = True
    sel = selecionar(con, cfg)
    ids = [x["id"] for x in sel.leads]
    assert not {rede, *cantina, lotada} & set(ids) and {bar, cheia, *generico, *sabor} <= set(ids)
    assert ("Bob's Lanches", "rede conhecida (Bob's)") in sel.grandes_e_redes and len(sel.grandes_e_redes) == 5
    assert sel.elegiveis == len(ids) == 8
    html, md, _ = gerar_relatorio(con, cfg, marcar=False, agora=datetime(2026, 12, 3, 9, 0))
    assert "Pizzaria Lotada (1500 avaliações no Google Maps)" in md.read_text(encoding="utf-8")
    assert "5 lugares grandes ou redes" in md.read_text(encoding="utf-8")
    assert "Pizzaria Lotada (1500 avaliações no Google Maps)" in html.read_text(encoding="utf-8")
    destino = tmp_path / "grandes.csv"
    exportar_csv(con, cfg, destino)
    linhas = {r["nome"]: r for r in csv.DictReader(destino.open(encoding="utf-8-sig"), delimiter=";")}
    assert linhas["Bob's Lanches"]["grande_ou_rede"] == "rede conhecida (Bob's)"
    assert linhas["Bar do Bob"]["grande_ou_rede"] == ""


def test_sem_cnpj_e_sem_nome_de_pessoa_recebe_aviso_tipo_nao_verificado(con, cfg):
    from radar_leads.report.builder import AVISO_TIPO_NAO_VERIFICADO

    repo = Repo(con)
    sem = _negocio(repo, "Cantina Exemplo", 1)
    com = _negocio(repo, "Cantina Registrada", 2, cnpj="11222333000181")
    leads = {x["id"]: x for x in selecionar(con, cfg).leads}
    assert set(leads) == {sem, com}  # o aviso não omite ninguém (D-043)
    assert leads[sem]["tipo_nao_verificado"] and AVISO_TIPO_NAO_VERIFICADO in leads[sem]["avisos"]
    assert not leads[com]["tipo_nao_verificado"] and AVISO_TIPO_NAO_VERIFICADO not in leads[com]["avisos"]
    html, md, _ = gerar_relatorio(con, cfg, marcar=False, agora=datetime(2026, 12, 3, 9, 0))
    texto_md, texto_html = md.read_text(encoding="utf-8"), html.read_text(encoding="utf-8")
    assert texto_md.count("tipo não verificado (pode ser MEI)") == 1 and "1 com tipo não verificado" in texto_md
    assert "Atenção: tipo não verificado (pode ser MEI)" in texto_html


def test_lista_de_redes_do_config_compara_palavras_inteiras(con, cfg):
    from radar_leads.report.grandes import GrandesERedes

    g = GrandesERedes(con, cfg)
    assert g.rede("McDonald's Unidade Centro") == "McDonald's"
    assert g.rede("Burger King - Loja 2") == "Burger King"
    assert g.rede("Bob´s Lanches") == "Bob's"  # acento agudo no lugar do apóstrofo
    for pequeno in ("Bar do Bob", "Studio de Sobrancelhas da Fulana", "Lanchonete Subsolo Exemplo",
                    "Kingdom Exemplo Barbearia"):
        assert g.rede(pequeno) is None, pequeno


# ---- data de abertura no relatório (D-022) -----------------------------------------------------------------------


def test_rotulo_de_abertura():
    from datetime import date

    from radar_leads.report.builder import rotulo_abertura

    hoje = date(2026, 12, 3)
    assert rotulo_abertura("2025-03-10", hoje) == "aberta em 10/03/2025 (há 1 ano)"
    assert rotulo_abertura("2026-06-03", hoje) == "aberta em 03/06/2026 (há 6 meses)"
    assert rotulo_abertura("2026-11-03", hoje) == "aberta em 03/11/2026 (há 1 mês)"
    assert rotulo_abertura("2026-11-20", hoje) == "aberta em 20/11/2026 (há menos de 1 mês)"
    assert rotulo_abertura("2019-12-04", hoje) == "aberta em 04/12/2019 (há 6 anos)"
    assert rotulo_abertura(None, hoje) is None and rotulo_abertura("xx", hoje) is None


def test_relatorio_e_csv_mostram_data_de_abertura(con, cfg, tmp_path):
    repo = Repo(con)
    _negocio(repo, "Cantina Nova", 1, data_abertura="2026-06-03", cnpj="11111111000111")
    _negocio(repo, "Cantina Sem Data", 2)
    html, md, sel = gerar_relatorio(con, cfg, marcar=False, agora=datetime(2026, 12, 3, 9, 0))
    abertura = {x["nome"]: x["abertura"] for x in sel.leads}
    assert abertura["Cantina Nova"].startswith("aberta em 03/06/2026 (há ") and abertura["Cantina Sem Data"] is None
    assert "aberta em 03/06/2026" in html.read_text(encoding="utf-8")
    assert "aberta em 03/06/2026" in md.read_text(encoding="utf-8")
    destino = tmp_path / "abertura.csv"
    exportar_csv(con, cfg, destino)
    linhas = {r["nome"]: r for r in csv.DictReader(destino.open(encoding="utf-8-sig"), delimiter=";")}
    assert linhas["Cantina Nova"]["data_abertura"] == "2026-06-03"


def test_agregador_no_campo_site_nao_aparece_como_site(cfg):
    """D-052: o endereço de agregador ou diretório (Foursquare, TripAdvisor...) informado pela fonte não é site."""
    from radar_leads.report.builder import agregadores, site_exibido

    lista = agregadores(cfg)
    sem = {"classe_site": "sem_site"}
    assert site_exibido({"site_url": "https://4sq.com/AbCd"}, sem, lista) is None
    assert site_exibido({"site_url": "https://www.tripadvisor.pt/x"}, sem, lista) is None
    assert site_exibido({"site_url": "https://exemplo.com.br/"}, sem, lista) == "https://exemplo.com.br/"


def test_redes_novas_de_portugal_espanha_e_canada_saem_do_relatorio(con, cfg):
    """D-021, ampliada no D-052: redes comuns de Portugal, Espanha e Canadá. Nomes inteiros, sem pegar negócio
    pequeno com uma palavra parecida."""
    from radar_leads.report.grandes import GrandesERedes

    for rede in ("Swiss Chalet", "Pizza Pizza", "Subway", "Pizza Nova", "Tim Hortons", "Telepizza",
                 "Foster's Hollywood", "Vapiano", "Rodilla"):
        assert rede in cfg.grandes_e_redes.redes, rede
    g = GrandesERedes(con, cfg)
    assert g.rede("Swiss Chalet Express") == "Swiss Chalet"
    assert g.rede("Foster's Hollywood") == "Foster's Hollywood"
    assert g.rede("Pans & Company") == "Pans & Company"
    assert g.rede("Telepizza Centro") == "Telepizza"
    for pequeno in ("Sorveteria Hollywood Exemplo", "Pizzaria Exemplo", "Barbearia Swiss Exemplo", "Pizza Exemplo"):
        assert g.rede(pequeno) is None, pequeno
