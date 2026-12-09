"""Oportunidade de venda de cada lead (D-042, D-052): regras, sinais medidos, rascunhos e relatório. A nota não muda."""

from __future__ import annotations

import csv
from dataclasses import replace
from datetime import datetime

import pytest

from radar_leads.config import OportunidadesCfg, RemetenteCfg
from radar_leads.db.repo import Repo
from radar_leads.models import InspectionResult, ScoreResult
from radar_leads.report.builder import gerar_relatorio, selecionar
from radar_leads.report.drafts import fato_en, fato_pt, rascunho_en, rascunho_pt
from radar_leads.report.export import exportar_csv
from radar_leads.report.oportunidades import Fatos, analisar, classificar, fatos_legiveis, sinais_automacao

REM = RemetenteCfg(nome="Fulano Sobrenome", marca="Fulano Web", email="contato@fulano.example", site="https://fulano.example",
                   cidade="Rio Bonito")
MOVIMENTO = {"whatsapp": "wa_me", "avaliacao": 4.8, "num_avaliacoes": 120}
SITE_OK = {"classe_site": "site_real", "host_site": "exemplo.com.br"}
PROMESSAS = ("mais clientes", "garant", "aumentar", "vender mais", "lucro", "faturar", "more customers", "guarantee",
             "increase", "boost", "grow your")


def _tipos(a):
    return a.principal.tipo, [o.tipo for o in a.secundarias]


def _sem_promessa(texto: str) -> bool:
    return not any(p in texto.lower() for p in PROMESSAS)


# ---- site novo e "site não verificado" -----------------------------------------------------------------------

def test_site_novo_por_classe_e_fontes_do_nao_verificado(cfg):
    a = classificar(Fatos(classe_site="sem_site"), cfg)
    assert _tipos(a) == ("site_novo", []) and a.principal.motivo == "não encontrei site"
    assert a.confianca == "normal" and not a.fatos.nao_verificado
    for fontes, onde in [(("cnpj_receita",), "só no CNPJ"), (("osm_overpass",), "só no OpenStreetMap"),
                         (("cnpj_receita", "osm_overpass"), "só no CNPJ e no OpenStreetMap")]:
        a = classificar(Fatos(classe_site="sem_site", site_nao_verificado=True, fontes_sem_site=fontes), cfg)
        assert a.principal.motivo == f"não encontrei site ({onde}; não conferido no Google Maps)"
        assert a.confianca == "baixa" and a.fatos.nao_verificado
    assert classificar(Fatos(classe_site="construtor_gratuito", host_site="x.wixsite.com"),
                       cfg).principal.motivo == "site em endereço gratuito (x.wixsite.com)"
    assert classificar(Fatos(classe_site="site_quebrado", host_site="exemplo.com.br", quebra="dns"),
                       cfg).principal.motivo == "o site exemplo.com.br não abre: o domínio não existe (DNS)"


def test_so_osm_ou_so_cnpj_e_site_nao_verificado_pela_lista_do_config(cfg):
    sem_site = {"classe_site": "sem_site"}
    so_osm = analisar({"id": 1}, sem_site, {"osm_overpass": {"tags": {}}}, cfg).fatos
    assert so_osm.site_nao_verificado and so_osm.fontes_sem_site == ("osm_overpass",)
    assert analisar({"id": 2}, sem_site, {"cnpj_receita": {}}, cfg).fatos.site_nao_verificado
    ambos = analisar({"id": 3}, sem_site, {"cnpj_receita": {}, "osm_overpass": {}}, cfg).fatos
    assert ambos.site_nao_verificado and ambos.fontes_sem_site == ("cnpj_receita", "osm_overpass")
    # o Google Maps conferiu: "não encontrei site" é fato medido
    com_maps = analisar({"id": 4}, sem_site, {"osm_overpass": {}, "apify": {}}, cfg).fatos
    assert not com_maps.site_nao_verificado and not com_maps.nao_verificado and com_maps.fontes_sem_site == ()
    # a regra v2 (só o CNPJ) continua disponível pelo config
    cfg.scoring.fontes_sem_verificacao_de_site = ["cnpj_receita"]
    assert not analisar({"id": 5}, sem_site, {"osm_overpass": {}}, cfg).fatos.site_nao_verificado


