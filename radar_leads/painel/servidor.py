"""Servidor do painel (D-051): uvicorn em 127.0.0.1, rodado dentro do próprio Python (sem uvicorn.exe, que o Smart
App Control pode bloquear). Abre o navegador quando o servidor estiver pronto, se pedido."""

from __future__ import annotations

import threading
import time
import webbrowser
from collections.abc import Callable

import uvicorn

from radar_leads.config import Config
from radar_leads.painel.app import criar_app
from radar_leads.painel.seguranca import HOST, exigir_local


def montar_servidor(cfg: Config, porta: int, *, host: str = HOST) -> uvicorn.Server:
    """O endereço passa por `exigir_local`: qualquer coisa diferente de 127.0.0.1 é recusada antes de servir."""
    config = uvicorn.Config(criar_app(cfg), host=exigir_local(host), port=porta, log_level="warning",
                            access_log=False, server_header=False, proxy_headers=False, lifespan="off")
    return uvicorn.Server(config)


def _abrir_quando_pronto(servidor: uvicorn.Server, url: str, espera_max: float = 15.0) -> None:
    fim = time.monotonic() + espera_max
    while time.monotonic() < fim:
        if servidor.started:
            webbrowser.open(url)
            return
        time.sleep(0.1)


def servir(cfg: Config, *, porta: int, abrir_navegador: bool = True, out: Callable[[str], None] = print) -> None:
    servidor = montar_servidor(cfg, porta)
    url = f"http://{HOST}:{porta}/"
    if abrir_navegador:
        threading.Thread(target=_abrir_quando_pronto, args=(servidor, url), daemon=True).start()
    out(f"painel em {url} (só neste computador; Ctrl+C para parar). Nada é enviado daqui: rascunhos para copiar.")
    servidor.run()
