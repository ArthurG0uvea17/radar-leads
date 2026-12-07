"""Normalização de nomes: sem acento, caixa baixa, sem sufixos societários."""

from __future__ import annotations

import re
import unicodedata

_SUFIXOS = {"ltda", "limitada", "me", "epp", "eireli", "sa", "mei", "cia", "ss"}  # saem do fim do nome
_SUFIXOS_EM_QUALQUER_LUGAR = frozenset({"ltda", "eireli", "epp"})  # nunca são palavra de nome: saem de onde estiverem
_CPF = re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b")
_PEQUENAS = {"de", "da", "do", "das", "dos", "e", "a", "o", "em", "na", "no", "com"}
# Apóstrofo reto, curvo, crase e acento agudo solto (no teclado brasileiro "Fulano´s" é comum). D-043.
_APOSTROFOS = "'’‘`´ʼ"
_POSSESSIVO = re.compile(rf"(?<=\w)[{_APOSTROFOS}]s\b")  # "'s" no fim de uma palavra: "Bob's" -> "Bob"
_APOSTROFO = re.compile(rf"[{_APOSTROFOS}]")
_SIGLAS = (
    (re.compile(r"\bs\s*/\s*a\b|\bs\.\s*a\b\.?"), " sa "),  # S/A, S.A.
    (re.compile(r"\bm\.\s*e\b\.?"), " me "),  # M.E.
    (re.compile(r"\be\.\s*p\.\s*p\b\.?"), " epp "),  # E.P.P.
)


def remover_acentos(s: str) -> str:
    nfkd = unicodedata.normalize("NFKD", s)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def remover_cpf(texto: str | None) -> str | None:
    """Remove sequências com formato de CPF (comuns na razão social de MEI)."""
    if texto is None:
        return None
    limpo = _CPF.sub(" ", texto)
    return re.sub(r"\s{2,}", " ", limpo).strip(" -") or None


def normalizar_nome(nome: str | None) -> str:
    """Nome para casar e agrupar: sem acento, caixa baixa, sem pontuação e sem sufixo societário. O "'s" sai inteiro
    e o apóstrofo some sem separar a palavra (D-043): "Fulano's Barbearia" e "FULANO BARBEARIA ME" viram
    "fulano barbearia"; "Pingo D'Água" vira "pingo dagua"."""
    if not nome:
        return ""
    s = _POSSESSIVO.sub("", nome.lower())
    s = remover_acentos(_APOSTROFO.sub("", s))
    for padrao, troca in _SIGLAS:
        s = padrao.sub(troca, s)
    s = s.replace("&", " e ")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    tokens = [t for t in s.split() if t not in _SUFIXOS_EM_QUALQUER_LUGAR] or s.split()
    original = list(tokens)
    while tokens and (tokens[-1] in _SUFIXOS or re.fullmatch(r"\d{11}", tokens[-1])):
        removido = tokens.pop()
        if removido == "cia" and tokens and tokens[-1] == "e":
            tokens.pop()
    if not tokens:  # nome era só sufixo: mantém algo comparável
        tokens = original
    return " ".join(tokens)


