"""Ledger de cotas.

Fonte da verdade: `quota_events` (só recebe inserções). `quota_ledger` é o resumo por período,
atualizado a cada registro, que o `radar quota` exibe.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

Clock = Callable[[], datetime]


def _now() -> datetime:
    return datetime.now(UTC)


def period_key(periodo: str, now: datetime) -> str:
    if periodo == "dia":
        return now.strftime("%Y-%m-%d")
    if periodo == "mes":
        return now.strftime("%Y-%m")
    if periodo == "janela30d":
        return "30d"
    raise ValueError(f"período desconhecido: {periodo}")


def period_start(periodo: str, now: datetime) -> datetime:
    if periodo == "dia":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if periodo == "mes":
        return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if periodo == "janela30d":
        return now - timedelta(days=30)
    raise ValueError(f"período desconhecido: {periodo}")


class QuotaLedger:
    def __init__(self, con: sqlite3.Connection, clock: Clock = _now) -> None:
        self.con = con
        self.clock = clock

    def consumed(self, fonte: str, unidade: str, periodo: str) -> float:
        now = self.clock()
        start = period_start(periodo, now).isoformat(timespec="seconds")
        row = self.con.execute(
            "SELECT COALESCE(SUM(quantidade), 0) FROM quota_events"
            " WHERE fonte = ? AND unidade = ? AND ts >= ?",
            (fonte, unidade, start),
        ).fetchone()
        return float(row[0])

    def record(
        self,
        fonte: str,
        unidade: str,
        quantidade: float,
        *,
        periodos_limites: list[tuple[str, float]],
        custo_estimado: float | None = None,
        custo_real: float | None = None,
        run_id: int | None = None,
        nota: str | None = None,
    ) -> None:
        """Registra consumo real e atualiza o resumo de cada período configurado."""
        now = self.clock()
        ts = now.isoformat(timespec="seconds")
        self.con.execute(
            "INSERT INTO quota_events (fonte, unidade, quantidade, custo_estimado, custo_real, run_id, nota, ts)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (fonte, unidade, quantidade, custo_estimado, custo_real, run_id, nota, ts),
        )
        for periodo, limite in periodos_limites:
            consumido = self.consumed(fonte, unidade, periodo)
            self.con.execute(
                "INSERT INTO quota_ledger (fonte, periodo, unidade, consumido, limite, custo_estimado, atualizado_em)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (fonte, periodo, unidade) DO UPDATE SET"
                "   consumido = excluded.consumido, limite = excluded.limite,"
                "   custo_estimado = quota_ledger.custo_estimado + excluded.custo_estimado,"
                "   atualizado_em = excluded.atualizado_em",
                (
                    fonte,
                    period_key(periodo, now),
                    unidade,
                    consumido,
                    limite,
                    custo_estimado or 0.0,
                    ts,
                ),
            )
