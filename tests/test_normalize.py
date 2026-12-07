from __future__ import annotations

import pytest

from radar_leads.normalize.address import (
    dominio_email,
    email_corporativo,
    host,
    montar_endereco,
    normalizar_cidade,
    normalizar_email,
    normalizar_endereco,
    normalizar_url,
)
from radar_leads.normalize.names import nome_exibicao, normalizar_nome, remover_cpf
from radar_leads.normalize.phone import (
    digitos_whatsapp,
    is_celular_br,
    normalizar_telefone,
    split_telefones,
    telefone_de_partes,
)

# ---- telefones -------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "e164", "movel"),
    [
        ("(21) 90000-0024", "+5521900000024", True),
        ("21900000024", "+5521900000024", True),
        ("+55 21 90000-0024", "+5521900000024", True),
        ("55 21 900000024", "+5521900000024", True),
        ("021 90000-0024", "+5521900000024", True),            # 0 + DDD
        ("0 21 21 90000-0024", "+5521900000024", True),        # código de operadora
        ("(0xx21) 2000-0002", "+552120000002", False),
        ("+55 21 2000-0002", "+552120000002", False),
        ("0800 000 0001", "+558000000001", False),
        ("Tel: (21) 2000-0002", "+552120000002", False),
        ("WhatsApp: 21 90000 0024", "+5521900000024", True),
    ],
)
def test_telefones_br_validos(raw, e164, movel):
    p = normalizar_telefone(raw, "BR")
    assert p is not None
    assert p.e164 == e164
    assert p.movel is movel


# Celular sem DDD: 90100-0001, e não 90000-..., porque sem DDD um número que começa com 900 vira 0900 (tarifado)
@pytest.mark.parametrize("raw", ["", None, "123", "(21) 8000-0000", "90100-0001", "abc", "0000000000"])
def test_telefones_invalidos(raw):
    assert normalizar_telefone(raw, "BR") is None


def test_ddd_padrao_completa_numero_sem_ddd():
    assert normalizar_telefone("90100-0001", "BR") is None
    p = normalizar_telefone("90100-0001", "BR", ddd_padrao="21")
    assert p and p.e164 == "+5521901000001" and p.movel


def test_regiao_configuravel_exterior():
    p = normalizar_telefone("(415) 555-0132", "US")
    assert p is None or p.e164.startswith("+1")
    uk = normalizar_telefone("020 7946 0958", "GB")
    assert uk and uk.e164 == "+442079460958" and uk.regiao == "GB"
    pt = normalizar_telefone("910 000 001", "PT")
    assert pt and pt.e164 == "+351910000001" and pt.movel


def test_split_varios_numeros():
    assert split_telefones("21 2000-0002; 21 90000-0024") == ["21 2000-0002", "21 90000-0024"]
    assert split_telefones("(21) 2000-0002 / (21) 90000-0024") == ["(21) 2000-0002", "(21) 90000-0024"]
    assert split_telefones("+55 21 2000-0002, +55 21 90000-0024") == ["+55 21 2000-0002", "+55 21 90000-0024"]
    assert split_telefones(None) == []


def test_formato_cnpj_ddd_separado():
    assert telefone_de_partes("21  ", "20000002") == "2120000002"
    assert telefone_de_partes("", "20000002") == "20000002"
    assert telefone_de_partes("21", "") is None
    assert telefone_de_partes("21", "00000000") is None


def test_celular_br_e_whatsapp():
    assert is_celular_br("+5521900000024")
    assert not is_celular_br("+552120000002")
    assert not is_celular_br("+351910000001")
    assert not is_celular_br(None)
    assert digitos_whatsapp("+5521900000024") == "5521900000024"


# ---- nomes -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("nome", "esperado"),
    [
        ("Barbearia do Zé LTDA", "barbearia do ze"),
        ("BARBEARIA DO ZE - ME", "barbearia do ze"),
        ("Mercado Mega ME", "mercado mega"),
        ("Padaria Pão & Cia Ltda", "padaria pao"),
        ("Sabor e Cia", "sabor"),
        ("Auto Peças Silva EIRELI EPP", "auto pecas silva"),
        ("Construtora Alfa S/A", "construtora alfa"),
        ("Construtora Alfa S.A.", "construtora alfa"),
        ("Mecânica Mercúrio", "mecanica mercurio"),   # "me" dentro de palavra não é sufixo
        ("Merenda Melodia", "merenda melodia"),
        ("JOAO DA SILVA 12345678901", "joao da silva"),
        ("  Salão   Glamour  ", "salao glamour"),
        ("ME", "me"),
        ("", ""),
        (None, ""),
        # D-043: apóstrofo e "'s"
        ("Zeca's Barbearia", "zeca barbearia"),
        ("Zeca’s Barbearia", "zeca barbearia"),  # apóstrofo curvo
        ("ZECA´S BARBEARIA", "zeca barbearia"),  # acento agudo no lugar do apóstrofo
        ("Pingo D'Água", "pingo dagua"),
        ("D'Sorriso Lanches", "dsorriso lanches"),  # "'s" no meio da palavra não é possessivo
        ("Zecas Barbearia", "zecas barbearia"),  # sem apóstrofo o "s" fica
        # D-043: sufixos com ponto e no meio do nome
        ("ZECA BARBEARIA M.E.", "zeca barbearia"),
        ("Mercado Alfa E.P.P.", "mercado alfa"),
        ("Barbearia Exemplo Eireli Filial", "barbearia exemplo filial"),
        ("Comercial Beta Ltda - Loja 2", "comercial beta loja 2"),
        ("Com. e Ind. Gama", "com e ind gama"),  # "m. e" de "Com. e" não vira "me"
        ("Lanches Me Acha", "lanches me acha"),  # "me" só sai do fim
    ],
)
def test_normalizar_nome(nome, esperado):
    assert normalizar_nome(nome) == esperado


