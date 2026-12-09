"""site_inspector: visita a home e até N páginas internas, extrai sinais e classifica o site.

Nunca acessa plataformas de rede social: URLs de perfil são só registradas (D-015). Página de agregador ou diretório
(Foursquare, TripAdvisor, Yelp, Google Maps..., lista em `agregadores`) não é site do negócio e não é visitada (D-052).
Toda página buscada passa pelo guard (unidade "paginas") e pelo robots.txt (via HttpClient.fetch).
"""

from __future__ import annotations

import logging
import re
from typing import Any

from radar_leads.http import FetchResult, HttpClient
from radar_leads.inspection.classify import (
    ERROS_DE_PAGINA,
    Evidencia,
    agregador_do_host,
    causa_da_evidencia,
    classificar,
    nao_e_site_proprio,
    pagina_estacionada,
    plataforma_do_host,
    rede_do_host,
)
from radar_leads.inspection.extractors import extrair, rede_de_url
from radar_leads.inspection.tech import construtor_por_host, detectar
from radar_leads.inspection.whatsapp import sinal_whatsapp
from radar_leads.models import InspectionResult
from radar_leads.normalize.address import dominio_email, email_corporativo, host
from radar_leads.quota import QuotaExceeded, QuotaGuard

log = logging.getLogger(__name__)
FONTE = "site_inspector"


