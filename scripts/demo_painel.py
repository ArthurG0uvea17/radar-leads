"""Painel de demonstração com dados 100% fictícios, numa pasta temporária apagada ao sair (D-051).

Tudo é inventado: nomes de negócio, "Cidade Exemplo", domínios `.example` (reservados pela RFC 2606), celulares
(21) 90000-00xx, telefone dos EUA na faixa 555-01xx e de Londres na faixa 020 7946 0xxx (reservadas para ficção) e os
CNPJs de exemplo 11.222.333/0001-81 e 11.444.777/0001-61. Não lê o banco nem o config.local.yaml e não usa a rede:
a Nova busca e a decisão de candidato usam versões de demonstração, e o Apify fica desligado.

    .venv\\Scripts\\python.exe scripts\\demo_painel.py
    .venv\\Scripts\\python.exe scripts\\demo_painel.py --captura docs\\exemplo\\painel-exemplo.png

A captura usa o Microsoft Edge sem janela (headless), com um perfil temporário, apontado só para o painel local.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

import httpx  # noqa: E402
import uvicorn  # noqa: E402

from radar_leads.candidatos import confirmar, recusar  # noqa: E402
from radar_leads.config import Config, RemetenteCfg, load_config  # noqa: E402
from radar_leads.db import apply_migrations, connect  # noqa: E402
from radar_leads.db.repo import Repo  # noqa: E402
from radar_leads.http import HttpClient  # noqa: E402
from radar_leads.ingest import ingest  # noqa: E402
from radar_leads.models import InspectionResult, RawBusiness  # noqa: E402
from radar_leads.painel.app import criar_app  # noqa: E402
from radar_leads.painel.execucao import Execucoes  # noqa: E402
from radar_leads.painel.seguranca import HOST, exigir_local  # noqa: E402
from radar_leads.pipeline import RunResult  # noqa: E402
from radar_leads.quota import QuotaGuard, QuotaLedger  # noqa: E402
from radar_leads.scoring import pontuar, sinais_de  # noqa: E402

PORTA = 8766
# Nomes dos negócios da Nova busca de demonstração. Números não servem: o dedupe ignora dígitos no nome.
_PALAVRAS = ("Alfa", "Bravo", "Cedro", "Delta", "Eco", "Farol", "Gávea", "Horizonte", "Ipê", "Jasmim", "Kiwi",
             "Lótus", "Mirante", "Nascente", "Oásis", "Pomar", "Quintal", "Riacho", "Sabiá", "Trilha")
CIDADE = {"cidade": "Cidade Exemplo", "regiao": "RJ"}
SITE_LENTO = InspectionResult(classe_site="site_real", url_testada="https://burgerdovale.example/",
                              url_final="http://burgerdovale.example/", http_status=200, ssl=False, mobile=False,
                              tempo_ms=4200, paginas=3)
SITE_BOM = InspectionResult(classe_site="site_real", url_testada="https://aurora-estetica.example/",
                            url_final="https://aurora-estetica.example/", http_status=200, ssl=True, mobile=True,
                            tempo_ms=900, form_contato=True, analytics=["ga4"], paginas=4)

# (registro da fonte, inspeção do site, status no funil)
NEGOCIOS: list[tuple[RawBusiness, InspectionResult, str]] = [
    (RawBusiness(fonte="osm_overpass", id_externo="node/ex-1", nome="Barbearia Navalha Fictícia",
                 categoria="barbearia", telefones=["(21) 90000-0041"], **CIDADE),
     InspectionResult(classe_site="sem_site", confianca="media", whatsapp="+5521900000041",
                      whatsapp_origem="celular_br"), "novo"),
    (RawBusiness(fonte="apify", id_externo="ex-2", nome="Burger do Vale Exemplo", categoria="hamburgueria",
                 emails=["pedidos@burgerdovale.example"], site_url="https://burgerdovale.example",
                 avaliacao=4.6, num_avaliacoes=88, **CIDADE), SITE_LENTO, "revisado"),
    (RawBusiness(fonte="osm_overpass", id_externo="node/ex-3", nome="Oficina Mecânica Ponteiro Exemplo",
                 categoria="oficina_mecanica", emails=["orcamento@ponteiro.example"], **CIDADE),
     InspectionResult(classe_site="sem_site", confianca="media"), "contatado"),
    (RawBusiness(fonte="apify", id_externo="ex-4", nome="Studio Teste Beleza", categoria="salao_beleza",
                 telefones=["(21) 90000-0042"], avaliacao=4.9, num_avaliacoes=41, **CIDADE),
     InspectionResult(classe_site="plataforma_agendamento", url_testada="https://agenda.example/studio-teste",
                      whatsapp="+5521900000042", whatsapp_origem="celular_br"), "novo"),
    (RawBusiness(fonte="osm_overpass", id_externo="node/ex-5", nome="Clínica Estética Aurora Exemplo",
                 categoria="clinica_estetica", emails=["contato@aurora-estetica.example"],
                 site_url="https://aurora-estetica.example", **CIDADE), SITE_BOM, "ignorado"),
    (RawBusiness(fonte="apify", id_externo="ex-6", nome="Cantina Sabor Fictício", categoria="restaurante",
                 telefones=["(21) 90000-0043"], site_url="https://sabor-ficticio.example", avaliacao=4.4,
                 num_avaliacoes=230, **CIDADE),
     InspectionResult(classe_site="site_quebrado", url_testada="https://sabor-ficticio.example/", erro="timeout"),
     "respondeu"),
    (RawBusiness(fonte="apify", id_externo="ex-7", nome="Example Diner", categoria="hamburgueria",
                 cidade="Springfield", regiao="IL", pais="US", telefones=["(217) 555-0142"], avaliacao=4.5,
                 num_avaliacoes=64), InspectionResult(classe_site="sem_site"), "novo"),
    (RawBusiness(fonte="osm_overpass", id_externo="node/ex-8", nome="Example Barbers", categoria="barbearia",
                 cidade="London", pais="GB", telefones=["020 7946 0018"], emails=["hello@examplebarbers.example"]),
     InspectionResult(classe_site="sem_site", confianca="media"), "novo"),
    (RawBusiness(fonte="osm_overpass", id_externo="node/ex-9", nome="Barbería Ejemplo", categoria="barbearia",
                 cidade="Madrid", pais="ES", emails=["hola@barberiaejemplo.example"]),
     InspectionResult(classe_site="sem_site", confianca="media"), "novo"),
]

# Pares para a tela de candidatos: o mesmo nome no CNPJ e no Google Maps, em endereços diferentes.
PARES = [
    ("11222333000181", "Restaurante Exemplo", "restaurante", "Avenida Fictícia, 900, Bairro Um",
     "R. Inventada, 15 - Centro, Cidade Exemplo", "(21) 90000-0031", "https://site-ficticio.example/"),
    ("11444777000161", "Oficina Ficticia Exemplo", "oficina_mecanica", "Estrada Imaginária, 1200, Bairro Dois",
     "R. Três, 3 - Centro, Cidade Exemplo", "(21) 90000-0032", None),
]


# CNAEs dos pares (D-055): o restaurante tem o CNAE principal de lanchonete e ganha o selo "categoria a conferir";
# a oficina tem comércio de vestuário, que é só uma dica no detalhe.
CNAES = {"11222333000181": {"cnae_principal": "5611203", "cnaes_secundarios": ["4723700"]},
         "11444777000161": {"cnae_principal": "4520001", "cnaes_secundarios": ["4530703", "4781400"]}}


def _pontuar(repo: Repo, cfg: Config, bid: int, run_id: int | None) -> None:
    b = repo.get_business(bid) or {}
    repo.add_score(bid, pontuar(sinais_de(b, repo.latest_inspection(bid), repo.source_payloads(bid)), cfg), run_id)


def montar_banco(pasta: Path) -> Config:
    cfg = load_config(RAIZ, local_file="__sem_config_local_na_demo__.yaml",
                      overrides={"app": {"data_dir": str(pasta), "db_path": str(pasta / "radar.db")}})
    for nome in cfg.fontes:  # o Apify (pago) e as fontes de rede ficam desligados
        cfg.fontes[nome]["enabled"] = nome in {"site_inspector", "osm_overpass", "cnpj_receita"}
    cfg.remetente = RemetenteCfg(nome="Fulano Exemplo", marca="Fulano Web", email="contato@fulano.example",
                                 site="https://fulano.example", cidade="Cidade Exemplo",
                                 assinatura_completa="{nome} · {site} · {email}")
    con = connect(cfg.db_path)
    apply_migrations(con)
    repo = Repo(con)
    with con:
        terminal = repo.start_run({"cidade": "Springfield", "uf": "IL", "pais": "US", "categorias": ["hamburgueria"],
                                   "fonte": "apify"})
        painel = repo.start_run({"cidade": "Cidade Exemplo", "uf": "RJ", "pais": "BR",
                                 "categorias": ["barbearia", "restaurante", "oficina_mecanica"],
                                 "fonte": "osm_overpass,cnpj_receita", "origem": "painel"})
        for raw, insp, status in NEGOCIOS:
            run_id = terminal if raw.pais == "US" else painel
            bid = ingest(repo, raw, cfg.dedupe, regiao_telefone=raw.pais).business_id
            repo.add_inspection(bid, insp)
            _pontuar(repo, cfg, bid, run_id)
            if status != "novo":
                repo.set_status(bid, status)
        for cnpj, nome, cat, end_cnpj, end_maps, tel, site in PARES:
            ingest(repo, RawBusiness(fonte="cnpj_receita", id_externo=cnpj, cnpj=cnpj, nome=nome, categoria=cat,
                                     endereco=end_cnpj, tipo_pessoa="pj", payload_resumido=CNAES[cnpj], **CIDADE),
                   cfg.dedupe)
            ingest(repo, RawBusiness(fonte="apify", id_externo=f"maps-{cnpj}", nome=nome, categoria=cat,
                                     endereco=end_maps, telefones=[tel], site_url=site, avaliacao=4.7,
                                     num_avaliacoes=80, **CIDADE), cfg.dedupe)
        for bid in repo.all_business_ids():  # os negócios dos pares ainda sem inspeção e sem nota
            if repo.latest_score(bid) is None:
                repo.add_inspection(bid, InspectionResult(classe_site="sem_site", confianca="baixa"))
                _pontuar(repo, cfg, bid, painel)
        repo.finish_run(terminal, {"novos": 1, "atualizados": 0, "inspecionados": 1, "pontuados": 1,
                                   "por_fonte": {"apify": {"lidos": 1, "novos": 1, "mesclados": 0, "candidatos": 0}}},
                        [])
        repo.finish_run(painel, {"novos": 8, "atualizados": 2, "inspecionados": 8, "pontuados": 8,
                                 "por_fonte": {"osm_overpass": {"lidos": 9, "novos": 5, "mesclados": 1,
                                                                "candidatos": 0},
                                               "cnpj_receita": {"lidos": 4, "novos": 3, "mesclados": 1,
                                                                "candidatos": 2}}},
                        [{"etapa": "inspect", "alvo": "6", "tipo": "Timeout",
                          "msg": "https://sabor-ficticio.example/ demorou mais de 15 s"}])
        guard = QuotaGuard(QuotaLedger(con), cfg.cotas, run_id=painel)
        for _ in range(3):
            with guard.spend("osm_overpass", "requisicoes", 1):
                pass
        with guard.spend("site_inspector", "paginas", 11):
            pass
        with guard.spend("pagespeed", "requisicoes", 1, nota="mobile https://burgerdovale.example/"):
            pass
    con.close()
    return cfg


# ---- Nova busca e candidatos de demonstração (sem rede) ----------------------------------------------------------

def plano_demo(cfg_run: Config, opts: Any, out: Callable[[str], None]) -> dict[str, Any]:
    out("Plano de demonstração: nenhuma consulta à internet e nenhuma execução paga.")
    fontes = opts.fonte.split(",")
    for f in fontes:
        out(f"- fonte {f} ({opts.cidade}): plano da demonstração")
    return {"queries": [], "fontes": {f: [{}] for f in fontes}}


def busca_demo(cfg_run: Config, opts: Any, *, out: Callable[[str], None]) -> RunResult:
    """Grava uma busca e dois negócios fictícios no banco da demonstração, sem rede."""
    fontes = opts.fonte.split(",")
    categorias = list(opts.categorias) or ["barbearia"]
    con = connect(cfg_run.db_path)
    try:
        repo = Repo(con)
        with con:
            rid = repo.start_run({"cidade": opts.cidade, "uf": opts.uf, "pais": opts.pais, "categorias": categorias,
                                  "fonte": opts.fonte, "origem": "painel"})
        for f in fontes:
            out(f"{f}: buscando em {opts.cidade} (demonstração, sem rede)...")
            time.sleep(1.0)
        with con:
            for i, cat in enumerate(categorias[:2], 1):
                palavra = _PALAVRAS[(2 * rid + i) % len(_PALAVRAS)]
                raw = RawBusiness(fonte="osm_overpass", id_externo=f"node/demo-{rid}-{i}",
                                  nome=f"Negócio Fictício {palavra}", categoria=cat, cidade=opts.cidade,
                                  regiao=opts.uf, pais=opts.pais, emails=[f"contato{rid}{i}@negocio-ficticio.example"])
                bid = ingest(repo, raw, cfg_run.dedupe, regiao_telefone=opts.pais).business_id
                repo.add_inspection(bid, InspectionResult(classe_site="sem_site", confianca="media"))
                _pontuar(repo, cfg_run, bid, rid)
            novos = min(2, len(categorias))
            por_fonte = {f: {"lidos": novos if f == fontes[0] else 0, "novos": novos if f == fontes[0] else 0,
                             "mesclados": 0, "candidatos": 0} for f in fontes}
            repo.finish_run(rid, {"novos": novos, "atualizados": 0, "inspecionados": novos, "pontuados": novos,
                                  "por_fonte": por_fonte}, [])
        out(f"inspeção de sites ({opts.cidade}): {novos} sem site")
        out(f"notas: {novos} gravadas")
    finally:
        con.close()
    return RunResult(run_id=rid, novos=novos, inspecionados=novos, pontuados=novos, por_fonte=por_fonte)


def _http_demo() -> HttpClient:
    def responder(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        if req.url.host == "site-ficticio.example":
            return httpx.Response(200, text="<html><head><meta name='viewport' content='width=device-width'></head>"
                                            "<body><h1>Restaurante Exemplo</h1><form></form></body></html>")
        raise httpx.ConnectError("demonstração: sem rede")

    return HttpClient("radar-leads/0.1 (demo)", transport=httpx.MockTransport(responder),
                      sleep=lambda _s: None, tentativas=1)


def decisor_demo(cfg: Config, cid: int, confirmar_par: bool) -> dict[str, Any]:
    http = _http_demo()
    try:
        return (confirmar if confirmar_par else recusar)(cfg, cid, http=http, out=lambda _linha: None)
    finally:
        http.close()


# ---- servidor e captura -------------------------------------------------------------------------------------------

def servidor(cfg: Config, porta: int) -> uvicorn.Server:
    app = criar_app(cfg, decisor=decisor_demo,
                    execucoes=Execucoes(plano_fn=plano_demo, executar_fn=busca_demo))
    return uvicorn.Server(uvicorn.Config(app, host=exigir_local(HOST), port=porta, log_level="warning",
                                         access_log=False, server_header=False, proxy_headers=False,
                                         lifespan="off"))


def _esperar(s: uvicorn.Server, limite: float = 15.0) -> None:
    fim = time.monotonic() + limite
    while not s.started:
        if time.monotonic() > fim:
            raise SystemExit("o painel de demonstração não subiu a tempo")
        time.sleep(0.1)


def achar_edge() -> str:
    for c in (shutil.which("msedge"), r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if c and Path(c).is_file():
            return c
    raise SystemExit("Microsoft Edge não encontrado: abra o painel sem --captura e tire a captura à mão")


def capturar(cfg: Config, destino: Path, *, porta: int, pagina: str, largura: int, altura: int) -> None:
    s = servidor(cfg, porta)
    t = threading.Thread(target=s.run, name="painel-demo", daemon=True)
    t.start()
    try:
        _esperar(s)
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.unlink(missing_ok=True)
        perfil = tempfile.mkdtemp(prefix="radar-demo-edge-")
        try:
            subprocess.run([achar_edge(), "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                            "--no-default-browser-check", "--disable-extensions", "--disable-sync",
                            "--disable-background-networking", "--disable-component-update",
                            "--force-device-scale-factor=1", f"--user-data-dir={perfil}",
                            f"--window-size={largura},{altura}", f"--screenshot={destino.resolve()}",
                            f"http://{HOST}:{porta}{pagina}"],
                           check=True, timeout=120, capture_output=True)
            _esperar_arquivo(destino)  # o msedge.exe devolve o controle antes: o processo filho grava a imagem
        finally:
            _apagar(Path(perfil))
    finally:
        s.should_exit = True
        t.join(10)
    print(f"captura em {destino}")


def _apagar(pasta: Path, tentativas: int = 20) -> None:
    """O perfil temporário do Edge fica preso por alguns segundos depois da captura."""
    for _ in range(tentativas):
        shutil.rmtree(pasta, ignore_errors=True)
        if not pasta.exists():
            return
        time.sleep(0.5)
    print(f"aviso: não consegui apagar o perfil temporário do Edge em {pasta}")


def _esperar_arquivo(caminho: Path, limite: float = 60.0) -> None:
    fim, tamanho = time.monotonic() + limite, -1
    while time.monotonic() < fim:
        if caminho.is_file() and caminho.stat().st_size > 0:
            if caminho.stat().st_size == tamanho:
                return
            tamanho = caminho.stat().st_size
        time.sleep(0.5)
    raise SystemExit(f"o Edge não gravou a captura em {caminho}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Painel com dados 100% fictícios (nada sai deste computador)")
    ap.add_argument("--porta", type=int, default=PORTA)
    ap.add_argument("--sem-navegador", action="store_true", help="não abre o navegador")
    ap.add_argument("--captura", type=Path, help="grava uma captura PNG da página e sai (Edge headless)")
    ap.add_argument("--pagina", default="/leads", help="página da captura (padrão: /leads)")
    ap.add_argument("--tamanho", default="1360x800", help="largura x altura da captura")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="radar-demo-painel-", ignore_cleanup_errors=True) as tmp:
        cfg = montar_banco(Path(tmp))
        if a.captura:
            largura, altura = (int(x) for x in a.tamanho.lower().split("x"))
            capturar(cfg, a.captura, porta=a.porta, pagina=a.pagina, largura=largura, altura=altura)
            return
        s = servidor(cfg, a.porta)
        url = f"http://{HOST}:{a.porta}/"
        if not a.sem_navegador:
            threading.Thread(target=lambda: (_esperar(s), webbrowser.open(url)), daemon=True).start()
        print(f"painel de demonstração em {url} (dados fictícios; Ctrl+C para parar e apagar a pasta temporária)")
        s.run()


if __name__ == "__main__":
    main()
