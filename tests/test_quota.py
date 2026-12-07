from __future__ import annotations

import pytest

from radar_leads.config import CotasCfg
from radar_leads.quota import QuotaExceeded, QuotaGuard, QuotaLedger, QuotaNotConfigured


def _guard(con, clock, fontes, margem=0.10):
    cotas = CotasCfg.model_validate({"margem": margem, "fontes": fontes})
    return QuotaGuard(QuotaLedger(con, clock=clock), cotas)


def _consume(guard, fonte, unidade, qtd):
    with guard.spend(fonte, unidade, qtd):
        pass


REQ_100 = {"api": [{"unidade": "req", "periodo": "dia", "limite": 100}]}


def test_bloqueia_exatamente_no_teto(con, clock):
    g = _guard(con, clock, REQ_100)
    _consume(g, "api", "req", 89)
    g.check("api", "req", 1)  # 89 + 1 = 90 = teto (100 - 10%): passa
    _consume(g, "api", "req", 1)
    with pytest.raises(QuotaExceeded):
        g.check("api", "req", 1)  # 90 + 1 > 90
    g.check("api", "req", 0)


@pytest.mark.parametrize(("ja", "pedido", "passa"), [(85, 5, True), (85, 6, False), (0, 90, True), (0, 91, False)])
def test_projecao_contra_teto(con, clock, ja, pedido, passa):
    g = _guard(con, clock, REQ_100)
    if ja:
        _consume(g, "api", "req", ja)
    if passa:
        g.check("api", "req", pedido)
    else:
        with pytest.raises(QuotaExceeded):
            g.check("api", "req", pedido)


def test_teto_em_dolares(con, clock):
    g = _guard(con, clock, {"apify": [{"unidade": "usd", "periodo": "mes", "limite": 4.00}]})
    _consume(g, "apify", "usd", 3.50)
    g.check("apify", "usd", 0.10)  # 3.60 = teto
    with pytest.raises(QuotaExceeded):
        g.check("apify", "usd", 0.11)


def test_spend_bloqueado_nao_executa_nem_registra(con, clock):
    g = _guard(con, clock, REQ_100)
    _consume(g, "api", "req", 90)
    executou = False
    with pytest.raises(QuotaExceeded), g.spend("api", "req", 1):
        executou = True
    assert not executou
    assert g.ledger.consumed("api", "req", "dia") == 90


def test_fonte_sem_cota_configurada_e_bloqueada(con, clock):
    g = _guard(con, clock, REQ_100)
    with pytest.raises(QuotaNotConfigured):
        g.check("fonte_paga_sem_cota", "req", 1)
    with pytest.raises(QuotaNotConfigured):
        g.check("api", "outra_unidade", 1)


def test_consumo_real_substitui_estimado(con, clock):
    g = _guard(con, clock, REQ_100)
    with g.spend("api", "req", 10) as tx:
        tx.set_real(3)
    assert g.ledger.consumed("api", "req", "dia") == 3


def test_falha_registra_estimado_de_forma_conservadora(con, clock):
    g = _guard(con, clock, REQ_100)
    with pytest.raises(RuntimeError), g.spend("api", "req", 5):
        raise RuntimeError("timeout depois de enviar")
    assert g.ledger.consumed("api", "req", "dia") == 5


def test_cancel_nao_registra(con, clock):
    g = _guard(con, clock, REQ_100)
    with pytest.raises(RuntimeError), g.spend("api", "req", 5) as tx:
        tx.cancel()
        raise RuntimeError("falhou antes de enviar")
    assert g.ledger.consumed("api", "req", "dia") == 0


def test_virada_de_dia_zera_cota_diaria(con, clock):
    g = _guard(con, clock, REQ_100)
    _consume(g, "api", "req", 90)
    with pytest.raises(QuotaExceeded):
        g.check("api", "req", 1)
    clock.advance(days=1)
    g.check("api", "req", 90)


def test_virada_de_mes(con, clock):
    g = _guard(con, clock, {"m": [{"unidade": "usd", "periodo": "mes", "limite": 10}]})
    _consume(g, "m", "usd", 9)
    clock.advance(days=31)  # 2026-12-01 -> 2027-01-01
    g.check("m", "usd", 9)


def test_janela_movel_30_dias(con, clock):
    g = _guard(con, clock, {"o": [{"unidade": "registros", "periodo": "janela30d", "limite": 500}]})
    _consume(g, "o", "registros", 450)
    clock.advance(days=29)
    with pytest.raises(QuotaExceeded):
        g.check("o", "registros", 1)
    clock.advance(days=2)  # agora o consumo tem 31 dias
    g.check("o", "registros", 450)


def test_multiplos_periodos_todos_checados(con, clock):
    g = _guard(
        con,
        clock,
        {"x": [{"unidade": "req", "periodo": "dia", "limite": 1000},
               {"unidade": "req", "periodo": "mes", "limite": 100}]},
    )
    _consume(g, "x", "req", 90)
    with pytest.raises(QuotaExceeded):
        g.check("x", "req", 1)  # diário folgado, mensal estourado


def test_ledger_resumo_e_status(con, clock):
    g = _guard(con, clock, REQ_100)
    _consume(g, "api", "req", 7)
    _consume(g, "api", "req", 3)
    row = con.execute("SELECT * FROM quota_ledger WHERE fonte='api'").fetchone()
    assert row["consumido"] == 10
    assert row["periodo"] == "2026-12-01"
    assert row["limite"] == 100
    [st] = g.status("api")
    assert st.teto_efetivo == pytest.approx(90)
    assert st.saldo == pytest.approx(80)
    assert g.remaining("api", "req") == pytest.approx(80)


def test_quantidade_negativa_rejeitada(con, clock):
    g = _guard(con, clock, REQ_100)
    with pytest.raises(ValueError):
        g.check("api", "req", -1)
