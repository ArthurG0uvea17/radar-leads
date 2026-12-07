-- Casamentos só por nome com similaridade abaixo de dedupe.limiar_nome_aplicar (D-035).
-- Nada é aplicado ao negócio: os dados da fonte ficam aqui até o Arthur confirmar ou recusar.

CREATE TABLE candidatos_casamento (
  id             INTEGER PRIMARY KEY,
  business_id    INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
  fonte          TEXT NOT NULL,
  id_externo     TEXT NOT NULL,
  nome_fonte     TEXT NOT NULL,
  similaridade   REAL,
  dados          TEXT NOT NULL DEFAULT '{}',
  status         TEXT NOT NULL DEFAULT 'pendente' CHECK (status IN ('pendente','confirmado','recusado')),
  criado_em      TEXT NOT NULL,
  atualizado_em  TEXT NOT NULL,
  UNIQUE (fonte, id_externo)
);
CREATE INDEX ix_candidatos_business ON candidatos_casamento(business_id);
