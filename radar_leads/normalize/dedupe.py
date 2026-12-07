"""Dedupe em camadas e mesclagem campo a campo.

Camadas: 1) CNPJ igual  2) telefone igual (não compartilhado)  3) nome + cidade (+ endereço) fuzzy.
Dois registros com CNPJs diferentes e preenchidos NUNCA são fundidos.
Fontes do Google Maps (D-037) usam uma camada 3 mais exigente: só aplica com nome limpo >= limiar_nome_aplicar E
endereço compatível; o resto que parece o mesmo negócio vira candidato para conferência, sem aplicar nada. Sem
nada parecido pelo nome, um CNPJ da mesma categoria na mesma rua e número também vira candidato (D-043).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from rapidfuzz import fuzz

from radar_leads.config import DedupeCfg
from radar_leads.normalize.address import normalizar_endereco
from radar_leads.normalize.names import chave_de_casamento, nome_distintivo

CAMPOS_MESCLAVEIS = (
    "nome", "razao_social", "categoria", "cidade", "cidade_normalizada", "regiao", "pais", "endereco",
    "lat", "lon", "email", "site_url", "cnpj", "tipo_pessoa", "data_abertura",
)
# Campos em que o valor "mais completo" (mais longo) substitui o existente.
_TEXTO_COMPLETUDE = {"endereco", "razao_social"}
NOME_FRACO = "razao_social"  # marcador em origem_campos: nome derivado da razão social


@dataclass(frozen=True)
class Candidato:
    id: int
    cnpj: str | None
    nome_normalizado: str
    endereco_normalizado: str | None = None
    endereco: str | None = None  # como veio da fonte: a vírgula separa a rua do número (D-043)
    categoria: str | None = None
    cnae: str | None = None  # CNAE principal, quando veio do CNPJ
    tipo_pessoa: str | None = None


@dataclass(frozen=True)
class Match:
    business_id: int
    # cnpj | telefone | nome_cidade | candidato_nome | candidato_endereco (os dois candidato_*: fonte do Maps,
    # parece o mesmo negócio, mas nada é aplicado)
    camada: str
    similaridade: float | None = None
    motivo: str | None = None  # candidato: por que não aplicou
    similaridade_endereco: float | None = None


MOTIVO_ENDERECO = "mesmo endereço e categoria"
CAMADAS_CANDIDATO = frozenset({"candidato_nome", "candidato_endereco"})
# Tipo de via no começo do nome da rua: "Rua" no Maps e "RUA" no CNPJ, ou um deles sem o tipo.
_TIPOS_DE_VIA = frozenset({"rua", "avenida", "travessa", "estrada", "rodovia", "praca", "alameda", "largo", "beco",
                           "ladeira", "via", "servidao", "vila"})
_CEP = re.compile(r"\s*\d{5}-?\d{3}\b")


def cnpj_conflita(a: str | None, b: str | None) -> bool:
    return bool(a and b and a != b)


def rua_e_numero(endereco: str | None) -> tuple[str, str] | None:
    """("sete de setembro", "100") de "R. Sete de Setembro, 100 - Centro, Rio Bonito - RJ" (Maps) ou de
    "RUA SETE DE SETEMBRO, 100, LOJA 2, CENTRO, CEP ..." (CNPJ): a rua antes da 1ª vírgula, sem o tipo de via, e o
    número logo depois dela. Sem número (S/N, 0, CEP) ou sem rua: None, e a regra de endereço não vale."""
    partes = (endereco or "").split(",")
    if len(partes) < 2 or _CEP.match(partes[1]):
        return None
    m = re.match(r"\s*(\d+)", partes[1])
    numero = m.group(1).lstrip("0") if m else ""
    rua = [t for t in (normalizar_endereco(partes[0]) or "").split() if t not in _TIPOS_DE_VIA]
    if not numero or not rua:
        return None
    return " ".join(rua), numero


def mesma_rua_e_numero(a: str | None, b: str | None, limiar_rua: float) -> float | None:
    """Similaridade do nome da rua quando o número é igual e a rua passa do limiar; senão None."""
    ra, rb = rua_e_numero(a), rua_e_numero(b)
    if not ra or not rb or ra[1] != rb[1]:
        return None
    sim = fuzz.token_set_ratio(ra[0], rb[0])
    return sim if sim >= limiar_rua else None


def mesma_categoria(categoria: str | None, c: Candidato, cfg: DedupeCfg) -> bool:
    """Mesma categoria-alvo: a do lugar é a do CNPJ, ou o CNAE do CNPJ é um dos da categoria do lugar (CNAE 9602501
    serve a barbearia e a salão: o CNPJ escolhe uma só)."""
    if not categoria or categoria not in cfg.cnaes_por_categoria:
        return False
    return c.categoria == categoria or (c.cnae is not None and c.cnae in cfg.cnaes_por_categoria[categoria])


def _por_endereco_e_categoria(nome: str, endereco: str | None, categoria: str | None, cnpj: str | None,
                              mesma_cidade: list[Candidato], cfg: DedupeCfg, cidade: str | None) -> Match | None:
    """Lugar do Maps sem casamento por nome, na mesma rua e número de um CNPJ da mesma categoria-alvo (D-043): o MEI
    de barbeiro com o nome do dono e sem nome fantasia não casa por nome com "Barbearia do Fulano". Vira candidato,
    nunca aplica. Entre vários, a rua mais parecida e depois o nome mais parecido."""
    if not cfg.candidato_por_endereco or rua_e_numero(endereco) is None:
        return None
    a = chave_de_casamento(nome, cidade)
    melhor: tuple[float, float, Candidato] | None = None
    for c in mesma_cidade:
        if not c.cnpj or cnpj_conflita(cnpj, c.cnpj) or not mesma_categoria(categoria, c, cfg):
            continue
        rua = mesma_rua_e_numero(endereco, c.endereco, cfg.limiar_rua)
        if rua is None:
            continue
        sim = fuzz.token_sort_ratio(a, chave_de_casamento(c.nome_normalizado, cidade))
        if melhor is None or (rua, sim) > melhor[:2]:
            melhor = (rua, sim, c)
    if melhor is None:
        return None
    rua, sim, c = melhor
    return Match(c.id, "candidato_endereco", sim, MOTIVO_ENDERECO, rua)


def encontrar_duplicata(
    *,
    cnpj: str | None,
    nome_normalizado: str,
    endereco_normalizado: str | None,
    por_cnpj: Candidato | None,
    por_telefone: list[Candidato],
    mesma_cidade: list[Candidato],
    cfg: DedupeCfg,
    modo_mapa: bool = False,
    cidade_normalizada: str | None = None,
    endereco: str | None = None,
    categoria: str | None = None,
) -> Match | None:
    """`endereco` (como veio da fonte) e `categoria`: só para a regra de endereço + categoria do Maps (D-043)."""
    # 1) CNPJ
    if cnpj and por_cnpj is not None:
        return Match(por_cnpj.id, "cnpj")

    # 2) telefone (a lista já vem sem telefones compartilhados)
    compat = [c for c in por_telefone if not cnpj_conflita(cnpj, c.cnpj)]
    if compat:
        melhor = max(compat, key=lambda c: fuzz.token_sort_ratio(nome_normalizado, c.nome_normalizado))
        return Match(melhor.id, "telefone")

    # 3) nome + cidade (+ endereço quando ambos têm)
    if not nome_normalizado:
        return None
    if modo_mapa:
        return (_por_nome_mapa(nome_normalizado, endereco_normalizado, cnpj, mesma_cidade, cfg, cidade_normalizada)
                or _por_endereco_e_categoria(nome_normalizado, endereco, categoria, cnpj, mesma_cidade, cfg,
                                             cidade_normalizada))
    best: Match | None = None
    for c in mesma_cidade:
        if cnpj_conflita(cnpj, c.cnpj):
            continue
        sim = fuzz.token_sort_ratio(nome_normalizado, c.nome_normalizado)
        if sim < cfg.limiar_nome:
            continue
        if endereco_normalizado and c.endereco_normalizado:
            sim_end = fuzz.token_set_ratio(endereco_normalizado, c.endereco_normalizado)
            if sim_end < cfg.limiar_endereco:
                continue
        if best is None or sim > (best.similaridade or 0):
            best = Match(c.id, "nome_cidade", sim)
    return best


def _por_nome_mapa(nome: str, endereco: str | None, cnpj: str | None, mesma_cidade: list[Candidato],
                   cfg: DedupeCfg, cidade: str | None) -> Match | None:
    """Camada 3 para nomes do Maps (D-037), com a chave sem cidade nem lista de tipos no fim dos dois lados:
    - aplica: nome >= limiar_nome_aplicar e endereço compatível (os dois têm endereço e >= limiar_endereco);
    - candidato: nome >= limiar_nome com endereço fraco ou ausente, ou entre limiar_nome e limiar_nome_aplicar;
    - candidato: um nome contém o outro (token_set_ratio >= limiar_nome_conjunto), se o menor identifica alguém.
    Aplicar ganha de candidato; entre iguais, a maior similaridade."""
    a = chave_de_casamento(nome, cidade)
    aplicar: Match | None = None
    candidato: Match | None = None
    for c in mesma_cidade:
        if cnpj_conflita(cnpj, c.cnpj):
            continue
        b = chave_de_casamento(c.nome_normalizado, cidade)
        sim = fuzz.token_sort_ratio(a, b)
        end = (fuzz.token_set_ratio(endereco, c.endereco_normalizado)
               if endereco and c.endereco_normalizado else None)
        m: Match | None = None
        if sim >= cfg.limiar_nome:
            if sim >= cfg.limiar_nome_aplicar and end is not None and end >= cfg.limiar_endereco:
                if aplicar is None or sim > (aplicar.similaridade or 0):
                    aplicar = Match(c.id, "nome_cidade", sim, similaridade_endereco=end)
                continue
            motivo = ("endereço diferente" if end is not None and end < cfg.limiar_endereco
                      else "sem endereço para comparar" if end is None
                      else f"nome abaixo de {cfg.limiar_nome_aplicar:g}")
            m = Match(c.id, "candidato_nome", sim, motivo, end)
        else:
            menor = min((a, b), key=lambda x: len(x.split()))
            conj = fuzz.token_set_ratio(a, b)
            if conj >= cfg.limiar_nome_conjunto and nome_distintivo(menor.split()):
                m = Match(c.id, "candidato_nome", conj, "um nome contém o outro", end)
        if m and (candidato is None or (m.similaridade or 0) > (candidato.similaridade or 0)):
            candidato = m
    return aplicar or candidato


def _vazio(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def mesclar(
    existente: dict[str, Any],
    novo: dict[str, Any],
    fonte: str,
    origem_campos: dict[str, str],
    *,
    nome_fraco: bool = False,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Retorna (campos a atualizar, origem_campos atualizado). Não altera os dicts de entrada.

    Regras: campo vazio é preenchido; texto mais completo substitui (empate mantém o existente);
    nome derivado da razão social (nome_fraco) nunca substitui um nome "forte", e um nome forte
    substitui um nome fraco.
    """
    upd: dict[str, Any] = {}
    origem = dict(origem_campos)
    for campo in CAMPOS_MESCLAVEIS:
        v_new = novo.get(campo)
        if _vazio(v_new):
            continue
        v_old = existente.get(campo)
        trocar = False
        if campo == "tipo_pessoa":
            trocar = v_old in (None, "desconhecido") and v_new != "desconhecido"
        elif campo == "nome":
            antigo_fraco = origem.get("nome", "").endswith(":" + NOME_FRACO)
            if _vazio(v_old) or (antigo_fraco and not nome_fraco):
                trocar = True
        elif _vazio(v_old):
            trocar = True
        elif campo in _TEXTO_COMPLETUDE:
            trocar = len(str(v_new).strip()) > len(str(v_old).strip())
        if trocar and v_new != v_old:
            upd[campo] = v_new
            origem[campo] = f"{fonte}:{NOME_FRACO}" if (campo == "nome" and nome_fraco) else fonte
    # redes sociais: união (mantém o perfil já conhecido)
    redes_old = dict(existente.get("redes") or {})
    redes_new = novo.get("redes") or {}
    adicionadas = {k: v for k, v in redes_new.items() if v and k not in redes_old}
    if adicionadas:
        upd["redes"] = {**redes_old, **adicionadas}
        for k in adicionadas:
            origem[f"redes.{k}"] = fonte
    return upd, origem
