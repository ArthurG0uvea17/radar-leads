-- 0001: schema inicial do radar-leads (Fase 1)

CREATE TABLE runs (
  id           INTEGER PRIMARY KEY,
  inicio       TEXT NOT NULL,
  fim          TEXT,
  parametros   TEXT NOT NULL DEFAULT '{}',
  resultado    TEXT NOT NULL DEFAULT '{}',
  erros        TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE businesses (
  id                  INTEGER PRIMARY KEY,
  nome                TEXT NOT NULL,
  nome_normalizado    TEXT NOT NULL,
  razao_social        TEXT,
  categoria           TEXT,
  cidade              TEXT,
  cidade_normalizada  TEXT,
  regiao              TEXT,                 -- UF no Brasil; estado/província no exterior
  pais                TEXT NOT NULL DEFAULT 'BR',
  endereco            TEXT,
  lat                 REAL,
  lon                 REAL,
  telefone_e164       TEXT,                 -- contato principal (não compartilhado)
  email               TEXT,
  site_url            TEXT,
  redes               TEXT NOT NULL DEFAULT '{}',
  cnpj                TEXT,
  tipo_pessoa         TEXT NOT NULL DEFAULT 'desconhecido'
                      CHECK (tipo_pessoa IN ('pj','mei','empresario_individual','desconhecido')),
  data_abertura       TEXT,
  primeira_fonte      TEXT NOT NULL,
  origem_campos       TEXT NOT NULL DEFAULT '{}',
  criado_em           TEXT NOT NULL,
  atualizado_em       TEXT NOT NULL
);
CREATE INDEX ix_businesses_telefone ON businesses(telefone_e164);
CREATE INDEX ix_businesses_nome_cidade ON businesses(nome_normalizado, cidade_normalizada);
CREATE INDEX ix_businesses_cidade ON businesses(cidade_normalizada);
CREATE UNIQUE INDEX ux_businesses_cnpj ON businesses(cnpj) WHERE cnpj IS NOT NULL;

CREATE TABLE business_contacts (
  id           INTEGER PRIMARY KEY,
  business_id  INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
  tipo         TEXT NOT NULL CHECK (tipo IN ('telefone','email','whatsapp','rede','site')),
  valor        TEXT NOT NULL,
  fonte        TEXT NOT NULL,
  movel        INTEGER,
  criado_em    TEXT NOT NULL,
  UNIQUE (business_id, tipo, valor)
);
CREATE INDEX ix_contacts_tipo_valor ON business_contacts(tipo, valor);

CREATE TABLE source_records (
  id                INTEGER PRIMARY KEY,
  business_id       INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
  fonte             TEXT NOT NULL,
  id_externo        TEXT NOT NULL,
  payload_resumido  TEXT NOT NULL DEFAULT '{}',
  coletado_em       TEXT NOT NULL,
  UNIQUE (fonte, id_externo)
);
CREATE INDEX ix_source_records_business ON source_records(business_id);

CREATE TABLE inspections (
  id               INTEGER PRIMARY KEY,
  business_id      INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
  classe_site      TEXT NOT NULL
                   CHECK (classe_site IN ('sem_site','so_rede_social','construtor_gratuito','site_real','site_quebrado')),
  confianca        TEXT NOT NULL DEFAULT 'alta' CHECK (confianca IN ('baixa','media','alta')),
  url_testada      TEXT,
  url_final        TEXT,
  http_status      INTEGER,
  tecnologia       TEXT,
  ssl              INTEGER,
  mobile           INTEGER,
  tempo_ms         INTEGER,
  form_contato     INTEGER,
  analytics        TEXT NOT NULL DEFAULT '[]',
  whatsapp         TEXT,
  whatsapp_origem  TEXT,
  emails           TEXT NOT NULL DEFAULT '[]',
  telefones        TEXT NOT NULL DEFAULT '[]',
  redes            TEXT NOT NULL DEFAULT '{}',
  paginas          INTEGER NOT NULL DEFAULT 0,
  erro             TEXT,
  inspecionado_em  TEXT NOT NULL
);
CREATE INDEX ix_inspections_business ON inspections(business_id, inspecionado_em);

CREATE TABLE scores (
  id             INTEGER PRIMARY KEY,
  business_id    INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
  score          REAL NOT NULL,
  breakdown      TEXT NOT NULL,
  versao_config  TEXT NOT NULL,
  run_id         INTEGER REFERENCES runs(id),
  calculado_em   TEXT NOT NULL
);
CREATE INDEX ix_scores_business ON scores(business_id, calculado_em);

CREATE TABLE leads_status (
  business_id    INTEGER PRIMARY KEY REFERENCES businesses(id) ON DELETE CASCADE,
  status         TEXT NOT NULL DEFAULT 'novo'
                 CHECK (status IN ('novo','revisado','contatado','descartado','cliente')),
  notas          TEXT,
  reportado_em   TEXT,
  atualizado_em  TEXT NOT NULL
);

CREATE TABLE suppression (
  id         INTEGER PRIMARY KEY,
  tipo       TEXT NOT NULL CHECK (tipo IN ('telefone','email','cnpj','dominio')),
  valor      TEXT NOT NULL,
  motivo     TEXT,
  criado_em  TEXT NOT NULL,
  UNIQUE (tipo, valor)
);

CREATE TABLE quota_ledger (
  fonte           TEXT NOT NULL,
  periodo         TEXT NOT NULL,
  unidade         TEXT NOT NULL,
  consumido       REAL NOT NULL DEFAULT 0,
  limite          REAL NOT NULL,
  custo_estimado  REAL NOT NULL DEFAULT 0,
  atualizado_em   TEXT NOT NULL,
  PRIMARY KEY (fonte, periodo, unidade)
);

CREATE TABLE quota_events (
  id              INTEGER PRIMARY KEY,
  fonte           TEXT NOT NULL,
  unidade         TEXT NOT NULL,
  quantidade      REAL NOT NULL,
  custo_estimado  REAL,
  custo_real      REAL,
  run_id          INTEGER,
  nota            TEXT,
  ts              TEXT NOT NULL
);
CREATE INDEX ix_quota_events ON quota_events(fonte, unidade, ts);
