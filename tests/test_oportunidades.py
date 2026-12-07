"""Oportunidade de venda de cada lead (D-042): regras, rascunhos e relatório. A nota não muda."""

from __future__ import annotations

import csv
from datetime import datetime

import pytest

from radar_leads.config import OportunidadesCfg, RemetenteCfg
from radar_leads.db.repo import Repo
from radar_leads.models import InspectionResult, ScoreResult
from radar_leads.report.builder import gerar_relatorio, selecionar
from radar_leads.report.drafts import rascunho_en, rascunho_pt
from radar_leads.report.export import exportar_csv
from radar_leads.report.oportunidades import Fatos, analisar, classificar

REM = RemetenteCfg(nome="Fulano Sobrenome", marca="Fulano Web", email="contato@fulano.example", site="https://fulano.example",
                   cidade="Rio Bonito")
MOVIMENTO = {"whatsapp": "wa_me", "avaliacao": 4.8, "num_avaliacoes": 120}
PROMESSAS = ("mais clientes", "garant", "aumentar", "vender mais", "more customers", "guarantee", "increase")


def _tipos(a):
    return a.principal.tipo, [o.tipo for o in a.secundarias]


def test_site_novo_por_classe_e_automacao_como_secundaria(cfg):
    a = classificar(Fatos(classe_site="sem_site"), cfg)
    assert _tipos(a) == ("site_novo", []) and a.principal.motivo == "não encontrei site"
    a = classificar(Fatos(classe_site="sem_site", site_nao_verificado=True), cfg)
    assert a.principal.motivo == "não encontrei site (só no CNPJ; não conferido no Google Maps)"
    a = classificar(Fatos(classe_site="so_rede_social", redes_sociais=("Instagram",), **MOVIMENTO), cfg)
    assert _tipos(a) == ("site_novo", ["automacao_atendimento"])
    assert a.principal.motivo == "o Instagram é o único canal online que encontrei"
    assert a.secundarias[0].motivo == ("atende pelo WhatsApp (link encontrado); 120 avaliações no Google Maps, "
                                       "nota 4,8; sem agenda online encontrada")
    assert classificar(Fatos(classe_site="construtor_gratuito", host_site="x.wixsite.com"),
                       cfg).principal.motivo == "site em endereço gratuito (x.wixsite.com)"
    assert classificar(Fatos(classe_site="site_quebrado", host_site="exemplo.com.br"),
                       cfg).principal.motivo == "o site exemplo.com.br não abriu"


def test_prioridade_configuravel(cfg):
    f = Fatos(classe_site="so_rede_social", redes_sociais=("Instagram",), **MOVIMENTO)
    cfg.oportunidades.prioridade = ["automacao_atendimento", "site_novo", "reforma_site"]
    assert _tipos(classificar(f, cfg)) == ("automacao_atendimento", ["site_novo"])
    with pytest.raises(ValueError, match="oportunidade desconhecida"):
        OportunidadesCfg(prioridade=["site_novo", "app_novo"])


def test_reforma_so_com_problema_medido(cfg):
    ruim = Fatos(classe_site="site_real", host_site="exemplo.com.br", sem_https=True, tempo_ms=4200, lento=True)
    a = classificar(ruim, cfg)
    assert _tipos(a) == ("reforma_site", [])
    assert a.principal.motivo == "site no ar, mas sem HTTPS e levou 4,2 s para responder"
    # tempo abaixo do limite e sinais não medidos (None) não viram problema
    bom = Fatos(classe_site="site_real", host_site="exemplo.com.br", tempo_ms=900)
    assert _tipos(classificar(bom, cfg)) == ("nenhuma", [])
    assert classificar(bom, cfg).principal.motivo == "site próprio sem problema medido; sem WhatsApp encontrado"


def test_agenda_online_enfraquece_automacao(cfg):
    pronto = Fatos(classe_site="site_real", host_site="exemplo.com.br", agenda="agenda.exemplo.com", **MOVIMENTO)
    a = classificar(pronto, cfg)
    assert _tipos(a) == ("nenhuma", ["automacao_atendimento"])  # site bom + agenda online: nada principal
    assert a.secundarias[0].enfraquecida and "já usa agenda online (agenda.exemplo.com)" in a.principal.motivo
    so_agenda = Fatos(classe_site="plataforma_agendamento", agenda="agenda.exemplo.com", **MOVIMENTO)
    a = classificar(so_agenda, cfg)
    assert _tipos(a) == ("site_novo", ["automacao_atendimento"])
    assert a.principal.motivo == "só agenda online (agenda.exemplo.com), sem site próprio"


