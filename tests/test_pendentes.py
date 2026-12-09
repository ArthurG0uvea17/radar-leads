"""Inspecionar pendentes (D-052): só leads da tabela nunca inspecionados, sem descoberta, em lotes, com robots.txt,
pausa por domínio e cota do ledger; depois a nota de todos com a versão atual. HTTP falso: nada sai da máquina.
Nomes, telefones e domínios são fictícios."""

from __future__ import annotations

import logging
import os
import shutil

import httpx
import pytest
from typer.testing import CliRunner

from radar_leads.config import PROJECT_ROOT, DedupeCfg, QuotaItemCfg
from radar_leads.db import apply_migrations, connect
from radar_leads.db.repo import Repo
from radar_leads.http import HttpClient
from radar_leads.ingest import ingest
from radar_leads.models import InspectionResult, RawBusiness, ScoreResult
from radar_leads.optout import registrar
from radar_leads.pendentes import inspecionar_pendentes, listar_pendentes, regiao_do_pais

SITE = "barbearia-um.example"
HTML = ('<html><head><meta name="viewport" content="width=device-width"></head><body><h1>Barbearia Um</h1>'
        + "<p>Cortes e barba no centro da cidade, de terça a sábado.</p>" * 40 + "</body></html>")


@pytest.fixture
def pcon(cfg):
    c = connect(cfg.db_path)
    apply_migrations(c)
    yield c
    c.close()


class Rede:
    """HTTP falso que registra cada pedido; o robots.txt do site de teste bloqueia /privado."""

    def __init__(self) -> None:
        self.pedidos: list[str] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.pedidos.append(f"{req.url.host}{req.url.path}")
        if req.url.host == SITE:
            if req.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nDisallow: /privado\n")
            return httpx.Response(200, text=HTML)
        raise httpx.ConnectError("sem rede nos testes")

    def cliente(self) -> HttpClient:
        return HttpClient("radar-leads/0.1 (teste)", transport=httpx.MockTransport(self), sleep=lambda s: None,
                          tentativas=1)


def _negocio(repo, nome, idx, *, score, site=None, tel=None, pais="BR", inspecionado=False):
    r = ingest(repo, RawBusiness(fonte="osm_overpass", id_externo=f"node/{idx}", nome=nome, cidade="Rio Bonito",
                                 regiao="RJ", pais=pais, categoria="barbearia", telefones=[tel] if tel else [],
                                 site_url=site), DedupeCfg())
    if inspecionado:
        repo.add_inspection(r.business_id, InspectionResult(classe_site="sem_site", confianca="media"))
    repo.add_score(r.business_id, ScoreResult(score=score, breakdown={"sem_site": score}, versao="2026.12-v2"), None)
    return r.business_id


@pytest.fixture
def base(pcon):
    repo = Repo(pcon)
    ids = {
        "sem_site": _negocio(repo, "Barbearia Sem Site", 1, score=80, tel="+55 21 90000-0031"),
        "com_site": _negocio(repo, "Barbearia Um", 2, score=30, site=f"https://{SITE}/", tel="+55 21 90000-0032"),
        "inspecionado": _negocio(repo, "Barbearia Vista", 3, score=60, tel="+55 21 90000-0033", inspecionado=True),
        "optout": _negocio(repo, "Barbearia Saiu", 4, score=70, tel="+55 21 90000-0034"),
    }
    registrar(pcon, "telefone", "+5521900000034", "teste")  # opt-out: fora da tabela, não é inspecionado
    return ids


def _inspecoes(con, bid) -> int:
    return con.execute("SELECT count(*) FROM inspections WHERE business_id = ?", (bid,)).fetchone()[0]


def test_fila_so_da_tabela_e_com_site_primeiro(cfg, pcon, base):
    fila = listar_pendentes(pcon, cfg)
    # o de site vem antes mesmo com nota menor; o já inspecionado e o opt-out não entram
    assert [p.id for p in fila] == [base["com_site"], base["sem_site"]]
    assert fila[0].site_url == f"https://{SITE}/" and fila[1].site_url is None


def test_regiao_do_telefone_segue_o_pais(cfg):
    assert regiao_do_pais(cfg, "BR") == cfg.busca.regiao_telefone
    assert regiao_do_pais(cfg, "PT") == "PT" and regiao_do_pais(cfg, "CA") == "CA"