class SiteInspector:
    def __init__(
        self,
        http: HttpClient,
        cfg: dict[str, Any],
        *,
        guard: QuotaGuard | None,
        regiao_telefone: str = "BR",
    ) -> None:
        self.http = http
        self.guard = guard
        self.paginas_internas = int(cfg.get("paginas_internas", 3))
        self.intervalo = float(cfg.get("intervalo_por_dominio_s", 2.0))
        self.agregadores: list[str] = list(cfg.get("agregadores") or [])
        self.regiao = regiao_telefone

    def _fetch(self, url: str, *, inseguro: bool = False) -> FetchResult:
        if self.guard is None:
            return self.http.fetch(url, inseguro=inseguro, intervalo=self.intervalo)
        with self.guard.spend(FONTE, "paginas", 1):
            return self.http.fetch(url, inseguro=inseguro, intervalo=self.intervalo)

    def inspecionar(
        self,
        *,
        site_url: str | None,
        emails: list[str] | None = None,
        telefones: list[str] | None = None,
        redes: dict[str, str] | None = None,
        fontes: set[str] | None = None,
    ) -> InspectionResult:
        emails = list(emails or [])
        telefones = list(telefones or [])
        redes_out = dict(redes or {})
        ev = Evidencia(tem_redes=bool(redes_out), fontes=set(fontes or ()))

        if agregador_do_host(site_url, self.agregadores):
            site_url = None  # agregador ou diretório no lugar do site: vale como se a fonte não informasse site
        url, origem = site_url, ("fonte" if site_url else None)
        if not url:
            dom = next((dominio_email(e) for e in emails if email_corporativo(e)), None)
            if dom and not construtor_por_host(dom) and not nao_e_site_proprio(dom):
                url, origem = f"https://{dom}/", "dominio_email"
        ev.url, ev.origem_url = url, origem

        if url is None:
            ev.plataforma = plataforma_do_host(redes_out.get("agendamento"))
            return self._resultado(ev, telefones=telefones, emails=emails, redes=redes_out)

        plataforma = plataforma_do_host(url)
        if plataforma:  # agenda online de terceiros: não é site próprio e não é visitada (D-033)
            ev.plataforma = plataforma
            redes_out.setdefault("agendamento", url)
            return self._resultado(ev, telefones=telefones, emails=emails, redes=redes_out, url_testada=url)

        rede = rede_do_host(url)
        if rede:
            ev.rede_social = rede
            wa: list[str] = []
            if rede == "whatsapp":
                wa = re.findall(r"(\d{10,15})", url)
            else:
                perfil = rede_de_url(url)
                redes_out.setdefault(rede, perfil[1] if perfil else url)
            ev.tem_redes = True
            return self._resultado(ev, telefones=telefones, emails=emails, redes=redes_out, wa=wa, url_testada=url)

        paginas = 0
        home = self._fetch(url)
        paginas += 1
        ssl_ok: bool | None = None
        if home.erro == "ssl":
            ssl_ok = False
            home = self._fetch(url, inseguro=True)
            paginas += 1
        elif home.erro in ("conexao", "timeout") and url.startswith("https://"):
            alt = "http://" + url[len("https://"):]
            home2 = self._fetch(alt)
            paginas += 1
            if home2.ok:
                home, ssl_ok = home2, False
        if ssl_ok is None and home.ok:
            ssl_ok = (home.url_final or url).startswith("https://")

        ev.status, ev.erro = home.status, home.erro
        final = home.url_final or url
        if agregador_do_host(final, self.agregadores):
            # o "site" redireciona para um agregador (ex.: 4sq.com), abra ou não: não é site do negócio (D-052)
            sem = Evidencia(tem_redes=bool(redes_out), fontes=ev.fontes)
            return self._resultado(sem, telefones=telefones, emails=emails, redes=redes_out,
                                   url_testada=url, home=home, paginas=paginas)
        if not home.ok:
            return self._resultado(ev, telefones=telefones, emails=emails, redes=redes_out,
                                   url_testada=url, home=home, paginas=paginas)

        if rede_do_host(final):  # o "site" redireciona para uma rede social
            ev.rede_social = rede_do_host(final)
            return self._resultado(ev, telefones=telefones, emails=emails, redes=redes_out,
                                   url_testada=url, home=home, paginas=paginas)
        if plataforma_do_host(final):  # ... ou para uma agenda online
            ev.plataforma = plataforma_do_host(final)
            redes_out.setdefault("agendamento", final)
            return self._resultado(ev, telefones=telefones, emails=emails, redes=redes_out,
                                   url_testada=url, home=home, paginas=paginas)

        ex = extrair(home.text, final, regiao_telefone=self.regiao)
        tech = detectar(host(final), home.text, home.headers, ex.generator)
        ev.texto_len, ev.html_len = ex.texto_len, ex.html_len
        ev.estacionado = pagina_estacionada(ex.texto)
        ev.construtor_gratuito = tech.gratuito

        wa = list(ex.whatsapp)
        tels = [*telefones, *ex.telefones]
        mails = [*emails, *ex.emails]
        for k, v in ex.redes.items():
            redes_out.setdefault(k, v)
        form, analytics = ex.form_contato, list(ex.analytics)

        vivo = not (ev.estacionado or (ev.texto_len < 30 and ev.html_len < 2000))
        if vivo:
            for link in ex.links_internos[: self.paginas_internas]:
                try:
                    r = self._fetch(link)
                except QuotaExceeded:
                    log.warning("cota de páginas do site_inspector atingida; interrompendo páginas internas")
                    break
                paginas += 1
                if not r.ok:
                    continue
                e2 = extrair(r.text, r.url_final or link, regiao_telefone=self.regiao)
                wa.extend(e2.whatsapp)
                tels.extend(e2.telefones)
                mails.extend(e2.emails)
                for k, v in e2.redes.items():
                    redes_out.setdefault(k, v)
                form = form or e2.form_contato
                analytics.extend(a for a in e2.analytics if a not in analytics)

        res = self._resultado(ev, telefones=tels, emails=mails, redes=redes_out, wa=wa,
                              url_testada=url, home=home, paginas=paginas)
        res.tecnologia = tech.nome
        res.construtor = tech.construtor
        res.ssl = ssl_ok
        res.mobile = ex.viewport_mobile
        res.form_contato = form
        res.analytics = analytics
        return res

    def _resultado(
        self,
        ev: Evidencia,
        *,
        telefones: list[str],
        emails: list[str],
        redes: dict[str, str],
        wa: list[str] | None = None,
        url_testada: str | None = None,
        home: FetchResult | None = None,
        paginas: int = 0,
    ) -> InspectionResult:
        classe, conf = classificar(ev)
        erro = home.erro if home else None
        if classe == "site_quebrado" and erro is None and causa_da_evidencia(ev) in ERROS_DE_PAGINA:
            erro = causa_da_evidencia(ev)  # 200 vazio ou estacionado: a causa fica gravada (D-052)
        tels = list(dict.fromkeys(telefones))
        whats, origem = sinal_whatsapp(list(dict.fromkeys(wa or [])), tels)
        return InspectionResult(
            classe_site=classe,
            confianca=conf,
            url_testada=url_testada,
            url_final=home.url_final if home else None,
            http_status=home.status if home else None,
            tempo_ms=home.elapsed_ms if home else None,
            whatsapp=whats,
            whatsapp_origem=origem,
            emails=list(dict.fromkeys(emails)),
            telefones=tels,
            redes=redes,
            paginas=paginas,
            erro=erro,
        )
