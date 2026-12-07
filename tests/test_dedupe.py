from __future__ import annotations

from radar_leads.config import DedupeCfg
from radar_leads.db.repo import Repo
from radar_leads.ingest import ingest
from radar_leads.models import RawBusiness
from radar_leads.normalize.dedupe import Candidato, encontrar_duplicata, mesclar

CFG = DedupeCfg(limiar_nome=88, limiar_endereco=70, telefone_compartilhado_min=3)


def _find(**kw):
    base = dict(cnpj=None, nome_normalizado="barbearia do ze", endereco_normalizado=None,
                por_cnpj=None, por_telefone=[], mesma_cidade=[], cfg=CFG)
    base.update(kw)
    return encontrar_duplicata(**base)


# ---- camadas (função pura) -----------------------------------------------


def test_camada_cnpj():
    m = _find(cnpj="11222333000181", por_cnpj=Candidato(7, "11222333000181", "outro nome"))
    assert m and m.business_id == 7 and m.camada == "cnpj"


def test_camada_telefone():
    m = _find(por_telefone=[Candidato(3, None, "ze barbearia")])
    assert m and m.business_id == 3 and m.camada == "telefone"


def test_telefone_com_cnpj_diferente_nao_funde():
    m = _find(cnpj="11222333000181", por_telefone=[Candidato(3, "99888777000166", "barbearia do ze")])
    assert m is None


def test_camada_nome_cidade_acima_do_limiar():
    m = _find(nome_normalizado="barbearia do ze",
              mesma_cidade=[Candidato(5, None, "barbearia ze"), Candidato(6, None, "barbearia do ze")])
    assert m and m.business_id == 6 and m.camada == "nome_cidade" and m.similaridade == 100


def test_nome_abaixo_do_limiar_nao_funde():
    assert _find(nome_normalizado="barbearia do ze", mesma_cidade=[Candidato(5, None, "barbearia do joao")]) is None
    assert _find(nome_normalizado="restaurante sabor", mesma_cidade=[Candidato(5, None, "restaurante")]) is None


def test_endereco_diferente_bloqueia_fuzzy():
    m = _find(nome_normalizado="pizzaria bella", endereco_normalizado="rua alfa 10 centro",
              mesma_cidade=[Candidato(9, None, "pizzaria bella", "avenida beta 900 boa esperanca")])
    assert m is None
    m2 = _find(nome_normalizado="pizzaria bella", endereco_normalizado="rua alfa 10 centro",
               mesma_cidade=[Candidato(9, None, "pizzaria bella", "rua alfa 10")])
    assert m2 and m2.business_id == 9


def test_fuzzy_respeita_cnpj_diferente():
    m = _find(cnpj="11222333000181", mesma_cidade=[Candidato(5, "99888777000166", "barbearia do ze")])
    assert m is None


# ---- mesclagem ---------------------------------------------------------------


def test_mescla_preenche_vazio_e_mantem_existente():
    ex = {"nome": "Barbearia do Zé", "endereco": "Rua A, 10", "email": None, "site_url": "https://ze.com.br/",
          "tipo_pessoa": "desconhecido", "redes": {"instagram": "https://instagram.com/ze"}}
    novo = {"nome": "BARBEARIA DO ZE LTDA", "endereco": "Rua A, 10 - Centro, Rio Bonito", "email": "ze@ze.com.br",
            "site_url": "https://outro.com/", "tipo_pessoa": "pj", "cnpj": "11222333000181",
            "redes": {"instagram": "https://instagram.com/outro", "facebook": "https://facebook.com/ze"}}
    upd, origem = mesclar(ex, novo, "cnpj_receita", {"nome": "osm_overpass", "endereco": "osm_overpass"})
    assert "nome" not in upd                                   # nome forte existente fica
    assert upd["endereco"] == "Rua A, 10 - Centro, Rio Bonito"  # mais completo
    assert upd["email"] == "ze@ze.com.br"
    assert "site_url" not in upd
    assert upd["tipo_pessoa"] == "pj"
    assert upd["cnpj"] == "11222333000181"
    assert upd["redes"] == {"instagram": "https://instagram.com/ze", "facebook": "https://facebook.com/ze"}
    assert origem["endereco"] == "cnpj_receita" and origem["email"] == "cnpj_receita"
    assert origem["nome"] == "osm_overpass" and origem["redes.facebook"] == "cnpj_receita"