def test_site_nao_inspecionado_fica_nao_verificado_e_a_automacao_so_em_tambem(cfg):
    f = analisar({"id": 1, "telefone_e164": "+5521900000010", "categoria": "barbearia"}, None, {"apify": {}}, cfg).fatos
    assert not f.inspecionado and f.nao_verificado and not f.site_nao_verificado
    a = classificar(f, cfg)
    assert _tipos(a) == ("nenhuma", ["automacao_atendimento"]) and a.confianca == "baixa"
    assert a.principal.motivo == "site ainda não inspecionado"
    assert a.secundarias[0].enfraquecida
    assert "agenda não verificada (site ainda não inspecionado)" in a.secundarias[0].motivo
    assert ("Site", "não verificado: ainda não inspecionado") in fatos_legiveis(f)


def test_so_rede_social_que_so_o_osm_conhece_tambem_e_nao_verificado(cfg):
    """D-052: o OSM traz o Instagram, mas ninguém procurou o site; o rascunho não diz "vocês não têm site"."""
    from radar_leads.report.builder import rotulo_classe
    from radar_leads.scoring import pontuar, sinais_de

    insp = {"classe_site": "so_rede_social", "confianca": "baixa",
            "redes": {"instagram": "https://instagram.com/exemplo"}}
    so_osm = analisar({"id": 1}, insp, {"osm_overpass": {}}, cfg)
    assert so_osm.fatos.site_nao_verificado and so_osm.confianca == "baixa"
    assert so_osm.principal.motivo == ("o Instagram é o único canal online que encontrei (só no OpenStreetMap; "
                                       "site não conferido no Google Maps)")
    lead = {"nome": "Studio Exemplo", "categoria": "salao_beleza"}
    pt = rascunho_pt(lead, so_osm, ["osm_overpass"], REM)
    en = rascunho_en(lead, so_osm, ["osm_overpass"], REM)
    assert "Achei Studio Exemplo no OpenStreetMap. Eu faço sites simples" in pt and "não têm site" not in pt
    assert "I came across Studio Exemplo on OpenStreetMap. I build" in en and "don't have a website" not in en
    assert rotulo_classe("so_rede_social", True, ["osm_overpass"]) == (
        "Só rede social (site não verificado: só OpenStreetMap)")
    # a nota de "só rede social" não muda (a v3 só mexe no "sem site")
    s = pontuar(sinais_de({"id": 1}, insp, {"osm_overpass": {}}), cfg)
    assert s.breakdown["so_rede_social"] == cfg.scoring.pesos["so_rede_social"]
    # com o Google Maps, "só o Instagram" é fato medido
    com_maps = analisar({"id": 2}, insp, {"osm_overpass": {}, "apify": {}}, cfg)
    assert not com_maps.fatos.site_nao_verificado
    assert "e vi que vocês não têm site, só o Instagram." in rascunho_pt(lead, com_maps, ["apify"], REM)


# ---- fatos medidos --------------------------------------------------------------------------------------------

def test_fatos_vem_do_que_foi_medido(cfg):
    b = {"id": 1, "redes": {"instagram": "https://instagram.com/x"}, "site_url": None, "categoria": "barbearia",
         "telefone_e164": "+5521900000010"}
    insp = {"classe_site": "so_rede_social", "whatsapp": "+5521900000010", "whatsapp_origem": "wa_me",
            "form_contato": 0, "redes": {"agendamento": "https://agenda.exemplo.com/x"}}
    payloads = {"apify": {"avaliacao": 4.7, "num_avaliacoes": 80}, "foursquare": {"avaliacao": 2.0}}
    f = analisar(b, insp, payloads, cfg).fatos
    assert f.redes_sociais == ("Instagram",) and f.agenda == "agenda.exemplo.com" and f.whatsapp == "wa_me"
    assert (f.avaliacao, f.num_avaliacoes) == (4.7, 80)  # só a nota do Google Maps conta
    assert f.host_site is None and not f.sem_https  # sem site próprio: nada de problema de site
    assert f.telefone and f.categoria == "barbearia"
    assert f.form_contato is None  # formulário só conta no site próprio
    assert not f.horario  # horário só do OpenStreetMap


