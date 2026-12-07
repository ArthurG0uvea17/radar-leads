"""D-043: candidato por endereço + categoria e nomes do banco renormalizados. Nomes e endereços fictícios."""

from __future__ import annotations

from radar_leads.config import DedupeCfg
from radar_leads.db.repo import Repo
from radar_leads.ingest import ingest
from radar_leads.models import RawBusiness
from radar_leads.normalize.dedupe import (
    MOTIVO_ENDERECO,
    Candidato,
    encontrar_duplicata,
    mesma_rua_e_numero,
    rua_e_numero,
)
from radar_leads.normalize.names import limpar_nome_maps, normalizar_nome

CNAES = {"barbearia": ["9602501"], "salao_beleza": ["9602501", "9602502"], "restaurante": ["5611201"]}
CFG = DedupeCfg(cnaes_por_categoria=CNAES)
END_MAPS = "R. Sete de Setembro, 100 - Centro, Rio Bonito - RJ, 28800-000, Brasil"
END_CNPJ = "RUA SETE DE SETEMBRO, 100, SALA 2, CENTRO, CEP 28800-000"


def test_rua_e_numero_nos_formatos_do_maps_e_do_cnpj():
    assert rua_e_numero(END_MAPS) == ("sete de setembro", "100")
    assert rua_e_numero(END_CNPJ) == ("sete de setembro", "100")
    assert rua_e_numero("Av. 7 de Setembro, 050 - Centro") == ("7 de setembro", "50")
    for sem in ("RODOVIA BR 101, S/N, KM 257, POSSE", "Rio Bonito, RJ, 28800-000, Brasil",
                "Mercado Central, Rio Bonito - RJ", "Rua das Flores, 28800-000", "RUA DAS FLORES, 0, CENTRO",
                "Rua das Flores 100", None, ""):
        assert rua_e_numero(sem) is None, sem


def test_mesma_rua_e_numero():
    assert mesma_rua_e_numero("R. Maj. Fulano Tal, 217 - Centro", "RUA MAJOR FULANO TAL, 217, CENTRO", 85)
    assert mesma_rua_e_numero("R. Maj. Fulano Tal, 217 - Centro", "RUA MAJOR FULANO TAL, 219, CENTRO", 85) is None
    assert mesma_rua_e_numero("Rua das Flores, 217 - Centro", "RUA DOS PINHEIROS, 217, CENTRO", 85) is None


def _cnpj(id_=1, categoria="salao_beleza", cnae="9602501", tipo="mei", endereco=END_CNPJ, cnpj="11222333000181",
          nome="fulano de tal"):
    from radar_leads.normalize.address import normalizar_endereco

    return Candidato(id_, cnpj, nome, normalizar_endereco(endereco), endereco, categoria, cnae, tipo)


def _mapa(banco, *, nome="Zeca's Barbearia", categoria="barbearia", endereco=END_MAPS, cfg=CFG):
    from radar_leads.normalize.address import normalizar_endereco

    return encontrar_duplicata(
        cnpj=None, nome_normalizado=normalizar_nome(limpar_nome_maps(nome, "Rio Bonito")),
        endereco_normalizado=normalizar_endereco(endereco), por_cnpj=None, por_telefone=[], mesma_cidade=banco,
        cfg=cfg, modo_mapa=True, cidade_normalizada="rio bonito", endereco=endereco, categoria=categoria)


def test_mesmo_endereco_e_categoria_vira_candidato_mesmo_com_nome_do_dono():
    m = _mapa([_cnpj()])
    assert m and m.camada == "candidato_endereco" and m.business_id == 1 and m.motivo == MOTIVO_ENDERECO
    assert m.similaridade is not None and m.similaridade < 50  # o nome não ajudou
    assert m.similaridade_endereco == 100


def test_regra_de_endereco_nao_vale_sem_mesma_categoria_rua_numero_ou_cnpj():
    assert _mapa([_cnpj(categoria="restaurante", cnae="5611201")]) is None  # outra categoria
    assert _mapa([_cnpj()], categoria="restaurante") is None
    assert _mapa([_cnpj(endereco="RUA SETE DE SETEMBRO, 102, CENTRO")]) is None  # outro número
    assert _mapa([_cnpj(endereco="RUA DAS FLORES, 100, CENTRO")]) is None  # outra rua
    assert _mapa([_cnpj(cnpj=None)]) is None  # só o CNPJ conta: lugar do Maps com lugar do Maps não
    assert _mapa([_cnpj()], endereco="Rio Bonito, RJ, 28800-000, Brasil") is None  # Maps sem rua e número
    assert _mapa([_cnpj()], cfg=DedupeCfg(cnaes_por_categoria=CNAES, candidato_por_endereco=False)) is None


