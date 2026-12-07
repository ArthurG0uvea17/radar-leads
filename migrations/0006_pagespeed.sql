-- PageSpeed Insights por negócio (D-046): desempenho no celular do site próprio. Alimenta a oportunidade
-- "reforma do site" e não entra na nota do lead. Uma linha por medição, inclusive a que falhou (erro preenchido),
-- para não medir de novo antes de `fontes.pagespeed.remedir_apos_dias`.
CREATE TABLE pagespeed (
  id              INTEGER PRIMARY KEY,
  business_id     INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
  url             TEXT NOT NULL,
  estrategia      TEXT NOT NULL DEFAULT 'mobile',
  nota_desempenho INTEGER,
  lcp_ms          REAL,
  cls             REAL,
  tbt_ms          REAL,
  resumo          TEXT,
  erro            TEXT,
  medido_em       TEXT NOT NULL
);
CREATE INDEX ix_pagespeed_business ON pagespeed (business_id, medido_em);
