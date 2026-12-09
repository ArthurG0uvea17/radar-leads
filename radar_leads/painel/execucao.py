"""Nova busca pelo painel (D-051, etapa C): plano (o dry-run do pipeline), execução em segundo plano e progresso.

Sem regra nova: o plano é `pipeline.plano` e a busca é `pipeline.executar`, com as mesmas fontes, cotas e ledger do
comando `radar run`. O que o painel acrescenta:
- fontes da tela: cnpj_receita (só no Brasil), osm_overpass e apify. O Apify começa desmarcado;
- teto do Apify: US$ 0,50 por busca e US$ 3,60 no mês (pelo ledger), mesmo que o config permita mais. O que sobra
  desse teto vira o `maxTotalChargeUsd` da execução, cobrado como limite pelo próprio Apify;
- executar exige o plano feito antes (token de uso único, válido por 15 minutos) e, com Apify, a confirmação
  explícita do custo. Na hora de executar o saldo do mês é conferido de novo;
- uma busca por vez (`trava.py`): também contra o `diario` e os comandos que gravam um run;
- PageSpeed só se marcado (começa desmarcado). O relatório não é gerado: a revisão é no painel.
Nada é enviado a ninguém.
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from radar_leads.config import Config, secrets_presence
from radar_leads.db import connect
from radar_leads.normalize.names import remover_acentos
from radar_leads.paises import FONTES_SO_NO_BRASIL, normalizar_pais
from radar_leads.pipeline import RunOptions, RunResult, executar, plano
from radar_leads.quota import QuotaLedger
from radar_leads.trava import BuscaEmAndamento, Trava

log = logging.getLogger(__name__)

FONTES_DA_BUSCA = {
    "cnpj_receita": "CNPJ (Receita Federal, só Brasil)",
    "osm_overpass": "OpenStreetMap",
    "apify": "Google Maps pelo Apify (pago)",
}
CHAVES = {"apify": "APIFY_TOKEN"}
TETO_APIFY_BUSCA_USD = 0.50
TETO_APIFY_MES_USD = 3.60
VALIDADE_DO_PLANO_S = 15 * 60
MAX_PLANOS = 20
MAX_LINHAS = 3000
MAX_CIDADE = 80
MAX_REGIAO = 40


class BuscaInvalida(ValueError):
    """Pedido com campo inválido; a mensagem vai para a tela."""


class BuscaRecusada(RuntimeError):
    """O plano não permite executar (expirou, teto do Apify, falta a confirmação)."""


@dataclass(frozen=True)
class Pedido:
    pais: str
    cidade: str
    regiao: str
    categorias: tuple[str, ...]
    fontes: tuple[str, ...]
    pagespeed: bool = False

    @property
    def com_apify(self) -> bool:
        return "apify" in self.fontes

    def opcoes(self, *, dry_run: bool) -> RunOptions:
        return RunOptions(cidade=self.cidade, uf=self.regiao or None, pais=self.pais, categorias=list(self.categorias),
                          fonte=",".join(self.fontes), dry_run=dry_run, gerar_relatorio=False, origem="painel")


def fontes_para_tela(cfg: Config) -> list[dict[str, Any]]:
    """As fontes da Nova busca, com o motivo quando não dá para usar (desligada no config, sem chave no .env)."""
    presenca = secrets_presence(tuple(CHAVES.values()))
    saida = []
    for nome, rotulo in FONTES_DA_BUSCA.items():
        motivo = None
        if not cfg.fonte_ligada(nome):
            motivo = "desligada no config"
        elif nome in CHAVES and not presenca.get(CHAVES[nome]):
            motivo = f"sem {CHAVES[nome]} no .env"
        saida.append({"nome": nome, "rotulo": rotulo, "disponivel": motivo is None, "motivo": motivo,
                      "padrao": motivo is None and nome != "apify", "so_brasil": nome in FONTES_SO_NO_BRASIL})
    return saida


def nome_do_pais(cfg: Config, codigo: str) -> str:
    """Nome em português para a tela (`paises.*.rotulo`); sem ele, o `nome` do config ou o código."""
    p = cfg.paises.get(codigo)
    return (p.rotulo or p.nome if p else None) or codigo


def paises_para_tela(cfg: Config) -> list[tuple[str, str]]:
    """(código, "Nome em português (XX)") dos países com configuração própria: o país da busca padrão primeiro, os
    outros em ordem alfabética."""
    codigos = [c for c in cfg.paises if c != "padrao"]
    padrao = normalizar_pais(cfg.busca.pais)
    if padrao not in codigos:
        codigos.append(padrao)
    codigos.sort(key=lambda c: (c != padrao, remover_acentos(nome_do_pais(cfg, c)).casefold()))
    return [(c, f"{nome_do_pais(cfg, c)} ({c})") for c in codigos]


def sugestoes_de_cidade(con: sqlite3.Connection, cfg: Config, limite: int = 200) -> list[dict[str, str]]:
    """Cidades já usadas (as do banco, mais leads primeiro) e as do config, sem repetir."""
    vistas: dict[tuple[str, str, str], dict[str, str]] = {}

    def juntar(cidade: str | None, regiao: str | None, pais: str | None) -> None:
        cidade = (cidade or "").strip()
        if not cidade:
            return
        pais = (pais or "BR").upper()
        chave = (cidade.casefold(), (regiao or "").casefold(), pais)
        if chave not in vistas and len(vistas) < limite:
            rotulo = ", ".join(p for p in (cidade, regiao) if p) + f" ({pais})"
            vistas[chave] = {"cidade": cidade, "regiao": regiao or "", "pais": pais, "rotulo": rotulo}

    for c in cfg.cidades_conhecidas:
        juntar(c.nome, c.uf, c.pais)
    sql = ("SELECT cidade, regiao, pais, COUNT(*) AS n FROM businesses WHERE TRIM(COALESCE(cidade, '')) <> ''"
           " GROUP BY cidade, regiao, pais ORDER BY n DESC, cidade LIMIT ?")
    for r in con.execute(sql, (limite,)):
        juntar(r["cidade"], r["regiao"], r["pais"])
    return list(vistas.values())


def _texto(v: str | None, maximo: int) -> str:
    t = " ".join((v or "").split())
    return "" if any(ord(c) < 32 for c in t) else t[:maximo]


def ler_pedido(campos: Mapping[str, Sequence[str]], cfg: Config) -> Pedido:
    """Valida o formulário. `campos`: nome -> lista de valores (checkbox repetido vira lista)."""
    def um(nome: str) -> str:
        return (list(campos.get(nome) or [""]) or [""])[0]

    try:
        pais = normalizar_pais(um("pais") or cfg.busca.pais)
    except ValueError as e:
        raise BuscaInvalida(str(e)) from e
    cidade = _texto(um("cidade"), MAX_CIDADE)
    if not cidade:
        raise BuscaInvalida("informe a cidade")
    regiao = _texto(um("regiao"), MAX_REGIAO)
    pedidas = set(campos.get("categorias") or [])
    desconhecidas = pedidas - set(cfg.categorias)
    if desconhecidas:
        raise BuscaInvalida(f"categoria desconhecida: {', '.join(sorted(desconhecidas))}")
    categorias = tuple(c for c in cfg.categorias if c in pedidas)
    if not categorias:
        raise BuscaInvalida("escolha ao menos uma categoria")
    fontes_pedidas = set(campos.get("fontes") or [])
    fora = fontes_pedidas - set(FONTES_DA_BUSCA)
    if fora:
        raise BuscaInvalida(f"fonte que o painel não usa: {', '.join(sorted(fora))}")
    tela = {f["nome"]: f for f in fontes_para_tela(cfg)}
    for nome in sorted(fontes_pedidas):
        if not tela[nome]["disponivel"]:
            raise BuscaInvalida(f"{tela[nome]['rotulo']}: {tela[nome]['motivo']}")
        if nome in FONTES_SO_NO_BRASIL and pais != "BR":
            raise BuscaInvalida("o CNPJ só existe no Brasil: desmarque essa fonte para buscar em outro país")
    fontes = tuple(f for f in FONTES_DA_BUSCA if f in fontes_pedidas)
    if not fontes:
        raise BuscaInvalida("escolha ao menos uma fonte")
    pagespeed = um("pagespeed") == "sim" and cfg.fonte_ligada("pagespeed")
    return Pedido(pais=pais, cidade=cidade, regiao=regiao, categorias=categorias, fontes=fontes, pagespeed=pagespeed)


def gasto_apify_no_mes(cfg: Config) -> float:
    """US$ do Apify no mês, pelo ledger (só leitura)."""
    if not cfg.db_path.exists():
        return 0.0
    con = connect(cfg.db_path)
    try:
        con.execute("PRAGMA query_only = ON")
        return float(QuotaLedger(con).consumed("apify", "usd", "mes"))
    finally:
        con.close()


def cfg_da_busca(cfg: Config, pedido: Pedido, gasto_mes: float) -> tuple[Config, float]:
    """Cópia do config para a busca: teto do Apify = o menor entre o do config, US$ 0,50 e o que falta para US$ 3,60
    no mês; PageSpeed desligado se não foi marcado. Devolve (config, teto do Apify)."""
    copia = cfg.model_copy(deep=True)
    teto = 0.0
    if pedido.com_apify:
        fonte = copia.fontes.setdefault("apify", {})
        teto = round(max(0.0, min(float(fonte.get("max_usd_por_execucao", TETO_APIFY_BUSCA_USD)),
                                  TETO_APIFY_BUSCA_USD, TETO_APIFY_MES_USD - gasto_mes)), 4)
        fonte["max_usd_por_execucao"] = teto
    if not pedido.pagespeed and "pagespeed" in copia.fontes:
        copia.fontes["pagespeed"] = {**(copia.fontes["pagespeed"] or {}), "enabled": False}
    return copia, teto


@dataclass
class Plano:
    token: str
    pedido: Pedido
    linhas: list[str]
    apify: dict[str, Any] | None  # o plano da fonte para a cidade: estimativa, teto, saldo, conta
    teto_apify: float
    gasto_apify_mes: float
    criado: float  # time.monotonic()
    erro: str | None = None

    @property
    def estimativa_apify(self) -> float | None:
        v = (self.apify or {}).get("estimativa_usd")
        return float(v) if isinstance(v, int | float) else None

    @property
    def bloqueio(self) -> str | None:
        """Por que este plano não pode ser executado (None: pode)."""
        if self.erro:
            return self.erro
        if not self.pedido.com_apify:
            return None
        if self.apify is None:
            return "o Apify ficou fora do plano (desligado, sem chave ou sem cota configurada): desmarque o Apify"
        if self.apify.get("estimativa_erro"):
            return f"sem estimativa de custo do Apify ({self.apify['estimativa_erro']}): desmarque o Apify"
        if self.teto_apify <= 0:
            return (f"o teto do Apify no mês (US$ {TETO_APIFY_MES_USD:.2f}) já foi usado: gasto US$ "
                    f"{self.gasto_apify_mes:.2f}")
        if self.apify.get("precisa_aprovacao"):
            limite = float(self.apify.get("aprovacao_acima_usd") or 0)
            return (f"estimativa do Apify (US$ {self.estimativa_apify or 0:.4f}) acima do limite de aprovação do "
                    f"config (US$ {limite:.2f}): o painel não aprova acima disso")
        est = self.estimativa_apify
        if est is None or est > self.teto_apify:
            return f"estimativa do Apify (US$ {est or 0:.4f}) acima do teto desta busca (US$ {self.teto_apify:.2f})"
        return None

    def valido(self, agora: float | None = None) -> bool:
        return ((agora if agora is not None else time.monotonic()) - self.criado) <= VALIDADE_DO_PLANO_S


def planejar(cfg: Config, pedido: Pedido, plano_fn: Callable[..., dict[str, Any]] = plano) -> Plano:
    """O dry-run da busca, com o config que a execução vai usar (teto do Apify já ajustado)."""
    gasto = gasto_apify_no_mes(cfg)
    cfg_run, teto = cfg_da_busca(cfg, pedido, gasto)
    linhas: list[str] = []
    erro = None
    resumo: dict[str, Any] = {}
    try:
        resumo = plano_fn(cfg_run, pedido.opcoes(dry_run=True), out=linhas.append) or {}
    except ValueError as e:
        erro = str(e)
    except Exception as e:  # plano que quebrou não executa
        log.exception("plano da busca falhou")
        erro = f"o plano falhou: {type(e).__name__}: {str(e)[:200]}"
    apify = None
    if pedido.com_apify:
        apify = next(iter((resumo.get("fontes") or {}).get("apify") or []), None)
    return Plano(token=secrets.token_urlsafe(24), pedido=pedido, linhas=linhas, apify=apify, teto_apify=teto,
                 gasto_apify_mes=gasto, criado=time.monotonic(), erro=erro)


def resumo_do_resultado(res: RunResult) -> dict[str, Any]:
    """Novos, juntados, candidatos e erros do run, para a tela."""
    return {
        "run_id": res.run_id,
        "novos": res.novos,
        "juntados": res.atualizados,
        "candidatos": sum(st.get("candidatos", 0) for st in res.por_fonte.values()),
        "inspecionados": res.inspecionados,
        "notas": res.pontuados,
        "pagespeed": res.pagespeed,
        "por_fonte": {n: {"lidos": st.get("lidos", 0), "novos": st.get("novos", 0),
                          "juntados": st.get("mesclados", 0)} for n, st in res.por_fonte.items()},
        "erros": len(res.erros),
        "erros_lista": [{"etapa": e.get("etapa"), "alvo": e.get("alvo"), "tipo": e.get("tipo"),
                         "msg": str(e.get("msg") or "")[:200]} for e in res.erros[:10]],
    }


@dataclass
class Busca:
    id: int
    pedido: Pedido
    inicio: datetime
    estado: str = "rodando"  # rodando, concluida, falhou
    linhas: list[str] = field(default_factory=list)
    fim: datetime | None = None
    resultado: dict[str, Any] | None = None
    erro: str | None = None

    def registrar(self, msg: object) -> None:
        for linha in str(msg).splitlines() or [""]:
            if len(self.linhas) < MAX_LINHAS:
                self.linhas.append(linha)

    def como_json(self, desde: int = 0) -> dict[str, Any]:
        linhas = list(self.linhas)
        desde = min(max(0, desde), len(linhas))
        return {"id": self.id, "estado": self.estado, "linhas": linhas[desde:], "total_linhas": len(linhas),
                "inicio": self.inicio.isoformat(timespec="seconds"),
                "fim": self.fim.isoformat(timespec="seconds") if self.fim else None,
                "resultado": self.resultado, "erro": self.erro}


class Execucoes:
    """Planos guardados e a busca do painel (uma por vez). `executar_fn` e `plano_fn` trocam o pipeline nos testes."""

    def __init__(self, *, executar_fn: Callable[..., RunResult] = executar,
                 plano_fn: Callable[..., dict[str, Any]] = plano) -> None:
        self._executar = executar_fn
        self._plano = plano_fn
        self._mutex = threading.Lock()
        self._planos: dict[str, Plano] = {}
        self._n = 0
        self._thread: threading.Thread | None = None
        self.atual: Busca | None = None

    @property
    def rodando(self) -> bool:
        return self.atual is not None and self.atual.estado == "rodando"

    def plano_guardado(self, token: str) -> Plano | None:
        with self._mutex:
            p = self._planos.get(token)
        return p if p is not None and p.valido() else None

    def planejar(self, cfg: Config, pedido: Pedido) -> Plano:
        p = planejar(cfg, pedido, self._plano)
        with self._mutex:
            agora = time.monotonic()
            self._planos = {t: x for t, x in self._planos.items() if x.valido(agora)}
            while len(self._planos) >= MAX_PLANOS:
                self._planos.pop(next(iter(self._planos)))
            self._planos[p.token] = p
        return p

    def iniciar(self, cfg: Config, token: str, *, confirmou_apify: bool) -> Busca:
        """Começa a busca do plano em segundo plano. O plano é de uso único."""
        with self._mutex:
            p = self._planos.get(token)
            if p is None or not p.valido():
                self._planos.pop(token, None)
                raise BuscaRecusada("o plano expirou ou já foi usado: faça o plano de novo")
            if p.bloqueio:
                raise BuscaRecusada(p.bloqueio)
            if p.pedido.com_apify and not confirmou_apify:
                raise BuscaRecusada("marque a confirmação do custo do Apify para executar")
            if self.rodando:
                raise BuscaEmAndamento("já há uma busca rodando no painel: espere ela terminar")
            trava = Trava(cfg.data_dir)
            trava.adquirir("painel")  # BuscaEmAndamento se o diario ou um comando estiver rodando
            try:
                cfg_run, teto = cfg_da_busca(cfg, p.pedido, gasto_apify_no_mes(cfg))
                est = p.estimativa_apify
                if p.pedido.com_apify and (est is None or teto <= 0 or est > teto):
                    raise BuscaRecusada(f"o saldo do Apify mudou desde o plano (teto agora US$ {teto:.2f}): faça o "
                                        "plano de novo")
                self._planos.pop(token, None)
                self._n += 1
                busca = Busca(id=self._n, pedido=p.pedido, inicio=datetime.now())
                busca.registrar(f"busca #{busca.id}: {p.pedido.cidade} ({p.pedido.pais}), "
                                f"fontes {', '.join(p.pedido.fontes)}")
                self.atual = busca
                self._thread = threading.Thread(target=self._rodar, args=(busca, cfg_run, trava),
                                                name=f"radar-busca-{busca.id}", daemon=True)
                self._thread.start()
            except BaseException:
                trava.liberar()
                raise
        return busca

    def _rodar(self, busca: Busca, cfg_run: Config, trava: Trava) -> None:
        estado = "falhou"
        try:
            res = self._executar(cfg_run, busca.pedido.opcoes(dry_run=False), out=busca.registrar)
            busca.resultado = resumo_do_resultado(res)
            estado = "concluida"
        except Exception as e:
            log.exception("busca do painel falhou")
            busca.erro = f"{type(e).__name__}: {str(e)[:300]}"
            busca.registrar(f"falhou: {busca.erro}")
        finally:
            trava.liberar()
            busca.fim = datetime.now()
            busca.estado = estado

    def esperar(self, timeout: float | None = None) -> None:
        """Espera a busca atual terminar (testes e encerramento)."""
        t = self._thread
        if t is not None:
            t.join(timeout)