def test_horario_do_osm_e_formulario_do_site_proprio(cfg):
    insp = {"classe_site": "site_real", "url_final": "https://exemplo.com.br/", "form_contato": 0, "ssl": 1,
            "mobile": 1}
    payloads = {"osm_overpass": {"tags": {"opening_hours": "Mo-Sa 11:00-23:00"}}, "apify": {}}
    f = analisar({"id": 1, "categoria": "restaurante"}, insp, payloads, cfg).fatos
    assert f.horario and f.form_contato is False and not f.telefone and f.inspecionado
    legiveis = dict(fatos_legiveis(f))
    assert legiveis["Horário de funcionamento"] == "publicado (OpenStreetMap)"
    assert legiveis["Formulário de contato"] == "não tem" and "Telefone" not in legiveis
    sem_horario = analisar({"id": 2}, insp, {"osm_overpass": {"tags": {"name": "x"}}}, cfg).fatos
    assert not sem_horario.horario


def test_fatos_legiveis_do_nao_verificado_nomeiam_as_fontes(cfg):
    f = analisar({"id": 1}, {"classe_site": "sem_site"}, {"osm_overpass": {}}, cfg).fatos
    assert ("Site", "não verificado: só no OpenStreetMap, ninguém procurou no Google Maps") in fatos_legiveis(f)


# ---- automação: cada sinal (D-052) ------------------------------------------------------------------------------

def test_sinais_da_automacao_sao_todos_medidos(cfg):
    s = sinais_automacao(Fatos(**SITE_OK), cfg)
    assert (s.canal, s.agenda_importa, s.volume, s.pedidos_com_horario, s.sem_botao_nem_form) == (
        None, False, False, False, False)
    assert sinais_automacao(Fatos(whatsapp="wa_me", telefone=True), cfg).canal == "wa_me"
    assert sinais_automacao(Fatos(whatsapp="celular_br"), cfg).canal == "celular"
    assert sinais_automacao(Fatos(telefone=True), cfg).canal == "telefone"
    for cat in ("barbearia", "salao_beleza", "clinica_estetica", "oficina_mecanica"):
        assert sinais_automacao(Fatos(categoria=cat), cfg).agenda_importa
    assert not sinais_automacao(Fatos(categoria="restaurante"), cfg).agenda_importa
    assert sinais_automacao(Fatos(num_avaliacoes=50), cfg).volume
    assert not sinais_automacao(Fatos(num_avaliacoes=49), cfg).volume
    assert sinais_automacao(Fatos(categoria="hamburgueria", horario=True), cfg).pedidos_com_horario
    assert not sinais_automacao(Fatos(categoria="hamburgueria"), cfg).pedidos_com_horario
    assert not sinais_automacao(Fatos(categoria="hamburgueria", horario=True), cfg).forte
    assert sinais_automacao(Fatos(**SITE_OK, form_contato=False), cfg).sem_botao_nem_form
    assert not sinais_automacao(Fatos(**SITE_OK, form_contato=None), cfg).sem_botao_nem_form  # não medido
    assert not sinais_automacao(Fatos(**SITE_OK, form_contato=False, whatsapp="wa_me"), cfg).sem_botao_nem_form


def test_automacao_principal_exige_canal_publico_e_sinal_forte(cfg):
    a = classificar(Fatos(**SITE_OK, telefone=True, categoria="barbearia"), cfg)
    assert _tipos(a) == ("automacao_atendimento", [])
    assert a.principal.motivo == ("telefone publicado; barbearia: agenda e atendimento importam; "
                                  "sem agenda online encontrada")
    a = classificar(Fatos(**SITE_OK, categoria="restaurante", **MOVIMENTO), cfg)
    assert a.principal.tipo == "automacao_atendimento"
    assert a.principal.motivo == ("atende pelo WhatsApp (link encontrado); 120 avaliações no Google Maps (nota 4,8); "
                                  "sem agenda online encontrada")
    a = classificar(Fatos(**SITE_OK, whatsapp="celular_br", categoria="oficina_mecanica"), cfg)
    assert a.principal.tipo == "automacao_atendimento"
    assert a.principal.motivo.startswith("celular publicado (provável WhatsApp, não confirmado); oficina mecânica")


def test_sem_canal_publico_nao_ha_automacao(cfg):
    a = classificar(Fatos(**SITE_OK, categoria="barbearia", avaliacao=4.9, num_avaliacoes=300), cfg)
    assert _tipos(a) == ("nenhuma", [])
    assert a.principal.motivo == "site próprio sem problema medido; sem WhatsApp nem telefone publicado"


