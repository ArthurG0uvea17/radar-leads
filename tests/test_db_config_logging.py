from __future__ import annotations

import json
import logging

import pytest

from radar_leads.config import load_config, secrets_presence
from radar_leads.db import apply_migrations, connect
from radar_leads.db.migrate import list_migrations
from radar_leads.logging_setup import mask_secrets, setup_logging


def test_migracoes_em_banco_vazio_e_idempotentes(tmp_path):
    con = connect(tmp_path / "a.db")
    primeira = apply_migrations(con)
    assert primeira == [1, 2, 3, 4, 5, 6, 7]
    assert apply_migrations(con) == []
    tabelas = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for t in ["businesses", "business_contacts", "source_records", "inspections", "scores",
              "leads_status", "suppression", "quota_ledger", "quota_events", "runs", "schema_migrations"]:
        assert t in tabelas
    indices = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"ix_businesses_telefone", "ix_businesses_nome_cidade", "ux_businesses_cnpj"} <= indices


def test_migracao_0002_aceita_plataforma_agendamento_e_preserva_inspecoes(tmp_path):
    import shutil

    from radar_leads.config import PROJECT_ROOT

    so_0001 = tmp_path / "m"
    so_0001.mkdir()
    shutil.copy(PROJECT_ROOT / "migrations" / "0001_schema_inicial.sql", so_0001)
    con = connect(tmp_path / "b.db")
    apply_migrations(con, so_0001)
    con.execute("INSERT INTO businesses (id, nome, nome_normalizado, primeira_fonte, criado_em, atualizado_em)"
                " VALUES (1, 'X', 'x', 't', '2026-12-01', '2026-12-01')")
    con.execute("INSERT INTO inspections (business_id, classe_site, confianca, url_testada, inspecionado_em)"
                " VALUES (1, 'sem_site', 'media', 'https://x.com.br/', '2026-12-01T00:00:00')")
    con.commit()
    assert apply_migrations(con) == [2, 3, 4, 5, 6, 7]
    linhas = con.execute("SELECT business_id, classe_site, confianca, url_testada FROM inspections").fetchall()
    assert [tuple(r) for r in linhas] == [(1, "sem_site", "media", "https://x.com.br/")]
    con.execute("INSERT INTO inspections (business_id, classe_site, inspecionado_em)"
                " VALUES (1, 'plataforma_agendamento', '2026-12-02T00:00:00')")
    with pytest.raises(Exception, match="CHECK"):
        con.execute("INSERT INTO inspections (business_id, classe_site, inspecionado_em)"
                    " VALUES (1, 'outra', '2026-12-02T00:00:00')")
    assert "ix_inspections_business" in {r[0] for r in con.execute("SELECT name FROM sqlite_master")}


def test_migracao_0004_candidato_por_par_preserva_dados(tmp_path):
    import shutil
    import sqlite3

    from radar_leads.config import PROJECT_ROOT

    ate_0003 = tmp_path / "m"
    ate_0003.mkdir()
    for f in ("0001_schema_inicial.sql", "0002_classe_plataforma_agendamento.sql", "0003_candidatos_casamento.sql"):
        shutil.copy(PROJECT_ROOT / "migrations" / f, ate_0003)
    con = connect(tmp_path / "b.db")
    apply_migrations(con, ate_0003)
    for i in (1, 2):
        con.execute("INSERT INTO businesses (id, nome, nome_normalizado, primeira_fonte, criado_em, atualizado_em)"
                    f" VALUES ({i}, 'X{i}', 'x{i}', 't', '2026-12-01', '2026-12-01')")
    con.execute("INSERT INTO candidatos_casamento (business_id, fonte, id_externo, nome_fonte, similaridade, status,"
                " criado_em, atualizado_em) VALUES (1, 'apify', 'p1', 'X', 95, 'recusado', 'a', 'a')")
    assert apply_migrations(con) == [4, 5, 6, 7]
    assert [tuple(r) for r in con.execute("SELECT business_id, id_externo, status FROM candidatos_casamento")] == [
        (1, "p1", "recusado")]
    # o mesmo registro pode formar par com outro negócio; o mesmo par, não
    con.execute("INSERT INTO candidatos_casamento (business_id, fonte, id_externo, nome_fonte, criado_em,"
                " atualizado_em) VALUES (2, 'apify', 'p1', 'X', 'a', 'a')")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO candidatos_casamento (business_id, fonte, id_externo, nome_fonte, criado_em,"
                    " atualizado_em) VALUES (2, 'apify', 'p1', 'X', 'a', 'a')")


def test_migracoes_em_ordem_e_sem_numero_repetido(tmp_path):
    (tmp_path / "0002_b.sql").write_text("CREATE TABLE b (x INTEGER);", encoding="utf-8")
    (tmp_path / "0001_a.sql").write_text("CREATE TABLE a (x INTEGER); -- comentário; com ponto e vírgula",
                                         encoding="utf-8")
    assert [v for v, _ in list_migrations(tmp_path)] == [1, 2]
    (tmp_path / "0002_c.sql").write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(RuntimeError):
        list_migrations(tmp_path)


def test_migracao_com_erro_faz_rollback(tmp_path):
    (tmp_path / "0001_ruim.sql").write_text("CREATE TABLE ok (x INTEGER); CREATE TABLE ok (y);",
                                            encoding="utf-8")
    con = connect(tmp_path / "b.db")
    with pytest.raises(Exception):  # noqa: B017
        apply_migrations(con, tmp_path)
    assert con.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 0


