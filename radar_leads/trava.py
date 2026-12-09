"""Uma busca por vez (D-051, etapa C): trava compartilhada entre o painel e os comandos que gravam um run (`run`,
`diario`, `inspecionar-pendentes`, `recasar` e, desde a etapa D, `candidatos confirmar|recusar`).

A trava é um lock do sistema operacional num byte do arquivo `<app.data_dir>/busca.lock` (msvcrt no Windows, flock
nos outros). Quem a segura grava no começo do arquivo quem é e desde quando, para a mensagem de quem chegou depois.
Se o processo morrer, o sistema solta o lock sozinho: um arquivo esquecido não trava a próxima busca.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path
from typing import IO, Any

ARQUIVO = "busca.lock"
_POSICAO = 4096  # o byte travado fica depois do texto, que continua legível por quem não tem a trava

if os.name == "nt":
    import msvcrt

    def _travar(f: IO[bytes]) -> None:
        f.seek(_POSICAO)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)

    def _soltar(f: IO[bytes]) -> None:
        f.seek(_POSICAO)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _travar(f: IO[bytes]) -> None:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _soltar(f: IO[bytes]) -> None:
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)


class BuscaEmAndamento(RuntimeError):
    """Já há uma busca rodando (no painel ou num comando). A mensagem diz qual e desde quando."""


def _mensagem(info: dict[str, Any]) -> str:
    quem = info.get("origem") or "outro processo"
    desde = ""
    with suppress(ValueError, TypeError):
        desde = f", iniciada em {datetime.fromisoformat(info['inicio']):%d/%m às %H:%M}"
    return (f"já há uma busca rodando ({quem}{desde}). Espere ela terminar"
            + (" e acompanhe no painel." if quem == "painel" else "."))


class Trava:
    """`adquirir()` e `liberar()` em threads diferentes é permitido: o painel adquire no pedido e a busca, em segundo
    plano, libera no fim."""

    def __init__(self, pasta: Path) -> None:
        self.caminho = Path(pasta) / ARQUIVO
        self._f: IO[bytes] | None = None
        self._mutex = threading.Lock()

    def adquirir(self, origem: str) -> None:
        with self._mutex:
            if self._f is not None:
                raise BuscaEmAndamento(_mensagem(self.info()))
            self.caminho.parent.mkdir(parents=True, exist_ok=True)
            f = self.caminho.open("a+b")  # não trunca: quem tem a trava continua com o texto dele
            try:
                _travar(f)
            except OSError:
                f.close()
                raise BuscaEmAndamento(_mensagem(self.info())) from None
            f.seek(0)
            f.truncate()
            f.write(json.dumps({"origem": origem, "pid": os.getpid(),
                                "inicio": datetime.now().isoformat(timespec="seconds")}).encode("utf-8"))
            f.flush()
            self._f = f

    def liberar(self) -> None:
        with self._mutex:
            f, self._f = self._f, None
        if f is None:
            return
        try:
            f.seek(0)
            f.truncate()
            f.flush()
            _soltar(f)
        finally:
            f.close()
        with suppress(OSError):  # outro processo pode estar abrindo o arquivo agora; vazio, ele não trava nada
            self.caminho.unlink()

    def ocupante(self) -> dict[str, Any] | None:
        """Quem está com a trava agora ({} se não der para ler) ou None se ela está livre. Só sonda: trava e solta na
        hora, sem mexer no texto do arquivo."""
        with self._mutex:
            if self._f is not None:
                return self.info()
        if not self.caminho.exists():
            return None
        try:
            f = self.caminho.open("a+b")
        except OSError:
            return None
        try:
            try:
                _travar(f)
            except OSError:
                return self.info()
            _soltar(f)
            return None
        finally:
            f.close()

    def info(self) -> dict[str, Any]:
        """Quem está com a trava, pelo texto do arquivo ({} se não der para ler)."""
        try:
            return dict(json.loads(self.caminho.read_bytes()[:_POSICAO].decode("utf-8") or "{}"))
        except (OSError, ValueError):
            return {}


@contextmanager
def trava_de_busca(pasta: Path, origem: str) -> Iterator[Trava]:
    """Segura a trava durante o bloco; levanta `BuscaEmAndamento` se outra busca estiver rodando."""
    t = Trava(pasta)
    t.adquirir(origem)
    try:
        yield t
    finally:
        t.liberar()
