-- Três status novos no funil (D-051): respondeu, sem_interesse e ignorado. Só acrescenta: os cinco antigos continuam
-- válidos, nenhuma linha muda de status e o relatório continua puxando só "novo".
-- O SQLite não altera um CHECK existente: a tabela é recriada com os mesmos dados (como na 0002).

CREATE TABLE leads_status_nova (
  business_id    INTEGER PRIMARY KEY REFERENCES businesses(id) ON DELETE CASCADE,
  status         TEXT NOT NULL DEFAULT 'novo'
                 CHECK (status IN ('novo','revisado','contatado','respondeu','sem_interesse','ignorado',
                                   'descartado','cliente')),
  notas          TEXT,
  reportado_em   TEXT,
  atualizado_em  TEXT NOT NULL
);

INSERT INTO leads_status_nova (business_id, status, notas, reportado_em, atualizado_em)
SELECT business_id, status, notas, reportado_em, atualizado_em
FROM leads_status;

DROP TABLE leads_status;
ALTER TABLE leads_status_nova RENAME TO leads_status;