def test_volume_abaixo_do_minimo_nao_e_sinal_forte(cfg):
    poucas = Fatos(**SITE_OK, telefone=True, categoria="restaurante", avaliacao=4.9, num_avaliacoes=49)
    a = classificar(poucas, cfg)
    assert _tipos(a) == ("nenhuma", [])
    assert "sem sinal forte de demanda (categoria de agenda ou 50+ avaliações no Google Maps)" in a.principal.motivo
    cfg.oportunidades.automacao_atendimento.avaliacoes_min = 40
    assert classificar(poucas, cfg).principal.tipo == "automacao_atendimento"


@pytest.mark.parametrize(("categoria", "rotulo"), [("restaurante", "restaurante"),
                                                    ("hamburgueria", "lanchonete/hamburgueria")])
def test_restaurante_com_horario_nao_basta_para_principal(cfg, categoria, rotulo):
    a = classificar(Fatos(**SITE_OK, whatsapp="wa_me", telefone=True, categoria=categoria, horario=True), cfg)
    assert _tipos(a) == ("nenhuma", ["automacao_atendimento"]) and a.secundarias[0].enfraquecida
    assert f"{rotulo} com horário publicado (sinal fraco: só também)" in a.secundarias[0].motivo
    assert f"{rotulo} com horário publicado é sinal fraco para automação" in a.principal.motivo
    # sem horário publicado: nem no "também"
    assert _tipos(classificar(Fatos(**SITE_OK, telefone=True, categoria=categoria), cfg)) == ("nenhuma", [])
    # pacote site novo + automação: a automação fica no "também"
    a = classificar(Fatos(classe_site="sem_site", telefone=True, categoria=categoria, horario=True), cfg)
    assert _tipos(a) == ("site_novo", ["automacao_atendimento"])
    # com volume medido no Maps (sinal forte), a automação pode ser a principal
    a = classificar(Fatos(**SITE_OK, telefone=True, categoria=categoria, horario=True, avaliacao=4.6,
                          num_avaliacoes=80), cfg)
    assert a.principal.tipo == "automacao_atendimento"
    assert "horário publicado" in a.principal.motivo and "sinal fraco" not in a.principal.motivo


def test_agenda_online_impede_a_principal(cfg):
    pronto = Fatos(**SITE_OK, agenda="agenda.exemplo.com", categoria="barbearia", **MOVIMENTO)
    a = classificar(pronto, cfg)
    assert _tipos(a) == ("nenhuma", ["automacao_atendimento"])
    assert a.secundarias[0].enfraquecida
    assert a.principal.motivo == "site próprio sem problema medido; já usa agenda online (agenda.exemplo.com)"
    so_agenda = Fatos(classe_site="plataforma_agendamento", agenda="agenda.exemplo.com", telefone=True,
                      categoria="barbearia")
    a = classificar(so_agenda, cfg)
    assert _tipos(a) == ("site_novo", ["automacao_atendimento"])
    assert a.principal.motivo == "só agenda online (agenda.exemplo.com), sem site próprio"


def test_site_sem_link_nem_formulario_entra_no_motivo(cfg):
    a = classificar(Fatos(**SITE_OK, telefone=True, categoria="barbearia", form_contato=False), cfg)
    assert "site sem link de WhatsApp nem formulário de contato" in a.principal.motivo
    for f in (Fatos(**SITE_OK, telefone=True, categoria="barbearia"),
              Fatos(**SITE_OK, whatsapp="wa_me", categoria="barbearia", form_contato=False)):
        assert "nem formulário" not in classificar(f, cfg).principal.motivo


def test_pacote_site_novo_e_automacao_e_prioridade_configuravel(cfg):
    f = Fatos(classe_site="so_rede_social", redes_sociais=("Instagram",), telefone=True, categoria="barbearia")
    a = classificar(f, cfg)
    assert _tipos(a) == ("site_novo", ["automacao_atendimento"]) and a.tambem == a.secundarias
    assert a.principal.motivo == "o Instagram é o único canal online que encontrei"
    cfg.oportunidades.prioridade = ["automacao_atendimento", "site_novo", "reforma_site"]
    assert _tipos(classificar(f, cfg)) == ("automacao_atendimento", ["site_novo"])
    with pytest.raises(ValueError, match="oportunidade desconhecida"):
        OportunidadesCfg(prioridade=["site_novo", "app_novo"])


