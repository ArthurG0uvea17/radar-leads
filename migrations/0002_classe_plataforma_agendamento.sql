-- Nova classe de site: plataforma_agendamento (agenda online de terceiros, D-033).
-- O SQLite não altera um CHECK existente: a tabela é recriada com os mesmos dados e o mesmo índice.

CREATE TABLE inspections_nova (
  id               INTEGER PRIMARY KEY,
  business_id      INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
  classe_site      TEXT NOT NULL
                   CHECK (classe_site IN ('sem_site','so_rede_social','plataforma_agendamento',
                                          'construtor_gratuito','site_real','site_quebrado')),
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

INSERT INTO inspections_nova (id, business_id, classe_site, confianca, url_testada, url_final, http_status,
                              tecnologia, ssl, mobile, tempo_ms, form_contato, analytics, whatsapp, whatsapp_origem,
                              emails, telefones, redes, paginas, erro, inspecionado_em)
SELECT id, business_id, classe_site, confianca, url_testada, url_final, http_status,
       tecnologia, ssl, mobile, tempo_ms, form_contato, analytics, whatsapp, whatsapp_origem,
       emails, telefones, redes, paginas, erro, inspecionado_em
FROM inspections;

DROP TABLE inspections;
ALTER TABLE inspections_nova RENAME TO inspections;
CREATE INDEX ix_inspections_business ON inspections(business_id, inspecionado_em);