def test_casamento_por_nome_vem_antes_do_endereco():
    banco = [_cnpj(id_=1), _cnpj(id_=2, cnpj="99888777000166", nome="zeca barbearia", tipo="pj")]
    m = _mapa(banco)
    assert m and m.camada == "nome_cidade" and m.business_id == 2  # nome 100 e endereço compatível: aplica


def test_ingest_guarda_candidato_por_endereco_sem_aplicar_e_mostra_mei(con):
    from radar_leads.candidatos import listar

    repo = Repo(con)
    base = ingest(repo, RawBusiness(
        fonte="cnpj_receita", id_externo="11222333000181", cnpj="11222333000181", nome="Fulano de Tal",
        tipo_pessoa="mei", categoria="salao_beleza", cidade="Rio Bonito", regiao="RJ", endereco=END_CNPJ,
        payload_resumido={"cnae_principal": "9602501", "nome_origem": "razao_social"}), CFG)
    maps = RawBusiness(fonte="apify", id_externo="lugar1", nome="Zeca's Barbearia", categoria="barbearia",
                       cidade="Rio Bonito", regiao="RJ", endereco=END_MAPS, telefones=["(21) 90000-0018"],
                       site_url="https://zecasbarbearia.com.br")
    r = ingest(repo, maps, CFG)
    assert r.candidato and r.camada == "candidato_endereco" and r.business_id == base.business_id
    assert r.motivo == MOTIVO_ENDERECO
    # nada aplicado: nem telefone, nem site, nem a fonte ligada
    assert repo.contacts(base.business_id) == [] and repo.sources_of(base.business_id) == ["cnpj_receita"]
    assert repo.get_business(base.business_id)["site_url"] is None
    (c,) = listar(con)
    assert c["motivo"] == MOTIVO_ENDERECO and c["tipo_cnpj"] == "MEI" and c["nome_fonte"] == "Zeca's Barbearia"
    # outra categoria no mesmo endereço entra como negócio novo
    outro = ingest(repo, maps.model_copy(update={"id_externo": "lugar2", "nome": "Cantina da Vila",
                                                 "categoria": "restaurante", "telefones": ["(21) 90000-0021"]}), CFG)
    assert outro.novo and not outro.candidato


def test_config_leva_os_cnaes_das_categorias_para_o_dedupe(cfg):
    assert cfg.dedupe.cnaes_por_categoria["barbearia"] == cfg.categorias["barbearia"].cnae
    assert set(cfg.dedupe.cnaes_por_categoria) == set(cfg.categorias)


def test_cnae_de_estetica_compativel_com_salao_e_clinica_so_no_candidato(cfg):
    """D-045: CNPJ de estética (9602502) na mesma rua e número de um salão do Maps vira candidato. A categoria do
    CNPJ não muda, e barbearia continua sem par com estética."""
    d = cfg.dedupe
    assert d.cnaes_por_categoria["salao_beleza"] == ["9602501", "9602502"]
    assert "9602502" in d.cnaes_por_categoria["clinica_estetica"]
    assert cfg.categorias["salao_beleza"].cnae == ["9602501"]  # a categoria que o CNPJ recebe é a mesma de antes
    estetica = _cnpj(categoria="clinica_estetica", cnae="9602502")
    m = _mapa([estetica], nome="Studio Bela Flor", categoria="salao_beleza", cfg=d)
    assert m and m.camada == "candidato_endereco" and m.motivo == MOTIVO_ENDERECO
    clinica = _mapa([estetica], nome="Espaço Bela Pele", categoria="clinica_estetica", cfg=d)
    assert clinica and clinica.camada == "candidato_endereco"
    assert _mapa([estetica], categoria="barbearia", cfg=d) is None


def test_renormalizar_nomes_do_banco(con):
    repo = Repo(con)

    def novo(nome, nn, cidade):
        return repo.insert_business({"nome": nome, "nome_normalizado": nn, "cidade_normalizada": cidade,
                                     "primeira_fonte": "teste"}, {})

    a = novo("Zeca's Barbearia", "zeca s barbearia", "rio bonito")  # gravado com a regra antiga
    b = novo("Fulano Bar", "fulano bar", "rio bonito")
    c = novo("Bob's", "bob s", "silva jardim")
    assert repo.renormalizar_nomes("rio bonito") == 1
    assert repo.get_business(a)["nome_normalizado"] == "zeca barbearia"
    assert repo.get_business(b)["nome_normalizado"] == "fulano bar"
    assert repo.get_business(c)["nome_normalizado"] == "bob s"  # outra cidade fica para o run dela
    assert repo.renormalizar_nomes() == 1 and repo.get_business(c)["nome_normalizado"] == "bob"