def test_reforma_so_com_problema_medido(cfg):
    ruim = Fatos(**SITE_OK, sem_https=True, tempo_ms=4200, lento=True)
    a = classificar(ruim, cfg)
    assert _tipos(a) == ("reforma_site", [])
    assert a.principal.motivo == "site no ar, mas sem HTTPS e levou 4,2 s para responder"
    # tempo abaixo do limite e sinais não medidos (None) não viram problema
    bom = Fatos(**SITE_OK, tempo_ms=900)
    assert _tipos(classificar(bom, cfg)) == ("nenhuma", [])
    assert classificar(bom, cfg).principal.motivo == ("site próprio sem problema medido; "
                                                      "sem WhatsApp nem telefone publicado")


# ---- rascunhos ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("fatos", "trecho_pt", "trecho_en"), [
    (Fatos(classe_site="sem_site"), "no Google e não encontrei um site.", "on Google and couldn't find a website."),
    (Fatos(classe_site="so_rede_social", redes_sociais=("Instagram",), whatsapp="wa_me"),
     "e vi que vocês não têm site, só o Instagram.", "and saw you don't have a website, just Instagram."),
    (Fatos(classe_site="so_rede_social", redes_sociais=("Facebook",)),
     "e não encontrei um site, só o Facebook.", "and couldn't find a website, just Facebook."),
    (Fatos(classe_site="so_rede_social", redes_sociais=("Instagram", "Facebook")),
     "e não encontrei um site, só o Instagram e o Facebook.",
     "and couldn't find a website, just Instagram and Facebook."),
    (Fatos(classe_site="site_quebrado", host_site="exemplo.com.br", quebra="dns"),
     "e vi que o endereço do site que encontrei não abre (exemplo.com.br).",
     "and noticed the website address I found doesn't open (exemplo.com.br)."),
    # dois problemas medidos: o rascunho cita só um (um único fato por mensagem, D-052)
    (Fatos(**SITE_OK, sem_mobile=True, tempo_ms=6100, lento=True),
     "e vi que o site não está adaptado para celular.", "and saw that the website isn't mobile-friendly."),
    (Fatos(**SITE_OK, **MOVIMENTO), "e vi que vocês atendem pelo WhatsApp.", "and saw you take messages on WhatsApp."),
])
def test_rascunho_curto_cita_um_so_fato_medido_sem_promessa(cfg, fatos, trecho_pt, trecho_en):
    a = classificar(fatos, cfg)
    lead = {"nome": "Cantina Exemplo", "categoria": "restaurante"}
    pt = rascunho_pt(lead, a, ["cnpj_receita", "apify"], REM)
    en = rascunho_en(lead, a, ["cnpj_receita", "apify"], REM)
    assert pt.startswith("Oi, tudo bem? Aqui é o Fulano, de Rio Bonito. Pesquisei Cantina Exemplo no Google e ")
    assert en.startswith("Hi, how are you? This is Fulano, from Rio Bonito. I looked up Cantina Exemplo on Google and ")
    assert "reparei" not in pt and "aqui de" not in pt
    assert trecho_pt in pt and trecho_en in en
    assert pt.endswith("Posso te mostrar uma ideia rápida? Se preferir não receber mensagens minhas, é só responder "
                       "SAIR.")
    assert en.endswith("Could I show you a quick idea? If you'd rather not get messages from me, just reply STOP.")
    for t in (pt, en):
        # primeira mensagem: sem sobrenome, link, e-mail nem marca; sem artigo antes do nome do negócio
        assert "Sobrenome" not in t and "fulano.example" not in t and "@" not in t and "Fulano Web" not in t
        assert "pessoal" not in t and "da Cantina" not in t and "do Cantina" not in t and "\n" not in t
        assert _sem_promessa(t)
    assert " e levou" not in pt and " and took" not in en  # o segundo problema medido não entra


