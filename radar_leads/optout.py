"""Opt-out (descadastro): quem pediu para sair (SAIR, STOP ou o que disser, em qualquer idioma) nunca mais aparece em
relatório, painel ou export de contato, em nenhum país (D-048).

Uma só lógica para o comando `radar optout` e para o botão SAIR do painel (D-051): o contato entra na tabela
`suppression` e todo lead com esse contato vira "descartado". Nada aqui envia mensagem nem sai do computador.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from radar_leads.db.connection import transaction
from radar_leads.db.repo import Repo
from radar_leads.normalize.address import host, normalizar_email
from radar_leads.normalize.phone import normalizar_telefone

MOTIVO_PADRAO = "pedido do contato"


@dataclass(frozen=True)
class Registro:
    tipo: str  # telefone | email | cnpj | dominio
    valor: str  # normalizado
    novo: bool  # False: já estava na lista
    leads: tuple[int, ...]  # leads marcados como descartado


def detectar_tipo(valor: str, regiao: str = "BR") -> tuple[str, str]:
    """('telefone', '+55...'), ('email', ...), ('cnpj', 14 dígitos) ou ('dominio', host). `regiao`: país de um
    telefone sem DDI; com '+' não precisa."""
    v = valor.strip()
    if "@" in v:
        e = normalizar_email(v)
        if not e:
            raise ValueError(f"e-mail inválido: {valor}")
        return "email", e
    digitos = re.sub(r"\D", "", v)
    if len(digitos) == 14 and not v.startswith("+") and regiao == "BR":  # CNPJ só existe no Brasil (D-048)
        return "cnpj", digitos
    p = normalizar_telefone(v, regiao)
    if p:
        return "telefone", p.e164
    h = host(v)
    if h and "." in h:
        return "dominio", h
    raise ValueError(f"não reconheci '{valor}' como telefone, e-mail, CNPJ ou domínio")


def _leads_com(con: sqlite3.Connection, tipo: str, valor: str) -> list[int]:
    if tipo == "cnpj":
        return [r[0] for r in con.execute("SELECT id FROM businesses WHERE cnpj = ?", (valor,))]
    if tipo in ("telefone", "email"):
        tipos = ("telefone", "whatsapp") if tipo == "telefone" else ("email",)
        marcadores = ",".join("?" * len(tipos))
        sql = f"SELECT DISTINCT business_id FROM business_contacts WHERE valor = ? AND tipo IN ({marcadores})"
        return [r[0] for r in con.execute(sql, (valor, *tipos))]
    return []  # domínio: o relatório já filtra pelo site e pelo e-mail


def _registrar(repo: Repo, tipo: str, valor: str, motivo: str) -> Registro:
    novo = repo.add_suppression(tipo, valor, motivo)
    ids = _leads_com(repo.con, tipo, valor)
    for bid in ids:
        repo.set_status(bid, "descartado", f"opt-out ({tipo})")
    return Registro(tipo, valor, novo, tuple(ids))


def registrar(con: sqlite3.Connection, tipo: str, valor: str, motivo: str = MOTIVO_PADRAO) -> Registro:
    """Um contato já normalizado (use `detectar_tipo`). Tudo numa transação."""
    with transaction(con):
        return _registrar(Repo(con), tipo, valor, motivo)


@dataclass(frozen=True)
class Saida:
    registros: tuple[Registro, ...]
    lead: int

    @property
    def tipos(self) -> list[str]:
        return sorted({r.tipo for r in self.registros})


def sair_do_lead(con: sqlite3.Connection, bid: int, canais: Iterable[tuple[str, str | None]],
                 motivo: str = MOTIVO_PADRAO) -> Saida:
    """Botão SAIR do painel: os canais mostrados do lead (telefone, WhatsApp, e-mail, já normalizados) e o CNPJ do
    cadastro, se houver, entram na lista; o lead e quem mais tiver esses contatos viram "descartado".

    O CNPJ é lido aqui e não volta para a tela: num MEI/EI ele é dado da pessoa (D-044). Ele entra para o negócio
    não reaparecer se outra fonte trouxer um telefone novo."""
    repo = Repo(con)
    if repo.get_business(bid) is None:
        raise KeyError(f"lead {bid} não existe")
    itens = [(t, v) for t, v in canais if v]
    cnpj = con.execute("SELECT cnpj FROM businesses WHERE id = ?", (bid,)).fetchone()[0]
    if cnpj:
        itens.append(("cnpj", cnpj))
    with transaction(con):
        registros = tuple(_registrar(repo, t, v, motivo) for t, v in dict.fromkeys(itens))
        repo.set_status(bid, "descartado", "opt-out (SAIR pelo painel)")
    return Saida(registros, bid)
