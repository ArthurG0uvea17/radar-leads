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


@pytest.mark.parametrize("fontes", [{"cnpj_receita"}, {"osm_overpass"}, {"cnpj_receita", "osm_overpass"}])
def test_so_cnpj_ou_osm_sem_site_vira_site_nao_verificado_com_confianca_baixa(cfg, fontes):
    from radar_leads.scoring import ROTULOS

    peso, mult = cfg.scoring.pesos["sem_site"], cfg.scoring.confianca_sem_site
    assert cfg.scoring.versao == "2026.12-v5"  # a regra da v3 segue na v5
    # D-031 e D-052: nem a Receita nem o OpenStreetMap informam se há site; a confiança da inspeção (média/alta)
    # não vale para quem só eles conhecem. Na nota v3: 40 x 0,6 = 24, em vez de 40 x 0,85 = 34.
    for conf in ("baixa", "media", "alta"):
        r = pontuar(_s(classe_site="sem_site", confianca=conf, fontes=frozenset(fontes)), cfg, HOJE)
        assert "sem_site" not in r.breakdown, conf
        assert r.breakdown["site_nao_verificado"] == pytest.approx(peso * mult["baixa"]) == pytest.approx(24), conf
    assert ROTULOS["site_nao_verificado"] == "site não verificado"
    # com uma fonte do Maps segue "não encontrei site" com a confiança da inspeção
    misto = pontuar(_s(classe_site="sem_site", confianca="media", fontes=frozenset({*fontes, "apify"})), cfg, HOJE)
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


def test_nota_v2_continua_disponivel_para_comparar(cfg):
    """v2 (D-031): só o CNPJ era "não verificado"; o negócio só do OpenStreetMap ficava com a confiança da inspeção."""
    cfg.scoring.versao, cfg.scoring.fontes_sem_verificacao_de_site = "2026.12-v2", ["cnpj_receita"]
    so_osm = pontuar(_s(classe_site="sem_site", confianca="media", fontes=frozenset({"osm_overpass"})), cfg, HOJE)
    assert so_osm.breakdown["sem_site"] == pytest.approx(34) and so_osm.versao == "2026.12-v2"
    so_cnpj = pontuar(_s(classe_site="sem_site", confianca="media", fontes=frozenset({"cnpj_receita"})), cfg, HOJE)
    assert so_cnpj.breakdown["site_nao_verificado"] == pytest.approx(24)


# ---- site quebrado: o peso segue a causa (D-052, v4) ---------------------------------------------------------

@pytest.mark.parametrize(("status", "erro", "chave", "peso"), [
    (None, "dns", "site_quebrado", 30), (None, "ssl", "site_quebrado", 30), (200, "estacionado", "site_quebrado", 30),
    (404, None, "site_quebrado", 25.5), (500, None, "site_quebrado", 25.5), (None, "timeout", "site_quebrado", 25.5),
    (403, None, "site_quebrado_nao_verificado", 18), (200, "pagina_vazia", "site_quebrado_nao_verificado", 18),
    (200, None, "site_quebrado_nao_verificado", 18),  # inspeção antiga sem a causa: na dúvida, não verificado
])
def test_peso_do_site_quebrado_segue_a_causa(cfg, status, erro, chave, peso):
    from radar_leads.scoring import ROTULOS

    assert cfg.scoring.versao == "2026.12-v5" and cfg.scoring.pesos["site_quebrado"] == 30
    r = pontuar(_s(classe_site="site_quebrado", confianca="alta", http_status=status, erro=erro), cfg, HOJE)
    assert r.breakdown[chave] == pytest.approx(peso)
    assert len({"site_quebrado", "site_quebrado_nao_verificado"} & set(r.breakdown)) == 1
    assert ROTULOS["site_quebrado_nao_verificado"].startswith("site não verificado")