@pytest.mark.parametrize(("extra", "fato_pt", "fato_en"), [
    ({"whatsapp": "wa_me", "num_avaliacoes": 120, "avaliacao": 4.8, "form_contato": False},
     "e vi que vocês atendem pelo WhatsApp.", "and saw you take messages on WhatsApp."),
    ({"telefone": True, "num_avaliacoes": 120, "avaliacao": 4.8, "form_contato": False},
     "e vi que vocês têm 120 avaliações.", "and saw you have 120 reviews."),
    ({"telefone": True, "form_contato": False},
     "e vi que o site não tem formulário de contato nem botão de mensagem.",
     "and saw your website has no contact form or message button."),
    ({"telefone": True}, "e vi que vocês divulgam um telefone para contato.",
     "and saw you list a phone number for contact."),
    ({"whatsapp": "celular_br"}, "e vi que vocês divulgam um telefone para contato.",
     "and saw you list a phone number for contact."),
])
def test_rascunho_de_automacao_cita_um_unico_fato_na_ordem(cfg, extra, fato_pt, fato_en):
    a = classificar(Fatos(**SITE_OK, categoria="barbearia", **extra), cfg)
    assert a.principal.tipo == "automacao_atendimento"
    lead = {"nome": "Barbearia Exemplo", "categoria": "barbearia"}
    pt = rascunho_pt(lead, a, ["apify"], REM)
    en = rascunho_en(lead, a, ["apify"], REM)
    assert f"Pesquisei Barbearia Exemplo no Google {fato_pt}" in pt and f"on Google {fato_en}" in en
    wa = extra.get("whatsapp") == "wa_me"
    assert ("WhatsApp" in pt) is wa and ("WhatsApp" in en) is wa
    canal_pt, canal_en = ("pelo WhatsApp", "WhatsApp") if wa else ("por mensagem", "message")
    assert f"Eu faço atendimento automático {canal_pt}, para marcação de horário." in pt
    assert f"I set up automated {canal_en} replies for bookings." in en
    assert pt.endswith("é só responder SAIR.") and en.endswith("just reply STOP.")
    assert _sem_promessa(pt) and _sem_promessa(en)


@pytest.mark.parametrize("fatos", [
    Fatos(classe_site="sem_site", telefone=True, categoria="barbearia"),
    Fatos(classe_site="so_rede_social", redes_sociais=("Instagram",), whatsapp="celular_br", categoria="barbearia"),
    Fatos(**SITE_OK, sem_https=True, telefone=True),
    Fatos(**SITE_OK, telefone=True, categoria="restaurante", horario=True),
    Fatos(telefone=True, categoria="oficina_mecanica"),
    Fatos(**SITE_OK, whatsapp="celular_br", categoria="clinica_estetica", num_avaliacoes=90, avaliacao=4.9),
])
@pytest.mark.parametrize("categoria", ["barbearia", "salao_beleza", "restaurante", "hamburgueria",
                                       "oficina_mecanica", "clinica_estetica", None])
def test_whatsapp_so_aparece_com_link_wa_me_medido(cfg, fatos, categoria):
    """Em qualquer país e em qualquer parte do rascunho (fato e oferta), sem link wa.me não há "WhatsApp" (D-052)."""
    a = classificar(fatos, cfg)
    lead = {"nome": "Negócio Exemplo", "categoria": categoria}
    for fontes in (["osm_overpass"], ["apify"], ["cnpj_receita"]):
        assert "WhatsApp" not in rascunho_pt(lead, a, fontes, REM)
        assert "WhatsApp" not in rascunho_en(lead, a, fontes, REM)
    com_link = classificar(replace(fatos, whatsapp="wa_me"), cfg)
    assert _sem_promessa(rascunho_pt(lead, com_link, ["apify"], REM))


def test_sem_fato_medido_a_frase_do_fato_sai(cfg):
    lead = {"nome": "Cantina Exemplo", "categoria": "restaurante"}
    nenhuma = classificar(Fatos(**SITE_OK, agenda="agenda.exemplo.com", **MOVIMENTO), cfg)
    assert nenhuma.principal.tipo == "nenhuma"
    pt = rascunho_pt(lead, nenhuma, ["apify"], REM)
    assert "Pesquisei Cantina Exemplo no Google. Eu faço sites e atendimento automático pelo WhatsApp para" in pt
    sem_link = classificar(Fatos(**SITE_OK, agenda="agenda.exemplo.com", telefone=True), cfg)
    assert "Eu faço sites e atendimento automático por mensagem para negócios locais." in rascunho_pt(
        lead, sem_link, ["apify"], REM)
    assert "I build websites and automated message replies for local businesses." in rascunho_en(
        lead, sem_link, ["apify"], REM)
    # só o CNPJ ou só o OpenStreetMap conhecem o negócio: ninguém procurou o site, então "não encontrei um site"
    # não é fato medido (D-031, D-052)
    for fonte, achei in (("cnpj_receita", "Achei Cantina Exemplo no cadastro público de CNPJ."),
                         ("osm_overpass", "Achei Cantina Exemplo no OpenStreetMap.")):
        a = classificar(Fatos(classe_site="sem_site", site_nao_verificado=True, fontes_sem_site=(fonte,)), cfg)
        pt = rascunho_pt(lead, a, [fonte], REM)
        assert f"{achei} Eu faço sites simples, com cardápio digital e pedidos por mensagem." in pt
        assert "Pesquisei" not in pt and "não encontrei" not in pt  # "Pesquisei ... no Google" só com fonte do Maps
    en = rascunho_en(lead, a, ["osm_overpass"], REM)
    assert "I came across Cantina Exemplo on OpenStreetMap. I build simple websites" in en
    assert "couldn't find" not in en


