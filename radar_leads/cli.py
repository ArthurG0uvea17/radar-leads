"""CLI `radar` (Typer)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import typer

from radar_leads.config import PROJECT_ROOT, SECRET_KEYS, Config, load_config, load_env, secrets_presence
from radar_leads.db import apply_migrations, connect
from radar_leads.db.repo import STATUS_VALIDOS, Repo
from radar_leads.logging_setup import setup_logging

app = typer.Typer(help="radar-leads: prospecção pessoal de negócios locais (só gera rascunhos; nada é enviado).",
                  no_args_is_help=True, add_completion=False)
cnpj_app = typer.Typer(help="Dados abertos do CNPJ (Receita Federal).", no_args_is_help=True)
app.add_typer(cnpj_app, name="cnpj")
candidatos_app = typer.Typer(help="Pares que pareceram o mesmo negócio e esperam sua conferência (D-041). "
                             "Nada é aplicado sem confirmar.", no_args_is_help=True)
app.add_typer(candidatos_app, name="candidatos")
spike_app = typer.Typer(help="Testes mínimos de fontes com chave/cota. Todo consumo vai para o ledger.",
                        no_args_is_help=True)
app.add_typer(spike_app, name="spike")

CONFIG_LOCAL_MODELO = """\
# Configuração pessoal (fora do git). Mesclada por cima do config.yaml.
# Preencha antes de usar os rascunhos. O site entra no User-Agent (identificação do robô).
remetente:
  nome: "SEU NOME"
  marca: "SUA MARCA"
  email: "voce@exemplo.com"
  site: "https://exemplo.com"
  whatsapp: "+55 00 00000-0000"