def test_limites_de_movimento_e_whatsapp(cfg):
    base = {"classe_site": "site_real", "host_site": "exemplo.com.br"}
    assert _tipos(classificar(Fatos(**base, **MOVIMENTO), cfg))[0] == "automacao_atendimento"
    poucas = Fatos(**base, whatsapp="wa_me", avaliacao=4.9, num_avaliacoes=49)
    nota_baixa = Fatos(**base, whatsapp="wa_me", avaliacao=4.4, num_avaliacoes=300)
    assert _tipos(classificar(poucas, cfg))[0] == _tipos(classificar(nota_baixa, cfg))[0] == "nenhuma"
    assert "49 avaliações no Google Maps (abaixo de 50)" in classificar(poucas, cfg).principal.motivo
    assert "nota 4,4 no Google Maps (abaixo de 4,5)" in classificar(nota_baixa, cfg).principal.motivo
    celular = Fatos(**base, whatsapp="celular_br", avaliacao=4.8, num_avaliacoes=120)
    a = classificar(celular, cfg)
    assert a.principal.tipo == "automacao_atendimento" and a.principal.motivo.startswith("contato por celular")
    cfg.oportunidades.automacao_atendimento.aceitar_celular_como_whatsapp = False
    assert classificar(celular, cfg).principal.tipo == "nenhuma"
    cfg.oportunidades.automacao_atendimento.avaliacoes_min = 40
    assert classificar(poucas, cfg).principal.tipo == "automacao_atendimento"


def test_fatos_vem_do_que_foi_medido(cfg):
    b = {"id": 1, "redes": {"instagram": "https://instagram.com/x"}, "site_url": None}
    insp = {"classe_site": "so_rede_social", "whatsapp": "+5521900000010", "whatsapp_origem": "wa_me",
            "redes": {"agendamento": "https://agenda.exemplo.com/x"}}
    payloads = {"apify": {"avaliacao": 4.7, "num_avaliacoes": 80}, "foursquare": {"avaliacao": 2.0}}
    f = analisar(b, insp, payloads, cfg).fatos
    assert f.redes_sociais == ("Instagram",) and f.agenda == "agenda.exemplo.com" and f.whatsapp == "wa_me"
    assert (f.avaliacao, f.num_avaliacoes) == (4.7, 80)  # só a nota do Google Maps conta
    assert f.host_site is None and not f.sem_https  # sem site próprio: nada de problema de site
    so_cnpj = analisar({"id": 2}, {"classe_site": "sem_site"}, {"cnpj_receita": {}}, cfg).fatos
    assert so_cnpj.site_nao_verificado


@pytest.mark.parametrize(("fatos", "trecho_pt", "trecho_en"), [
    (Fatos(classe_site="sem_site"), "no Google e não encontrei um site.", "on Google and couldn't find a website."),
    (Fatos(classe_site="so_rede_social", redes_sociais=("Instagram",), whatsapp="wa_me"),
     "e vi que vocês não têm site, só o Instagram.", "and saw you don't have a website, just Instagram."),
    (Fatos(classe_site="so_rede_social", redes_sociais=("Facebook",)),
     "e não encontrei um site, só o Facebook.", "and couldn't find a website, just Facebook."),
    (Fatos(classe_site="so_rede_social", redes_sociais=("Instagram", "Facebook")),
     "e não encontrei um site, só o Instagram e o Facebook.",
     "and couldn't find a website, just Instagram and Facebook."),
    (Fatos(classe_site="site_quebrado", host_site="exemplo.com.br"),
     "e tentei abrir o site exemplo.com.br, mas ele não abriu.",
     "and tried to open exemplo.com.br, but it didn't load."),
    (Fatos(classe_site="site_real", host_site="exemplo.com.br", sem_mobile=True, tempo_ms=6100, lento=True),
     "e vi que o site não está adaptado para celular e levou cerca de 6 segundos para abrir quando eu testei.",
     "and saw that the website isn't mobile-friendly and took about 6 seconds to open when I tested it."),
    (Fatos(classe_site="site_real", host_site="exemplo.com.br", **MOVIMENTO),
     "e vi que vocês atendem pelo WhatsApp e têm 120 avaliações, com nota 4,8.",
     "and saw you take messages on WhatsApp and have 120 reviews, rated 4.8."),
])
def test_rascunho_curto_cita_so_fato_medido_sem_promessa(cfg, fatos, trecho_pt, trecho_en):
    a = classificar(fatos, cfg)
    lead = {"nome": "Cantina Exemplo", "categoria": "restaurante"}
    pt = rascunho_pt(lead, a, ["cnpj_receita", "apify"], REM)
    en = rascunho_en(lead, a, ["cnpj_receita", "apify"], REM)
    assert pt.startswith("Oi, tudo bem? Aqui é o Fulano, de Rio Bonito. Pesquisei Cantina Exemplo no Google e ")
    assert en.startswith("Hi, how are you? This is Fulano, from Rio Bonito. I looked up Cantina Exemplo on Google and ")
    assert "reparei" not in pt and "aqui de" not in pt and "noticed" not in en
    assert trecho_pt in pt and trecho_en in en
    assert pt.endswith("Posso te mostrar uma ideia rápida? Se preferir não receber mensagens minhas, é só responder "
                       "SAIR.")
    assert en.endswith("Could I show you a quick idea? If you'd rather not get messages from me, just reply STOP.")
    for t in (pt, en):
        # primeira mensagem: sem sobrenome, link, e-mail nem marca; sem artigo antes do nome do negócio
        assert "Sobrenome" not in t and "fulano.example" not in t and "@" not in t and "Fulano Web" not in t
        assert "pessoal" not in t and "da Cantina" not in t and "do Cantina" not in t and "\n" not in t
        assert not any(p in t.lower() for p in PROMESSAS)


