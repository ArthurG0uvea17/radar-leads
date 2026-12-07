"""Guard de cota: consultado ANTES de qualquer chamada com cota ou custo.

Regra: bloqueia se (consumido + pedido) > limite * (1 - margem). Igual ao teto passa.
Fonte com custo/cota sem limite configurado: bloqueada (fail-closed).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from radar_leads.config import CotasCfg, QuotaItemCfg
from radar_leads.quota.ledger import QuotaLedger

log = logging.getLogger(__name__)
_EPS = 1e-9


class QuotaExceeded(RuntimeError):
    pass


class QuotaNotConfigured(RuntimeError):
    pass


@dataclass
class QuotaStatus:
    fonte: str
    unidade: str
    periodo: str
    consumido: float
    limite: float
    teto_efetivo: float

    @property
    def saldo(self) -> float:
        return max(0.0, self.teto_efetivo - self.consumido)


@dataclass
class Spend:
    """Transação de consumo aberta por `QuotaGuard.spend`."""

    estimado: float
    real: float | None = None
    custo_real: float | None = None
    cancelado: bool = False
    nota_extra: str | None = None  # completa a nota depois da chamada (ex.: id da execução no provedor)

    def set_real(self, quantidade: float, custo_real: float | None = None) -> None:
        self.real = quantidade
        if custo_real is not None:
            self.custo_real = custo_real

    def cancel(self) -> None:
        """Use SOMENTE quando há certeza de que nada foi enviado ao provedor."""
        self.cancelado = True


class QuotaGuard:
    def __init__(self, ledger: QuotaLedger, cotas: CotasCfg, *, run_id: int | None = None) -> None:
        self.ledger = ledger
        self.cotas = cotas
        self.run_id = run_id

    def _items(self, fonte: str, unidade: str) -> list[QuotaItemCfg]:
        return [i for i in self.cotas.fontes.get(fonte, []) if i.unidade == unidade]

    def teto(self, limite: float) -> float:
        return limite * (1.0 - self.cotas.margem)

    def status(self, fonte: str) -> list[QuotaStatus]:
        out = []
        for item in self.cotas.fontes.get(fonte, []):
            out.append(
                QuotaStatus(
                    fonte=fonte,
                    unidade=item.unidade,
                    periodo=item.periodo,
                    consumido=self.ledger.consumed(fonte, item.unidade, item.periodo),
                    limite=item.limite,
                    teto_efetivo=self.teto(item.limite),
                )
            )
        return out

    def check(self, fonte: str, unidade: str, quantidade: float) -> None:
        if quantidade < 0:
            raise ValueError("quantidade negativa")
        items = self._items(fonte, unidade)
        if not items:
            raise QuotaNotConfigured(
                f"{fonte}: sem limite configurado para '{unidade}' em cotas.fontes (fail-closed)"
            )
        for item in items:
            consumido = self.ledger.consumed(fonte, unidade, item.periodo)
            teto = self.teto(item.limite)
            projetado = consumido + quantidade
            if projetado > teto + _EPS:
                raise QuotaExceeded(
                    f"{fonte}: {unidade}/{item.periodo} projetado {projetado:g} > teto {teto:g}"
                    f" (limite {item.limite:g} - margem {self.cotas.margem:.0%}); consumido {consumido:g}"
                )

    def remaining(self, fonte: str, unidade: str) -> float:
        items = self._items(fonte, unidade)
        if not items:
            return 0.0
        return min(
            self.teto(i.limite) - self.ledger.consumed(fonte, unidade, i.periodo) for i in items
        )

    @contextmanager
    def spend(
        self,
        fonte: str,
        unidade: str,
        estimado: float,
        *,
        custo_estimado: float | None = None,
        nota: str | None = None,
    ) -> Iterator[Spend]:
        """Checa a cota, executa o bloco e registra o consumo.

        Em caso de exceção, registra o estimado (conservador), a menos que `tx.cancel()` tenha sido chamado.
        """
        self.check(fonte, unidade, estimado)
        tx = Spend(estimado=estimado)
        try:
            yield tx
        finally:
            if not tx.cancelado:
                qtd = tx.real if tx.real is not None else tx.estimado
                self.ledger.record(
                    fonte,
                    unidade,
                    qtd,
                    periodos_limites=[(i.periodo, i.limite) for i in self._items(fonte, unidade)],
                    custo_estimado=custo_estimado,
                    custo_real=tx.custo_real,
                    run_id=self.run_id,
                    nota=" | ".join(x for x in (nota, tx.nota_extra) if x) or None,
                )
