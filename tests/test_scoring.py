from __future__ import annotations

from datetime import date

import pytest

from radar_leads.scoring import Sinais, pontuar, sinais_de

HOJE = date(2026, 12, 1)


def _s(**kw):
    base = dict(categoria="barbearia", cidade="rio bonito", telefone_movel=True)
    base.update(kw)
    return Sinais(**base)


def test_breakdown_soma_e_versao(cfg):
    r = pontuar(_s(classe_site="sem_site", confianca="alta", whatsapp=True, email=True), cfg, HOJE)
    p = cfg.scoring.pesos
    assert r.breakdown == {"sem_site": p["sem_site"], "whatsapp": p["whatsapp"], "telefone_movel": p["telefone_movel"],
                           "email": p["email"], "categoria_alvo": p["categoria_alvo"], "cidade_alvo": p["cidade_alvo"]}
    assert r.score == pytest.approx(sum(r.breakdown.values()))
    assert r.versao == cfg.scoring.versao


@pytest.mark.parametrize(("conf", "mult"), [("baixa", 0.6), ("media", 0.85), ("alta", 1.0)])
def test_confianca_multiplica_sem_site(cfg, conf, mult):
    r = pontuar(_s(classe_site="sem_site", confianca=conf), cfg, HOJE)
    assert r.breakdown["sem_site"] == pytest.approx(cfg.scoring.pesos["sem_site"] * mult)


def test_so_cnpj_sem_site_vira_site_nao_verificado_com_confianca_baixa(cfg):
    from radar_leads.scoring import ROTULOS

    peso, mult = cfg.scoring.pesos["sem_site"], cfg.scoring.confianca_sem_site
    # D-031: a Receita não informa site; confiança da inspeção (média/alta) não vale para quem só o CNPJ conhece
    for conf in ("baixa", "media", "alta"):
        r = pontuar(_s(classe_site="sem_site", confianca=conf, fontes=frozenset({"cnpj_receita"})), cfg, HOJE)
        assert "sem_site" not in r.breakdown, conf
        assert r.breakdown["site_nao_verificado"] == pytest.approx(peso * mult["baixa"]), conf
    assert ROTULOS["site_nao_verificado"] == "site não verificado"
    # com outra fonte (OSM, Maps) segue "não encontrei site" com a confiança da inspeção
    misto = pontuar(_s(classe_site="sem_site", confianca="media", fontes=frozenset({"cnpj_receita", "osm_overpass"})),
                    cfg, HOJE)
    assert misto.breakdown["sem_site"] == pytest.approx(peso * mult["media"])
    assert "site_nao_verificado" not in misto.breakdown
    # fontes desconhecidas não mudam nada; e só vale para "sem site"
    assert "sem_site" in pontuar(_s(classe_site="sem_site", confianca="alta"), cfg, HOJE).breakdown
    real = pontuar(_s(classe_site="site_real", fontes=frozenset({"cnpj_receita"})), cfg, HOJE)
    assert "site_real" in real.breakdown and "site_nao_verificado" not in real.breakdown


def test_sinais_de_guarda_as_fontes():
    s = sinais_de({}, {"classe_site": "sem_site"}, {"cnpj_receita": {}, "apify": {"avaliacao": 4.0}})
    assert s.fontes == {"cnpj_receita", "apify"}
    assert sinais_de({}, None).fontes == frozenset()


def test_site_real_moderno_penalizado_e_problemas_somam(cfg):
    moderno = pontuar(_s(classe_site="site_real", ssl=True, mobile=True, tempo_ms=800, form_contato=True), cfg, HOJE)
    ruim = pontuar(_s(classe_site="site_real", ssl=False, mobile=False, tempo_ms=5000, form_contato=False,
                      construtor=True), cfg, HOJE)
    assert moderno.breakdown["site_real"] < 0
    problemas = {"sem_ssl", "sem_mobile", "site_lento", "sem_form_contato", "construtor_dominio_proprio"}
    assert problemas <= set(ruim.breakdown)
    assert ruim.score > moderno.score
    sem = pontuar(_s(classe_site="sem_site", confianca="baixa"), cfg, HOJE)
    assert sem.score > moderno.score


def test_sem_contato_penaliza_mas_fixo_conta_como_contato(cfg):
    r = pontuar(_s(telefone_movel=False, classe_site="sem_site"), cfg, HOJE)
    assert r.breakdown["sem_contato"] < 0
    r2 = pontuar(_s(telefone_movel=False, telefone_fixo=True, classe_site="sem_site"), cfg, HOJE)
    assert "sem_contato" not in r2.breakdown


def test_categoria_cidade_e_empresa_recente(cfg):
    r = pontuar(_s(categoria="padaria", cidade="niteroi", data_abertura="2026-06-01"), cfg, HOJE)
    assert "categoria_alvo" not in r.breakdown and "cidade_alvo" not in r.breakdown
    assert "empresa_recente" in r.breakdown
    assert "empresa_recente" not in pontuar(_s(data_abertura="2010-01-01"), cfg, HOJE).breakdown
    assert "empresa_recente" not in pontuar(_s(data_abertura="lixo"), cfg, HOJE).breakdown


def test_avaliacoes_altas_com_presenca_fraca(cfg):
    r = pontuar(_s(classe_site="so_rede_social", avaliacao=4.8, num_avaliacoes=120), cfg, HOJE)
    assert "avaliacoes_altas_presenca_fraca" in r.breakdown
    r2 = pontuar(_s(classe_site="site_real", avaliacao=4.8, num_avaliacoes=120), cfg, HOJE)
    assert "avaliacoes_altas_presenca_fraca" not in r2.breakdown
    r3 = pontuar(_s(classe_site="so_rede_social", avaliacao=4.8, num_avaliacoes=5), cfg, HOJE)
    assert "avaliacoes_altas_presenca_fraca" not in r3.breakdown


def test_pesos_configuraveis(cfg):
    cfg.scoring.pesos["sem_site"] = 100
    cfg.scoring.versao = "teste-v2"
    r = pontuar(_s(classe_site="sem_site", confianca="alta"), cfg, HOJE)
    assert r.breakdown["sem_site"] == 100 and r.versao == "teste-v2"


def test_sinais_de_business_e_inspecao():
    b = {"telefone_e164": "+5521900000024", "email": "a@b.com", "categoria": "barbearia", "cidade": "Rio Bonito",
         "cidade_normalizada": "rio bonito", "data_abertura": None}
    insp = {"classe_site": "site_real", "confianca": "alta", "ssl": 0, "mobile": 1, "tempo_ms": 100,
            "form_contato": None, "tecnologia": "wix", "whatsapp": "+5521900000024"}
    s = sinais_de(b, insp, {"x": {"avaliacao": 4.9, "num_avaliacoes": 30}})
    assert s.ssl is False and s.mobile is True and s.form_contato is None
    assert s.construtor and s.whatsapp and s.telefone_movel and not s.telefone_fixo and s.email
    assert s.avaliacao == 4.9
    assert not sinais_de(b, {"tecnologia": "wordpress"}).construtor
    vazio = sinais_de({"telefone_e164": "+552120000002"}, None)
    assert vazio.telefone_fixo and vazio.classe_site is None