@pytest.mark.parametrize(
    ("a", "b"),
    [("Zeca's", "Zeca"), ("Zeca's Barbearia", "ZECA BARBEARIA ME"), ("Pingo D'Água", "pingo dagua"),
     ("Bob´s", "BOB'S"), ("Fulano’s Bar", "Fulano's Bar Ltda")],
)
def test_normalizacao_junta_os_dois_lados(a, b):
    assert normalizar_nome(a) == normalizar_nome(b)


@pytest.mark.parametrize(
    ("a", "b"),
    [("Zeca's Barbearia", "Zecas Barbearia"), ("Pingo D'Água", "Pingo de Água"), ("Bar do Zeca", "Zeca's Bar")],
)
def test_normalizacao_nao_junta_nomes_diferentes(a, b):
    assert normalizar_nome(a) != normalizar_nome(b)


def test_chave_de_rede_mantem_o_s_do_possessivo():
    from radar_leads.normalize.names import chave_de_rede

    assert chave_de_rede("Bob's") == chave_de_rede("BOB´S") == "bob s"
    assert chave_de_rede("Bar do Bob") == "bar do bob"


def test_remover_cpf():
    assert remover_cpf("MARIA SOUZA 123.456.789-01") == "MARIA SOUZA"
    assert remover_cpf("MARIA SOUZA 12345678901") == "MARIA SOUZA"
    assert remover_cpf("Oficina 2000") == "Oficina 2000"
    assert remover_cpf(None) is None


def test_nome_exibicao():
    assert nome_exibicao("BARBEARIA DO ZE") == "Barbearia do Ze"
    assert nome_exibicao("Burger House") == "Burger House"
    assert nome_exibicao("DE EXEMPLO ESTETICA") == "De Exemplo Estetica"


# ---- endereço, e-mail, URL ------------------------------------------------


def test_cidade():
    assert normalizar_cidade("Rio Bonito") == "rio bonito"
    assert normalizar_cidade("RIO BONITO - RJ") == "rio bonito"
    assert normalizar_cidade("Rio Bonito/RJ") == "rio bonito"
    assert normalizar_cidade("São João del-Rei") == "sao joao del rei"
    assert normalizar_cidade(None) is None


def test_endereco():
    a = normalizar_endereco("R. Dr. Matta, nº 123 - Centro")
    b = normalizar_endereco("Rua Dr Matta 123, Centro")
    assert a == b
    assert normalizar_endereco("Av. Sete de Maio, 10") == "avenida sete de maio 10"
    assert montar_endereco("RUA", "  DR MATTA ", None, "123") == "RUA, DR MATTA, 123"
    assert montar_endereco(None, "") is None


def test_email():
    assert normalizar_email(" Contato@Padaria.com.BR ") == "contato@padaria.com.br"
    assert normalizar_email("mailto:oi@x.com?subject=Oi") == "oi@x.com"
    assert normalizar_email("invalido@") is None
    assert normalizar_email("logo@2x.png") is None
    assert normalizar_email("banner@3x.webp") is None
    assert dominio_email("a@Padaria.com.br") == "padaria.com.br"
    assert email_corporativo("contato@padaria.com.br")
    assert not email_corporativo("fulano@gmail.com")
    assert not email_corporativo(None)


def test_url():
    assert normalizar_url("www.Padaria.com.br") == "https://www.padaria.com.br/"
    assert normalizar_url("http://padaria.com.br/contato#x") == "http://padaria.com.br/contato"
    assert normalizar_url("ftp://x.com") is None
    assert normalizar_url("não tem") is None
    assert normalizar_url("localhost") is None
    assert host("https://WWW.Padaria.com.br/x") == "padaria.com.br"
    assert host("padaria.com.br") == "padaria.com.br"
    assert host(None) is None