def test_demora_no_celular_so_com_o_pagespeed(cfg):
    lead = {"nome": "Cantina Exemplo", "categoria": "restaurante"}
    com_teste = classificar(Fatos(**SITE_OK, sem_https=True, lcp_ms=6900.0, lcp_lento=True, nota_celular=45,
                                  nota_celular_baixa=True), cfg)
    pt = rascunho_pt(lead, com_teste, ["apify"], REM)
    assert "e vi que o site demora para abrir no celular." in pt  # um fato só: o HTTPS fica para depois
    assert "HTTPS" not in pt and "nota 45" not in pt and "Eu faço ajustes em sites, sem refazer tudo do zero." in pt
    so_inspetor = classificar(Fatos(**SITE_OK, tempo_ms=5200, lento=True), cfg)
    pt = rascunho_pt(lead, so_inspetor, ["apify"], REM)
    assert "no celular" not in pt and "levou cerca de 5 segundos para abrir quando eu testei" in pt


def test_celular_sem_link_vira_telefone_no_rascunho(cfg):
    a = classificar(Fatos(**SITE_OK, whatsapp="celular_br", avaliacao=4.8, num_avaliacoes=120), cfg)
    pt = rascunho_pt({"nome": "Oficina Exemplo", "categoria": "oficina_mecanica"}, a, [], REM)
    assert a.principal.tipo == "automacao_atendimento"
    assert "WhatsApp" not in pt and "e vi que vocês têm 120 avaliações." in pt
    assert "Eu faço atendimento automático por mensagem, para pedidos de orçamento." in pt
    assert "Achei Oficina Exemplo numa pesquisa pública" in pt


# ---- relatório e CSV ------------------------------------------------------------------------------------------

def _lead_maps(repo, nome, idx, *, classe="so_rede_social", redes=None, avaliacoes=120, score=60.0):
    from radar_leads.normalize.names import normalizar_nome

    bid = repo.insert_business({"nome": nome, "nome_normalizado": normalizar_nome(nome), "categoria": "barbearia",
                                "cidade": "Rio Bonito", "regiao": "RJ", "telefone_e164": f"+5521900001{idx:03d}",
                                "redes": redes or {"instagram": "https://instagram.com/exemplo"},
                                "primeira_fonte": "apify"}, {})
    repo.upsert_source_record(bid, "apify", f"lugar{idx}", {"avaliacao": 4.8, "num_avaliacoes": avaliacoes})
    repo.add_inspection(bid, InspectionResult(classe_site=classe, confianca="media", whatsapp=f"+5521900001{idx:03d}",
                                              whatsapp_origem="wa_me"))
    repo.add_score(bid, ScoreResult(score=score, breakdown={"so_rede_social": score}, versao="v"), None)
    return bid


def test_relatorio_e_csv_mostram_oportunidade_so_com_a_chave_e_nota_nao_muda(con, cfg, tmp_path):
    repo = Repo(con)
    _lead_maps(repo, "Barbearia Exemplo", 1)
    cfg.oportunidades.mostrar_no_relatorio = False
    desligada = selecionar(con, cfg, incluir_reportados=True).leads[0]
    assert desligada["oportunidade_principal"] == "site_novo"  # o campo existe sempre
    assert [o["tipo"] for o in desligada["oportunidades_secundarias"]] == ["automacao_atendimento"]
    assert desligada["nao_verificado"] is False
    _html, md, _ = gerar_relatorio(con, cfg, marcar=False, agora=datetime(2026, 12, 3, 9, 0))
    assert "Oportunidade:" not in md.read_text(encoding="utf-8")

    cfg.oportunidades.mostrar_no_relatorio = True
    ligada = selecionar(con, cfg, incluir_reportados=True).leads[0]
    assert ligada["score"] == desligada["score"] and ligada["motivos"] == desligada["motivos"]
    assert "no Google e vi que vocês não têm site, só o Instagram." in ligada["rascunho"]
    assert desligada["rascunho"] == ligada["rascunho"]  # o rascunho não depende da chave (D-047)
    assert "WhatsApp" not in ligada["rascunho"].split("Eu faço")[0]  # o fato é o canal único, não o WhatsApp
    html, md, _ = gerar_relatorio(con, cfg, marcar=False, agora=datetime(2026, 12, 3, 9, 1))
    texto_md = md.read_text(encoding="utf-8")
    assert "- Oportunidade: **Site novo**: o Instagram é o único canal online que encontrei" in texto_md
    assert "também: Automação de atendimento (atende pelo WhatsApp" in texto_md
    assert "Oportunidade: Site novo" in html.read_text(encoding="utf-8")
    assert "Assinatura para a segunda mensagem, se responderem: " in texto_md

    destino = tmp_path / "op.csv"
    exportar_csv(con, cfg, destino)
    linha = next(csv.DictReader(destino.open(encoding="utf-8-sig"), delimiter=";"))
    assert linha["oportunidade_principal"] == "site_novo" and linha["nao_verificado"] == ""
    assert linha["oportunidade_motivo"] == "o Instagram é o único canal online que encontrei"
    assert linha["oportunidades_secundarias"].startswith("automacao_atendimento: atende pelo WhatsApp")