# Exemplos de override:
# fontes:
#   osm_overpass:
#     respeitar_robots_txt: false   # só se você decidir isso (docs/decisions.md D-007)
# relatorio:
#   top_n: 20
"""


def _root() -> Path:
    return Path(os.environ.get("RADAR_HOME", PROJECT_ROOT))


def _cfg(console_log: bool = True) -> Config:
    root = _root()
    load_env(root)
    cfg = load_config(root)
    setup_logging(cfg.data_dir / "logs", cfg.app.log_level, console=console_log)
    return cfg


def _con(cfg: Config):
    con = connect(cfg.db_path)
    apply_migrations(con)
    return con


@contextmanager
def _uma_busca_por_vez(cfg: Config, origem: str, dry_run: bool) -> Iterator[None]:
    """Trava de busca (D-051): o comando que grava não roda junto com o painel nem com outro comando. O dry-run só
    lê e não trava."""
    from radar_leads.trava import BuscaEmAndamento, Trava

    if dry_run:
        yield
        return
    trava = Trava(cfg.data_dir)
    try:
        trava.adquirir(origem)
    except BuscaEmAndamento as e:
        typer.echo(f"erro: {e}", err=True)
        raise typer.Exit(1) from e
    try:
        yield
    finally:
        trava.liberar()


# ---- init ---------------------------------------------------------------------

@app.command()
def init() -> None:
    """Cria banco, pastas e config.local.yaml; checa o .env (só presença das chaves, nunca valores)."""
    cfg = _cfg()
    for sub in ("", "cache", "reports", "logs", "cnpj", "exports"):
        (cfg.data_dir / sub).mkdir(parents=True, exist_ok=True)
    con = _con(cfg)
    con.close()
    typer.echo(f"banco: {cfg.db_path} (migrações ok)")
    local = cfg.root / "config.local.yaml"
    if not local.exists():
        modelo = cfg.root / "config.example.yaml"  # modelo comentado do repositório, se existir
        local.write_text(modelo.read_text(encoding="utf-8") if modelo.exists() else CONFIG_LOCAL_MODELO,
                         encoding="utf-8")
        typer.echo(f"criado {local.name} com placeholders: preencha o remetente")
    else:
        typer.echo(f"{local.name}: já existe")
    if cfg.remetente.nome == "SEU NOME":
        typer.echo("aviso: remetente ainda com placeholders (rascunhos e User-Agent)")

    env = cfg.root / ".env"
    typer.echo(f".env: {'encontrado' if env.exists() else 'não encontrado (copie .env.example para .env)'}")
    for nome, ok in secrets_presence(SECRET_KEYS).items():
        typer.echo(f"  {nome}: {'presente' if ok else 'ausente'}")
    typer.echo("módulos:")
    for nome, opts in cfg.fontes.items():
        typer.echo(f"  {nome}: {'ligado' if (opts or {}).get('enabled') else 'desligado'}")


# ---- run ----------------------------------------------------------------------

@app.command()
def run(
    cidade: str = typer.Option(None, help="Cidade (padrão: busca.cidades do config)"),
    uf: str = typer.Option(None, "--uf", "--regiao", help="UF no Brasil; estado, província ou região em outro país "
                           "(opcional)"),
    pais: str = typer.Option(None, "--pais", help="País, código ISO de 2 letras: BR, PT, ES, FR, DE, GB (ou UK), "
                             "US, CA... Padrão: busca.pais (BR). Fora do Brasil: osm_overpass e apify; o "
                             "cnpj_receita nunca roda (D-048)"),
    categoria: str = typer.Option(None, help="Uma categoria do config (padrão: busca.categorias)"),
    fonte: str = typer.Option(None, help="Só estas fontes de descoberta, separadas por vírgula "
                              "(ex.: cnpj_receita,osm_overpass)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Mostra o plano e a cota projetada; sem rede, sem escrita"),
    sem_relatorio: bool = typer.Option(False, "--sem-relatorio", help="Não gera o relatório ao final"),
    aberta_desde: str = typer.Option(None, "--aberta-desde", help="Só empresas do CNPJ abertas a partir de "
                                     "AAAA-MM-DD ou de 'N meses' atrás (padrão: config)"),
) -> None:
    """Executa o pipeline: descoberta, dedupe, inspeção de sites, score e relatório."""
    from radar_leads.pipeline import RunOptions, executar

    cfg = _cfg()
    opts = RunOptions(cidade=cidade, uf=uf, pais=pais, categoria=categoria, fonte=fonte, dry_run=dry_run,
                      gerar_relatorio=False if sem_relatorio else None, aberta_desde=aberta_desde)
    try:
        with _uma_busca_por_vez(cfg, "comando run", dry_run):
            res = executar(cfg, opts, out=typer.echo)
    except ValueError as e:
        typer.echo(f"erro: {e}", err=True)
        raise typer.Exit(2) from e
    if dry_run:
        return
    typer.echo(f"run #{res.run_id}: {res.novos} novos, {res.atualizados} atualizados, "
               f"{res.inspecionados} sites inspecionados, {res.pontuados} scores gravados")
    for nome, st in res.por_fonte.items():
        typer.echo(f"  {nome}: {st}")
    if res.erros:
        typer.echo(f"{len(res.erros)} erro(s) isolado(s); detalhes em runs.erros e data/logs/radar.log")
        for e in res.erros[:5]:
            typer.echo(f"  - {e['etapa']} {e['alvo']}: {e['tipo']}: {e['msg'][:160]}")


# ---- diario -------------------------------------------------------------------

@app.command()
def diario(
    dry_run: bool = typer.Option(False, "--dry-run", help="Mostra o plano do dia; sem rede, sem escrita, sem custo"),
) -> None:
    """Rotina diária para o Agendador de Tarefas (D-050): fontes grátis nas cidades de `agendamento.cidades`, Apify
    só dentro do teto do dia e do mês, e um relatório novo. Log em data/logs/diario.log. Nada é enviado."""
    import sys

    from radar_leads.diario import rodar_diario

    for fluxo in (sys.stdout, sys.stderr):  # sem console (Agendador), acento não pode derrubar a rotina
        if fluxo is not None and hasattr(fluxo, "reconfigure"):
            fluxo.reconfigure(errors="replace")
    cfg = _cfg()
    try:
        res = rodar_diario(cfg, dry_run=dry_run, out=typer.echo)
    except ValueError as e:
        typer.echo(f"erro: {e}", err=True)
        raise typer.Exit(2) from e
    if res.falhas:
        raise typer.Exit(1)


# ---- inspecionar-pendentes ----------------------------------------------------

@app.command("inspecionar-pendentes")
def inspecionar_pendentes_cmd(
    limite: int = typer.Option(None, "--limite", min=1, help="Quantos neste lote (no máximo "
                               "app.max_inspecoes_por_run)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Mostra a fila e a cota; sem rede, sem escrita"),
) -> None:
    """Inspeciona só os leads da tabela nunca inspecionados (D-052), sem descoberta nova: primeiro os que têm site
    informado pela fonte. Respeita robots.txt, a pausa por domínio e a cota diária do site_inspector; depois refaz a
    nota de todos com a versão atual. Sem PageSpeed, sem relatório e sem custo. Rode de novo para o próximo lote."""
    from radar_leads.pendentes import inspecionar_pendentes

    cfg = _cfg()
    try:
        with _uma_busca_por_vez(cfg, "comando inspecionar-pendentes", dry_run):
            res = inspecionar_pendentes(cfg, limite=limite, dry_run=dry_run, out=typer.echo)
    except ValueError as e:
        typer.echo(f"erro: {e}", err=True)
        raise typer.Exit(2) from e
    if dry_run:
        return
    typer.echo(f"run #{res.run_id}: {res.inspecionados} de {res.lote} inspecionados; {res.restantes} ainda "
               f"pendentes; {res.pontuados} notas gravadas")
    if res.cota:
        typer.echo("o lote parou na cota diária do site_inspector: rode de novo amanhã")
    erros = [e for e in res.erros if e["alvo"] != "site_inspector"]
    if erros:
        typer.echo(f"{len(erros)} inspeção(ões) com erro; detalhes em runs.erros e data/logs/radar.log")


# ---- painel -------------------------------------------------------------------

PORTA_PAINEL = 8765
EXTRA_PAINEL = ("fastapi", "uvicorn", "multipart")


@app.command()
def painel(
    porta: int = typer.Option(PORTA_PAINEL, "--porta", min=1024, max=65535,
                              help="Porta local. O endereço é sempre 127.0.0.1 (só este computador)"),
    sem_navegador: bool = typer.Option(False, "--sem-navegador", help="Não abre o navegador ao iniciar"),
) -> None:
    """Painel web local (D-051) em http://127.0.0.1:<porta>: busca e revisão de leads sem o terminal. Só atende neste
    computador e nunca envia mensagem: mostra rascunhos para copiar e links wa.me que você abre."""
    import importlib.util

    faltando = [m for m in EXTRA_PAINEL if importlib.util.find_spec(m) is None]
    if faltando:
        typer.echo(f"o painel precisa do extra [painel] (falta: {', '.join(faltando)}). Instale com:\n"
                   r"  .\.venv\Scripts\python.exe -m pip install -e .[painel]", err=True)
        raise typer.Exit(2)
    from radar_leads.painel.servidor import servir

    cfg = _cfg()
    _con(cfg).close()  # cria o banco e aplica as migrações antes de servir
    servir(cfg, porta=porta, abrir_navegador=not sem_navegador, out=typer.echo)


# ---- recasar ------------------------------------------------------------------

@app.command()
def recasar(
    cidade: str = typer.Option(..., help="Cidade dos negócios a recasar"),
    uf: str = typer.Option(None, help="UF/estado da cidade"),
    fonte: str = typer.Option("apify", help="Fonte cujos negócios (só dela) serão recasados"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Mostra o que mudaria; desfaz tudo no fim"),
) -> None:
    """Refaz o casamento com os dados já pagos, sem consultar a fonte (D-040). Faz backup do banco antes."""
    import sqlite3

    from radar_leads.pipeline import RunOptions
    from radar_leads.recasar import recasar as _recasar

    cfg = _cfg()
    with _uma_busca_por_vez(cfg, "comando recasar", dry_run):
        if not dry_run:
            backup = cfg.db_path.with_name(f"{cfg.db_path.name}.antes-recasar-{datetime.now():%Y%m%d_%H%M%S}")
            origem = _con(cfg)
            destino = sqlite3.connect(str(backup))
            origem.backup(destino)
            destino.close()
            origem.close()
            typer.echo(f"backup: {backup}")
        try:
            rel = _recasar(cfg, RunOptions(cidade=cidade, uf=uf), fonte=fonte, dry_run=dry_run, out=typer.echo)
        except ValueError as e:
            typer.echo(f"erro: {e}", err=True)
            raise typer.Exit(2) from e
    from radar_leads.candidatos import ROTULO_TIPO_CNPJ

    typer.echo(f"{'DRY-RUN: ' if dry_run else ''}{rel['renormalizados']} nomes renormalizados no banco · "
               f"{rel['avaliados']} negócios só de {fonte} · "
               f"{rel['seguem_novos']} seguem sem par · {len(rel['desfeitos'])} duplicados desfeitos · "
               f"{len(rel['candidatos'])} candidatos")
    for titulo, chave in (("desfeitos", "desfeitos"), ("candidatos (nada aplicado)", "candidatos")):
        if rel[chave]:
            typer.echo(f"{titulo}:")
            for i in rel[chave]:
                tipo = ROTULO_TIPO_CNPJ.get(i.get("tipo_banco") or "")
                typer.echo(f"  {i['maps']} -> {i['banco']} · nome {i['similaridade']} · endereço "
                           f"{i['endereco'] if i['endereco'] is not None else '-'}"
                           f"{' · ' + i['motivo'] if i['motivo'] else ''}{f' · {tipo} no CNPJ' if tipo else ''}")
    for nome, de, para, base in rel["reclassificados"]:
        typer.echo(f"reclassificado: {nome}: {de} -> {para} (Maps: {base})")
    for nome, de, base in rel["fora_do_alvo"]:
        typer.echo(f"fora do alvo: {nome} (busca: {de}; Maps: {base})")
    res = rel.get("run")
    if res is not None:
        typer.echo(f"run #{res.run_id}: {res.atualizados} mesclados, {res.inspecionados} sites inspecionados, "
                   f"{res.pontuados} scores gravados")
        diverge = [c for c in rel["conferencia"] if c[1] != c[2]]
        typer.echo("conferência: gravado igual à prévia" if not diverge
                   else f"conferência: {len(diverge)} diferença(s)")
        for nome, esperado, gravado in diverge:
            typer.echo(f"  {nome}: esperado {esperado}, gravado {gravado}")


# ---- candidatos ---------------------------------------------------------------

@candidatos_app.command("listar")
def candidatos_listar(
    status: str = typer.Option("pendente", help="pendente, confirmado, recusado ou todos"),
) -> None:
    """Lista os pares: nome na fonte, nome no banco, similaridade do nome e do endereço."""
    from radar_leads.candidatos import listar

    cfg = _cfg()
    con = _con(cfg)
    itens = listar(con, None if status == "todos" else status)
    con.close()
    if not itens:
        typer.echo(f"nenhum candidato {status}")
        return
    efeito = ("confirmado, entra só com o canal público do negócio (D-044)" if cfg.relatorio.mei_canal_publico
              else "confirmado, sai do relatório pelo filtro de MEI/EI")
    for c in itens:
        end = c["similaridade_endereco"]
        typer.echo(f"[{c['id']}] {c['status']} · {c['nome_fonte']}  ->  {c['nome_banco']} (#{c['id_banco']})")
        typer.echo(f"      nome {c['similaridade']:.0f} · endereço {'-' if end is None else f'{end:.0f}'}"
                   f"{' · ' + c['motivo'] if c['motivo'] else ''}")
        if c["tipo_cnpj"]:
            typer.echo(f"      no CNPJ: {c['tipo_cnpj']} ({efeito})")
        typer.echo(f"      endereço na fonte: {c['endereco_fonte'] or '-'}")
        typer.echo(f"      endereço no banco: {c['endereco_banco'] or '-'}")
    typer.echo("confirmar: radar candidatos confirmar <id> · recusar: radar candidatos recusar <id>")


def _decidir_candidato(cid: int, confirmar_par: bool) -> None:
    from radar_leads.candidatos import CandidatoInvalido, confirmar, recusar

    cfg = _cfg()
    try:
        with _uma_busca_por_vez(cfg, f"comando candidatos {'confirmar' if confirmar_par else 'recusar'} {cid}", False):
            r = (confirmar if confirmar_par else recusar)(cfg, cid, out=typer.echo)
    except CandidatoInvalido as e:
        typer.echo(f"erro: {e}", err=True)
        raise typer.Exit(2) from e
    acao = "mesclado em" if confirmar_par else "mantido separado como"
    typer.echo(f"candidato {cid}: {acao} #{r['business_id']} {r['nome']} · site {r['classe_site'] or '-'} · "
               f"nota {r['score'] if r['score'] is not None else '-'} (run #{r['run']})")


@candidatos_app.command("confirmar")
def candidatos_confirmar(
    cid: int = typer.Argument(..., help="id do candidato (veja `radar candidatos listar`)"),
) -> None:
    """É o mesmo negócio: aplica os dados da fonte ao negócio do banco, reinspeciona e recalcula a nota."""
    _decidir_candidato(cid, True)


@candidatos_app.command("recusar")
def candidatos_recusar(
    cid: int = typer.Argument(..., help="id do candidato (veja `radar candidatos listar`)"),
) -> None:
    """São negócios diferentes: o registro entra como negócio próprio e o par não é proposto de novo."""
    _decidir_candidato(cid, False)


# ---- quota --------------------------------------------------------------------

@app.command()
def quota() -> None:
    """Consumo e saldo por fonte (teto = limite menos a margem)."""
    from radar_leads.quota import QuotaGuard, QuotaLedger

    cfg = _cfg()
    con = _con(cfg)
    guard = QuotaGuard(QuotaLedger(con), cfg.cotas)
    typer.echo(f"margem de segurança: {cfg.cotas.margem:.0%}")
    typer.echo(f"{'fonte':<16}{'unidade':<14}{'período':<11}{'consumido':>11}{'teto':>9}{'limite':>9}{'saldo':>9}")
    for fonte in cfg.cotas.fontes:
        for st in guard.status(fonte):
            typer.echo(f"{fonte:<16}{st.unidade:<14}{st.periodo:<11}{st.consumido:>11.2f}{st.teto_efetivo:>9.2f}"
                       f"{st.limite:>9.2f}{st.saldo:>9.2f}")
    con.close()


# ---- export -------------------------------------------------------------------

@app.command()
def export(
    formato: str = typer.Option("csv", "--formato", help="Formato (csv)"),
    saida: Path = typer.Option(None, help="Arquivo de saída (padrão: data/exports/leads_AAAAMMDD_HHMM.csv)"),
) -> None:
    """Exporta leads com score, status e sinais."""
    from radar_leads.report.export import exportar_csv

    if formato.lower() != "csv":
        typer.echo("só o formato csv é suportado", err=True)
        raise typer.Exit(2)
    cfg = _cfg()
    con = _con(cfg)
    destino = saida or cfg.data_dir / "exports" / f"leads_{datetime.now():%Y%m%d_%H%M}.csv"
    n = exportar_csv(con, cfg, destino)
    con.close()
    typer.echo(f"{n} leads exportados para {destino}")


# ---- report -------------------------------------------------------------------

@app.command()
def report(
    todos: bool = typer.Option(False, "--todos", help="Inclui leads já reportados (não marca de novo)"),
) -> None:
    """Gera o relatório (HTML + Markdown) com os top leads novos e rascunhos."""
    from radar_leads.report.builder import gerar_relatorio

    cfg = _cfg()
    con = _con(cfg)
    html, md, sel = gerar_relatorio(con, cfg, marcar=not todos, incluir_reportados=todos)
    con.close()
    grandes = (f" · {len(sel.grandes_e_redes)} grandes ou redes" if cfg.grandes_e_redes.omitir_do_relatorio
               else "")
    mei_pub = f" · {sel.mei_com_canal_publico} MEI/EI com canal público" if cfg.relatorio.mei_canal_publico else ""
    typer.echo(f"{len(sel.leads)} leads (de {sel.elegiveis} que passam nos filtros)"
               f" · {sel.omitidos_pessoa_fisica} MEI/EI omitidos"
               f"{f' ({sel.omitidos_nome_de_pessoa} pelo nome, sem CNPJ)' if sel.omitidos_nome_de_pessoa else ''}"
               f"{mei_pub}"
               f" · {sel.fora_do_alvo} fora do alvo{grandes} · {sel.suprimidos} em opt-out"
               f" · {sel.sem_contato} sem contato")
    for nome, motivo in sel.grandes_e_redes:
        typer.echo(f"  fora por grande ou rede: {nome} ({motivo})")
    typer.echo(f"HTML: {html}")
    typer.echo(f"Markdown: {md}")


# ---- status -------------------------------------------------------------------

@app.command()
def status(
    lead_id: int = typer.Argument(..., help="id do lead (aparece no relatório como #id)"),
    novo_status: str = typer.Argument(..., help=" | ".join(STATUS_VALIDOS)),
    nota: str = typer.Option(None, help="Anotação opcional"),
) -> None:
    """Atualiza o funil de um lead."""
    cfg = _cfg()
    con = _con(cfg)
    try:
        Repo(con).set_status(lead_id, novo_status, nota)
    except (ValueError, KeyError) as e:
        typer.echo(f"erro: {e}", err=True)
        raise typer.Exit(2) from e
    finally:
        con.close()
    typer.echo(f"lead #{lead_id} -> {novo_status}")


# ---- optout -------------------------------------------------------------------

def detectar_tipo_optout(valor: str, regiao: str = "BR") -> tuple[str, str]:
    """Mantido para quem já importa daqui; a lógica mora em `radar_leads.optout` (usada também pelo painel)."""
    from radar_leads.optout import detectar_tipo

    return detectar_tipo(valor, regiao)


@app.command()
def optout(
    valor: str = typer.Argument(..., help="telefone, e-mail, CNPJ ou domínio"),
    motivo: str = typer.Option("pedido do contato", help="Motivo registrado"),
    pais: str = typer.Option(None, "--pais", help="País do telefone sem DDI (ex.: PT para '910 000 001'). Com "
                             "'+' (DDI) não precisa. Padrão: busca.regiao_telefone (BR)"),
) -> None:
    """Registra pedido de descadastro (SAIR, STOP ou o que a pessoa disser, em qualquer idioma): o contato nunca
    mais aparece em relatório nem export de contato, em nenhum país (D-048)."""
    from radar_leads.optout import detectar_tipo, registrar
    from radar_leads.paises import normalizar_pais

    cfg = _cfg()
    con = _con(cfg)
    try:
        regiao = normalizar_pais(pais) if pais else cfg.busca.regiao_telefone
        tipo, norm = detectar_tipo(valor, regiao)
    except ValueError as e:
        typer.echo(f"erro: {e}", err=True)
        con.close()
        raise typer.Exit(2) from e
    try:
        reg = registrar(con, tipo, norm, motivo)
    finally:
        con.close()
    typer.echo(f"opt-out {'registrado' if reg.novo else 'já existia'}: {tipo} {norm}"
               + (f" · {len(reg.leads)} lead(s) marcados como descartado" if reg.leads else ""))


# ---- cnpj sync ----------------------------------------------------------------

@cnpj_app.command("sync")
def cnpj_sync(
    origem: Path = typer.Option(..., exists=True, file_okay=False, help="Pasta com os zips baixados da Receita"),
    versao: str = typer.Option(None, help="AAAA-MM (padrão: inferido do nome da pasta)"),
    ufs: str = typer.Option(None, help="UFs do recorte, separadas por vírgula (padrão: config)"),
    todas_situacoes: bool = typer.Option(False, "--todas-situacoes", help="Inclui CNPJs não ativos"),
    parcial: bool = typer.Option(False, "--parcial", help="Aceita Empresas/Estabelecimentos incompletos "
                                 "(recorte parcial; o manifesto registra o que faltou)"),
) -> None:
    """Importa os zips do CNPJ baixados manualmente e gera o recorte local (sem download automático)."""
    from radar_leads.sources.cnpj_receita.sync import ArquivosFaltando, LayoutMudou, sincronizar

    cfg = _cfg()
    opts = cfg.fonte("cnpj_receita")
    lista_ufs = [u.strip().upper() for u in (ufs.split(",") if ufs else opts.get("ufs", []))] or ["RJ"]
    try:
        m = sincronizar(origem, cfg.data_dir, ufs=lista_ufs, versao=versao,
                        apenas_ativas=not todas_situacoes and bool(opts.get("apenas_ativas", True)),
                        manter_zips=bool(opts.get("manter_zips", True)), exigir_completo=not parcial,
                        progresso=typer.echo)
    except (ArquivosFaltando, LayoutMudou, ValueError) as e:
        typer.echo(f"erro: {e}", err=True)
        raise typer.Exit(2) from e
    except ImportError as e:
        typer.echo(f"erro: o DuckDB não carregou ({e}). Se a mensagem fala em política de Controle de Aplicativo, "
                   "é o Windows bloqueando a DLL; veja docs/decisions.md D-029.", err=True)
        raise typer.Exit(2) from e
    typer.echo(f"versão {m.versao} · UFs {', '.join(m.ufs)} · contagens {m.contagens}")
    if m.partes_faltando:
        typer.echo(f"AVISO: recorte parcial, faltam {len(m.partes_faltando)} partes ({', '.join(m.partes_faltando)})")
    if m.linhas_rejeitadas:
        typer.echo(f"AVISO: linhas ilegíveis que ficaram de fora (antes do filtro de UF): {m.linhas_rejeitadas}")


@cnpj_app.command("secundarios")
def cnpj_secundarios(
    dry_run: bool = typer.Option(False, "--dry-run", help="Só conta; não grava"),
) -> None:
    """Completa os CNAEs secundários dos registros do CNPJ já gravados, pelo recorte local (sem rede, sem custo).
    Servem só para o selo "categoria a conferir" (D-055). Faça um backup do banco antes."""
    from radar_leads.sources.cnpj_receita.secundarios import completar_secundarios

    cfg = _cfg()
    with _uma_busca_por_vez(cfg, "comando cnpj secundarios", dry_run):
        con = _con(cfg)
        try:
            r = completar_secundarios(con, cfg.data_dir, dry_run=dry_run)
        except (FileNotFoundError, ImportError) as e:
            typer.echo(f"erro: {e}", err=True)
            raise typer.Exit(2) from e
        finally:
            con.close()
    acao = "seriam completados" if dry_run else "completados"
    typer.echo(f"registros do CNPJ sem o campo: {r.sem_campo} · {acao}: {r.achados} "
               f"({r.com_secundario} com algum CNAE secundário) · fora do recorte {r.recorte or '-'}: "
               f"{r.nao_achados}")


# ---- spikes de fontes com chave ----------------------------------------------------

def _spike_ctx(cfg: Config, fonte: str, chave: str):
    from radar_leads.config import get_secret
    from radar_leads.http import HttpClient
    from radar_leads.quota import QuotaGuard, QuotaLedger
    from radar_leads.sources.base import SourceContext

    if not cfg.fonte_ligada(fonte):
        typer.echo(f"erro: {fonte} está desligada (fontes.{fonte}.enabled)", err=True)
        raise typer.Exit(2)
    if not get_secret(chave):
        typer.echo(f"erro: {chave} ausente no .env", err=True)
        raise typer.Exit(2)
    con = _con(cfg)
    http = HttpClient(cfg.user_agent, timeout=cfg.http.timeout_s, tentativas=cfg.http.tentativas)
    guard = QuotaGuard(QuotaLedger(con), cfg.cotas)
    return con, http, guard, SourceContext(cfg, http, guard)


def _falha_spike(e: Exception) -> typer.Exit:
    from radar_leads.http import RobotsBlocked
    from radar_leads.quota import QuotaExceeded, QuotaNotConfigured
    from radar_leads.sources.erros import ApiError

    if isinstance(e, ApiError):
        tipo = e.tipo
    elif isinstance(e, QuotaExceeded | QuotaNotConfigured):
        tipo = "cota (guard local)"
    elif isinstance(e, RobotsBlocked):
        tipo = "robots.txt"
    else:
        tipo = "outro"
    typer.echo(f"ERRO [{tipo}]: {e}", err=True)
    return typer.Exit(3)


def _mostrar_cota(guard, fonte: str) -> None:
    for st in guard.status(fonte):
        typer.echo(f"  ledger {fonte}: {st.consumido:g} {st.unidade}/{st.periodo} de teto {st.teto_efetivo:g} "
                   f"(limite {st.limite:g}), saldo {st.saldo:g}")


def _pct(n: int, total: int) -> str:
    return f"{(100 * n / total):.0f}%" if total else "-"


def _salvar_spike(cfg: Config, nome: str, dados: object) -> Path:
    import json

    pasta = cfg.data_dir / "spikes"
    pasta.mkdir(parents=True, exist_ok=True)
    destino = pasta / f"{nome}_{datetime.now():%Y%m%d_%H%M%S}.json"
    destino.write_text(json.dumps(dados, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return destino


def _resumo_raws(raws, campo_cats: str) -> dict:
    from collections import Counter

    n = len(raws)
    cats_fonte: Counter[str] = Counter(c for r in raws for c in (r.payload_resumido.get(campo_cats) or [])[:1])
    return {
        "resultados": n,
        "com_telefone": sum(1 for r in raws if r.telefones),
        "com_site": sum(1 for r in raws if r.site_url),
        "com_email": sum(1 for r in raws if r.emails),
        "fora_da_cidade": sum(1 for r in raws if r.payload_resumido.get("fora_da_cidade")),
        "redes_franquias": sum(1 for r in raws if r.payload_resumido.get("redes_fsq")),
        "categoria_principal_fonte": dict(cats_fonte.most_common(10)),
        "nossa_categoria": dict(Counter(r.categoria or "-" for r in raws)),
        "amostra": [{"nome": r.nome, "categorias": (r.payload_resumido.get(campo_cats) or [])[:2],
                     "cidade": r.cidade, "tel": bool(r.telefones), "site": r.site_url} for r in raws],
    }


@spike_app.command("foursquare")
def spike_foursquare(
    cidade: list[str] = typer.Option(..., "--cidade", help="Repita para várias cidades"),
    uf: str = typer.Option("RJ", help="UF das cidades"),
    max_resultados: int = typer.Option(20, "--max", help="Máximo por cidade, dividido entre as categorias"),
) -> None:
    """Spike da Foursquare Places API (só campos Pro): cobertura por cidade."""
    from radar_leads.models import SearchQuery
    from radar_leads.sources.foursquare import FoursquareSource

    cfg = _cfg()
    con, http, guard, ctx = _spike_ctx(cfg, "foursquare", "FOURSQUARE_API_KEY")
    src = FoursquareSource(ctx)
    saida: dict[str, object] = {}
    try:
        for c in cidade:
            q = SearchQuery(cidade=c, regiao=uf, categorias=list(cfg.busca.categorias))
            typer.echo(f"== {c}/{uf}: até {max_resultados} resultados em {len(q.categorias)} buscas ==")
            try:
                raws = list(src.discover(q, max_resultados=max_resultados))
            except Exception as e:
                saida[c] = {"erro": str(e)}
                raise _falha_spike(e) from e
            r = _resumo_raws(raws, "categorias_fsq")
            saida[c] = r
            n = r["resultados"]
            typer.echo(f"  resultados {n} · telefone {_pct(r['com_telefone'], n)} · site {_pct(r['com_site'], n)}"
                       f" · e-mail {_pct(r['com_email'], n)} · fora da cidade {r['fora_da_cidade']}"
                       f" · com rede/franquia {r['redes_franquias']}")
            typer.echo(f"  categoria Foursquare: {r['categoria_principal_fonte']}")
            for a in r["amostra"][:8]:
                typer.echo(f"    - {a['nome']} | {', '.join(a['categorias'])} | {a['cidade']}"
                           f" | tel={'sim' if a['tel'] else 'não'} | site={a['site'] or '-'}")
    finally:
        typer.echo(f"chamadas feitas: {src.chamadas}")
        _mostrar_cota(guard, "foursquare")
        if saida:
            typer.echo(f"resumo salvo em {_salvar_spike(cfg, 'foursquare', saida)}")
        http.close()
        con.close()


@spike_app.command("apify")
def spike_apify(
    cidade: str = typer.Option("Rio Bonito", help="Cidade"),
    uf: str = typer.Option("RJ", help="UF"),
    busca: list[str] = typer.Option(["barbearia", "restaurante"], "--busca", help="Termos (repita a opção)"),
    max_por_busca: int = typer.Option(5, "--max-por-busca", help="Lugares por termo"),
    so_estimar: bool = typer.Option(False, "--so-estimar", help="Só mostra o custo estimado; não roda"),
    aprovar: bool = typer.Option(False, "--aprovar", help="OK explícito quando a estimativa passa do limite"),
) -> None:
    """Uma execução mínima do Google Maps Scraper no Apify, com custo estimado antes."""
    from radar_leads.models import SearchQuery
    from radar_leads.sources.apify_gmaps import ApifyGoogleMapsSource, item_para_raw

    cfg = _cfg()
    con, http, guard, ctx = _spike_ctx(cfg, "apify", "APIFY_TOKEN")
    src = ApifyGoogleMapsSource(ctx)
    local = f"{cidade}, {uf}, Brasil"
    lugares = len(busca) * max_por_busca
    try:
        est = src.estimar(lugares)
        typer.echo(f"actor {src.actor} · eventos de preço (maior faixa, US$): "
                   + ", ".join(f"{k}={v:g}" for k, v in sorted(est.eventos.items())))
        typer.echo(f"estimativa para {lugares} lugares: US$ {est.usd:.4f} "
                   f"(start {est.preco_start:g} + {lugares} x {est.evento_lugar} {est.preco_lugar:g})")
        conta = src.limites_conta()
        typer.echo(f"conta Apify: uso do mês US$ {conta['uso_mes_usd']} de US$ {conta['max_mes_usd']}")
        teto = min(src.teto_execucao, guard.remaining("apify", "usd"))
        typer.echo(f"teto desta execução (maxTotalChargeUsd): US$ {teto:.2f}"
                   f" · aprovação exigida acima de US$ {src.aprovar_acima:.2f}")
        if so_estimar:
            return
        if est.usd > src.aprovar_acima and not aprovar:
            typer.echo("parado: estimativa acima do limite de aprovação; rode de novo com --aprovar se concordar")
            raise typer.Exit(4)
        exe = src.executar(list(busca), local, max_por_busca, aprovado=aprovar, estimativa=est)
        q = SearchQuery(cidade=cidade, regiao=uf, categorias=list(cfg.busca.categorias))
        raws = [r for it in exe.itens if (r := item_para_raw(it, q, None, cfg))]
        resumo = _resumo_raws(raws, "categorias_gmaps")
        campos = sorted({k for it in exe.itens for k, v in it.items() if v not in (None, "", [], {})})
        n = resumo["resultados"]
        typer.echo(f"execução {exe.run_id}: {exe.status} · custo real US$ {exe.custo_usd}"
                   f" · eventos {exe.eventos_cobrados}")
        typer.echo(f"  itens {n} · telefone {_pct(resumo['com_telefone'], n)} · site {_pct(resumo['com_site'], n)}")
        typer.echo(f"  campos presentes: {', '.join(campos)}")
        for a in resumo["amostra"]:
            typer.echo(f"    - {a['nome']} | {', '.join(a['categorias'])} | {a['cidade']}"
                       f" | tel={'sim' if a['tel'] else 'não'} | site={a['site'] or '-'}")
        dados = {"execucao": exe.run_id, "custo_usd": exe.custo_usd, "eventos": exe.eventos_cobrados,
                 "campos": campos, **resumo}
        typer.echo(f"resumo salvo em {_salvar_spike(cfg, 'apify', dados)}")
    except typer.Exit:
        raise
    except Exception as e:
        raise _falha_spike(e) from e
    finally:
        _mostrar_cota(guard, "apify")
        http.close()
        con.close()


@app.command()
def pagespeed(
    dry_run: bool = typer.Option(False, "--dry-run", help="Só mostra a fila; não chama a API"),
) -> None:
    """Mede no celular (PageSpeed) o site próprio dos leads do topo (D-046), sem rodar o pipeline. Não mexe na nota."""
    from radar_leads.http import HttpClient
    from radar_leads.inspection.pagespeed import medir_topo, resumo_do_passo
    from radar_leads.quota import QuotaGuard, QuotaLedger

    cfg = _cfg()
    if not cfg.fonte_ligada("pagespeed"):
        typer.echo("erro: pagespeed está desligada (fontes.pagespeed.enabled)", err=True)
        raise typer.Exit(2)
    con = _con(cfg)
    http = HttpClient(cfg.user_agent, timeout=cfg.http.timeout_s, tentativas=cfg.http.tentativas)
    guard = QuotaGuard(QuotaLedger(con), cfg.cotas)
    try:
        res = medir_topo(con, cfg, http, guard, dry_run=dry_run)
        for a in res.com_site:
            estado = "na fila" if a in res.fila else "medido há pouco"
            typer.echo(f"  {a.posicao}º {a.nome} · {estado}")
        for a, motivo in res.falhas:
            typer.echo(f"  falhou: {a.nome} · {motivo}")
        typer.echo(("PRÉVIA: " if dry_run else "") + resumo_do_passo(res, int(cfg.fonte("pagespeed").get(
            "remedir_apos_dias", 30))))
        if not dry_run:
            _mostrar_cota(guard, "pagespeed")
    finally:
        http.close()
        con.close()


@spike_app.command("pagespeed")
def spike_pagespeed(
    url: str = typer.Argument(..., help="URL a analisar"),
    estrategia: str = typer.Option("mobile", help="mobile | desktop"),
) -> None:
    """Uma análise do PageSpeed Insights (Lighthouse) para uma URL."""
    from radar_leads.inspection.pagespeed import PageSpeedClient

    cfg = _cfg()
    con, http, guard, _ = _spike_ctx(cfg, "pagespeed", "PAGESPEED_API_KEY")
    try:
        res = PageSpeedClient(http, cfg, guard).analisar(url, estrategia)
        typer.echo(f"{res['url_final']} · {res['estrategia']}")
        typer.echo("  notas: " + ", ".join(f"{k} {v}" for k, v in res["notas"].items()))
        for k, m in res["metricas"].items():
            typer.echo(f"  {k}: {m['valor']}")
        typer.echo(f"  dados de campo (CrUX): {res['dados_de_campo'] or 'sem dados'}")
        if res["erro_lighthouse"]:
            typer.echo(f"  erro do Lighthouse: {res['erro_lighthouse']}")
        typer.echo(f"resumo salvo em {_salvar_spike(cfg, 'pagespeed', res)}")
    except Exception as e:
        raise _falha_spike(e) from e
    finally:
        _mostrar_cota(guard, "pagespeed")
        http.close()
        con.close()


if __name__ == "__main__":  # pragma: no cover
    app()
