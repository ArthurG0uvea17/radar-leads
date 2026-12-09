"""Opt-out numa só lógica (radar_leads.optout), usada pelo comando `radar optout` e pelo botão SAIR do painel (D-051).
Telefones, e-mails e CNPJ são fictícios."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import radar_leads
from radar_leads import optout
from radar_leads.config import DedupeCfg
from radar_leads.db.repo import Repo
from radar_leads.ingest import ingest
from radar_leads.models import InspectionResult, RawBusiness, ScoreResult
from radar_leads.report.builder import selecionar


def _negocio(repo, nome, idx, *, tels=(), emails=(), cnpj=None, whats=None):
    r = ingest(repo, RawBusiness(fonte="osm_overpass", id_externo=f"node/{idx}", nome=nome, cidade="Rio Bonito",
                                 regiao="RJ", categoria="barbearia", telefones=list(tels), emails=list(emails),
                                 cnpj=cnpj), DedupeCfg())
    repo.add_inspection(r.business_id, InspectionResult(classe_site="sem_site", confianca="media", whatsapp=whats,
                                                        whatsapp_origem="celular_br" if whats else None))
    repo.add_score(r.business_id, ScoreResult(score=50.0, breakdown={"sem_site": 50.0}, versao="v"), None)
    return r.business_id


def test_detectar_tipo_e_o_mesmo_no_cli():
    from radar_leads.cli import detectar_tipo_optout

    casos = [("Contato@Barbearia.example", "BR"), ("11.222.333/0001-81", "BR"), ("(21) 90000-0024", "BR"),
             ("910 000 001", "PT"), ("+351 910 000 001", "BR"), ("https://www.barbearia.example/x", "BR")]
    for valor, regiao in casos:
        assert detectar_tipo_optout(valor, regiao) == optout.detectar_tipo(valor, regiao)
    assert optout.detectar_tipo("11.222.333/0001-81") == ("cnpj", "11222333000181")
    assert optout.detectar_tipo("910 000 001", "PT") == ("telefone", "+351910000001")
    with pytest.raises(ValueError):
        optout.detectar_tipo("???")


def test_registrar_marca_todo_lead_com_o_contato(con):
    repo = Repo(con)
    a = _negocio(repo, "Barbearia Alfa", 1, tels=["(21) 90000-0024"])
    repo.add_contact(b := _negocio(repo, "Barbearia Beta", 2, tels=["(21) 90000-0031"]), "whatsapp",
                     "+5521900000024", "site_inspector", True)  # o mesmo número, como WhatsApp de outro negócio
    c = _negocio(repo, "Barbearia Gama", 3, tels=["(21) 90000-0032"])
    reg = optout.registrar(con, *optout.detectar_tipo("(21) 90000-0024"))
    assert reg.novo and reg.tipo == "telefone" and set(reg.leads) == {a, b}
    status = dict(con.execute("SELECT business_id, status FROM leads_status").fetchall())
    assert status[a] == status[b] == "descartado" and status[c] == "novo"
    assert not optout.registrar(con, "telefone", "+5521900000024").novo  # de novo: já existia


def test_sair_do_lead_registra_canais_e_cnpj_e_tira_do_relatorio(con, cfg):
    repo = Repo(con)
    a = _negocio(repo, "Barbearia Alfa", 1, tels=["(21) 90000-0024"], emails=["contato@alfa.example"],
                 cnpj="11222333000181", whats="+5521900000024")
    outro = _negocio(repo, "Barbearia Outra", 2, tels=["(21) 90000-0033"])
    cfg.relatorio.exigir_contato = False
    assert {x["id"] for x in selecionar(con, cfg).leads} == {a, outro}

    saida = optout.sair_do_lead(con, a, [("telefone", "+5521900000024"), ("telefone", None),
                                         ("email", "contato@alfa.example")])
    assert saida.tipos == ["cnpj", "email", "telefone"]
    sup = {(t, v) for t, v in con.execute("SELECT tipo, valor FROM suppression")}
    assert sup == {("telefone", "+5521900000024"), ("email", "contato@alfa.example"), ("cnpj", "11222333000181")}
    assert con.execute("SELECT status FROM leads_status WHERE business_id = ?", (a,)).fetchone()[0] == "descartado"
    assert [x["id"] for x in selecionar(con, cfg).leads] == [outro]  # some do relatório; o outro fica
    # repetir não duplica nada
    optout.sair_do_lead(con, a, [("telefone", "+5521900000024")])
    assert con.execute("SELECT count(*) FROM suppression").fetchone()[0] == 3
    with pytest.raises(KeyError):
        optout.sair_do_lead(con, 9999, [])


def _importa_de_optout(arquivo: Path) -> set[str]:
    nomes = set()
    for no in ast.walk(ast.parse(arquivo.read_text(encoding="utf-8"))):
        if isinstance(no, ast.ImportFrom) and no.module == "radar_leads.optout":
            nomes |= {a.name for a in no.names}
    return nomes


def test_cli_e_painel_usam_a_mesma_logica():
    raiz = Path(radar_leads.__file__).parent
    assert {"detectar_tipo", "registrar"} <= _importa_de_optout(raiz / "cli.py")
    assert "sair_do_lead" in _importa_de_optout(raiz / "painel" / "app.py")
    cli = (raiz / "cli.py").read_text(encoding="utf-8")
    assert "add_suppression" not in cli  # nenhuma cópia da lógica ficou no CLI
