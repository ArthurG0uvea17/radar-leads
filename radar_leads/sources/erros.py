"""Erros de APIs com chave, cota ou cobrança, classificados para o relatório do run e da CLI.

tipo: "chave" (inválida/sem permissão) | "cota" (limite do provedor) | "cobranca" (pede pagamento/cartão)
      | "aprovacao" (custo estimado acima do limite sem OK) | "outro".
A mensagem sempre passa pelo mascaramento de segredos.
"""

from __future__ import annotations

from radar_leads.logging_setup import mask_secrets


class ApiError(RuntimeError):
    def __init__(self, fonte: str, tipo: str, mensagem: str, *, status: int | None = None) -> None:
        self.fonte = fonte
        self.tipo = tipo
        self.status = status
        super().__init__(mask_secrets(f"{fonte}: [{tipo}] " + (f"HTTP {status}: " if status else "") + mensagem))


def tipo_por_status(status: int) -> str:
    if status == 401:
        return "chave"
    if status == 402:
        return "cobranca"
    if status == 429:
        return "cota"
    return "outro"


PALAVRAS_COBRANCA = ("billing", "payment", "credit card", "problem-with-card", "insufficient", "not-enough-usage",
                     "no-payment-method", "failed-to-charge", "monthly-usage-limit")
PALAVRAS_COTA = ("quota", "rate limit", "rate-limit", "resource_exhausted", "limit-reached", "too many")
PALAVRAS_CHAVE = ("api key", "api_key", "invalid token", "invalid-token", "token-not-provided", "unauthorized",
                  "permission_denied", "invalid request token")


def classificar(status: int, texto: str) -> str:
    """Status HTTP primeiro; o texto da resposta desempata 400/403."""
    t = (texto or "").lower()
    base = tipo_por_status(status)
    if base != "outro":
        return base
    if any(p in t for p in PALAVRAS_COBRANCA):
        return "cobranca"
    if any(p in t for p in PALAVRAS_COTA):
        return "cota"
    if status == 403 or any(p in t for p in PALAVRAS_CHAVE):
        return "chave"
    return "outro"