def chave_de_rede(nome: str | None) -> str:
    """Palavras do nome para comparar com a lista de redes (D-021): sem acento e sem pontuação, mas com o "s" do
    "'s" ("Bob's" = "bob s"), para "Bar do Bob" não passar por rede. Não tira sufixo societário."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", remover_acentos(nome or "").lower()).split())


def nome_exibicao(nome: str) -> str:
    """'BARBEARIA DO ZE' -> 'Barbearia do Ze'. Mantém nomes que já têm caixa mista."""
    nome = re.sub(r"\s{2,}", " ", nome).strip()
    if not nome or not nome.isupper():
        return nome
    palavras = nome.lower().split(" ")
    out = []
    for i, p in enumerate(palavras):
        out.append(p if (i > 0 and p in _PEQUENAS) else p[:1].upper() + p[1:])
    return " ".join(out)


# ---- nomes do Google Maps (D-036) ------------------------------------------------------------------------------
# No Maps o dono escreve propaganda no nome: "Exemplo Burger | Hamburgueria e Pizzaria em Rio Bonito". Para casar com o
# cadastro (CNPJ, OSM) compara-se o nome sem a propaganda; o nome original fica no payload da fonte (`nome_maps`).

# Palavras que só dizem o tipo do negócio. Um pedaço de nome feito só delas não identifica ninguém, então nunca
# sobra sozinho depois de um corte (ex.: "Studio de Beleza - Espaço Exemplo" não vira "Studio de Beleza").
GENERICOS = frozenset({
    "barbearia", "barber", "barbershop", "shop", "salao", "beleza", "cabeleireiro", "cabeleireira", "studio",
    "estudio", "espaco", "centro", "estetica", "clinica", "restaurante", "lanchonete", "lanches", "lanche",
    "hamburgueria", "hamburguer", "burger", "burguer", "pizzaria", "bar", "petiscaria", "churrascaria", "oficina",
    "mecanica", "mecanico", "auto", "center", "autocenter", "eletrica", "eletrico", "comida", "delivery",
    "sanduicheria", "cafeteria", "lancheria", "self", "service",
})
# Lista de tipos no fim do nome ("... Hamburgueria e Pizzaria"): propaganda quando o começo já diz o tipo.
TIPOS_DE_SLOGAN = frozenset({
    "hamburgueria", "pizzaria", "lanchonete", "restaurante", "bar", "churrascaria", "petiscaria", "sanduicheria",
    "cafeteria", "acaiteria", "sorveteria", "padaria", "barbearia", "salao", "estetica", "oficina", "lanches",
})
_PARTICULAS = frozenset(_PEQUENAS | {"&"})
_SEPARADOR = re.compile(r"\s*[|•·]\s*|\s+/\s+|\s+[-–—]\s*|\s*[-–—]\s+")


def _tok(s: str) -> list[str]:
    return re.sub(r"[^a-z0-9&]+", " ", remover_acentos(s).lower()).split()


def _chaves(palavras: list[str]) -> list[str]:
    """Uma chave por palavra ("Auto-Peças" -> "autopecas", "Ltda." -> "ltda"), para cortar palavras inteiras."""
    return ["".join(_tok(p)) for p in palavras]


def nome_distintivo(tokens: list[str]) -> bool:
    """Tem ao menos uma palavra que não é tipo de negócio nem partícula ("Exemplo", "58", "Beltrano")."""
    return any(t not in GENERICOS and t not in _PARTICULAS for t in tokens)


def _sem_slogan_final(palavras: list[str], tokens: list[str]) -> int:
    """Quantas palavras do fim formam uma lista de tipos ("Hamburgueria e Pizzaria") que pode sair: precisa de 2+
    tipos ligados por "e"/"&", e o que sobra precisa ter um tipo e algo distintivo ("Exemplo Burger")."""
    i = len(tokens)
    tipos = 0
    tem_e = False
    while i > 0 and (tokens[i - 1] in TIPOS_DE_SLOGAN or tokens[i - 1] in ("e", "&")):
        if tokens[i - 1] in ("e", "&"):
            tem_e = True
        else:
            tipos += 1
        i -= 1
    while i < len(tokens) and tokens[i] in ("e", "&"):  # não começa a lista com "e"
        i += 1
    resto = tokens[:i]
    if tipos >= 2 and tem_e and nome_distintivo(resto) and any(t in GENERICOS for t in resto):
        return len(palavras) - i
    return 0


def _sem_cidade_final(palavras: list[str], tokens: list[str], cidade: str | None, *, exigir_em: bool) -> int:
    """Quantas palavras do fim são "em <cidade>" (+ UF opcional). Com exigir_em=False, a cidade sozinha também."""
    cid = _tok(cidade or "")
    if not cid:
        return 0
    fim = len(tokens)
    uf_no_fim = fim and len(tokens[fim - 1]) == 2 and tokens[fim - 1] not in cid and fim - 1 >= len(cid)
    if uf_no_fim and tokens[fim - 1 - len(cid):fim - 1] == cid:  # "... Rio Bonito RJ"
        fim -= 1
    if tokens[fim - len(cid):fim] != cid or fim - len(cid) <= 0:
        return 0
    ini = fim - len(cid)
    if ini > 0 and tokens[ini - 1] in ("em", "de"):
        ini -= 1
    elif exigir_em:
        return 0
    if not nome_distintivo(tokens[:ini]):
        return 0
    return len(palavras) - ini


def limpar_nome_maps(nome: str, cidade: str | None = None) -> str:
    """Nome do Maps sem a propaganda. Corta:
    - depois do 1º separador ("|", " - ", " / ", "•") quando o começo identifica o negócio;
    - um parêntese no fim ("Restaurante Exemplo (Dona Fulana)");
    - "em <cidade>" no fim (+ UF), e uma lista de tipos no fim quando o começo já diz o tipo
      ("Exemplo Burger Hamburgueria e Pizzaria").
    Não corta hífen sem espaço ("Auto-Peças"), nem tipo que faz parte do nome ("Petiscos do Exemplo Bar e Restaurante",
    "Hamburgueria e Pizzaria do Exemplo"). Sem nada a cortar, devolve o nome como veio."""
    original = re.sub(r"\s{2,}", " ", (nome or "").strip())
    s = original
    partes = [p for p in _SEPARADOR.split(s) if p.strip()]
    if len(partes) > 1:
        s = partes[0].strip() if nome_distintivo(_tok(partes[0])) else f"{partes[0].strip()} {partes[1].strip()}"
    sem_par = re.sub(r"\s*\([^)]*\)\s*$", "", s)
    if sem_par != s and nome_distintivo(_tok(sem_par)):
        s = sem_par
    palavras = s.split()
    n = _sem_cidade_final(palavras, _chaves(palavras), cidade, exigir_em=True)
    if n:
        palavras = palavras[:-n]
    n = _sem_slogan_final(palavras, _chaves(palavras))
    if n:
        palavras = palavras[:-n]
    limpo = " ".join(palavras).strip(" -–—|/•·,")
    return limpo if nome_distintivo(_tok(limpo)) else original


def chave_de_casamento(nome_normalizado: str, cidade_normalizada: str | None = None) -> str:
    """Nome normalizado para comparar com o Maps, aplicado aos DOIS lados: sem a cidade no fim (com ou sem "em") e
    sem a lista de tipos no fim. "exemplo burger hamburgueria e pizzaria" e "exemplo burger" viram a mesma chave."""
    tokens = nome_normalizado.split()
    n = _sem_cidade_final(tokens, tokens, cidade_normalizada, exigir_em=False)
    if n:
        tokens = tokens[:-n]
    n = _sem_slogan_final(tokens, tokens)
    if n:
        tokens = tokens[:-n]
    return " ".join(tokens) or nome_normalizado
