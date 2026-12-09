"""Carga de configuração: config.yaml + config.local.yaml (merge) + presença de chaves do .env.

Os VALORES das chaves do .env nunca são impressos nem logados; só a presença é reportada.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Nomes das chaves conhecidas (espelham o .env.example). Usados para mascarar logs.
SECRET_KEYS: tuple[str, ...] = (
    "APIFY_TOKEN",
    "FOURSQUARE_API_KEY",
    "GOOGLE_PLACES_API_KEY",
    "OUTSCRAPER_API_KEY",
    "PAGESPEED_API_KEY",
)


class _Base(BaseModel):
    model_config = ConfigDict(extra="allow")


class AppCfg(_Base):
    data_dir: str = "data"
    db_path: str = "data/radar.db"
    log_level: str = "INFO"
    max_novos_por_run: int = 300
    max_inspecoes_por_run: int = 150


class RemetenteCfg(_Base):
    nome: str = "SEU NOME"
    marca: str = "SUA MARCA"
    email: str = "voce@exemplo.com"
    site: str = "https://exemplo.com"
    whatsapp: str = ""
    cidade: str = ""  # "Aqui é o <primeiro nome>, de <cidade>." Vazia: a frase sai sem a cidade (D-047)
    pais: str = "BR"  # país do remetente: `cidade` só entra nos rascunhos de negócios deste país (D-053)
    cidade_exterior: str = ""  # localidade nos rascunhos dos outros países; vazia: sem localidade (D-053)
    # Assinatura da segunda mensagem, se a pessoa responder: aceita {nome}, {marca}, {site}, {email} e
    # {whatsapp}. Vazia: nome, marca, site e e-mail. A primeira mensagem não leva assinatura (D-047).
    assinatura_completa: str = ""


class HttpCfg(_Base):
    user_agent: str = "radar-leads/0.1 (ferramenta pessoal de prospeccao; +{site})"
    timeout_s: float = 20
    tentativas: int = 3


class CidadeCfg(_Base):
    nome: str
    uf: str | None = None
    pais: str = "BR"
    ddd: str | None = None                 # completa telefones sem DDD (OSM às vezes omite)
    osm_relation_id: int | None = None     # força a relação do município no OSM (desambiguação)


class BuscaCfg(_Base):
    pais: str = "BR"
    regiao_telefone: str = "BR"
    cidades: list[CidadeCfg] = Field(default_factory=list)
    categorias: list[str] = Field(default_factory=list)
    # Fontes padrão fora do Brasil (D-048). O cnpj_receita nunca roda fora do Brasil, nem pedido em --fonte.
    fontes_fora_do_br: list[str] = Field(default_factory=lambda: ["osm_overpass", "apify"])


class CategoriaCfg(_Base):
    rotulo: str
    cnae: list[str] = Field(default_factory=list)
    osm: list[str] = Field(default_factory=list)
    palavras: list[str] = Field(default_factory=list)
    fallback: bool = False  # escolhida quando várias categorias casam e nenhuma palavra decide
    gmaps: list[str] = Field(default_factory=list)  # categoria do Google Maps que confirma esta (D-038)
    termos: dict[str, str] = Field(default_factory=dict)  # busca no Maps por idioma: pt, en, es, fr, de (D-048)


CANAIS = ("email", "whatsapp", "telefone")


class PaisCfg(_Base):
    """Um país da busca (D-048). O que não está na tabela usa `paises.padrao`."""

    nome: str | None = None  # como o país entra no local da busca do Apify ("Lisboa, Portugal"); vazio: o código
    rotulo: str | None = None  # nome em português nas telas do painel ("Espanha"); vazio: o `nome` ou o código
    idioma: str = "en"  # termos de busca das categorias e rascunho (sem rascunho no idioma: inglês)
    admin_levels: list[str] = Field(default_factory=list)  # níveis do município no OSM; vazio: os da fonte


class PerfilPrivacidadeCfg(_Base):
    """Aviso de risco por país (D-048). Não é aconselhamento jurídico."""

    rotulo: str
    aviso: str
    canais_checar: list[str] = Field(default_factory=list)  # canais marcados "checar regra local antes de abordar"
    paises: list[str] = Field(default_factory=list)  # códigos ISO; o perfil sem país é o de quem não está em nenhum

    @field_validator("canais_checar")
    @classmethod
    def _canais_conhecidos(cls, v: list[str]) -> list[str]:
        desconhecidos = set(v) - set(CANAIS)
        if desconhecidos:
            raise ValueError(f"canal desconhecido em canais_checar: {', '.join(sorted(desconhecidos))}")
        return v


class ForaDoAlvoCfg(_Base):
    categorias_maps: list[str] = Field(default_factory=list)  # categoria do Maps que tira do alvo (D-038)
    nomes: list[str] = Field(default_factory=list)  # palavra no nome, quando o Maps não decide


class CategoriaAConferirCfg(_Base):
    """Selo "categoria a conferir" (D-055): não tira o lead da tabela nem muda a nota, a menos que `ocultar` esteja
    ligado. Sinal forte (selo): CNAE principal fora dos CNAEs da categoria, palavra de outra atividade no nome ou CNAE
    secundário de `divisoes_secundarias` (menos `exceto_cnae`). CNAE secundário de comércio fora do ramo da categoria
    é só uma dica no detalhe."""
    ocultar: bool = False
    nome: dict[str, list[str]] = Field(default_factory=dict)  # atividade -> palavras (começo de palavra, sem acento)
    divisoes_secundarias: dict[str, list[str]] = Field(default_factory=dict)  # atividade -> divisões (2 dígitos)
    exceto_cnae: list[str] = Field(default_factory=list)
    divisoes_comercio: list[str] = Field(default_factory=lambda: ["45", "46", "47"])
    ramo: dict[str, list[str]] = Field(default_factory=dict)  # categoria -> prefixos de CNAE do mesmo ramo


class NomeDePessoaCfg(_Base):
    omitir_sem_cnpj: bool = False  # D-039: sem CNPJ e nome de pessoa = possível MEI/EI, fora do relatório
    titulos: list[str] = Field(default_factory=list)
    profissoes: list[str] = Field(default_factory=list)
    termos_de_negocio: list[str] = Field(default_factory=list)


class GrandesERedesCfg(_Base):
    omitir_do_relatorio: bool = False  # D-021: grande ou rede fica no banco e no CSV, fora do relatório
    redes: list[str] = Field(default_factory=list)  # redes e franquias, comparadas como palavras inteiras do nome
    mesmo_nome_enderecos_min: int = 3  # mesmo nome (distintivo) em tantos endereços diferentes no banco
    avaliacoes_min: int = 1000  # avaliações no Google Maps a partir das quais o lugar conta como grande


class ReformaSiteCfg(_Base):
    lento_ms: int = 3000
    # PageSpeed no celular (D-046). Os padrões são as faixas "ruim" do Google: nota abaixo de 50 (vermelho no
    # Lighthouse), LCP acima de 4 s, CLS acima de 0,25 e TBT acima de 600 ms.
    pagespeed_nota_min: int = 50
    pagespeed_lcp_max_ms: int = 4000
    pagespeed_cls_max: float = 0.25
    pagespeed_tbt_max_ms: int = 600


class AutomacaoCfg(_Base):
    """D-052: a automação vale com um canal público medido (WhatsApp ou telefone) e um sinal de demanda medido."""

    avaliacoes_min: int = 50  # avaliações no Google Maps a partir das quais há volume de atendimento (sinal forte)
    categorias_agenda: list[str] = Field(  # categorias em que agenda e atendimento importam (sinal forte)
        default_factory=lambda: ["barbearia", "salao_beleza", "clinica_estetica", "oficina_mecanica"])
    # Pedidos com horário publicado é sinal fraco: a automação fica só em "também", nunca principal.
    categorias_pedidos: list[str] = Field(default_factory=lambda: ["restaurante", "hamburgueria"])


class OportunidadesCfg(_Base):
    mostrar_no_relatorio: bool = False  # D-042: oportunidade e rascunho por oportunidade no relatório
    prioridade: list[str] = Field(default_factory=lambda: ["site_novo", "automacao_atendimento", "reforma_site"])
    reforma_site: ReformaSiteCfg = Field(default_factory=ReformaSiteCfg)
    automacao_atendimento: AutomacaoCfg = Field(default_factory=AutomacaoCfg)

    @field_validator("prioridade")
    @classmethod
    def _tipos_conhecidos(cls, v: list[str]) -> list[str]:
        desconhecidos = set(v) - {"site_novo", "reforma_site", "automacao_atendimento"}
        if desconhecidos:
            raise ValueError(f"oportunidade desconhecida em prioridade: {', '.join(sorted(desconhecidos))}")
        return v


class QuotaItemCfg(_Base):
    unidade: str
    periodo: Literal["dia", "mes", "janela30d"]
    limite: float


class CotasCfg(_Base):
    margem: float = 0.10
    fontes: dict[str, list[QuotaItemCfg]] = Field(default_factory=dict)


class DedupeCfg(_Base):
    limiar_nome: float = 88
    limiar_nome_aplicar: float = 90  # casamento só por nome abaixo disso vira candidato, sem aplicar nada (D-035)
    limiar_endereco: float = 70
    telefone_compartilhado_min: int = 3
    # Fontes do Google Maps: nome limpo da propaganda e camada de nome mais exigente (D-036, D-037).
    fontes_mapa: list[str] = Field(default_factory=lambda: ["apify", "google_places", "outscraper"])
    limiar_nome_conjunto: float = 90  # token_set_ratio: um nome contém o outro -> candidato (só fontes do Maps)
    # Candidato por endereço + categoria (D-043): lugar do Maps sem casamento por nome, na mesma rua e número de um
    # CNPJ da mesma categoria-alvo (mesma categoria ou CNAE da categoria do lugar). Nunca aplica.
    candidato_por_endereco: bool = True
    limiar_rua: float = 85  # token_set_ratio do nome da rua sem o tipo de via; o número tem de ser igual
    # CNAEs a mais que contam como a mesma categoria só nessa regra (D-045). Não mudam a categoria do CNPJ.
    cnaes_compativeis: dict[str, list[str]] = Field(default_factory=dict)
    # Preenchido pelo Config a partir de `categorias.*.cnae` + `cnaes_compativeis`; não vem do YAML.
    cnaes_por_categoria: dict[str, list[str]] = Field(default_factory=dict, exclude=True)


class ScoringCfg(_Base):
    versao: str
    pesos: dict[str, float]
    # Fontes que não dizem nada sobre site: "sem site" de negócio que só elas conhecem é "site não verificado", com
    # confiança baixa (D-031). v2: só o CNPJ; v3 (D-052): o OpenStreetMap também.
    fontes_sem_verificacao_de_site: list[str] = Field(default_factory=lambda: ["cnpj_receita"])
    confianca_sem_site: dict[str, float] = Field(
        default_factory=lambda: {"baixa": 0.6, "media": 0.85, "alta": 1.0}
    )
    # Peso de "site_quebrado" pela confiança da causa (D-052, v4). Sem a chave no config (notas antigas): peso inteiro.
    confianca_site_quebrado: dict[str, float] = Field(default_factory=dict)
    # E-mail de domínio inexistente (o site do domínio falhou no DNS, D-053) conta como "tem e-mail"? Sem a chave no
    # config (notas até a v4): conta. A v5 (D-054) desliga.
    email_de_dominio_inexistente_conta: bool = True
    limiares: dict[str, float] = Field(default_factory=dict)


class RelatorioCfg(_Base):
    top_n: int = 30
    gerar_no_run: bool = True
    incluir_pessoa_fisica_no_topo: bool = False
    exigir_contato: bool = True  # lead sem telefone, WhatsApp nem e-mail fica fora do relatório
    so_categorias_alvo: bool = True  # categoria fora do alvo (D-038) fica no banco e no CSV, fora do relatório
    # MEI/EI com canal público do próprio negócio entra no relatório, só com o que o Maps/OSM/site mostram (D-044)
    mei_canal_publico: bool = False


class AgendamentoApifyCfg(_Base):
    ligado: bool = False  # D-050: só com true (e fontes.apify.enabled) a rotina diária gasta no Apify
    buscas_por_dia: int = 1  # cada busca é uma categoria de uma cidade
    lugares_por_busca: int = 10
    refazer_apos_dias: int = 30  # a mesma categoria na mesma cidade só volta depois disso
    max_usd_por_dia: float = 0.10  # somado no ledger; o teto do mês (cotas.apify) vale também


class AgendamentoCfg(_Base):
    cidades: list[CidadeCfg] = Field(default_factory=list)  # lista no config.local.yaml
    fontes_gratis: list[str] = Field(default_factory=lambda: ["cnpj_receita", "osm_overpass"])
    apify: AgendamentoApifyCfg = Field(default_factory=AgendamentoApifyCfg)
    gerar_relatorio: bool = True
    log: str | None = None  # vazio: <app.data_dir>/logs/diario.log, ao lado do radar.log


class Config(_Base):
    app: AppCfg = Field(default_factory=AppCfg)
    remetente: RemetenteCfg = Field(default_factory=RemetenteCfg)
    http: HttpCfg = Field(default_factory=HttpCfg)
    busca: BuscaCfg = Field(default_factory=BuscaCfg)
    categorias: dict[str, CategoriaCfg] = Field(default_factory=dict)
    fontes: dict[str, dict[str, Any]] = Field(default_factory=dict)
    cotas: CotasCfg = Field(default_factory=CotasCfg)
    dedupe: DedupeCfg = Field(default_factory=DedupeCfg)
    scoring: ScoringCfg
    relatorio: RelatorioCfg = Field(default_factory=RelatorioCfg)
    fora_do_alvo: ForaDoAlvoCfg = Field(default_factory=ForaDoAlvoCfg)
    nome_de_pessoa: NomeDePessoaCfg = Field(default_factory=NomeDePessoaCfg)
    grandes_e_redes: GrandesERedesCfg = Field(default_factory=GrandesERedesCfg)
    oportunidades: OportunidadesCfg = Field(default_factory=OportunidadesCfg)
    categoria_a_conferir: CategoriaAConferirCfg = Field(default_factory=CategoriaAConferirCfg)
    paises: dict[str, PaisCfg] = Field(default_factory=dict)
    privacidade: dict[str, PerfilPrivacidadeCfg] = Field(default_factory=dict)
    agendamento: AgendamentoCfg = Field(default_factory=AgendamentoCfg)

    # Preenchido pelo loader; não vem do YAML.
    root: Path = Field(default=PROJECT_ROOT, exclude=True)

    @model_validator(mode="after")
    def _cnaes_no_dedupe(self) -> Config:
        """O dedupe só recebe `cfg.dedupe`: leva junto o CNAE de cada categoria para a regra de endereço (D-043), com
        os compatíveis a mais (D-045)."""
        if not self.dedupe.cnaes_por_categoria:
            extra = self.dedupe.cnaes_compativeis
            self.dedupe.cnaes_por_categoria = {k: list(dict.fromkeys([*c.cnae, *extra.get(k, [])]))
                                               for k, c in self.categorias.items()}
        return self

    # ---- helpers -------------------------------------------------------
    def path(self, rel: str | Path) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else self.root / p

    @property
    def data_dir(self) -> Path:
        return self.path(self.app.data_dir)

    @property
    def db_path(self) -> Path:
        return self.path(self.app.db_path)

    def fonte(self, nome: str) -> dict[str, Any]:
        return self.fontes.get(nome, {}) or {}

    def fonte_ligada(self, nome: str) -> bool:
        return bool(self.fonte(nome).get("enabled", False))

    @property
    def cidades_conhecidas(self) -> list[CidadeCfg]:
        """Cidades com configuração própria (DDD, osm_relation_id): `busca.cidades` e as da rotina diária."""
        return [*self.busca.cidades, *self.agendamento.cidades]

    def pais(self, codigo: str | None) -> PaisCfg:
        """Configuração do país (D-048); o que não está na tabela usa `paises.padrao`."""
        from radar_leads.paises import APELIDOS

        c = (codigo or self.busca.pais or "BR").upper()
        c = APELIDOS.get(c, c)
        return self.paises.get(c) or self.paises.get("padrao") or PaisCfg()

    def perfil_privacidade(self, codigo: str | None) -> tuple[str, PerfilPrivacidadeCfg | None]:
        """(chave, perfil) do país: o perfil que lista o país; senão, o perfil sem lista de países ("outros")."""
        from radar_leads.paises import APELIDOS

        c = (codigo or self.busca.pais or "BR").upper()
        c = APELIDOS.get(c, c)
        for k, p in self.privacidade.items():
            if c in {x.upper() for x in p.paises}:
                return k, p
        return next(((k, p) for k, p in self.privacidade.items() if not p.paises), ("outros", None))

    @property
    def user_agent(self) -> str:
        return self.http.user_agent.format(email=self.remetente.email, site=self.remetente.site)


def _deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(
    root: Path | None = None,
    *,
    config_file: str = "config.yaml",
    local_file: str = "config.local.yaml",
    overrides: dict[str, Any] | None = None,
) -> Config:
    root = Path(root) if root else PROJECT_ROOT
    raw: dict[str, Any] = {}
    main = root / config_file
    if main.exists():
        raw = yaml.safe_load(main.read_text(encoding="utf-8")) or {}
    local = root / local_file
    if local.exists():
        raw = _deep_merge(raw, yaml.safe_load(local.read_text(encoding="utf-8")) or {})
    if overrides:
        raw = _deep_merge(raw, overrides)
    cfg = Config.model_validate(raw)
    cfg.root = root
    return cfg


# ---- segredos -------------------------------------------------------------

def load_env(root: Path | None = None) -> None:
    """Carrega o .env para o ambiente do processo (sem sobrescrever variáveis já definidas).

    Nunca imprime nem loga valores.
    """
    env_file = (Path(root) if root else PROJECT_ROOT) / ".env"
    if env_file.exists():
        for k, v in dotenv_values(env_file).items():
            if v is not None and k not in os.environ:
                os.environ[k] = v


def get_secret(name: str) -> str | None:
    v = os.environ.get(name)
    return v if v else None


def secrets_presence(names: tuple[str, ...] = SECRET_KEYS) -> dict[str, bool]:
    """Só diz se cada chave existe e não está vazia. Nunca retorna o valor."""
    return {n: bool(os.environ.get(n)) for n in names}


def secret_values() -> list[str]:
    """Valores atuais dos segredos (uso exclusivo do filtro de mascaramento de log)."""
    return [v for n in SECRET_KEYS if (v := os.environ.get(n)) and len(v) >= 4]