def test_email_digitado_errado_e_de_contador_nao_sao_dominio_proprio():
    from radar_leads.normalize.address import email_de_contador, provedor_com_erro

    erros = {"gmil.com": "gmail.com", "gmai.com": "gmail.com", "gmail.conm": "gmail.com",
             "hotmai.com": "hotmail.com", "altlook.com": "outlook.com", "outlok.com": "outlook.com"}
    for dom, certo in erros.items():
        assert provedor_com_erro(dom) == certo, dom
        assert not email_corporativo(f"x@{dom}")
    # domínio curto a 2 edições pode ser real (gmax.com); provedores certos e domínios reais não são erro
    for dom in ("gmax.com", "gmail.com", "yahoo.com.br", "navalha.com.br", "barbeariaalfa.com.br"):
        assert provedor_com_erro(dom) is None, dom
    assert email_corporativo("contato@navalha.com.br")
    for e in ("sac@exemplocontabilidade.com.br", "fulanocontabilidade@gmail.com", "contadora.exemplo@hotmail.com",
              "fiscal@escritoriocontábil.com.br"):
        assert email_de_contador(e) and not email_corporativo(e), e
    assert not email_de_contador("contato@navalha.com.br") and not email_de_contador(None)


def test_excecoes_do_detector_de_digitacao():
    from rapidfuzz.distance import OSA

    from radar_leads.normalize.address import NAO_SAO_ERRO_DE_DIGITACAO, provedor_com_erro

    assert "hotmart.com" in NAO_SAO_ERRO_DE_DIGITACAO
    # sem a exceção, hotmart.com cairia na regra: 2 edições de hotmail.com em domínio com 10+ caracteres
    assert OSA.distance("hotmart.com", "hotmail.com") == 2 and len("hotmart.com") >= 10
    for dom in NAO_SAO_ERRO_DE_DIGITACAO:
        assert provedor_com_erro(dom) is None, dom
    assert email_corporativo("contato@hotmart.com")
    # a exceção é exata: erros de verdade perto do mesmo provedor continuam detectados
    for dom in ("hotmai.com", "hotmial.com", "hotmal.com"):
        assert provedor_com_erro(dom) == "hotmail.com", dom


# ---- nome do Google Maps sem propaganda (D-036) ------------------------------------------------------------------


def test_limpa_propaganda_dos_nomes_reais_do_maps():
    from radar_leads.normalize.names import limpar_nome_maps

    casos = {
        "Exemplo Burger | Hamburgueria e Pizzaria em Rio Bonito": "Exemplo Burger",
        "Barbearia Beltrano Exemplo - 1ª Barbearia por assinatura da Região - Barbearia em Rio Bonito":
            "Barbearia Beltrano Exemplo",
        "Restaurante Exemplo 58 - Comida Mineira a Kilo": "Restaurante Exemplo 58",
        "Studio Fulana Exemplo / Salão de Beleza em Rio Bonito": "Studio Fulana Exemplo",
        "Vaccine Exemplo - RIo Bonito - RJ": "Vaccine Exemplo",
        "Restaurante Exemplo (Dona Fulana)": "Restaurante Exemplo",
        "Dra Fulana Exemplo- Emagrecimento e estética avançada": "Dra Fulana Exemplo",
        # sem separador: "em <cidade>" e a lista de tipos depois de um nome que já diz o tipo
        "Exemplo Burger Hamburgueria e Pizzaria em Rio Bonito": "Exemplo Burger",
        "Auto-Peças Exemplo em Rio Bonito - RJ": "Auto-Peças Exemplo",
    }
    for nome, esperado in casos.items():
        assert limpar_nome_maps(nome, "Rio Bonito") == esperado, nome


def test_nao_corta_o_que_faz_parte_do_nome():
    from radar_leads.normalize.names import limpar_nome_maps

    for nome in ["Petiscos do Exemplo Bar e Restaurante",          # tipo é o próprio nome: não há outro tipo antes
                 "Hamburgueria e Pizzaria do Exemplo",       # lista de tipos no começo
                 "Fulano Burger Lanches",                 # um tipo só no fim não é lista de slogan
                 "Oficina Mecânica & Elétrica",
                 "Auto-Peças Rio Bonito",               # hífen sem espaço; cidade sem "em" pode ser o nome
                 "Burguer Exemplo Rio Bonito",
                 "Brasa Exemplo Hambúrguer e Churrasco na Brasa",
                 "Barbearia em Rio Bonito",             # sobraria só "Barbearia": não identifica ninguém
                 "Bar e Restaurante",
                 "Pesqueiro_XYZ"]:
        assert limpar_nome_maps(nome, "Rio Bonito") == nome, nome
    # o começo genérico não sobra sozinho: junta com o pedaço seguinte
    assert limpar_nome_maps("Studio de Beleza - Espaço Exemplo", "Rio Bonito") == "Studio de Beleza Espaço Exemplo"


def test_chave_de_casamento_tira_cidade_e_lista_de_tipos_dos_dois_lados():
    from radar_leads.normalize.names import chave_de_casamento

    assert chave_de_casamento("exemplo burger hamburgueria e pizzaria", "rio bonito") == "exemplo burger"
    assert chave_de_casamento("burguer exemplo rio bonito", "rio bonito") == "burguer exemplo"
    assert chave_de_casamento("auto pecas rio bonito", "rio bonito") == "auto pecas"
    assert chave_de_casamento("barbearia rio bonito", "rio bonito") == "barbearia rio bonito"  # sobraria genérico
    petiscos = "petiscos do exemplo bar e restaurante"
    assert chave_de_casamento(petiscos, "rio bonito") == petiscos
