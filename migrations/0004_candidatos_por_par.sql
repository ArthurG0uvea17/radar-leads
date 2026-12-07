-- Candidato de casamento passa a ser um PAR (registro da fonte x negócio do banco), D-041.
-- Assim a recusa de um par fica guardada e não é proposta de novo, mesmo que o mesmo registro pareça com outro
-- negócio depois. O SQLite não altera um UNIQUE existente: a tabela é recriada com os mesmos dados.

CREATE TABLE candidatos_casamento_nova (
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
  UNIQUE (fonte, id_externo, business_id)
);

INSERT INTO candidatos_casamento_nova (id, business_id, fonte, id_externo, nome_fonte, similaridade, dados, status,
                                       criado_em, atualizado_em)
SELECT id, business_id, fonte, id_externo, nome_fonte, similaridade, dados, status, criado_em, atualizado_em
FROM candidatos_casamento;

DROP TABLE candidatos_casamento;
ALTER TABLE candidatos_casamento_nova RENAME TO candidatos_casamento;
CREATE INDEX ix_candidatos_business ON candidatos_casamento(business_id);
CREATE INDEX ix_candidatos_registro ON candidatos_casamento(fonte, id_externo);