# ---- site quebrado: falha medida ou não verificado (D-052) ----------------------------------------------------

BLOQUEIO = "pode estar bloqueando robôs ou depender de JavaScript"


@pytest.mark.parametrize("extra", [{"http_status": 403}, {"http_status": 200, "erro": "pagina_vazia"},
                                   {"http_status": 200}])
def test_site_quebrado_por_403_ou_pagina_vazia_fica_nao_verificado(cfg, extra):
    from radar_leads.report.builder import etiqueta_nao_verificado, rotulo_classe

    insp = {"classe_site": "site_quebrado", "url_testada": "https://exemplo.com.br/", **extra}
    a = analisar({"id": 1, "categoria": "barbearia"}, insp, {"osm_overpass": {}}, cfg)
    f = a.fatos
    assert f.site_bloqueado_ou_vazio and f.nao_verificado and a.confianca == "baixa"
    assert a.principal.tipo == "site_novo"
    assert a.principal.motivo == f"o site exemplo.com.br não foi verificado ({BLOQUEIO})"
    assert ("Site", f"não verificado: {BLOQUEIO}") in fatos_legiveis(f)
    assert etiqueta_nao_verificado(f) == f"não verificado: {BLOQUEIO}"
    assert rotulo_classe("site_quebrado", False, ["osm_overpass"], bloqueado=True) == (
        f"Site não verificado ({BLOQUEIO})")
    # o rascunho não afirma nada sobre o site
    assert fato_pt(a) is None and fato_en(a) is None
    pt = rascunho_pt({"nome": "Barbearia Exemplo", "categoria": "barbearia"}, a, ["osm_overpass"], REM)
    assert "Achei Barbearia Exemplo no OpenStreetMap. Eu faço" in pt
    assert "exemplo.com.br" not in pt and "não abre" not in pt and "não têm site" not in pt


@pytest.mark.parametrize(("extra", "causa"), [
    ({"erro": "dns"}, "o domínio não existe (DNS)"),
    ({"erro": "ssl"}, "erro no certificado de segurança (SSL)"),
    ({"http_status": 404}, "página não encontrada (HTTP 404)"),
])
def test_site_que_nao_abre_e_falha_medida_e_o_rascunho_so_diz_que_o_endereco_nao_abre(cfg, extra, causa):
    insp = {"classe_site": "site_quebrado", "url_testada": "https://exemplo.com.br/", **extra}
    a = analisar({"id": 1, "categoria": "barbearia"}, insp, {"osm_overpass": {}}, cfg)
    assert not a.fatos.nao_verificado and a.confianca == "normal" and a.principal.tipo == "site_novo"
    assert a.principal.motivo == f"o site exemplo.com.br não abre: {causa}"
    assert ("Resultado do teste", causa) in fatos_legiveis(a.fatos)
    assert fato_pt(a) == "vi que o endereço do site que encontrei não abre (exemplo.com.br)"
    assert fato_en(a) == "noticed the website address I found doesn't open (exemplo.com.br)"
    for t in (rascunho_pt({"nome": "Barbearia Exemplo"}, a, ["osm_overpass"], REM),
              rascunho_en({"nome": "Barbearia Exemplo"}, a, ["osm_overpass"], REM)):
        assert "não têm site" not in t and "don't have a website" not in t and _sem_promessa(t)
