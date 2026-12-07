"""Layout dos dados abertos do CNPJ (documento "Novo layout dos dados abertos do CNPJ", RFB).

CSV sem cabeçalho, separador ';', aspas '"', codificação latin-1. Validado na importação (D-006).
Sócios NÃO é usado (dados pessoais desnecessários).
"""

from __future__ import annotations

import re

LAYOUT: dict[str, list[str]] = {
    "estabelecimentos": [
        "cnpj_basico", "cnpj_ordem", "cnpj_dv", "identificador_matriz_filial", "nome_fantasia",
        "situacao_cadastral", "data_situacao_cadastral", "motivo_situacao_cadastral", "nome_cidade_exterior",
        "pais", "data_inicio_atividade", "cnae_fiscal_principal", "cnae_fiscal_secundaria", "tipo_logradouro",
        "logradouro", "numero", "complemento", "bairro", "cep", "uf", "municipio", "ddd_1", "telefone_1",
        "ddd_2", "telefone_2", "ddd_fax", "fax", "correio_eletronico", "situacao_especial",
        "data_situacao_especial",
    ],
    "empresas": [
        "cnpj_basico", "razao_social", "natureza_juridica", "qualificacao_responsavel", "capital_social",
        "porte_empresa", "ente_federativo_responsavel",
    ],
    "simples": [
        "cnpj_basico", "opcao_simples", "data_opcao_simples", "data_exclusao_simples", "opcao_mei",
        "data_opcao_mei", "data_exclusao_mei",
    ],
    "municipios": ["codigo", "descricao"],
    "cnaes": ["codigo", "descricao"],
    "naturezas": ["codigo", "descricao"],
}

# Nomes dos zips publicados pela RFB (case-insensitive).
PADROES_ZIP: dict[str, re.Pattern[str]] = {
    "estabelecimentos": re.compile(r"^estabelecimentos?\d*\.zip$", re.I),
    "empresas": re.compile(r"^empresas\d*\.zip$", re.I),
    "simples": re.compile(r"^simples.*\.zip$", re.I),
    "municipios": re.compile(r"^municipios.*\.zip$", re.I),
    "cnaes": re.compile(r"^cnaes.*\.zip$", re.I),
    "naturezas": re.compile(r"^naturezas.*\.zip$", re.I),
}
OBRIGATORIOS = ("estabelecimentos", "empresas", "municipios")

SITUACAO_ATIVA = "02"
NATUREZA_EMPRESARIO_INDIVIDUAL = "2135"
