"""Export CSV: leads com score, status e sinais. Leads na lista de opt-out saem sem dados de contato. MEI e
empresário individual saem só com o canal público do negócio, com a chave do D-044 ligada ou não."""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path

from radar_leads.config import Config
from radar_leads.db.repo import Repo, _row
from radar_leads.report.builder import (
    AVISO_TIPO_NAO_VERIFICADO,
    agregadores,
    chave_de_ordem,
    com_flag_de_email,
    privacidade_do_pais,
    site_exibido,
    suprimido,
    tipo_nao_verificado,
)
from radar_leads.report.grandes import GrandesERedes
from radar_leads.report.oportunidades import analisar
from radar_leads.report.publico import AVISO_MEI, e_pessoa_fisica, visao_publica_completa

COLUNAS = [
    "id", "nome", "categoria", "cidade", "regiao", "pais", "tipo_pessoa", "cnpj", "score", "versao_score",
    "status", "classe_site", "confianca", "nao_verificado", "tecnologia", "ssl", "mobile", "tempo_ms", "whatsapp",
    "whatsapp_origem", "telefone", "email", "email_dominio_inexistente", "site", "redes", "motivos", "fontes",
    "suprimido", "notas",
    "data_abertura", "grande_ou_rede", "oportunidade_principal", "oportunidade_motivo",
    "oportunidades_secundarias", "aviso", "privacidade", "checar_regra_local",
]
CONTATO = ("whatsapp", "telefone", "email", "email_dominio_inexistente", "site", "redes", "oportunidade_motivo",
           "oportunidades_secundarias")


def exportar_csv(con: sqlite3.Connection, cfg: Config, destino: Path) -> int:
    repo = Repo(con)
    sets = repo.suppression_sets()
    rows = con.execute(
        "SELECT b.*, ls.status, ls.notas, s.score, s.breakdown, s.versao_config"
        " FROM businesses b LEFT JOIN leads_status ls ON ls.business_id = b.id"
        " LEFT JOIN scores s ON s.id = (SELECT id FROM scores WHERE business_id = b.id"
        "                               ORDER BY calculado_em DESC, id DESC LIMIT 1)"
    ).fetchall()
    linhas = []
    for b in (_row(r) or {} for r in rows):
        insp = repo.latest_inspection(b["id"]) or {}
        fontes, payloads = repo.sources_of(b["id"]), repo.source_payloads(b["id"])
        sup = suprimido(repo, b, sets)  # com o cadastro completo: o opt-out vale para tudo
        mei = e_pessoa_fisica(b)
        if mei:  # D-044: nome, CNPJ, e-mail, telefone, endereço e origem do cadastro nunca saem; a nota é a pública
            v = visao_publica_completa(repo, b, insp, cfg)
            b, insp, fontes, payloads = v.negocio, v.inspecao, v.fontes, v.payloads
        b = com_flag_de_email(b, insp)  # e-mail de domínio inexistente fica fora do desempate (D-053)
        linhas.append((b, insp, fontes, payloads, sup, mei))
    linhas.sort(key=lambda x: chave_de_ordem(x[0]))  # mesmo desempate do relatório (D-032), já com a nota pública
    grandes = GrandesERedes(con, cfg)  # o motivo sai no CSV mesmo com a regra desligada no relatório (D-021)
    destino.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with destino.open("w", encoding="utf-8-sig", newline="") as f:  # BOM: abre certo no Excel
        w = csv.DictWriter(f, fieldnames=COLUNAS, delimiter=";")
        w.writeheader()
        for b, insp, fontes, payloads, sup, mei in linhas:
            aviso = AVISO_MEI if mei else (AVISO_TIPO_NAO_VERIFICADO if tipo_nao_verificado(repo, b, cfg) else "")
            op = analisar(b, insp, payloads, cfg, repo.latest_pagespeed(b["id"]))  # rótulo à parte (D-042, D-046)
            _k, perfil, _aviso, checar = privacidade_do_pais(cfg, b.get("pais"))  # rótulo do perfil (D-048)
            linha = {
                "id": b["id"], "nome": b["nome"] or "", "categoria": b.get("categoria"), "cidade": b.get("cidade"),
                "regiao": b.get("regiao"), "pais": b.get("pais"), "tipo_pessoa": b.get("tipo_pessoa"),
                "cnpj": b.get("cnpj"), "score": b.get("score"), "versao_score": b.get("versao_config"),
                "status": b.get("status"), "classe_site": insp.get("classe_site"),
                "confianca": "baixa" if op.fatos.nao_verificado else insp.get("confianca"),
                "nao_verificado": "sim" if op.fatos.nao_verificado else "",  # sem medição do site (D-052)
                "tecnologia": insp.get("tecnologia"),
                "ssl": insp.get("ssl"), "mobile": insp.get("mobile"), "tempo_ms": insp.get("tempo_ms"),
                "whatsapp": insp.get("whatsapp"), "whatsapp_origem": insp.get("whatsapp_origem"),
                "telefone": b.get("telefone_e164"), "email": b.get("email"),
                "email_dominio_inexistente": "sim" if b.get("email_dominio_inexistente") else "",
                "site": site_exibido(b, insp, agregadores(cfg)),
                "redes": json.dumps(b.get("redes") or {}, ensure_ascii=False),
                "motivos": json.dumps(b.get("breakdown") or {}, ensure_ascii=False),
                "fontes": ",".join(fontes), "suprimido": "sim" if sup else "",
                "notas": b.get("notas"),
                "data_abertura": b.get("data_abertura"),
                "grande_ou_rede": grandes.motivo(repo, b) or "",
                "oportunidade_principal": op.principal.tipo,
                "oportunidade_motivo": op.principal.motivo,
                "oportunidades_secundarias": " | ".join(f"{o.tipo}: {o.motivo}" for o in op.secundarias),
                "aviso": aviso,
                "privacidade": perfil,
                "checar_regra_local": ",".join(checar),
            }
            if sup:
                for c in CONTATO:
                    linha[c] = ""
            w.writerow(linha)
            n += 1
    return n
