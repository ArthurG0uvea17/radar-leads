"""Gera o relatório de exemplo de `docs/exemplo/` com dados 100% fictícios, pelo mesmo caminho do relatório real.

Tudo é inventado: nomes de negócio, cidades "Cidade Exemplo", domínios `.example` (reservados pela RFC 2606),
telefones dos EUA e do Canadá na faixa 555-01xx e de Londres na faixa 020 7946 0xxx (reservadas para ficção).
Negócios do Brasil saem só com e-mail, porque o Brasil não tem faixa de telefone reservada para ficção.
Não usa o banco, o config.local.yaml nem a rede.

    .venv\\Scripts\\python.exe scripts\\gerar_relatorio_exemplo.py
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ))

from radar_leads.config import RemetenteCfg, load_config  # noqa: E402
from radar_leads.db import apply_migrations, connect  # noqa: E402
from radar_leads.db.repo import Repo  # noqa: E402
from radar_leads.ingest import ingest  # noqa: E402
from radar_leads.models import InspectionResult, RawBusiness  # noqa: E402
from radar_leads.report.builder import gerar_relatorio  # noqa: E402
from radar_leads.scoring import pontuar, sinais_de  # noqa: E402

DESTINO = RAIZ / "docs" / "exemplo"

# (registro da fonte, inspeção do site)
NEGOCIOS: list[tuple[RawBusiness, InspectionResult]] = [
    (RawBusiness(fonte="apify", id_externo="ex-1", nome="Barbearia Navalha de Prata", categoria="barbearia",
                 cidade="Cidade Exemplo", regiao="RJ", emails=["contato@navalhadeprata.example"], avaliacao=4.8,
                 num_avaliacoes=126, payload_resumido={"categorias_gmaps": ["Barbearia"], "nome_maps":
                                                       "Barbearia Navalha de Prata"}),
     InspectionResult(classe_site="sem_site", confianca="alta")),
    (RawBusiness(fonte="apify", id_externo="ex-2", nome="Burger do Vale Exemplo", categoria="hamburgueria",
                 cidade="Cidade Exemplo", regiao="RJ", emails=["pedidos@burgerdovale.example"],
                 site_url="https://burgerdovale.example", avaliacao=4.6, num_avaliacoes=88,
                 payload_resumido={"categorias_gmaps": ["Hamburgueria"], "nome_maps": "Burger do Vale Exemplo"}),
     InspectionResult(classe_site="site_real", confianca="alta", url_final="http://burgerdovale.example/",
                      ssl=False, mobile=False, tempo_ms=4200, paginas=3)),
    (RawBusiness(fonte="osm_overpass", id_externo="node/ex-3", nome="Oficina Mecânica Ponteiro Exemplo",
                 categoria="oficina_mecanica", cidade="Cidade Exemplo", regiao="RJ",
                 emails=["orcamento@ponteiro.example"]),
     InspectionResult(classe_site="sem_site", confianca="media")),
    (RawBusiness(fonte="apify", id_externo="ex-4", nome="Example Diner", categoria="hamburgueria",
                 cidade="Springfield", regiao="IL", pais="US", telefones=["(217) 555-0142"], avaliacao=4.5,
                 num_avaliacoes=64, payload_resumido={"categorias_gmaps": ["Hamburgueria"],
                                                      "nome_maps": "Example Diner"}),
     InspectionResult(classe_site="sem_site", confianca="alta")),
    (RawBusiness(fonte="osm_overpass", id_externo="node/ex-5", nome="Example Barbers", categoria="barbearia",
                 cidade="London", pais="GB", telefones=["020 7946 0018"], emails=["hello@examplebarbers.example"]),
     InspectionResult(classe_site="sem_site", confianca="media")),
    (RawBusiness(fonte="osm_overpass", id_externo="node/ex-6", nome="Barbería Ejemplo", categoria="barbearia",
                 cidade="Madrid", pais="ES", emails=["hola@barberiaejemplo.example"]),
     InspectionResult(classe_site="sem_site", confianca="media")),
]


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        dados = Path(tmp) / "data"
        cfg = load_config(RAIZ, local_file="__sem_config_local__.yaml",
                          overrides={"app": {"data_dir": str(dados), "db_path": str(dados / "radar.db")}})
        cfg.remetente = RemetenteCfg(nome="Fulano Exemplo", marca="Fulano Web", email="contato@fulano.example",
                                     site="https://fulano.example", cidade="Cidade Exemplo",
                                     assinatura_completa="{nome} · {site} · {email}")
        con = connect(dados / "radar.db")
        apply_migrations(con)
        repo = Repo(con)
        for raw, insp in NEGOCIOS:
            bid = ingest(repo, raw, cfg.dedupe, regiao_telefone=raw.pais).business_id
            repo.add_inspection(bid, insp)
            b = repo.get_business(bid) or {}
            repo.add_score(bid, pontuar(sinais_de(b, repo.latest_inspection(bid), repo.source_payloads(bid)), cfg),
                           None)
        con.commit()
        html, md, sel = gerar_relatorio(con, cfg, agora=datetime(2026, 12, 4, 8, 0))
        con.close()
        DESTINO.mkdir(parents=True, exist_ok=True)
        shutil.copy(html, DESTINO / "relatorio-exemplo.html")
        shutil.copy(md, DESTINO / "relatorio-exemplo.md")
    print(f"{len(sel.leads)} leads fictícios em {DESTINO}")


if __name__ == "__main__":
    main()