def test_config_local_sobrescreve(tmp_path):
    (tmp_path / "config.yaml").write_text(
        "scoring: {versao: v1, pesos: {a: 1}}\nremetente: {nome: X, email: a@b.c, site: 'https://b.c'}\n",
        encoding="utf-8",
    )
    (tmp_path / "config.local.yaml").write_text("remetente: {nome: Fulano}\n", encoding="utf-8")
    cfg = load_config(tmp_path)
    assert cfg.remetente.nome == "Fulano"
    assert cfg.remetente.email == "a@b.c"
    assert cfg.user_agent.startswith("radar-leads/") and "https://b.c" in cfg.user_agent
    assert "a@b.c" not in cfg.user_agent


def test_config_do_projeto_valida(cfg):
    assert cfg.fonte_ligada("cnpj_receita")
    assert cfg.fonte_ligada("site_inspector")
    assert not cfg.fonte_ligada("google_places")
    assert set(cfg.busca.categorias) <= set(cfg.categorias)
    assert cfg.relatorio.incluir_pessoa_fisica_no_topo is False


def test_presenca_de_segredos_nao_expoe_valor(monkeypatch):
    monkeypatch.setenv("APIFY_TOKEN", "apify_api_SEGREDO123")
    monkeypatch.delenv("FOURSQUARE_API_KEY", raising=False)
    pres = secrets_presence()
    assert pres["APIFY_TOKEN"] is True
    assert pres["FOURSQUARE_API_KEY"] is False
    assert "SEGREDO" not in json.dumps(pres)


def test_log_mascara_segredos(tmp_path, monkeypatch):
    monkeypatch.setenv("PAGESPEED_API_KEY", "AIzaSEGREDO999")
    assert mask_secrets("url?key=AIzaSEGREDO999&x=1") == "url?key=***&x=1"
    setup_logging(tmp_path, "INFO", console=False)
    logging.getLogger("t").warning("chamando %s", "https://x/?key=AIzaSEGREDO999")
    try:
        raise ValueError("falhou com AIzaSEGREDO999")
    except ValueError:
        logging.getLogger("t").exception("erro")
    for h in logging.getLogger().handlers:
        h.flush()
    conteudo = (tmp_path / "radar.log").read_text(encoding="utf-8")
    assert "AIzaSEGREDO999" not in conteudo
    assert "***" in conteudo
    for h in list(logging.getLogger().handlers):
        h.close()
        logging.getLogger().removeHandler(h)


def test_migracao_0007_so_acrescenta_status_e_preserva_o_funil(tmp_path):
    """D-051: respondeu, sem_interesse e ignorado entram; os cinco antigos continuam valendo, nenhuma linha muda e o
    relatório continua puxando só "novo"."""
    import shutil
    import sqlite3

    from radar_leads.config import PROJECT_ROOT

    ate_0006 = tmp_path / "m"
    ate_0006.mkdir()
    for f in sorted((PROJECT_ROOT / "migrations").glob("000[1-6]_*.sql")):
        shutil.copy(f, ate_0006)
    con = connect(tmp_path / "c.db")
    assert apply_migrations(con, ate_0006) == [1, 2, 3, 4, 5, 6]
    antigos = ("novo", "revisado", "contatado", "descartado", "cliente")
    for i, st in enumerate(antigos, 1):
        con.execute("INSERT INTO businesses (id, nome, nome_normalizado, primeira_fonte, criado_em, atualizado_em)"
                    f" VALUES ({i}, 'X{i}', 'x{i}', 't', '2026-12-01', '2026-12-01')")
        con.execute("INSERT INTO leads_status (business_id, status, notas, reportado_em, atualizado_em)"
                    f" VALUES ({i}, '{st}', 'nota {i}', {'NULL' if i % 2 else "'2026-12-02'"}, '2026-12-01')")
    with pytest.raises(sqlite3.IntegrityError):  # antes da 0007 o status novo não existe
        con.execute("UPDATE leads_status SET status = 'respondeu' WHERE business_id = 1")
    antes = [tuple(r) for r in con.execute("SELECT * FROM leads_status ORDER BY business_id")]
    assert apply_migrations(con) == [7]
    assert [tuple(r) for r in con.execute("SELECT * FROM leads_status ORDER BY business_id")] == antes
    for st in (*antigos, "respondeu", "sem_interesse", "ignorado"):
        con.execute("UPDATE leads_status SET status = ? WHERE business_id = 1", (st,))
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("UPDATE leads_status SET status = 'outro' WHERE business_id = 1")
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    # apagar o negócio ainda apaga o status (ON DELETE CASCADE continua)
    con.execute("DELETE FROM businesses WHERE id = 5")
    assert con.execute("SELECT count(*) FROM leads_status WHERE business_id = 5").fetchone()[0] == 0


def test_relatorio_continua_so_com_novo(cfg):
    from radar_leads.config import DedupeCfg
    from radar_leads.db.repo import STATUS_VALIDOS, Repo
    from radar_leads.ingest import ingest
    from radar_leads.models import RawBusiness, ScoreResult
    from radar_leads.report.builder import carregar_candidatos

    con = connect(cfg.db_path)
    apply_migrations(con)
    repo = Repo(con)
    ids = {}
    for i, st in enumerate(STATUS_VALIDOS, 1):
        nome = f"Barbearia {st.replace('_', ' ').title()}"  # nomes diferentes: o dedupe não junta
        r = ingest(repo, RawBusiness(fonte="osm_overpass", id_externo=f"node/{i}", nome=nome, cidade="Rio Bonito",
                                     regiao="RJ", categoria="barbearia"), DedupeCfg())
        repo.add_score(r.business_id, ScoreResult(score=50.0, breakdown={}, versao="v"), None)
        repo.set_status(r.business_id, st)
        ids[st] = r.business_id
    assert len(set(ids.values())) == len(STATUS_VALIDOS)  # um negócio por status
    assert [b["id"] for b in carregar_candidatos(con, incluir_reportados=True)] == [ids["novo"]]
    con.close()