def test_lote_inspeciona_so_pendentes_respeita_robots_e_refaz_a_nota(cfg, pcon, base):
    rede = Rede()
    msgs: list[str] = []
    res = inspecionar_pendentes(cfg, limite=1, http=rede.cliente(), con=pcon, out=msgs.append)
    assert (res.pendentes, res.com_site, res.lote, res.inspecionados, res.restantes) == (2, 1, 1, 1, 1)
    assert _inspecoes(pcon, base["com_site"]) == 1 and _inspecoes(pcon, base["sem_site"]) == 0
    assert pcon.execute("SELECT classe_site FROM inspections WHERE business_id = ?",
                        (base["com_site"],)).fetchone()[0] == "site_real"
    # robots.txt lido antes da página; nada além do site de teste (sem PageSpeed, sem descoberta)
    assert rede.pedidos[0] == f"{SITE}/robots.txt" and f"{SITE}/" in rede.pedidos
    assert {p.split("/")[0] for p in rede.pedidos} == {SITE}
    # cota do site_inspector no ledger
    assert pcon.execute("SELECT sum(consumido) FROM quota_ledger WHERE fonte = 'site_inspector'").fetchone()[0] >= 1
    # nota de todos refeita na versão atual; a v2 continua no banco para comparar
    versoes = {r[0] for r in pcon.execute("SELECT versao_config FROM scores")}
    assert versoes == {"2026.12-v2", cfg.scoring.versao}
    assert res.pontuados >= 3
    ult = Repo(pcon).latest_score(base["sem_site"])
    assert ult["versao_config"] == cfg.scoring.versao and "site_nao_verificado" not in ult["breakdown"]  # não inspec.
    # sem relatório e sem PageSpeed: nada marcado como reportado, nenhuma medição
    assert pcon.execute("SELECT count(*) FROM leads_status WHERE reportado_em IS NOT NULL").fetchone()[0] == 0
    assert pcon.execute("SELECT count(*) FROM pagespeed").fetchone()[0] == 0
    run = pcon.execute("SELECT parametros, resultado FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    assert '"modo": "inspecionar_pendentes"' in run["parametros"] and '"restantes": 1' in run["resultado"]

    # 2º lote: o que faltou; 3º: nada a fazer e nenhuma nota nova
    res2 = inspecionar_pendentes(cfg, http=rede.cliente(), con=pcon, out=msgs.append)
    assert (res2.lote, res2.inspecionados, res2.restantes) == (1, 1, 0)
    ult = Repo(pcon).latest_score(base["sem_site"])
    assert ult["breakdown"].get("site_nao_verificado") == pytest.approx(24)  # só o OSM conhece: v3 (D-052)
    res3 = inspecionar_pendentes(cfg, http=rede.cliente(), con=pcon, out=msgs.append)
    assert (res3.pendentes, res3.lote, res3.inspecionados, res3.pontuados) == (0, 0, 0, 0)
    assert _inspecoes(pcon, base["inspecionado"]) == 1 and _inspecoes(pcon, base["optout"]) == 0


def test_lote_nunca_passa_do_maximo_por_execucao(cfg, pcon, base):
    cfg.app.max_inspecoes_por_run = 1
    res = inspecionar_pendentes(cfg, limite=500, http=Rede().cliente(), con=pcon, out=lambda m: None)
    assert res.lote == 1 and res.inspecionados == 1


def test_cota_diaria_para_o_lote(cfg, pcon, base):
    cfg.cotas.fontes["site_inspector"] = [QuotaItemCfg(unidade="paginas", periodo="dia", limite=1)]
    msgs: list[str] = []
    rede = Rede()
    res = inspecionar_pendentes(cfg, http=rede.cliente(), con=pcon, out=msgs.append)
    assert res.cota and res.inspecionados == 0 and res.restantes == 2
    assert not any(p.startswith(f"{SITE}/") and not p.endswith("robots.txt") for p in rede.pedidos)
    assert any("cota atingida" in m for m in msgs)


def test_dry_run_sem_rede_e_sem_escrita(cfg, pcon, base):
    def proibido(req):
        raise AssertionError("dry-run não pode acessar a rede")

    antes = [pcon.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("runs", "inspections", "scores")]
    msgs: list[str] = []
    http = HttpClient("x", transport=httpx.MockTransport(proibido))
    res = inspecionar_pendentes(cfg, dry_run=True, http=http, con=pcon, out=msgs.append)
    assert (res.pendentes, res.lote, res.inspecionados) == (2, 2, 0)
    assert [pcon.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("runs", "inspections", "scores")] == antes
    texto = "\n".join(msgs)
    assert "pendentes: 2 leads da tabela nunca inspecionados (1 com site informado)" in texto
    assert "cota do site_inspector dia" in texto and "sem PageSpeed" in texto


@pytest.fixture
def home(tmp_path, monkeypatch):
    shutil.copy(PROJECT_ROOT / "config.yaml", tmp_path / "config.yaml")
    antes = dict(os.environ)
    monkeypatch.setenv("RADAR_HOME", str(tmp_path))
    yield tmp_path
    os.environ.clear()
    os.environ.update(antes)
    for h in list(logging.getLogger().handlers):
        h.close()
        logging.getLogger().removeHandler(h)


def test_cli_inspecionar_pendentes_dry_run(home):
    from radar_leads.cli import app

    r = CliRunner().invoke(app, ["inspecionar-pendentes", "--dry-run"])
    assert r.exit_code == 0, r.output
    assert "pendentes: 0 leads da tabela nunca inspecionados" in r.output
    assert CliRunner().invoke(app, ["inspecionar-pendentes", "--limite", "0"]).exit_code == 2