def test_nome_fraco_da_razao_social():
    # existente veio da razão social (fraco) -> nome forte do OSM substitui
    upd, origem = mesclar({"nome": "Jose da Silva"}, {"nome": "Barbearia do Zé"}, "osm_overpass",
                          {"nome": "cnpj_receita:razao_social"})
    assert upd["nome"] == "Barbearia do Zé" and origem["nome"] == "osm_overpass"
    # existente forte -> nome fraco não substitui
    upd2, _ = mesclar({"nome": "Barbearia do Zé"}, {"nome": "Jose da Silva"}, "cnpj_receita",
                      {"nome": "osm_overpass"}, nome_fraco=True)
    assert "nome" not in upd2


# ---- ingestão ponta a ponta (SQLite) -----------------------------------------


def _raw(**kw):
    base = dict(fonte="osm_overpass", id_externo="node/1", nome="Barbearia do Zé", cidade="Rio Bonito",
                regiao="RJ", categoria="barbearia")
    base.update(kw)
    return RawBusiness(**base)


def test_ingest_idempotente(con):
    repo = Repo(con)
    r1 = ingest(repo, _raw(telefones=["(21) 90000-0024"]), CFG)
    r2 = ingest(repo, _raw(telefones=["(21) 90000-0024"]), CFG)
    assert r1.novo and not r2.novo and r1.business_id == r2.business_id
    assert con.execute("SELECT count(*) FROM businesses").fetchone()[0] == 1
    assert con.execute("SELECT count(*) FROM source_records").fetchone()[0] == 1
    assert repo.get_status(r1.business_id)["status"] == "novo"


def test_ingest_funde_por_telefone_entre_fontes(con):
    repo = Repo(con)
    a = ingest(repo, _raw(telefones=["21 90000-0024"]), CFG)
    b = ingest(repo, _raw(fonte="cnpj_receita", id_externo="11222333000181", nome="ZE CORTES",
                          razao_social="JOSE DA SILVA 12345678901", cnpj="11.222.333/0001-81",
                          telefones=["21900000024"], emails=["ze.exemplo@gmail.com"], tipo_pessoa="mei",
                          payload_resumido={"nome_origem": "fantasia"}), CFG)
    assert b.business_id == a.business_id and b.camada == "telefone"
    biz = repo.get_business(a.business_id)
    assert biz["cnpj"] == "11222333000181"
    assert biz["tipo_pessoa"] == "mei"
    assert biz["razao_social"] == "JOSE DA SILVA"          # CPF removido
    assert biz["email"] == "ze.exemplo@gmail.com"
    assert biz["origem_campos"]["cnpj"] == "cnpj_receita"
    assert set(repo.sources_of(a.business_id)) == {"osm_overpass", "cnpj_receita"}


def test_ingest_telefone_de_contador_nao_funde_e_nao_vira_principal(con):
    repo = Repo(con)
    contador = "(21) 2000-0002"
    ids = []
    for i, nome in enumerate(["Padaria Alfa", "Oficina Beta", "Salão Gama"]):
        cnpj = f"1122233300{i:02d}81".ljust(14, "0")[:14]
        r = ingest(repo, _raw(fonte="cnpj_receita", id_externo=cnpj, nome=nome, cnpj=cnpj,
                              telefones=[contador]), CFG)
        ids.append(r.business_id)
    assert len(set(ids)) == 3
    # um registro do OSM sem CNPJ com o mesmo telefone: telefone compartilhado não serve de chave
    r = ingest(repo, _raw(id_externo="node/99", nome="Pizzaria Delta", telefones=[contador]), CFG)
    assert r.novo
    repo.recompute_primary_contacts(CFG.telefone_compartilhado_min)
    for bid in [*ids, r.business_id]:
        assert repo.get_business(bid)["telefone_e164"] is None