def test_nota_v3_do_site_quebrado_continua_disponivel_para_comparar(cfg):
    """v3: peso inteiro para qualquer site quebrado. Sem `confianca_site_quebrado` no config, a regra é a da v3."""
    cfg.scoring.versao, cfg.scoring.confianca_site_quebrado = "2026.12-v3", {}
    r = pontuar(_s(classe_site="site_quebrado", http_status=403), cfg, HOJE)
    assert r.breakdown["site_quebrado"] == pytest.approx(30) and r.versao == "2026.12-v3"


def test_sinais_le_status_e_erro_da_inspecao():
    s = sinais_de({"telefone_e164": None}, {"classe_site": "site_quebrado", "http_status": 403, "erro": None})
    assert (s.classe_site, s.http_status, s.erro) == ("site_quebrado", 403, None)


# ---- e-mail de domínio inexistente (D-054, v5) -----------------------------------------------------------------

INSP_DNS = {"classe_site": "site_quebrado", "confianca": "alta", "erro": "dns",
            "url_testada": "https://www.negocio-ficticio.example/"}


def test_sinais_marcam_email_de_dominio_inexistente():
    morto = sinais_de({"email": "contato@negocio-ficticio.example"}, INSP_DNS)
    sub = sinais_de({"email": "loja@mail.negocio-ficticio.example"}, INSP_DNS)
    outro = sinais_de({"email": "contato@outro-ficticio.example"}, INSP_DNS)
    no_ar = sinais_de({"email": "contato@negocio-ficticio.example"}, {**INSP_DNS, "erro": "ssl"})
    assert morto.email and morto.email_dominio_inexistente
    assert sub.email_dominio_inexistente
    assert outro.email and not outro.email_dominio_inexistente
    assert not no_ar.email_dominio_inexistente


def test_v5_nao_soma_email_de_dominio_inexistente(cfg):
    assert cfg.scoring.versao == "2026.12-v5" and cfg.scoring.email_de_dominio_inexistente_conta is False
    tel = "+5521900000024"  # celular fictício: o lead tem outro canal
    com_tel = pontuar(sinais_de({"email": "contato@negocio-ficticio.example", "telefone_e164": tel}, INSP_DNS),
                      cfg, HOJE)
    assert "email" not in com_tel.breakdown and "sem_contato" not in com_tel.breakdown
    assert com_tel.breakdown["telefone_movel"] == cfg.scoring.pesos["telefone_movel"]
    # o e-mail morto era o único contato: não é canal, então vale o "sem forma de contato"
    so_email = pontuar(sinais_de({"email": "contato@negocio-ficticio.example"}, INSP_DNS), cfg, HOJE)
    assert "email" not in so_email.breakdown
    assert so_email.breakdown["sem_contato"] == cfg.scoring.pesos["sem_contato"]
    # e-mail de outro domínio continua somando
    vivo = pontuar(sinais_de({"email": "contato@outro-ficticio.example"}, INSP_DNS), cfg, HOJE)
    assert vivo.breakdown["email"] == cfg.scoring.pesos["email"] and "sem_contato" not in vivo.breakdown
    assert com_tel.versao == "2026.12-v5"


def test_nota_v4_do_email_de_dominio_inexistente_continua_disponivel_para_comparar(cfg):
    """v4: o e-mail conta mesmo com o domínio inexistente. Sem `email_de_dominio_inexistente_conta` no config, a
    regra é a da v4."""
    from radar_leads.config import ScoringCfg

    assert ScoringCfg(versao="x", pesos={}).email_de_dominio_inexistente_conta is True
    cfg.scoring.versao, cfg.scoring.email_de_dominio_inexistente_conta = "2026.12-v4", True
    r = pontuar(sinais_de({"email": "contato@negocio-ficticio.example"}, INSP_DNS), cfg, HOJE)
    assert r.breakdown["email"] == cfg.scoring.pesos["email"] and "sem_contato" not in r.breakdown
    assert r.versao == "2026.12-v4"
