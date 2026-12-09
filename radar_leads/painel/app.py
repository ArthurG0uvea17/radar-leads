"""Aplicação FastAPI do painel local (D-051).

Páginas GET só leem: abrem o banco com `PRAGMA query_only`, então nada que uma página faça grava. Toda rota que
altera dados entra no roteador `acoes`, que exige o token CSRF e uma origem local. O Host é conferido em todo pedido.
Nenhuma rota envia mensagem: o painel mostra rascunhos para copiar e links wa.me que você abre no navegador.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from starlette.concurrency import run_in_threadpool

from radar_leads.candidatos import CandidatoInvalido
from radar_leads.config import Config
from radar_leads.db import connect
from radar_leads.db.repo import Repo
from radar_leads.optout import sair_do_lead
from radar_leads.painel import consultas, execucao, registros
from radar_leads.painel.execucao import BuscaInvalida, BuscaRecusada, Execucoes
from radar_leads.painel.seguranca import (
    CABECALHO_CSRF,
    CABECALHOS,
    CAMPO_CSRF,
    TokenCSRF,
    host_permitido,
    origem_local,
)
from radar_leads.report.builder import AVISO_JURIDICO, CHECAR_REGRA_LOCAL
from radar_leads.trava import BuscaEmAndamento, Trava

PASTA = Path(__file__).parent
# Mensagens depois de uma ação: a URL leva só o código, nunca texto livre nem dado do lead.
AVISOS = {
    "status": "Status atualizado.",
    "sair": "Opt-out registrado: os contatos deste lead entraram na lista de quem pediu para sair e ele não aparece "
            "mais no painel nem no relatório.",
}


def _pagina_da_query(v: str | None) -> int:
    try:
        return max(1, int(v or "1"))
    except ValueError:
        return 1


@contextmanager
def leitura(cfg: Config) -> Iterator[sqlite3.Connection]:
    """Conexão só de leitura: qualquer escrita dá erro (PRAGMA query_only)."""
    con = connect(cfg.db_path)
    con.execute("PRAGMA query_only = ON")
    try:
        yield con
    finally:
        con.close()


@contextmanager
def escrita(cfg: Config) -> Iterator[sqlite3.Connection]:
    """Conexão que grava: só dentro das ações (roteador `acoes`, com CSRF)."""
    con = connect(cfg.db_path)
    try:
        yield con
    finally:
        con.close()


def link_seguro(url: object) -> str | None:
    """Só http(s) vira link: endereço vindo de fonte externa (site, rede) não pode ser javascript: ou data:."""
    u = str(url or "").strip()
    return u if u.lower().startswith(("https://", "http://")) else None


async def exigir_csrf(request: Request) -> None:
    """Dependência de toda ação que altera dados: origem local e o token da página (campo ou cabeçalho)."""
    if not origem_local(request.headers.get("origin") or request.headers.get("referer")):
        raise HTTPException(403, "pedido de fora do painel")
    recebido: object = request.headers.get(CABECALHO_CSRF)
    if recebido is None:
        recebido = (await request.form()).get(CAMPO_CSRF)
    if not request.app.state.csrf.confere(recebido):
        raise HTTPException(403, "token CSRF ausente ou inválido: recarregue a página do painel")


def criar_app(cfg: Config, *, csrf: TokenCSRF | None = None, execucoes: Execucoes | None = None,
              decisor: registros.Decisor | None = None) -> FastAPI:
    """`execucoes`: a Nova busca; `decisor`: confirma ou recusa um candidato. Os testes trocam os dois (sem rede)."""
    app = FastAPI(title="radar-leads · painel local", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.cfg = cfg
    app.state.csrf = csrf or TokenCSRF()
    execucoes = app.state.execucoes = execucoes or Execucoes()
    decisor = decisor or registros.decisor_padrao
    # Escape HTML sempre ligado: o padrão do Starlette só escapa .html, e os templates são .html.j2. Nome de negócio
    # vem de fonte externa (Maps, OSM, sites) e não pode virar HTML na página.
    templates = Jinja2Templates(env=Environment(loader=FileSystemLoader(PASTA / "templates"), autoescape=True))
    templates.env.globals.update(csrf_token=app.state.csrf.valor, campo_csrf=CAMPO_CSRF,
                                 rotulo_status=consultas.rotulo_status)
    templates.env.filters["link_seguro"] = link_seguro
    templates.env.filters["data_local"] = registros.data_local
    app.state.templates = templates
    app.mount("/static", StaticFiles(directory=PASTA / "static"), name="static")

    @app.middleware("http")
    async def _seguranca(request: Request, call_next):  # type: ignore[no-untyped-def]
        if not host_permitido(request.headers.get("host")):
            resposta = PlainTextResponse("host não permitido: o painel só atende em 127.0.0.1", status_code=400)
        else:
            resposta = await call_next(request)
        for k, v in CABECALHOS.items():
            resposta.headers.setdefault(k, v)
        return resposta

    @app.get("/", response_class=HTMLResponse)
    def inicio(request: Request) -> HTMLResponse:
        with leitura(cfg) as con:
            r = consultas.resumo(con, cfg)
        return templates.TemplateResponse(request, "inicio.html.j2", {"pagina": "inicio", "r": r})

    @app.get("/leads", response_class=HTMLResponse)
    def leads(request: Request) -> HTMLResponse:
        f = consultas.Filtros.de_query(request.query_params)
        with leitura(cfg) as con:
            linhas, _ = consultas.linhas_de_leads(con, cfg)
        filtradas = consultas.filtrar(linhas, f)
        itens, atual, total_paginas = consultas.pagina(filtradas, f.pagina)
        return templates.TemplateResponse(request, "leads.html.j2", {
            "pagina": "leads", "f": f, "itens": itens, "total": len(filtradas), "total_geral": len(linhas),
            "atual": atual, "total_paginas": total_paginas, "opcoes": consultas.opcoes(linhas, cfg),
            "aviso": AVISOS.get(request.query_params.get("aviso", "")),
        })

    def _nao_encontrado(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "nao_encontrado.html.j2", {"pagina": "leads"}, status_code=404)

    @app.get("/leads/{bid}", response_class=HTMLResponse)
    def lead(request: Request, bid: int) -> HTMLResponse:
        with leitura(cfg) as con:
            dados = consultas.detalhe(con, cfg, bid)
        if dados is None:
            return _nao_encontrado(request)
        return templates.TemplateResponse(request, "lead.html.j2", {
            "pagina": "leads", "l": dados, "status_opcoes": [(s, consultas.rotulo_status(s))
                                                             for s in consultas.STATUS_PAINEL],
            "aviso": AVISOS.get(request.query_params.get("aviso", "")),
            "aviso_juridico": AVISO_JURIDICO, "checar_regra_local": CHECAR_REGRA_LOCAL,
        })

    # ---- Nova busca (etapa C): formulário, plano e progresso ------------------------------------------------
    def _form_busca(request: Request, *, valores: dict[str, list[str]] | None = None, erro: str | None = None,
                    status_code: int = 200) -> HTMLResponse:
        with leitura(cfg) as con:
            sugestoes = execucao.sugestoes_de_cidade(con, cfg)
        fontes = execucao.fontes_para_tela(cfg)
        if valores is None:
            valores = {"pais": [execucao.normalizar_pais(cfg.busca.pais)],
                       "categorias": [c for c in cfg.busca.categorias if c in cfg.categorias] or list(cfg.categorias),
                       "fontes": [f["nome"] for f in fontes if f["padrao"]]}
        ocupante = None if execucoes.rodando else Trava(cfg.data_dir).ocupante()
        return templates.TemplateResponse(request, "busca.html.j2", {
            "pagina": "busca", "erro": erro, "v": valores, "paises": execucao.paises_para_tela(cfg),
            "categorias": [(k, c.rotulo) for k, c in cfg.categorias.items()], "fontes": fontes,
            "pagespeed_ligado": cfg.fonte_ligada("pagespeed"), "sugestoes": sugestoes,
            "atual": execucoes.atual, "ocupante": ocupante,
            "teto_busca": execucao.TETO_APIFY_BUSCA_USD, "teto_mes": execucao.TETO_APIFY_MES_USD,
        }, status_code=status_code)

    def _pagina_plano(request: Request, p: execucao.Plano, *, erro: str | None = None,
                      status_code: int = 200) -> HTMLResponse:
        rotulos = dict(cfg.categorias.items())
        return templates.TemplateResponse(request, "busca_plano.html.j2", {
            "pagina": "busca", "p": p, "erro": erro,
            "categorias": [rotulos[c].rotulo if c in rotulos else c for c in p.pedido.categorias],
            "fontes": [execucao.FONTES_DA_BUSCA[f] for f in p.pedido.fontes],
            "teto_busca": execucao.TETO_APIFY_BUSCA_USD, "teto_mes": execucao.TETO_APIFY_MES_USD,
            "validade_min": execucao.VALIDADE_DO_PLANO_S // 60,
        }, status_code=status_code)

    @app.get("/busca", response_class=HTMLResponse)
    def busca(request: Request) -> HTMLResponse:
        return _form_busca(request)

    @app.get("/busca/andamento", response_class=HTMLResponse)
    def busca_andamento(request: Request) -> HTMLResponse:
        atual = execucoes.atual
        return templates.TemplateResponse(request, "busca_andamento.html.j2", {
            "pagina": "busca", "b": atual, "dados": atual.como_json() if atual else None,
        })

    @app.get("/busca/andamento.json")
    def busca_andamento_json(desde: int = 0) -> JSONResponse:
        atual = execucoes.atual
        if atual is None:
            return JSONResponse({"estado": "nenhuma"})
        return JSONResponse(atual.como_json(desde), headers={"Cache-Control": "no-store"})

    # ---- Candidatos, histórico e cotas (etapa D) ----------------------------------------------------------
    def _pagina_candidatos(request: Request, *, status: str = "pendente", feito: int | None = None,
                           erro: str | None = None, status_code: int = 200) -> HTMLResponse:
        status = status if status in registros.STATUS_CANDIDATO else "pendente"
        with leitura(cfg) as con:
            itens = registros.candidatos_para_tela(con, cfg, status)
            contagem = registros.contar_candidatos(con)
            resultado = registros.resultado_candidato(con, feito) if feito else None
        ocupante = None if execucoes.rodando else Trava(cfg.data_dir).ocupante()
        return templates.TemplateResponse(request, "candidatos.html.j2", {
            "pagina": "candidatos", "itens": itens, "status": status, "abas": registros.STATUS_CANDIDATO,
            "contagem": contagem, "resultado": resultado, "erro": erro, "busca_rodando": execucoes.rodando,
            "ocupante": ocupante,
        }, status_code=status_code)

    @app.get("/candidatos", response_class=HTMLResponse)
    def candidatos(request: Request, status: str = "pendente", feito: str = "") -> HTMLResponse:
        return _pagina_candidatos(request, status=status, feito=int(feito) if feito.isdigit() else None)

    @app.get("/historico", response_class=HTMLResponse)
    def historico(request: Request) -> HTMLResponse:
        with leitura(cfg) as con:
            h = registros.historico(con, cfg, _pagina_da_query(request.query_params.get("pagina")))
        return templates.TemplateResponse(request, "historico.html.j2", {
            "pagina": "historico", "h": h, "atual": execucoes.atual,
        })

    @app.get("/historico/{rid}", response_class=HTMLResponse)
    def historico_run(request: Request, rid: int) -> HTMLResponse:
        with leitura(cfg) as con:
            run = registros.detalhe_run(con, cfg, rid)
        if run is None:
            return templates.TemplateResponse(request, "nao_encontrado.html.j2", {
                "pagina": "historico", "titulo": "Busca não encontrada",
                "texto": f"Não há busca #{rid} no histórico.", "voltar": ("/historico", "Voltar ao histórico"),
            }, status_code=404)
        return templates.TemplateResponse(request, "historico_run.html.j2", {"pagina": "historico", "run": run})

    @app.get("/cotas", response_class=HTMLResponse)
    def cotas(request: Request) -> HTMLResponse:
        with leitura(cfg) as con:
            c = registros.cotas_completas(con, cfg)
        return templates.TemplateResponse(request, "cotas.html.j2", {
            "pagina": "cotas", "c": c, "teto_busca": execucao.TETO_APIFY_BUSCA_USD,
            "teto_mes": execucao.TETO_APIFY_MES_USD,
        })

    # Ações que alteram dados: todas passam pelo CSRF e pela origem local. Nenhuma envia mensagem.
    acoes = APIRouter(dependencies=[Depends(exigir_csrf)])

    @acoes.post("/busca/plano")
    async def busca_plano(request: Request) -> HTMLResponse:
        form = await request.form()
        campos = {k: [str(v) for v in form.getlist(k)] for k in form if k != CAMPO_CSRF}
        try:
            pedido = execucao.ler_pedido(campos, cfg)
        except BuscaInvalida as e:
            return _form_busca(request, valores=campos, erro=str(e), status_code=400)
        # o plano pode consultar a tabela de preços do Apify (grátis): fora do laço de eventos
        p = await run_in_threadpool(execucoes.planejar, cfg, pedido)
        return _pagina_plano(request, p)

    @acoes.post("/busca/executar")
    async def busca_executar(request: Request) -> HTMLResponse:
        form = await request.form()
        token = str(form.get("plano") or "")
        confirmou = form.get("confirmo_apify") == "sim"
        try:
            await run_in_threadpool(lambda: execucoes.iniciar(cfg, token, confirmou_apify=confirmou))
        except (BuscaRecusada, BuscaEmAndamento) as e:
            p = execucoes.plano_guardado(token)
            if p is not None:
                return _pagina_plano(request, p, erro=str(e), status_code=409)
            return _form_busca(request, erro=str(e), status_code=409)
        return RedirectResponse("/busca/andamento", status_code=303)

    @acoes.post("/candidatos/{cid}/{decisao}")
    async def decidir_candidato(request: Request, cid: int, decisao: str) -> HTMLResponse:
        """Confirmar (é o mesmo negócio) ou recusar (são diferentes): o mesmo do `radar candidatos`. Nada é aplicado
        sem este clique; a decisão reinspeciona o site e refaz a nota, por isso roda dentro da trava de busca."""
        if decisao not in ("confirmar", "recusar"):
            raise HTTPException(404, "decisão desconhecida: confirmar ou recusar")
        if execucoes.rodando:
            return _pagina_candidatos(request, erro="já há uma busca rodando no painel: espere ela terminar",
                                      status_code=409)
        try:
            await run_in_threadpool(registros.decidir_candidato, cfg, cid, decisao == "confirmar", decisor)
        except (CandidatoInvalido, BuscaEmAndamento) as e:
            return _pagina_candidatos(request, erro=str(e), status_code=409)
        return RedirectResponse(f"/candidatos?feito={cid}", status_code=303)

    @acoes.post("/leads/{bid}/status")
    def mudar_status(request: Request, bid: int, status: str = Form(...)) -> HTMLResponse:
        if status not in consultas.STATUS_PAINEL:
            raise HTTPException(400, "status inválido (descartado só pelo SAIR)")
        with escrita(cfg) as con:
            if consultas.detalhe(con, cfg, bid) is None:
                return _nao_encontrado(request)
            Repo(con).set_status(bid, status, "pelo painel")
        return RedirectResponse(f"/leads/{bid}?aviso=status", status_code=303)

    @acoes.post("/leads/{bid}/sair")
    def sair(request: Request, bid: int, confirmo: str = Form("")) -> HTMLResponse:
        if confirmo != "sim":
            raise HTTPException(400, "confirme que a pessoa pediu para sair")
        with escrita(cfg) as con:
            dados = consultas.detalhe(con, cfg, bid)
            if dados is None:
                return _nao_encontrado(request)
            sair_do_lead(con, bid, consultas.canais_para_optout(dados), "SAIR (registrado pelo painel)")
        return RedirectResponse("/leads?aviso=sair", status_code=303)

    app.include_router(acoes)
    return app