def test_ingest_principal_prefere_celular_nao_compartilhado(con):
    repo = Repo(con)
    r = ingest(repo, _raw(telefones=["(21) 2000-0009; (21) 90000-0024"]), CFG)
    repo.recompute_primary_contacts(3)
    assert repo.get_business(r.business_id)["telefone_e164"] == "+5521900000024"


def test_ingest_fuzzy_nome_cidade(con):
    repo = Repo(con)
    a = ingest(repo, _raw(nome="Hamburgueria Brasa Burger"), CFG)
    b = ingest(repo, _raw(fonte="cnpj_receita", id_externo="x1", nome="HAMBURGUERIA BRASA BURGER LTDA"), CFG)
    c = ingest(repo, _raw(id_externo="node/2", nome="Brasa Burger", cidade="Silva Jardim"), CFG)
    assert b.business_id == a.business_id and b.camada == "nome_cidade"
    assert c.novo  # outra cidade


def test_casamento_so_por_nome_abaixo_de_90_vira_candidato_sem_aplicar(con):
    import pytest
    from rapidfuzz import fuzz

    from radar_leads.normalize.names import normalizar_nome

    repo = Repo(con)
    cfg = DedupeCfg(limiar_nome=60, limiar_endereco=70, telefone_compartilhado_min=3, limiar_nome_aplicar=90)
    base = ingest(repo, _raw(fonte="cnpj_receita", id_externo="11111111000111", cnpj="11111111000111",
                             nome="Barbearia Navalha Ltda", telefones=[],
                             endereco="Rua Sete de Setembro, 100, Centro"), cfg)
    maps = _raw(fonte="apify", id_externo="p1", nome="Barbearia Navalha de Ouro", telefones=["(21) 90000-0025"],
                site_url="https://navalhadeouro.com.br")
    sim = fuzz.token_sort_ratio(normalizar_nome(maps.nome), normalizar_nome("Barbearia Navalha Ltda"))
    assert 60 <= sim < 90
    r = ingest(repo, maps, cfg)
    # D-035: nada aplicado e a fonte não é ligada ao negócio; fica como candidato com a similaridade
    assert r.candidato and r.business_id == base.business_id and r.similaridade == pytest.approx(sim)
    b = repo.get_business(base.business_id)
    assert b["site_url"] is None and b["telefone_e164"] is None
    assert repo.contacts(base.business_id) == [] and repo.sources_of(base.business_id) == ["cnpj_receita"]
    cand = repo.candidatos()
    assert len(cand) == 1 and cand[0]["similaridade"] == pytest.approx(sim)
    assert cand[0]["dados"]["site"] == "https://navalhadeouro.com.br" and cand[0]["nome_fonte"] == maps.nome
    assert cand[0]["dados"]["registro"]["nome"] == maps.nome  # registro inteiro guardado (D-037)
    ingest(repo, maps, cfg)
    assert len(repo.candidatos()) == 1  # re-leitura não duplica
    # 90 ou mais, mas sem endereço para conferir: candidato também (fonte do Maps, D-037)
    sem_end = _raw(fonte="apify", id_externo="p3", nome="Barbearia Navalha", telefones=["(21) 90000-0027"])
    r0 = ingest(repo, sem_end, cfg)
    assert r0.candidato and r0.motivo == "sem endereço para comparar" and repo.contacts(base.business_id) == []
    # 90 ou mais e endereço compatível: aplica e guarda como casou, também na re-leitura
    igual = _raw(fonte="apify", id_externo="p2", nome="Barbearia Navalha", telefones=["(21) 90000-0026"],
                 endereco="R. Sete de Setembro, 100 - Centro, Rio Bonito - RJ")
    r2 = ingest(repo, igual, cfg)
    assert not r2.candidato and r2.camada == "nome_cidade" and r2.similaridade == 100
    assert {c["valor"] for c in repo.contacts(base.business_id)} == {"+5521900000026"}
    casou = {"camada": "nome_cidade", "similaridade": 100.0}
    assert repo.source_payloads(base.business_id)["apify"]["casamento"] == casou
    ingest(repo, igual, cfg)
    assert repo.source_payloads(base.business_id)["apify"]["casamento"] == casou


