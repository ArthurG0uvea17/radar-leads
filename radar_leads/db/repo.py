"""Acesso ao SQLite (todas as queries ficam aqui)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from radar_leads.db.connection import utcnow
from radar_leads.models import PESSOA_FISICA, InspectionResult, ScoreResult
from radar_leads.normalize.address import email_de_contador, normalizar_endereco
from radar_leads.normalize.dedupe import Candidato
from radar_leads.normalize.names import normalizar_nome

STATUS_VALIDOS = ("novo", "revisado", "contatado", "respondeu", "sem_interesse", "ignorado", "descartado", "cliente")
_JSON_COLS = {"redes", "origem_campos"}


def _row(r: sqlite3.Row | None) -> dict[str, Any] | None:
    if r is None:
        return None
    d = dict(r)
    for k in _JSON_COLS | {"analytics", "emails", "telefones", "breakdown", "dados"}:
        if k in d and isinstance(d[k], str):
            d[k] = json.loads(d[k])
    return d


class Repo:
    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con

    # ---- runs -------------------------------------------------------------
    def start_run(self, parametros: dict[str, Any]) -> int:
        cur = self.con.execute(
            "INSERT INTO runs (inicio, parametros) VALUES (?, ?)",
            (utcnow(), json.dumps(parametros, ensure_ascii=False)),
        )
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, resultado: dict[str, Any], erros: list[dict[str, Any]]) -> None:
        self.con.execute(
            "UPDATE runs SET fim = ?, resultado = ?, erros = ? WHERE id = ?",
            (utcnow(), json.dumps(resultado, ensure_ascii=False), json.dumps(erros, ensure_ascii=False), run_id),
        )

    # ---- businesses -------------------------------------------------------
    def get_business(self, bid: int) -> dict[str, Any] | None:
        return _row(self.con.execute("SELECT * FROM businesses WHERE id = ?", (bid,)).fetchone())

    def _candidato(self, r: sqlite3.Row) -> Candidato:
        colunas = r.keys()  # em sqlite3.Row, "in" procura nos valores, não nas colunas
        extra = {k: r[k] for k in ("categoria", "cnae", "tipo_pessoa") if k in colunas}
        return Candidato(
            id=r["id"], cnpj=r["cnpj"], nome_normalizado=r["nome_normalizado"],
            endereco_normalizado=normalizar_endereco(r["endereco"]), endereco=r["endereco"], **extra,
        )

    def find_by_cnpj(self, cnpj: str) -> Candidato | None:
        r = self.con.execute(
            "SELECT id, cnpj, nome_normalizado, endereco FROM businesses WHERE cnpj = ?", (cnpj,)
        ).fetchone()
        return self._candidato(r) if r else None

    def find_by_phone(self, e164: str) -> list[Candidato]:
        rows = self.con.execute(
            "SELECT DISTINCT b.id, b.cnpj, b.nome_normalizado, b.endereco FROM business_contacts c"
            " JOIN businesses b ON b.id = c.business_id WHERE c.tipo = 'telefone' AND c.valor = ?",
            (e164,),
        ).fetchall()
        return [self._candidato(r) for r in rows]

    def find_by_city(self, cidade_normalizada: str | None) -> list[Candidato]:
        if not cidade_normalizada:
            return []
        # categoria, CNAE e tipo: para a regra de endereço + categoria do Maps (D-043)
        rows = self.con.execute(
            "SELECT b.id, b.cnpj, b.nome_normalizado, b.endereco, b.categoria, b.tipo_pessoa,"
            " (SELECT json_extract(sr.payload_resumido, '$.cnae_principal') FROM source_records sr"
            "  WHERE sr.business_id = b.id AND sr.fonte = 'cnpj_receita' LIMIT 1) AS cnae"
            " FROM businesses b WHERE b.cidade_normalizada = ?",
            (cidade_normalizada,),
        ).fetchall()
        return [self._candidato(r) for r in rows]

    def renormalizar_nomes(self, cidade_normalizada: str | None = None) -> int:
        """Recalcula `nome_normalizado` com a regra atual de `normalizar_nome` (D-043), para casar e agrupar os
        nomes já gravados do mesmo jeito que os novos. Só os da cidade, se informada. Devolve quantos mudaram."""
        sql = "SELECT id, nome, nome_normalizado FROM businesses"
        args: tuple[Any, ...] = ()
        if cidade_normalizada:
            sql, args = sql + " WHERE cidade_normalizada = ?", (cidade_normalizada,)
        mudou = [(nn, r["id"]) for r in self.con.execute(sql, args).fetchall()
                 if (nn := normalizar_nome(r["nome"])) != r["nome_normalizado"]]
        self.con.executemany("UPDATE businesses SET nome_normalizado = ? WHERE id = ?", mudou)
        return len(mudou)

    def insert_business(self, campos: dict[str, Any], origem_campos: dict[str, str]) -> int:
        now = utcnow()
        dados = {**campos}
        dados["redes"] = json.dumps(dados.get("redes") or {}, ensure_ascii=False)
        dados["origem_campos"] = json.dumps(origem_campos, ensure_ascii=False)
        dados["criado_em"] = now
        dados["atualizado_em"] = now
        cols = ", ".join(dados)
        ph = ", ".join("?" for _ in dados)
        cur = self.con.execute(f"INSERT INTO businesses ({cols}) VALUES ({ph})", tuple(dados.values()))
        bid = int(cur.lastrowid)
        self.ensure_status(bid)
        return bid

    def update_business(self, bid: int, campos: dict[str, Any], origem_campos: dict[str, str] | None = None) -> None:
        if not campos and origem_campos is None:
            return
        dados = dict(campos)
        if "redes" in dados:
            dados["redes"] = json.dumps(dados["redes"], ensure_ascii=False)
        if origem_campos is not None:
            dados["origem_campos"] = json.dumps(origem_campos, ensure_ascii=False)
        dados["atualizado_em"] = utcnow()
        sets = ", ".join(f"{k} = ?" for k in dados)
        self.con.execute(f"UPDATE businesses SET {sets} WHERE id = ?", (*dados.values(), bid))

    # ---- contatos ---------------------------------------------------------
    def add_contact(self, bid: int, tipo: str, valor: str, fonte: str, movel: bool | None = None) -> None:
        """`fonte` fica com a primeira que trouxe o contato; `fontes` junta todas (D-044): o telefone do Maps igual
        ao do cadastro do CNPJ é público."""
        self.con.execute(
            "INSERT INTO business_contacts (business_id, tipo, valor, fonte, fontes, movel, criado_em)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (business_id, tipo, valor) DO UPDATE SET fontes = CASE"
            "   WHEN instr(',' || coalesce(fontes, fonte) || ',', ',' || excluded.fonte || ',') > 0"
            "   THEN coalesce(fontes, fonte) ELSE coalesce(fontes, fonte) || ',' || excluded.fonte END",
            (bid, tipo, valor, fonte, fonte, None if movel is None else int(movel), utcnow()),
        )

    def contact_usage(self, tipo: str, valor: str) -> int:
        return int(self.con.execute(
            "SELECT COUNT(DISTINCT business_id) FROM business_contacts WHERE tipo = ? AND valor = ?",
            (tipo, valor),
        ).fetchone()[0])

    def de_pessoa_fisica(self, tipo: str, valor: str, exceto: int) -> bool:
        """O e-mail ou telefone também é contato de um MEI/EI que não é `exceto` (D-044)."""
        tipos = ("email",) if tipo == "email" else ("telefone", "whatsapp")
        pf = sorted(PESSOA_FISICA)
        return self.con.execute(
            "SELECT 1 FROM business_contacts c JOIN businesses b ON b.id = c.business_id"
            f" WHERE c.tipo IN ({','.join('?' * len(tipos))}) AND c.valor = ? AND c.business_id != ?"
            f" AND b.tipo_pessoa IN ({','.join('?' * len(pf))}) LIMIT 1",
            (*tipos, valor, exceto, *pf),
        ).fetchone() is not None

    def contato_compartilhado(self, tipo: str, valor: str, bid: int, min_compartilhado: int) -> bool:
        """Contato que não é só do negócio: não conta como contato dele, não vira principal e não soma pontos.
        - usado por `min_compartilhado` negócios ou mais (provável contador, D-010);
        - em negócio com CNPJ que não é MEI/EI, também contato de um MEI/EI (D-044): pode ser o contato pessoal do
          dono, e o cadastro de MEI/EI nunca sai do sistema."""
        if self.contact_usage(tipo, valor) >= min_compartilhado:
            return True
        b = self.con.execute("SELECT cnpj, tipo_pessoa FROM businesses WHERE id = ?", (bid,)).fetchone()
        return bool(b and b[0] and b[1] not in PESSOA_FISICA and self.de_pessoa_fisica(tipo, valor, bid))

    def contacts(self, bid: int) -> list[dict[str, Any]]:
        return [dict(r) for r in self.con.execute(
            "SELECT * FROM business_contacts WHERE business_id = ? ORDER BY id", (bid,)
        )]

    def recompute_primary_contacts(self, min_compartilhado: int, ids: Iterable[int] | None = None) -> int:
        """Define telefone/e-mail principal ignorando contatos compartilhados (provável contador, ou de um MEI/EI
        quando o negócio não é, D-044) e e-mails de contador pelo nome (D-028).

        Prioridade de telefone: WhatsApp confirmado no site > celular > fixo; site > osm > demais fontes.
        """
        prio_fonte = {"site_inspector": 0, "osm_overpass": 1}
        alvo = list(ids) if ids is not None else [r[0] for r in self.con.execute("SELECT id FROM businesses")]
        alterados = 0
        for bid in alvo:
            cs = self.contacts(bid)
            whats = {c["valor"] for c in cs if c["tipo"] == "whatsapp"}
            tels = [c for c in cs if c["tipo"] == "telefone"
                    and not self.contato_compartilhado("telefone", c["valor"], bid, min_compartilhado)]
            tels.sort(key=lambda c: (c["valor"] not in whats, not c["movel"], prio_fonte.get(c["fonte"], 9), c["id"]))
            emails = [c for c in cs if c["tipo"] == "email" and not email_de_contador(c["valor"])
                      and not self.contato_compartilhado("email", c["valor"], bid, min_compartilhado)]
            emails.sort(key=lambda c: (prio_fonte.get(c["fonte"], 9), c["id"]))
            tel = tels[0]["valor"] if tels else None
            email = emails[0]["valor"] if emails else None
            atual = self.con.execute("SELECT telefone_e164, email FROM businesses WHERE id = ?", (bid,)).fetchone()
            if atual and (atual[0], atual[1]) != (tel, email):
                self.con.execute(
                    "UPDATE businesses SET telefone_e164 = ?, email = ?, atualizado_em = ? WHERE id = ?",
                    (tel, email, utcnow(), bid),
                )
                alterados += 1
        return alterados

    # ---- source records ---------------------------------------------------
    def business_by_source(self, fonte: str, id_externo: str) -> int | None:
        r = self.con.execute(
            "SELECT business_id FROM source_records WHERE fonte = ? AND id_externo = ?", (fonte, id_externo)
        ).fetchone()
        return int(r[0]) if r else None

    def upsert_source_record(self, bid: int, fonte: str, id_externo: str, payload: dict[str, Any]) -> None:
        self.con.execute(
            "INSERT INTO source_records (business_id, fonte, id_externo, payload_resumido, coletado_em)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT (fonte, id_externo) DO UPDATE SET"
            "   payload_resumido = excluded.payload_resumido, coletado_em = excluded.coletado_em",
            (bid, fonte, id_externo, json.dumps(payload, ensure_ascii=False, default=str), utcnow()),
        )

    def upsert_candidato(self, bid: int, fonte: str, id_externo: str, nome_fonte: str, similaridade: float | None,
                         dados: dict[str, Any]) -> None:
        """Par (registro da fonte x negócio) que pareceu o mesmo, mas não foi aplicado (D-035, D-037). Re-leitura
        atualiza os dados e mantém o status do par (D-041)."""
        agora = utcnow()
        self.con.execute(
            "INSERT INTO candidatos_casamento (business_id, fonte, id_externo, nome_fonte, similaridade, dados,"
            " criado_em, atualizado_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (fonte, id_externo, business_id) DO UPDATE SET"
            "   nome_fonte = excluded.nome_fonte, similaridade = excluded.similaridade, dados = excluded.dados,"
            "   atualizado_em = excluded.atualizado_em",
            (bid, fonte, id_externo, nome_fonte, similaridade, json.dumps(dados, ensure_ascii=False, default=str),
             agora, agora),
        )

    def candidatos(self, status: str | None = "pendente") -> list[dict[str, Any]]:
        """Pares candidatos com o nome e o endereço do negócio do banco. status=None: todos."""
        sql = ("SELECT c.*, b.nome AS nome_banco, b.endereco AS endereco_banco, b.tipo_pessoa AS tipo_banco"
               " FROM candidatos_casamento c JOIN businesses b ON b.id = c.business_id")
        args: tuple[Any, ...] = ()
        if status:
            sql += " WHERE c.status = ?"
            args = (status,)
        return [_row(r) for r in self.con.execute(sql + " ORDER BY c.similaridade, c.id", args)]  # type: ignore[misc]

    def candidato(self, cid: int) -> dict[str, Any] | None:
        return _row(self.con.execute(
            "SELECT c.*, b.nome AS nome_banco, b.endereco AS endereco_banco, b.cidade AS cidade_banco,"
            " b.regiao AS regiao_banco FROM candidatos_casamento c JOIN businesses b ON b.id = c.business_id"
            " WHERE c.id = ?", (cid,)).fetchone())

    def set_status_candidato(self, cid: int, status: str) -> None:
        self.con.execute("UPDATE candidatos_casamento SET status = ?, atualizado_em = ? WHERE id = ?",
                         (status, utcnow(), cid))

    def par_recusado(self, fonte: str, id_externo: str, bid: int) -> bool:
        """O usuário já disse que este registro da fonte não é este negócio (D-041)."""
        return self.con.execute(
            "SELECT 1 FROM candidatos_casamento WHERE fonte = ? AND id_externo = ? AND business_id = ?"
            " AND status = 'recusado'", (fonte, id_externo, bid)).fetchone() is not None

    def negocios_so_da_fonte(self, fonte: str, cidade_normalizada: str | None = None) -> list[dict[str, Any]]:
        """Negócios que só esta fonte trouxe (nenhuma outra fonte ligada), com o registro dela."""
        sql = ("SELECT b.*, sr.id_externo AS sr_id_externo, sr.payload_resumido AS sr_payload FROM businesses b"
               " JOIN source_records sr ON sr.business_id = b.id AND sr.fonte = ?"
               " WHERE NOT EXISTS (SELECT 1 FROM source_records o WHERE o.business_id = b.id AND o.fonte <> ?)")
        args: list[Any] = [fonte, fonte]
        if cidade_normalizada:
            sql += " AND b.cidade_normalizada = ?"
            args.append(cidade_normalizada)
        out = []
        for r in self.con.execute(sql + " ORDER BY b.id", args):
            d = _row(r) or {}
            d["sr_payload"] = json.loads(d.get("sr_payload") or "{}")
            out.append(d)
        return out

    def remover_business(self, bid: int) -> None:
        """Apaga o negócio e, em cascata, contatos, registros de fonte, inspeções, scores e status."""
        self.con.execute("DELETE FROM businesses WHERE id = ?", (bid,))

    def sources_of(self, bid: int) -> list[str]:
        return [r[0] for r in self.con.execute(
            "SELECT DISTINCT fonte FROM source_records WHERE business_id = ?", (bid,)
        )]

    def source_payloads(self, bid: int) -> dict[str, dict[str, Any]]:
        return {r[0]: json.loads(r[1]) for r in self.con.execute(
            "SELECT fonte, payload_resumido FROM source_records WHERE business_id = ? ORDER BY id", (bid,)
        )}

    # ---- PageSpeed (D-046) ---------------------------------------------------
    def add_pagespeed(self, bid: int, url: str, medicao: dict[str, Any] | None, *, erro: str | None = None,
                      estrategia: str = "mobile") -> None:
        m = medicao or {}
        self.con.execute(
            "INSERT INTO pagespeed (business_id, url, estrategia, nota_desempenho, lcp_ms, cls, tbt_ms, resumo, erro,"
            " medido_em) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (bid, url, estrategia, m.get("nota_desempenho"), m.get("lcp_ms"), m.get("cls"), m.get("tbt_ms"),
             json.dumps(m.get("resumo"), ensure_ascii=False) if m.get("resumo") is not None else None, erro,
             utcnow()),
        )

    def latest_pagespeed(self, bid: int) -> dict[str, Any] | None:
        r = self.con.execute(
            "SELECT * FROM pagespeed WHERE business_id = ? ORDER BY medido_em DESC, id DESC LIMIT 1", (bid,)
        ).fetchone()
        return dict(r) if r else None

    def pagespeed_recente(self, bid: int, url: str, dias: int) -> bool:
        """Já houve medição (com resultado ou erro) desta URL nos últimos `dias`."""
        desde = (datetime.now(UTC) - timedelta(days=dias)).isoformat(timespec="seconds")
        return self.con.execute(
            "SELECT 1 FROM pagespeed WHERE business_id = ? AND url = ? AND medido_em >= ? LIMIT 1", (bid, url, desde)
        ).fetchone() is not None

    # ---- inspeções --------------------------------------------------------
    def add_inspection(self, bid: int, r: InspectionResult) -> None:
        self.con.execute(
            "INSERT INTO inspections (business_id, classe_site, confianca, url_testada, url_final, http_status,"
            " tecnologia, ssl, mobile, tempo_ms, form_contato, analytics, whatsapp, whatsapp_origem, emails,"
            " telefones, redes, paginas, erro, inspecionado_em)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                bid, r.classe_site, r.confianca, r.url_testada, r.url_final, r.http_status, r.tecnologia,
                _b(r.ssl), _b(r.mobile), r.tempo_ms, _b(r.form_contato), json.dumps(r.analytics),
                r.whatsapp, r.whatsapp_origem, json.dumps(r.emails), json.dumps(r.telefones),
                json.dumps(r.redes, ensure_ascii=False), r.paginas, r.erro, utcnow(),
            ),
        )

    def latest_inspection(self, bid: int) -> dict[str, Any] | None:
        return _row(self.con.execute(
            "SELECT * FROM inspections WHERE business_id = ? ORDER BY inspecionado_em DESC, id DESC LIMIT 1",
            (bid,),
        ).fetchone())

    def businesses_to_inspect(self, limite: int, reinspecionar_apos_dias: int,
                              cidade_normalizada: str | None = None) -> list[dict[str, Any]]:
        corte = (datetime.now(UTC) - timedelta(days=reinspecionar_apos_dias)).isoformat(timespec="seconds")
        sql = (
            "SELECT b.* FROM businesses b"
            " LEFT JOIN (SELECT business_id, MAX(inspecionado_em) AS ult FROM inspections GROUP BY business_id) i"
            "   ON i.business_id = b.id"
            " WHERE (i.ult IS NULL OR i.ult < ?)"
        )
        params: list[Any] = [corte]
        if cidade_normalizada:
            sql += " AND b.cidade_normalizada = ?"
            params.append(cidade_normalizada)
        sql += " ORDER BY (i.ult IS NOT NULL), b.criado_em DESC, b.id DESC LIMIT ?"
        params.append(limite)
        return [_row(r) for r in self.con.execute(sql, params)]  # type: ignore[misc]

    def businesses_com_site_adivinhado(self, cidade_normalizada: str | None = None) -> list[dict[str, Any]]:
        """Negócios sem site na fonte cuja última inspeção testou uma URL (palpite pelo domínio do e-mail)."""
        sql = (
            "SELECT b.*, i.url_testada AS url_adivinhada FROM businesses b"
            " JOIN inspections i ON i.id = (SELECT id FROM inspections WHERE business_id = b.id"
            "                               ORDER BY inspecionado_em DESC, id DESC LIMIT 1)"
            " WHERE b.site_url IS NULL AND i.url_testada IS NOT NULL"
        )
        params: list[Any] = []
        if cidade_normalizada:
            sql += " AND b.cidade_normalizada = ?"
            params.append(cidade_normalizada)
        return [_row(r) for r in self.con.execute(sql + " ORDER BY b.id", params)]  # type: ignore[misc]

    def businesses_com_site_inspecionado(self, cidade_normalizada: str | None = None) -> list[dict[str, Any]]:
        """Negócios cuja última inspeção classificou uma URL como site (real, construtor ou quebrado)."""
        sql = (
            "SELECT b.*, COALESCE(i.url_final, i.url_testada) AS url_inspecionada FROM businesses b"
            " JOIN inspections i ON i.id = (SELECT id FROM inspections WHERE business_id = b.id"
            "                               ORDER BY inspecionado_em DESC, id DESC LIMIT 1)"
            " WHERE i.classe_site IN ('site_real', 'construtor_gratuito', 'site_quebrado')"
        )
        params: list[Any] = []
        if cidade_normalizada:
            sql += " AND b.cidade_normalizada = ?"
            params.append(cidade_normalizada)
        return [_row(r) for r in self.con.execute(sql + " ORDER BY b.id", params)]  # type: ignore[misc]

    # ---- scores -----------------------------------------------------------
    def add_score(self, bid: int, s: ScoreResult, run_id: int | None) -> None:
        self.con.execute(
            "INSERT INTO scores (business_id, score, breakdown, versao_config, run_id, calculado_em)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (bid, s.score, json.dumps(s.breakdown, ensure_ascii=False), s.versao, run_id, utcnow()),
        )

    def latest_score(self, bid: int) -> dict[str, Any] | None:
        return _row(self.con.execute(
            "SELECT * FROM scores WHERE business_id = ? ORDER BY calculado_em DESC, id DESC LIMIT 1", (bid,)
        ).fetchone())

    def all_business_ids(self, cidade_normalizada: str | None = None) -> list[int]:
        if cidade_normalizada:
            q = self.con.execute("SELECT id FROM businesses WHERE cidade_normalizada = ?", (cidade_normalizada,))
        else:
            q = self.con.execute("SELECT id FROM businesses")
        return [r[0] for r in q]

    # ---- funil ------------------------------------------------------------
    def ensure_status(self, bid: int) -> None:
        self.con.execute(
            "INSERT OR IGNORE INTO leads_status (business_id, status, atualizado_em) VALUES (?, 'novo', ?)",
            (bid, utcnow()),
        )

    def set_status(self, bid: int, status: str, nota: str | None = None) -> None:
        if status not in STATUS_VALIDOS:
            raise ValueError(f"status inválido: {status} (use {', '.join(STATUS_VALIDOS)})")
        if self.get_business(bid) is None:
            raise KeyError(f"lead {bid} não existe")
        self.ensure_status(bid)
        if nota:
            self.con.execute(
                "UPDATE leads_status SET status = ?, notas = COALESCE(notas || char(10), '') || ?,"
                " atualizado_em = ? WHERE business_id = ?",
                (status, nota, utcnow(), bid),
            )
        else:
            self.con.execute(
                "UPDATE leads_status SET status = ?, atualizado_em = ? WHERE business_id = ?",
                (status, utcnow(), bid),
            )

    def get_status(self, bid: int) -> dict[str, Any] | None:
        return _row(self.con.execute("SELECT * FROM leads_status WHERE business_id = ?", (bid,)).fetchone())

    def mark_reported(self, ids: Iterable[int]) -> None:
        now = utcnow()
        self.con.executemany(
            "UPDATE leads_status SET reportado_em = ? WHERE business_id = ? AND reportado_em IS NULL",
            [(now, i) for i in ids],
        )

    # ---- supressão (opt-out) ---------------------------------------------
    def add_suppression(self, tipo: str, valor: str, motivo: str | None = None) -> bool:
        cur = self.con.execute(
            "INSERT OR IGNORE INTO suppression (tipo, valor, motivo, criado_em) VALUES (?, ?, ?, ?)",
            (tipo, valor, motivo, utcnow()),
        )
        return cur.rowcount > 0

    def suppression_sets(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {"telefone": set(), "email": set(), "cnpj": set(), "dominio": set()}
        for tipo, valor in self.con.execute("SELECT tipo, valor FROM suppression"):
            out[tipo].add(valor)
        return out


def _b(v: bool | None) -> int | None:
    return None if v is None else int(v)