def test_sem_fato_medido_a_frase_do_fato_sai(cfg):
    lead = {"nome": "Cantina Exemplo", "categoria": "restaurante"}
    nenhuma = classificar(Fatos(classe_site="site_real", host_site="exemplo.com.br", agenda="agenda.exemplo.com",
                                **MOVIMENTO), cfg)
    assert nenhuma.principal.tipo == "nenhuma"
    pt = rascunho_pt(lead, nenhuma, ["apify"], REM)
    assert "Pesquisei Cantina Exemplo no Google. Eu faço sites e atendimento automático" in pt
    # só o CNPJ conhece o negócio: ninguém procurou o site, então "não encontrei um site" não é fato medido (D-031)
    so_cnpj = classificar(Fatos(classe_site="sem_site", site_nao_verificado=True), cfg)
    pt = rascunho_pt(lead, so_cnpj, ["cnpj_receita"], REM)
    assert "Achei Cantina Exemplo no cadastro público de CNPJ. Eu faço sites simples" in pt
    assert "Pesquisei" not in pt and "não encontrei" not in pt  # "Pesquisei ... no Google" só com fonte do Maps


def test_demora_no_celular_so_com_o_pagespeed(cfg):
    lead = {"nome": "Cantina Exemplo", "categoria": "restaurante"}
    com_teste = classificar(Fatos(classe_site="site_real", host_site="exemplo.com.br", sem_https=True, lcp_ms=6900.0,
                                  lcp_lento=True, nota_celular=45, nota_celular_baixa=True), cfg)
    pt = rascunho_pt(lead, com_teste, ["apify"], REM)
    assert "e vi que o site demora para abrir no celular e não tem o cadeado de segurança (HTTPS)." in pt
    assert "nota 45" not in pt and "Eu faço ajustes em sites, sem refazer tudo do zero." in pt
    so_inspetor = classificar(Fatos(classe_site="site_real", host_site="exemplo.com.br", tempo_ms=5200, lento=True),
                              cfg)
    pt = rascunho_pt(lead, so_inspetor, ["apify"], REM)
    assert "no celular" not in pt and "levou cerca de 5 segundos para abrir quando eu testei" in pt


def test_celular_sem_link_nao_vira_atende_pelo_whatsapp(cfg):
    a = classificar(Fatos(classe_site="site_real", host_site="exemplo.com.br", whatsapp="celular_br",
                          avaliacao=4.8, num_avaliacoes=120), cfg)
    pt = rascunho_pt({"nome": "Oficina Exemplo", "categoria": "oficina_mecanica"}, a, [], REM)
    assert a.principal.tipo == "automacao_atendimento"
    assert "atendem pelo WhatsApp" not in pt and "e vi que vocês têm 120 avaliações, com nota 4,8." in pt
    assert "Eu faço atendimento automático pelo WhatsApp, para pedidos de orçamento." in pt
    assert "Achei Oficina Exemplo numa pesquisa pública" in pt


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
    assert linha["oportunidade_principal"] == "site_novo"
    assert linha["oportunidade_motivo"] == "o Instagram é o único canal online que encontrei"
    assert linha["oportunidades_secundarias"].startswith("automacao_atendimento: atende pelo WhatsApp")