def test_ingest_nome_fraco_substituido_por_osm(con):
    repo = Repo(con)
    a = ingest(repo, _raw(fonte="cnpj_receita", id_externo="c1", nome="MARIA SOUZA 12345678901",
                          cnpj="11222333000181", telefones=["21 90000-0024"],
                          payload_resumido={"nome_origem": "razao_social"}), CFG)
    assert repo.get_business(a.business_id)["nome"] == "Maria Souza"
    ingest(repo, _raw(nome="Studio Maria Beleza", telefones=["21 90000-0024"]), CFG)
    biz = repo.get_business(a.business_id)
    assert biz["nome"] == "Studio Maria Beleza"
    assert biz["nome_normalizado"] == "studio maria beleza"


# ---- camada de nome para fontes do Google Maps (D-037) -----------------------------------------------------------


def _mapa(nome, mesma_cidade, endereco="rua sete de setembro 100 centro"):
    from radar_leads.normalize.names import limpar_nome_maps, normalizar_nome

    return _find(nome_normalizado=normalizar_nome(limpar_nome_maps(nome, "Rio Bonito")),
                 endereco_normalizado=endereco, mesma_cidade=mesma_cidade, modo_mapa=True,
                 cidade_normalizada="rio bonito", cfg=DedupeCfg())


def test_mapa_aplica_com_nome_limpo_e_endereco_compativel():
    banco = [Candidato(23, None, "exemplo burger", "rua sete de setembro 100 centro rio bonito")]
    m = _mapa("Exemplo Burger | Hamburgueria e Pizzaria em Rio Bonito", banco)
    assert m and m.camada == "nome_cidade" and m.business_id == 23 and m.similaridade == 100
    banco = [Candidato(586, "11111111000111", "barbearia beltrano exemplo", "rua sete de setembro 100")]
    m = _mapa("Barbearia Beltrano Exemplo - 1ª Barbearia por assinatura da Região - Barbearia em Rio Bonito", banco)
    assert m and m.camada == "nome_cidade" and m.business_id == 586


def test_mapa_nome_alto_com_endereco_fraco_ou_ausente_vira_candidato():
    m = _mapa("Restaurante Sabiá", [Candidato(400, "1", "restaurante sabia", "avenida xv de novembro 900 bairro x")])
    assert m and m.camada == "candidato_nome" and m.motivo == "endereço diferente" and m.similaridade == 100
    m = _mapa("Restaurante Sabiá", [Candidato(400, "1", "restaurante sabia", None)])
    assert m and m.camada == "candidato_nome" and m.motivo == "sem endereço para comparar"


def test_mapa_um_nome_contido_no_outro_vira_candidato_so_se_o_menor_identifica():
    m = _mapa("Pesqueiro_XYZ", [Candidato(19, None, "pesqueiro", None)])
    assert m and m.camada == "candidato_nome" and m.motivo == "um nome contém o outro"
    m = _mapa("Oficina Mecânica Exemplo", [Candidato(336, "2", "xy oficina mecanica", "avenida y 50")])
    assert m and m.camada == "candidato_nome" and m.business_id == 336
    # "Barbearia" sozinho no banco não puxa toda barbearia do Maps como candidata
    assert _mapa("Barbearia Navalha Preta", [Candidato(5, None, "barbearia", None)]) is None


def test_mapa_aplicar_ganha_de_candidato_e_fontes_comuns_seguem_a_regra_antiga():
    banco = [Candidato(1, None, "exemplo burger", None),
             Candidato(2, None, "exemplo burger", "rua sete de setembro 100 centro")]
    m = _mapa("Exemplo Burger", banco)
    assert m and m.camada == "nome_cidade" and m.business_id == 2
    # fora do modo Maps: nome igual sem endereço continua casando (CNPJ, OSM), como antes
    m = _find(nome_normalizado="exemplo burger", mesma_cidade=[Candidato(1, None, "exemplo burger", None)])
    assert m and m.camada == "nome_cidade"
