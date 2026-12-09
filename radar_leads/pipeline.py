"""Orquestração do run: discover -> normaliza/dedupe -> inspeciona -> pontua -> relatório.

Erros são isolados por fonte e por lead: uma falha não derruba o run (fica em runs.erros).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from radar_leads.config import CidadeCfg, Config
from radar_leads.db import apply_migrations, connect
from radar_leads.db.connection import transaction
from radar_leads.db.repo import Repo
from radar_leads.http import HttpClient, RobotsBlocked
from radar_leads.ingest import ingest
from radar_leads.inspection.classify import FONTES_SITE_CONFIAVEL, nao_e_site_proprio
from radar_leads.inspection.crawler import SiteInspector
from radar_leads.models import InspectionResult, SearchQuery, resolver_aberta_desde
from radar_leads.normalize.address import dominio_email, email_corporativo, email_de_contador, host, normalizar_cidade
from radar_leads.normalize.phone import is_celular_br
from radar_leads.paises import FONTES_SO_NO_BRASIL, fonte_roda_no_pais, normalizar_pais
from radar_leads.quota import QuotaExceeded, QuotaGuard, QuotaLedger, QuotaNotConfigured
from radar_leads.scoring import pontuar, sinais_de
from radar_leads.sources.base import Source, SourceContext, build_sources, nomes_de_fontes

log = logging.getLogger(__name__)
Out = Callable[[str], None]


@dataclass
class RunOptions:
    cidade: str | None = None
    uf: str | None = None
    categoria: str | None = None
    categorias: list[str] | None = None  # várias categorias numa busca (o painel); vale por cima de `categoria`
    fonte: str | None = None
    dry_run: bool = False
    gerar_relatorio: bool | None = None  # None = segue config
    aberta_desde: str | None = None  # "AAAA-MM-DD" ou "N meses"; só o cnpj_receita usa (D-022)
    origem: str | None = None  # ex.: "recasar" (refaz o casamento com dados já pagos, sem consultar a fonte)
    pais: str | None = None  # ISO de 2 letras (D-048); None = busca.pais (BR)


@dataclass
class RunResult:
    run_id: int | None = None
    novos: int = 0
    atualizados: int = 0
    por_fonte: dict[str, dict[str, int]] = field(default_factory=dict)
    inspecionados: int = 0
    pontuados: int = 0
    pagespeed: int = 0  # sites medidos no PageSpeed neste run (D-046)
    erros: list[dict[str, Any]] = field(default_factory=list)
    relatorio: str | None = None
    plano: dict[str, Any] | None = None


def montar_queries(cfg: Config, opts: RunOptions) -> list[tuple[SearchQuery, CidadeCfg]]:
    categorias = (list(opts.categorias) if opts.categorias
                  else [opts.categoria] if opts.categoria else list(cfg.busca.categorias))
    for c in categorias:
        if c not in cfg.categorias:
            raise ValueError(f"categoria desconhecida: {c} (opções: {', '.join(cfg.categorias)})")
    pais = normalizar_pais(opts.pais) if opts.pais else None  # D-048: "uk" -> GB; código inválido para aqui
    if opts.cidade:
        cid = next((c for c in cfg.cidades_conhecidas if normalizar_cidade(c.nome) == normalizar_cidade(opts.cidade)
                    and (not opts.uf or (c.uf or "").upper() == opts.uf.upper())
                    and (pais is None or normalizar_pais(c.pais, cfg.busca.pais) == pais)), None)
        cidades = [cid or CidadeCfg(nome=opts.cidade, uf=opts.uf, pais=pais or cfg.busca.pais)]
    else:
        cidades = [c for c in cfg.busca.cidades if pais is None or normalizar_pais(c.pais, cfg.busca.pais) == pais]
        if not cidades:
            raise ValueError(f"nenhuma cidade de busca.cidades em {pais}; informe --cidade")
    regiao_tel = cfg.busca.regiao_telefone
    desde = resolver_aberta_desde(opts.aberta_desde)  # valor inválido para aqui, antes de qualquer consulta
    queries = []
    for c in cidades:
        p = normalizar_pais(c.pais, cfg.busca.pais)
        queries.append((SearchQuery(cidade=c.nome, regiao=c.uf, pais=p, categorias=categorias,
                                    regiao_telefone=regiao_tel if p == "BR" else p, aberta_desde=desde), c))
    so_br = nomes_de_fontes(opts.fonte) & FONTES_SO_NO_BRASIL
    if so_br and all(q.pais != "BR" for q, _ in queries):
        raise ValueError(f"{', '.join(sorted(so_br))} só roda no Brasil (CNPJ é brasileiro); fora do Brasil use "
                         f"{', '.join(cfg.busca.fontes_fora_do_br)}")
    return queries


def roda_no_pais(cfg: Config, opts: RunOptions, nome: str, q: SearchQuery) -> bool:
    """A fonte roda nesta consulta? Fora do Brasil: as padrão de lá ou as pedidas, nunca o CNPJ (D-048)."""
    return fonte_roda_no_pais(nome, q.pais, nomes_de_fontes(opts.fonte), cfg.busca.fontes_fora_do_br)


def _http(cfg: Config) -> HttpClient:
    si = cfg.fonte("site_inspector")
    return HttpClient(
        cfg.user_agent,
        timeout=float(si.get("timeout_s", cfg.http.timeout_s)),
        tentativas=cfg.http.tentativas,
        intervalo_por_dominio=float(si.get("intervalo_por_dominio_s", 2.0)),
        max_bytes=int(si.get("max_bytes", 1_500_000)),
    )


def _abrir_db(cfg: Config) -> sqlite3.Connection:
    con = connect(cfg.db_path)
    apply_migrations(con)
    return con


def _erro(etapa: str, alvo: str, e: BaseException) -> dict[str, Any]:
    return {"etapa": etapa, "alvo": alvo, "tipo": type(e).__name__, "msg": str(e)[:300]}


# ---- dry-run -------------------------------------------------------------------

def plano(cfg: Config, opts: RunOptions, out: Out = print) -> dict[str, Any]:
    """Mostra fontes, consultas e consumo projetado de cota. Sem escrita e sem execução paga; a única rede são
    consultas grátis que a fonte faz para estimar custo (ex.: tabela de preços do Apify)."""
    queries = montar_queries(cfg, opts)
    con = None
    if cfg.db_path.exists():
        con = sqlite3.connect(f"file:{cfg.db_path.as_posix()}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
    mem = connect(":memory:")
    apply_migrations(mem)
    ledger = QuotaLedger(con or mem)
    guard = QuotaGuard(ledger, cfg.cotas)
    http = _http(cfg)
    try:
        ctx = SourceContext(cfg=cfg, http=http, guard=guard)
        fontes = build_sources(ctx, somente=opts.fonte)
        resumo: dict[str, Any] = {"queries": [q.model_dump() for q, _ in queries], "fontes": {}}
        out("DRY-RUN: nenhuma escrita no banco e nenhuma execução paga "
            "(só consultas grátis de preço/limite quando a fonte é paga).")
        for q, _ in queries:
            pcfg = cfg.pais(q.pais)
            perfil, pp = cfg.perfil_privacidade(q.pais)
            out(f"- cidade: {q.cidade}/{q.regiao or '-'} ({q.pais}) | idioma: {pcfg.idioma} | privacidade: "
                f"{pp.rotulo if pp else perfil} | categorias: {', '.join(q.categorias)}")
            if q.pais != "BR":
                fora = [s.name for s in fontes if not roda_no_pais(cfg, opts, s.name, q)]
                out(f"    fontes fora do Brasil: {', '.join(s.name for s in fontes if s.name not in fora) or 'nenhuma'}"
                    + (f" (não rodam em {q.pais}: {', '.join(fora)})" if fora else ""))
        for src in fontes:
            alvo = [(q, c) for q, c in queries if roda_no_pais(cfg, opts, src.name, q)]
            proj = [src.plano(q) for q, _ in alvo]
            resumo["fontes"][src.name] = proj
            if not alvo:
                continue
            for (q, _), pl in zip(alvo, proj, strict=True):
                out(f"- fonte {src.name} ({q.cidade}):")
                for k, v in pl.items():
                    if isinstance(v, list):
                        out(f"    {k}:")
                        for x in v:
                            out(f"      - {x}")
                    else:
                        out(f"    {k}: {v}")
            if cfg.fonte(src.name).get("respeitar_robots_txt"):
                out("    robots.txt da API é checado na execução; se bloquear, a fonte fica de fora (D-007)")
            for st in guard.status(src.name):
                out(f"    cota {st.unidade}/{st.periodo}: consumido {st.consumido:g} de teto {st.teto_efetivo:g} "
                    f"(limite {st.limite:g}), saldo {st.saldo:g}")
        if cfg.fonte_ligada("site_inspector"):
            si = cfg.fonte("site_inspector")
            max_insp = cfg.app.max_inspecoes_por_run
            paginas = max_insp * (1 + int(si.get("paginas_internas", 3)))
            pend = 0
            if con is not None:
                pend = len(Repo(con).businesses_to_inspect(max_insp, int(si.get("reinspecionar_apos_dias", 30))))
            out(f"- site_inspector: até {max_insp} sites por run (pendentes agora: {pend}), "
                f"no máximo {paginas} páginas")
            for st in guard.status("site_inspector"):
                out(f"    cota {st.unidade}/{st.periodo}: saldo {st.saldo:g} de teto {st.teto_efetivo:g}")
        if not fontes:
            out("- nenhuma fonte de descoberta ativa (veja os avisos acima / no log)")
        return resumo
    finally:
        http.close()
        mem.close()
        if con is not None:
            con.close()


# ---- run -----------------------------------------------------------------------

def _contatos_proprios(repo: Repo, bid: int, min_comp: int) -> tuple[list[str], list[str]]:
    """E-mails e telefones do próprio negócio: sem os compartilhados (D-010; de MEI/EI em quem não é, D-044) e sem
    e-mail de contador (D-028)."""
    contatos = repo.contacts(bid)
    emails = [c["valor"] for c in contatos if c["tipo"] == "email" and not email_de_contador(c["valor"])
              and not repo.contato_compartilhado("email", c["valor"], bid, min_comp)]
    tels = [c["valor"] for c in contatos if c["tipo"] == "telefone"
            and not repo.contato_compartilhado("telefone", c["valor"], bid, min_comp)]
    return emails, tels


def _palpite_invalido(url_adivinhada: str | None, emails: list[str]) -> bool:
    """A URL testada veio de um domínio de e-mail que a regra atual não usaria mais como palpite de site."""
    return host(url_adivinhada) not in {dominio_email(e) for e in emails if email_corporativo(e)}


def _reavaliar(repo: Repo, ids: set[int], cidade_n: str | None, ja: set[int]) -> list[dict[str, Any]]:
    """Negócios que receberam dados novos de uma fonte do Google Maps neste run (site, telefone ou a própria
    ausência de site): a inspeção anterior não sabia disso."""
    out = []
    for bid in sorted(ids - ja):
        b = repo.get_business(bid)
        if b and b.get("cidade_normalizada") == cidade_n:
            out.append(b)
    return out


def _plataforma_como_site(repo: Repo, cidade_n: str | None) -> list[dict[str, Any]]:
    """Inspeções antigas que trataram rede, Linktree ou agenda online como site (regra D-033): refaz."""
    out = []
    for b in repo.businesses_com_site_inspecionado(cidade_n):
        if nao_e_site_proprio(b["url_inspecionada"]) or nao_e_site_proprio(b.get("site_url")):
            out.append(b)
    return out


def _aplicar_inspecao(repo: Repo, bid: int, r: InspectionResult) -> None:
    repo.add_inspection(bid, r)
    for e in r.emails:
        repo.add_contact(bid, "email", e, "site_inspector")
    for t in r.telefones:
        repo.add_contact(bid, "telefone", t, "site_inspector", is_celular_br(t))
    if r.whatsapp and r.whatsapp_origem == "wa_me":
        repo.add_contact(bid, "telefone", r.whatsapp, "site_inspector", True)
        repo.add_contact(bid, "whatsapp", r.whatsapp, "site_inspector", True)
    b = repo.get_business(bid) or {}
    upd: dict[str, Any] = {}
    redes = dict(b.get("redes") or {})
    novas = {k: v for k, v in r.redes.items() if k not in redes and k != "whatsapp"}
    if novas:
        upd["redes"] = {**redes, **novas}
    if not b.get("site_url") and r.classe_site in ("site_real", "construtor_gratuito") and r.url_final:
        upd["site_url"] = r.url_final
    if upd:
        origem = dict(b.get("origem_campos") or {})
        for k in upd:
            origem[k] = "site_inspector"
        repo.update_business(bid, upd, origem)


def repontuar(repo: Repo, cfg: Config, ids: Iterable[int], run_id: int | None) -> int:
    """Refaz a nota com a versão atual do config. Grava só quando muda a nota, a versão ou o detalhamento (a tabela
    scores só cresce: as notas antigas ficam para comparar). Devolve quantas gravou."""
    n = 0
    for bid in sorted(ids):
        b = repo.get_business(bid)
        if b is None:
            continue
        s = pontuar(sinais_de(b, repo.latest_inspection(bid), repo.source_payloads(bid)), cfg)
        ult = repo.latest_score(bid)
        if ult and ult["versao_config"] == s.versao and ult["score"] == s.score and ult["breakdown"] == s.breakdown:
            continue
        repo.add_score(bid, s, run_id)
        n += 1
    return n


def executar(cfg: Config, opts: RunOptions, *, http: HttpClient | None = None,
             con: sqlite3.Connection | None = None, out: Out = print,
             fontes: Callable[[SourceContext], list[Source]] | None = None) -> RunResult:
    """`fontes`: fontes prontas no lugar das do config (ex.: reprocessar registros já pagos, sem rede)."""
    if opts.dry_run:
        return RunResult(plano=plano(cfg, opts, out))

    queries = montar_queries(cfg, opts)
    proprio_con = con is None
    con = con or _abrir_db(cfg)
    proprio_http = http is None
    http = http or _http(cfg)
    repo = Repo(con)
    res = RunResult()
    try:
        res.run_id = repo.start_run({k: v for k, v in opts.__dict__.items() if v is not None})
        guard = QuotaGuard(QuotaLedger(con), cfg.cotas, run_id=res.run_id)
        ctx = SourceContext(cfg=cfg, http=http, guard=guard)
        fontes_run = fontes(ctx) if fontes else build_sources(ctx, somente=opts.fonte)
        tocados: set[int] = set()
        do_maps: set[int] = set()  # tocados por fonte do Google Maps: refaz a inspeção (site/ausência confiável)
        limite_novos = cfg.app.max_novos_por_run
        with transaction(con):  # nomes já gravados com a regra atual antes de casar os novos (D-043)
            for cidade_n in {normalizar_cidade(q.cidade) for q, _ in queries}:
                repo.renormalizar_nomes(cidade_n)

        # 1) descoberta + ingestão
        for src in fontes_run:
            st = res.por_fonte.setdefault(src.name, {"lidos": 0, "novos": 0, "mesclados": 0})
            camadas = {"cnpj": "por_cnpj", "telefone": "por_telefone", "nome_cidade": "por_nome"}
            for q, cid in queries:
                if res.novos >= limite_novos:
                    break
                if not roda_no_pais(cfg, opts, src.name, q):  # D-048: o CNPJ nunca roda fora do Brasil
                    continue
                antes = dict(st)
                out(f"{src.name}: buscando em {q.cidade}...")
                try:
                    for raw in src.discover(q):
                        st["lidos"] += 1
                        try:
                            with transaction(con):
                                r = ingest(repo, raw, cfg.dedupe, regiao_telefone=q.regiao_telefone, ddd_padrao=cid.ddd)
                        except Exception as e:  # registro ruim não derruba a fonte
                            log.exception("falha ao ingerir registro", extra={"fonte": src.name})
                            res.erros.append(_erro("ingest", f"{src.name}:{raw.id_externo}", e))
                            continue
                        if r.candidato:  # nome parecido abaixo do limiar de aplicar: nada mudou no cadastro
                            st["candidatos"] = st.get("candidatos", 0) + 1
                            continue
                        if r.camada in camadas:
                            st[camadas[r.camada]] = st.get(camadas[r.camada], 0) + 1
                        tocados.add(r.business_id)
                        if src.name in FONTES_SITE_CONFIAVEL:
                            do_maps.add(r.business_id)
                        if r.novo:
                            res.novos += 1
                            st["novos"] += 1
                        else:
                            res.atualizados += 1
                            st["mesclados"] += 1
                        if res.novos >= limite_novos:
                            out(f"limite de {limite_novos} negócios novos por run atingido")
                            break
                except (QuotaExceeded, QuotaNotConfigured, RobotsBlocked) as e:
                    log.warning("fonte interrompida: %s", e, extra={"fonte": src.name})
                    out(f"[{src.name}] interrompida: {e}")
                    res.erros.append(_erro("discover", src.name, e))
                except Exception as e:
                    log.exception("fonte falhou", extra={"fonte": src.name})
                    out(f"[{src.name}] falhou: {type(e).__name__}: {str(e)[:200]}")
                    res.erros.append(_erro("discover", src.name, e))
                out(f"{src.name} em {q.cidade}: {st['lidos'] - antes['lidos']} lidos, "
                    f"{st['novos'] - antes['novos']} novos, {st['mesclados'] - antes['mesclados']} juntados")
        n_cand = sum(st.get("candidatos", 0) for st in res.por_fonte.values())
        if n_cand:
            out(f"{n_cand} registro(s) parecido(s) com negócios do banco ficaram como candidatos para conferência, "
                "sem aplicar site, telefone nem redes (D-035, D-037)")
        if tocados:
            with transaction(con):
                repo.recompute_primary_contacts(cfg.dedupe.telefone_compartilhado_min, tocados)

        # 2) inspeção de sites
        cidades = [normalizar_cidade(q.cidade) for q, _ in queries]
        regiao_por_cidade = {normalizar_cidade(q.cidade): q.regiao_telefone for q, _ in queries}
        if cfg.fonte_ligada("site_inspector"):
            si = cfg.fonte("site_inspector")
            min_comp = cfg.dedupe.telefone_compartilhado_min
            restante = cfg.app.max_inspecoes_por_run
            for cidade_n in cidades:
                # telefone sem DDI achado no site é lido com a região do país da cidade (D-048)
                inspector = SiteInspector(http, si, guard=guard, regiao_telefone=regiao_por_cidade[cidade_n])
                # palpites de site que a regra atual não faria mais (domínio digitado errado, de contador): refaz
                refazer = [b for b in repo.businesses_com_site_adivinhado(cidade_n)
                           if _palpite_invalido(b["url_adivinhada"], _contatos_proprios(repo, b["id"], min_comp)[0])]
                ja = {b["id"] for b in refazer}
                plataformas = [b for b in _plataforma_como_site(repo, cidade_n) if b["id"] not in ja]
                ja |= {b["id"] for b in plataformas}
                novos_dados = _reavaliar(repo, do_maps, cidade_n, ja)
                if plataformas:
                    out(f"reinspecionando {len(plataformas)} negócios cuja inspeção tratou rede ou agenda online "
                        "como site")
                if novos_dados:
                    out(f"reinspecionando {len(novos_dados)} negócios com dados novos do Google Maps")
                refazer = [*refazer, *plataformas, *novos_dados]
                alvos = refazer[:restante]
                if len(alvos) < restante:
                    ids_ja = {b["id"] for b in alvos}
                    alvos += [b for b in repo.businesses_to_inspect(restante - len(alvos),
                                                                    int(si.get("reinspecionar_apos_dias", 30)),
                                                                    cidade_n) if b["id"] not in ids_ja]
                n_palpites = len(refazer) - len(plataformas) - len(novos_dados)
                if n_palpites:
                    out(f"reinspecionando {n_palpites} sites adivinhados por e-mail que a regra atual descarta")
                if alvos:
                    out(f"inspeção de sites ({cidade_n}): {len(alvos)} na fila")
                for i, b in enumerate(alvos, 1):
                    if i > 1 and (i - 1) % 10 == 0:
                        out(f"  {i - 1} de {len(alvos)} sites inspecionados")
                    emails, tels = _contatos_proprios(repo, b["id"], min_comp)
                    try:
                        r = inspector.inspecionar(site_url=b.get("site_url"), emails=emails, telefones=tels,
                                                  redes=b.get("redes") or {}, fontes=set(repo.sources_of(b["id"])))
                    except QuotaExceeded as e:
                        out(f"[site_inspector] cota atingida: {e}")
                        res.erros.append(_erro("inspect", "site_inspector", e))
                        break
                    except Exception as e:
                        log.exception("inspeção falhou", extra={"business_id": b["id"]})
                        res.erros.append(_erro("inspect", str(b["id"]), e))
                        continue
                    with transaction(con):
                        _aplicar_inspecao(repo, b["id"], r)
                    tocados.add(b["id"])
                    res.inspecionados += 1
                restante = cfg.app.max_inspecoes_por_run - res.inspecionados
                if restante <= 0:
                    break
            if tocados:
                with transaction(con):
                    repo.recompute_primary_contacts(min_comp, tocados)

        # 3) scoring (grava só quando muda o score ou a versão)
        ids = {i for c in cidades for i in repo.all_business_ids(c)} | tocados
        with transaction(con):
            # contato principal de toda a cidade: regra nova (ex.: e-mail de contador, D-028) vale sem re-ingestão
            repo.recompute_primary_contacts(cfg.dedupe.telefone_compartilhado_min, ids)
            res.pontuados += repontuar(repo, cfg, ids, res.run_id)
        out(f"notas: {res.pontuados} gravadas ({len(ids)} negócios conferidos)")

        # 3b) PageSpeed (D-046): celular do site próprio dos leads do topo. Alimenta a reforma do site; a nota não muda
        if cfg.fonte_ligada("pagespeed"):
            from radar_leads.inspection.pagespeed import medir_topo, resumo_do_passo

            try:
                ps = medir_topo(con, cfg, http, guard)
                res.pagespeed = len(ps.medidos)
                out(resumo_do_passo(ps, int(cfg.fonte("pagespeed").get("remedir_apos_dias", 30))))
            except Exception as e:
                log.exception("PageSpeed falhou")
                res.erros.append(_erro("pagespeed", "pagespeed", e))

        # 4) relatório
        gerar = cfg.relatorio.gerar_no_run if opts.gerar_relatorio is None else opts.gerar_relatorio
        if gerar:
            try:
                from radar_leads.report.builder import gerar_relatorio

                html, _md, sel = gerar_relatorio(con, cfg)
                res.relatorio = str(html)
                out(f"relatório: {html} ({len(sel.leads)} leads)")
            except Exception as e:
                log.exception("falha ao gerar relatório")
                res.erros.append(_erro("report", "builder", e))

        repo.finish_run(res.run_id, {
            "novos": res.novos, "atualizados": res.atualizados, "por_fonte": res.por_fonte,
            "inspecionados": res.inspecionados, "pontuados": res.pontuados, "pagespeed": res.pagespeed,
            "relatorio": res.relatorio,
        }, res.erros)
        return res
    finally:
        if proprio_http:
            http.close()
        if proprio_con:
            con.close()
