"""Painel web local do radar-leads (D-051): `radar painel` em http://127.0.0.1:8765.

Só escuta no próprio computador e nunca envia mensagem: mostra rascunhos para copiar e links wa.me que você abre.
As regras de negócio são as do resto do sistema (seleção do relatório, visão pública de MEI/EI, opt-out, cotas);
o painel só as mostra e chama. Precisa do extra `[painel]` (fastapi, uvicorn, python-multipart).
"""
