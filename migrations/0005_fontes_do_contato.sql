-- D-044: todas as fontes que trouxeram cada contato, não só a primeira. O lead de MEI/EI só mostra canal que uma
-- fonte pública (Maps, OSM) trouxe, e o telefone do Maps igual ao do cadastro do CNPJ ficava gravado só como CNPJ.
ALTER TABLE business_contacts ADD COLUMN fontes TEXT;

UPDATE business_contacts SET fontes = fonte;

-- Dados já gravados: negócio casado com um lugar do Maps pela camada de telefone e com um único telefone. O lugar do
-- Maps tinha esse telefone (foi por ele que casou), então ele também é do Maps. Com dois ou mais telefones não dá
-- para saber qual foi, e nada é marcado.
UPDATE business_contacts
SET fontes = fontes || ',' || (
    SELECT sr.fonte FROM source_records sr
    WHERE sr.business_id = business_contacts.business_id
      AND sr.fonte IN ('apify', 'google_places', 'outscraper')
      AND json_extract(sr.payload_resumido, '$.casamento.camada') = 'telefone'
    ORDER BY sr.id LIMIT 1)
WHERE tipo = 'telefone'
  AND fonte NOT IN ('apify', 'google_places', 'outscraper')
  AND EXISTS (
    SELECT 1 FROM source_records sr
    WHERE sr.business_id = business_contacts.business_id
      AND sr.fonte IN ('apify', 'google_places', 'outscraper')
      AND json_extract(sr.payload_resumido, '$.casamento.camada') = 'telefone')
  AND (SELECT COUNT(*) FROM business_contacts c2
       WHERE c2.business_id = business_contacts.business_id AND c2.tipo = 'telefone') = 1;
