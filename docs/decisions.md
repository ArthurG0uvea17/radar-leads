# Decisões e dúvidas registradas

Formato: **D-NNN, título** · data · status (decidido / pendente / spike) · quem decidiu.

---

## D-001 Python 3.12 no venv
2026-12-01 · decidido · Arthur
A máquina só tinha o 3.14. Instalado o 3.12.10 com `py install 3.12`, e o venv usa o 3.12, como na spec,
para evitar surpresa com wheels de duckdb e selectolax. `requires-python = ">=3.12"`.

## D-002 Subpacote `inspection/` em vez de `inspect/`
2026-12-01 · decidido · Arthur
Assim não há colisão com o módulo `inspect` da biblioteca padrão (usado por pytest e pydantic) quando
algum script roda de dentro da pasta do pacote.

## D-003 Dependências mínimas
2026-12-01 · decidido · Arthur
- Parser HTML: só **selectolax**. bs4 ficou de fora, porque um parser basta.
- **tldextract** ficou de fora: na primeira execução ele baixa a Public Suffix List, uma chamada externa
  fora da lista aprovada. O host é extraído com `urllib.parse`, removendo o `www.`.
- Sem pandas nem structlog: o DuckDB e o `logging` da stdlib (JSON + arquivo rotativo) cobrem.
- Os mocks de HTTP usam `httpx.MockTransport` (nativo). O `pytest-socket` bloqueia a rede em todos os testes.
- O DuckDB instalado é o 2.0.1. Uma "relation" não tem mais `fetchone()`; use `con.execute(...).fetchone()`.
  O `read_csv(..., encoding='latin-1')` foi testado e decodifica corretamente (Ã, Ç etc.).

## D-004 Endereço atual dos dados abertos do CNPJ (spike)
2026-12-01 · spike concluído · Arthur (acesso só a `arquivos.receitafederal.gov.br` e `dados.gov.br`)
- `https://dadosabertos.rfb.gov.br/CNPJ/dados_abertos_cnpj/`: **timeout** (20 s). Endereço antigo, fora do ar.
- `https://arquivos.receitafederal.gov.br/dados/cnpj/dados_abertos_cnpj/` e `/cnpj/dados_abertos_cnpj/`: **404**.
- `https://arquivos.receitafederal.gov.br/` redireciona para um **compartilhamento público Nextcloud**:
  `https://arquivos.receitafederal.gov.br/index.php/s/gn672Ad4CF8N6TK`, cujas pastas de topo são `Dados/`,
  `Documentos/` e `Programas/` (listadas com um único PROPFIND WebDAV).
- **`https://arquivos.receitafederal.gov.br/robots.txt` = `User-agent: *` / `Disallow: /`.** Pela regra 3
  (respeitar robots.txt), **o radar não baixa nada desse servidor automaticamente** e não fiz nenhum outro
  acesso a ele depois de ler o robots.
- `dados.gov.br`: a API (`/api/publico/conjuntos-dados/...`) responde **401** (exige autenticação) e a página do
  conjunto é uma SPA sem os links no HTML. Não fui além disso.

**Consequência:** `radar cnpj sync --origem <pasta>` processa zips que **você baixa pelo navegador** a partir
do link acima (pasta `Dados/`, mês mais recente). Arquivos necessários: `Estabelecimentos0..9.zip`,
`Empresas0..9.zip`, `Simples.zip`, `Municipios.zip`, `Cnaes.zip`, `Naturezas.zip`.
**Decidido (Arthur, 2026-12-01):** sem download automático. O Arthur baixa os zips pelo navegador e o radar
só importa a pasta local (`radar cnpj sync --origem`).

## D-005 Manter os zips do CNPJ após recortar
2026-12-01 · decidido · Arthur
`fontes.cnpj_receita.manter_zips: true`. Com isso dá para refazer o recorte com outras UFs sem baixar de novo.

## D-006 Layout dos arquivos do CNPJ e minimização de dados
2026-12-01 · decidido (validar na 1ª carga real) · Arthur
- O layout segue o documento "Novo layout dos dados abertos do CNPJ" da RFB: CSV sem cabeçalho, separador `;`,
  aspas `"`, latin-1. Estabelecimentos tem 30 colunas, Empresas 7, Simples 7, Municipios e Cnaes 2.
  O importador **confere a quantidade de colunas** e aborta com erro claro se o layout mudar.
- **Sócios não é baixado nem lido.** São dados pessoais de sócios, desnecessários para o objetivo (LGPD, minimização).
- O código de município da RFB **não é o do IBGE**. O casamento é por nome normalizado + UF usando
  `Municipios.zip`, sem chamar API do IBGE (fora da lista aprovada).

## D-007 robots.txt do Overpass (`Disallow: /api/`)
2026-12-01 · **decidido: liberar** · Arthur
`https://overpass-api.de/robots.txt` tem `User-agent: *` / `Disallow: /api/`. Leitura possível: o robots mira
crawlers de busca, e o uso programático da API segue a política de uso da instância (limites diários).
**Decisão do Arthur:** liberar só a fonte `osm_overpass`, com `respeitar_robots_txt: false` no
`config.local.yaml` (fora do git). O padrão do `config.yaml` continua `true`, então uma instalação nova começa
bloqueada.
Salvaguardas que continuam valendo:
- cerca de 2 requisições por cidade;
- cache em disco por dias;
- cota de 200 req/dia com margem de 10%;
- pausa entre chamadas;
- User-Agent identificável.
A exceção **não se estende** ao `site_inspector`: sites de negócios sempre têm o robots.txt respeitado.

## D-008 MEI e empresário individual fora do topo do relatório
2026-12-01 · decidido · Arthur
`tipo_pessoa` vem de natureza jurídica 213-5 (empresário individual) e de `opcao_mei = S` (Simples).
Esses negócios entram no banco, marcados, e ficam fora do topo do relatório diário
(`relatorio.incluir_pessoa_fisica_no_topo: false`). O relatório mostra só a contagem dos omitidos.
Se a razão social trouxer dígitos de CPF, eles são removidos antes de gravar.
Em parte substituído pelo D-044 (2026-12-04): com `relatorio.mei_canal_publico` ligada, MEI/EI com canal público do
próprio negócio entra no relatório, só com esse canal.

## D-009 "sem_site" tem confiança
2026-12-01 · decidido · Arthur
Ausência de URL numa fonte significa "desconhecido", não "não tem". A classe `sem_site` sai com confiança:
- `baixa`: só fontes sem campo de site confiável (OSM ou CNPJ) foram consultadas;
- `media`: além disso, o domínio do e-mail corporativo foi testado e não respondeu;
- `alta`: só com fonte baseada no Google Maps (Fase 2/3).

O peso `sem_site` é multiplicado por `scoring.confianca_sem_site`. Os rascunhos dizem "não encontrei um site",
nunca "vocês não têm site".

## D-010 Telefones e e-mails compartilhados (contador)
2026-12-01 · decidido · Arthur
No CNPJ é comum o telefone ou e-mail cadastrado ser do escritório de contabilidade. Um contato que aparece em
`dedupe.telefone_compartilhado_min` (3) ou mais negócios distintos é tratado como compartilhado: não serve para
dedupe nem vira contato principal.

## D-011 Classe `construtor_gratuito`
2026-12-01 · decidido · Arthur
- `construtor_gratuito`: o site está num **subdomínio** de construtor (`*.wixsite.com`, `*.wordpress.com`,
  `*.webnode.*`, `*.blogspot.com`, `sites.google.com`, `linktr.ee`, `*.site123.me`, `*.godaddysites.com` etc.).
- Construtor detectado em **domínio próprio** (Wix, Webnode etc.): fica `site_real` com `tecnologia` preenchida
  e o sinal `construtor_dominio_proprio` (peso pequeno).

## D-012 Semântica do guard de cota
2026-12-01 · decidido · Arthur
- Teto efetivo = `limite × (1 − margem)`. Bloqueia se `consumido + pedido > teto` (igual ao teto passa;
  qualquer coisa acima bloqueia).
- Fonte com custo ou cota **sem limite configurado = bloqueada** (fail-closed).
- O consumo é registrado **após** a chamada (valor real, se o módulo informar). Se a chamada falha, o consumo
  estimado é registrado mesmo assim (conservador), a menos que o módulo marque explicitamente que nada foi enviado.
- A fonte da verdade é `quota_events` (só recebe inserções). `quota_ledger` é o resumo por período mostrado no
  `radar quota`. `janela30d` soma os eventos dos últimos 30 dias.

## D-013 Dedupe nunca funde CNPJs diferentes
2026-12-01 · decidido · Arthur
As camadas são CNPJ → telefone (não compartilhado) → nome + cidade (+ endereço, se ambos tiverem).
Dois registros com CNPJs diferentes e preenchidos nunca são fundidos. Na fusão, campo vazio é preenchido, e entre
dois valores fica o mais completo (empate mantém o existente). `origem_campos` guarda a fonte de cada campo.

## D-014 Mapeamento CNAE das categorias
2026-12-01 · decidido (confirmar com `Cnaes.zip`) · Arthur
barbearia e salão = 9602-5/01; clínica de estética = 9602-5/02; restaurante = 5611-2/01;
hamburgueria = 5611-2/03 (lanchonetes); oficina = 4520-0/01. Barbearia e salão compartilham o CNAE, e o desempate
é por palavras no nome. As descrições serão conferidas com `Cnaes.zip` na primeira carga.

## D-015 Descoberta de site sem raspar redes sociais
2026-12-01 · decidido · Arthur
Ordem: (a) campo de site da fonte; (b) domínio do e-mail cadastral, quando não é provedor gratuito
(gmail, hotmail, outlook, yahoo, bol, uol, terra, icloud...); (c) URL de perfil social é **registrada, não
acessada**. Instagram, Facebook, TikTok e LinkedIn proíbem coleta automatizada, então a classe fica
`so_rede_social` sem nenhuma requisição a essas plataformas.

## D-016 Política de robots.txt no cliente HTTP
2026-12-01 · decidido · Arthur
- Páginas web (site_inspector): robots.txt **sempre** checado, com o token de agente `radar-leads`.
  robots 4xx = sem restrições; 5xx = tudo bloqueado (RFC 9309). Se o próprio robots.txt falha por
  **erro de rede** (DNS, timeout, recusa, SSL), o site é tratado como inacessível com aquele erro, e não como
  "bloqueado por robots". Nada é baixado do site nesse caso. Falhas de rede no robots não são cacheadas.
- Certificado SSL inválido: a página é lida sem verificação, só para inspeção (leitura), e `ssl = false`.
  HTTPS recusado: tenta uma vez por `http://`.
- Parser HTML: selectolax 1.x com o backend **lexbor**. O backend antigo (modest) foi removido no selectolax 1.0.
- APIs com política de uso própria: a checagem é configurável por fonte e vem ligada por padrão (ver D-007).

## D-017 Opt-out e lista de supressão
2026-12-01 · decidido · Arthur
`radar optout <telefone|email|cnpj|dominio>` grava na tabela `suppression`. Lead que casa com a supressão nunca
aparece em relatório nem export de contato, mesmo se for redescoberto com outro id.
Opt-out por telefone, e-mail ou CNPJ também marca como `descartado` os leads que já estão no banco. Opt-out por domínio
vale só pela supressão: o filtro checa o domínio do e-mail e o host do site.

## D-018 User-Agent identificável sem e-mail pessoal
2026-12-01 · decidido · Arthur
O User-Agent é `radar-leads/0.1 (ferramenta pessoal de prospeccao; +{site})`, com `{site}` vindo de
`remetente.site` no config.local.yaml. Ele identifica a ferramenta e dá um endereço de contato, como pedem as boas
práticas de crawler, sem mandar o e-mail pessoal para cada site e API visitados. Quem preferir e-mail pode
usar `{email}` no `http.user_agent` do config.local.yaml.
Enquanto o remetente estiver com placeholder, o UA leva `https://exemplo.com`. Preencher antes do primeiro run real.

## D-019 Rascunhos e relatório
2026-12-01 · decidido · Arthur
- O rascunho sai em PT para leads do Brasil e em EN para o exterior. Todo rascunho identifica o remetente (nome,
  marca, site, e-mail), diz de onde veio o contato (Receita, OpenStreetMap etc.) e termina com opt-out explícito
  (`SAIR` / `STOP`).
- A observação é sempre do tipo "não encontrei um site", nunca "vocês não têm site": a ausência de site é inferida
  e tem confiança (D-009).
- O link `wa.me` só pré-preenche o texto no WhatsApp de quem clica. Nada é enviado pelo sistema.
- O relatório marca os leads como `reportado_em`, e o próximo relatório não repete os mesmos leads
  (`radar report --todos` repete).
- Leads do exterior levam o aviso "REVISAR CONFORMIDADE ANTES DE CONTATAR" (GDPR/PECR/CAN-SPAM).
- Quando a marca é igual ao nome (ou está vazia), a marca é omitida da apresentação e da assinatura.

## D-020 Relatório só com leads contatáveis
2026-12-02 · decidido · Arthur (após o 1º run real em Rio Bonito)
- No 1º run só com OSM, 23 dos 25 negócios não tinham contato nenhum. Eles entravam no relatório com um rascunho
  que dizia "encontrei o contato de vocês".
- Com `relatorio.exigir_contato: true` (padrão), o relatório só inclui quem tem telefone próprio, WhatsApp ou e-mail.
  Telefone compartilhado (contador, D-010) não conta. Os demais continuam no banco e no CSV, não são marcados como
  reportados, e o cabeçalho do relatório mostra quantos ficaram de fora.
- Correção junto: o SQLite devolve `ssl`, `mobile` e `form_contato` como 0/1. O rascunho comparava com `False` e
  ignorava problemas reais, embora o score já os contasse. Agora 0 = problema medido e `None` = não medido.

## D-021 (Fase 2) Tirar do topo lugares grandes e redes
2026-12-02 · implementado em 2026-12-03 · ativado em 2026-12-03 · Arthur
- Motivo: o 1º colocado em Rio Bonito foi um complexo de beira de estrada (`amenity=restaurant` + `shop=mall` no
  OSM), que não é o público-alvo.
- Regra configurável no `config.yaml` (ex.: `filtros.grandes_e_redes`) com:
  - tags OSM que indicam lugar grande (`shop=mall`, `amenity=fuel`, etc.);
  - presença de `brand`, `brand:wikidata` ou `operator`;
  - lista de nomes de redes e franquias;
  - no CNPJ, porte da empresa e quantidade de filiais do mesmo `cnpj_basico`.
- Ação configurável: tirar do relatório (como MEI hoje) ou aplicar uma penalidade no score. O lead continua no banco,
  e o motivo aparece no CSV.
- Implementação (2026-12-03, `radar_leads/report/grandes.py`). O Arthur pediu três sinais medidos, com os limites
  no bloco `grandes_e_redes` do `config.yaml`:
  - nome na lista `redes`, comparado como palavras inteiras, sem acento e sem pontuação ("Bob's" vira "bob s" e não
    casa com "Bar do Bob"). Termo que aparece em negócio pequeno ("sobrancelhas") não entra na lista;
  - o mesmo nome, com alguma palavra distintiva, em `mesmo_nome_enderecos_min` (3) endereços diferentes no banco.
    Endereços parecidos (token_set_ratio >= `dedupe.limiar_endereco`) e com o mesmo número contam uma vez, para o
    mesmo lugar escrito pelo CNPJ e pelo Maps não virar dois. Na dúvida (um deles sem número), conta como o mesmo:
    a regra erra para menos. Nome genérico ("Restaurante") não conta;
  - `avaliacoes_min` (1000) avaliações no Google Maps.
- Tags do OSM, porte e filiais do CNPJ, previstos acima, ficaram de fora desta versão.
- Ação: com `omitir_do_relatorio: true`, o lugar sai do relatório. O relatório e o `radar report` listam quem saiu,
  com o motivo. No CSV, a coluna `grande_ou_rede` traz o motivo sempre, mesmo com a regra desligada.
- Projeção em Rio Bonito (2026-12-03): nenhum negócio sai do top 30. A regra marca só as 2 unidades de uma rede
  nacional de lanchonetes que está na lista, as duas fora do top 30. O lugar com mais avaliações tem 609; um limite
  de 500 tiraria 2 lugares locais (uma hamburgueria e um restaurante), por isso 1000. Ninguém tem o mesmo
  nome em 3 endereços.
- Ativada em 2026-12-03 (`omitir_do_relatorio: true`), depois de o Arthur conferir a projeção. O top 10 do relatório
  de Rio Bonito não mudou com a regra ligada.
- Teste: `test_grandes_e_redes_sinais_limites_e_chave`, `test_lista_de_redes_do_config_compara_palavras_inteiras`.
- Ampliada em 2026-12-07 (D-052): mais 84 redes comuns de Portugal, da Espanha e do Canadá na lista `redes`. A
  regra continua a mesma: nomes inteiros e só nomes que não aparecem em negócio pequeno por acaso. Nomes de rede
  que também são palavras comuns ficaram de fora, mesmo quando apareceram nos dados.
  Teste: `test_redes_novas_de_portugal_espanha_e_canada_saem_do_relatorio`.

## D-022 (Fase 2) Empresas recém-abertas no cnpj_receita
2026-12-02 · implementado em 2026-12-03 · Arthur
- Filtro `aberta_desde` (data de início de atividade) no `cnpj_receita`, para buscar só empresas abertas a partir de
  uma data (ex.: últimos 12 meses), aplicado na consulta DuckDB ao recorte.
- Peso no scoring para empresas abertas há menos de 12 meses: **já existe** desde a Fase 1 (`empresa_recente: 6`,
  `limiares.empresa_recente_dias: 365`). Só dispara com data de abertura, ou seja, com o CNPJ; o OSM não informa
  essa data. Na Fase 2, revisar o valor do peso, aumentar se fizer sentido, e mostrar a data de abertura no relatório.
- Implementação (2026-12-03):
  - `fontes.cnpj_receita.aberta_desde` no config (padrão `null`, todas as datas) ou `radar run --aberta-desde`, que
    vale por cima do config. Aceita "AAAA-MM-DD" ou "N meses" (contados a partir de hoje). Valor inválido para o run
    antes de qualquer consulta. O filtro entra na consulta DuckDB ao recorte (`data_inicio_atividade >= AAAAMMDD`;
    a coluna é texto e a comparação respeita a ordem das datas). O `--dry-run` mostra a data usada.
  - Só afeta a descoberta. Negócios já no banco continuam lá.
  - O relatório mostra "aberta em DD/MM/AAAA (há N meses)" ao lado da classe do site, quando há data. Só o CNPJ
    informa a data. O CSV ganhou a coluna `data_abertura`.
  - O peso `empresa_recente` (6) não mudou. Revisar depois de um run com o filtro.
  - O relatório e o `radar report` também passam a mostrar quantos leads passam nos filtros antes do corte em
    `top_n`.
- Teste: `test_cnpj_aberta_desde_filtra_pela_data_de_abertura`, `test_resolver_aberta_desde`, `test_montar_queries`,
  `test_rotulo_de_abertura`, `test_relatorio_e_csv_mostram_data_de_abertura`.

## D-023 Foursquare Places API (spike de 2026-12-02)
2026-12-02 · decidido · Arthur (fontes ligadas no config.local.yaml)
- API nova: `GET https://places-api.foursquare.com/places/search`, com `Authorization: Bearer <chave>` e
  `X-Places-Api-Version: 2025-06-17`. Parâmetros usados: `near`, `query`, `limit` (máx. 50) e `fields`.
- `tel`, `email` e `website` são campos **Pro**. Campos **Premium** (rating, hours, photos, tips etc.) não têm faixa
  grátis. O código recusa a configuração se algum campo Premium for pedido.
- Cota: a tabela de preços mostra o Pro grátis de 0 a 500 chamadas, mas o destaque da mesma página fala em 10.000.
  Vale o menor: **500 requisições/mês** no ledger. Toda chamada passa pelo guard, sem retry (`tentativas=1`).
- Spike (18 chamadas, até 20 resultados por cidade, 6 categorias):

  | Cidade | Resultados | Com telefone | Com site |
  |---|---|---|---|
  | Rio Bonito/RJ | 14 | 50% | 0% |
  | Niterói/RJ | 19 | 79% | 42% |
  | Itaboraí/RJ | 14 | 14% | 0% |

  Nenhum resultado trouxe e-mail, e não houve erro de chave, cota nem cobrança.
- Problemas de qualidade:
  - A busca usa a 1ª palavra da categoria. Por isso "oficina" traz papelarias ("Materiais de Escritório"),
    "estetica" traz óticas e estética automotiva, e "salao" não trouxe nada em Rio Bonito.
  - Um resultado veio de outra cidade (Primavera do Leste/MT) e um era rede (Burger King).
  - Alguns nomes são genéricos ("Salão", "Toca").
- Fase 2 (planejado, não implementado):
  - Buscar pelo `rotulo` da categoria ("oficina mecânica", "salão de beleza", "clínica de estética").
  - Conferir a categoria do Foursquare contra a nossa e descartar o que não bate.
  - Descartar resultados de outra cidade (`fora_da_cidade` já é gravado) e redes (`chains`).
- Até esses ajustes, o Foursquare não deve entrar no `radar run` diário (use `--fonte` para escolher as fontes).
  Depois deles, serve de complemento de telefone em cidades médias, como Niterói. Em cidades pequenas a cobertura
  é fraca.
- 2026-12-03 · decidido · Arthur: o Foursquare fica **fora do run diário e do padrão de `--fonte`**, mesmo ligado no
  `config.local.yaml` (`fontes.foursquare.fora_do_run_padrao: true`). Só roda se pedido pelo nome
  (`radar run --fonte foursquare`) ou pelo spike (`radar spike foursquare`), que continua disponível para uso
  manual. Os ajustes acima ficam para quando ele voltar ao run. Teste: `test_build_sources_aceita_lista_de_fontes`.

## D-024 Apify Google Maps Scraper (spike de 2026-12-02)
2026-12-02 · decidido · Arthur
- Actor `compass~crawler-google-places`, cobrado por evento (pay-per-event). O plano Free da Apify inclui
  US$ 5/mês sem cartão. O teto do Arthur é **US$ 4,00/mês** no ledger (limite efetivo US$ 3,60 com a margem).
- Chamada:
  - `POST /v2/acts/{actor}/runs?maxTotalChargeUsd=…`, com o token no header. `maxTotalChargeUsd` é o teto duro
    cobrado pela própria Apify, por padrão US$ 0,50.
  - Depois `GET /v2/actor-runs/{id}`, esperando cerca de 10 s para o `usageTotalUsd` estabilizar, e
    `GET /v2/datasets/{id}/items`.
- Todos os extras pagos ficam desligados: página de detalhes, reviews, imagens, contatos, perfis sociais, leads,
  verificação de e-mail e concorrentes.
- A estimativa usa o maior preço entre as faixas: start + `place-scraped` × lugares. Estimativa acima de
  US$ 0,50 exige `--aprovar`. O ledger grava a estimativa antes e o custo real (`usageTotalUsd`) depois.
- Spike (barbearia + restaurante, 5 de cada, em Rio Bonito/RJ):
  - Estimativa de US$ 0,0401 contra custo real de **US$ 0,0202**: 10 × `place-scraped` mais 4 eventos
    `apify-actor-start`. O start é cobrado por GB de memória, e a estimativa pela maior faixa continuou acima do real.
  - 10 itens, todos em Rio Bonito: telefone 90%, site 60%, e-mail 0% (e-mail só com extras pagos).
  - Sem erro de chave, cota nem cobrança.
- Problemas de qualidade:
  - O campo `website` muitas vezes não é o site do negócio. Vieram Instagram e plataformas de agendamento
    (appbarber, cashbarber, salonsoft/agendeonline). Na Fase 2, tratar essas plataformas como "sem site próprio",
    como já se faz com link na bio (D-011).
  - O spike mostrou um bug de categoria: um restaurante virou salão porque a palavra "unha" casava dentro de outra
    palavra do nome (como em "Cunhado"). Corrigido: as palavras de categoria agora casam só no início de uma
    palavra.

## D-025 PageSpeed Insights (spike de 2026-12-02)
2026-12-02 · decidido · Arthur
- Endpoint: `GET https://pagespeedonline.googleapis.com/pagespeedonline/v5/runPagespeed`.
- A chave vai no header `x-goog-api-key`, para não aparecer em URL nem em log.
- Parâmetros: `strategy=MOBILE`, com `category` repetido (PERFORMANCE, ACCESSIBILITY, BEST_PRACTICES, SEO).
- A cota oficial não ficou confirmada na documentação lida. Limite conservador: **200 requisições/dia** no ledger,
  uma chamada por análise, sem retry. O robots.txt do site analisado é respeitado antes de pedir a análise.
- Spike (1 URL, mobile):
  - Notas: performance 92, acessibilidade 93, boas práticas 78, SEO 100.
  - LCP 1,4 s, TBT 130 ms, CLS 0,005.
  - Sem dados de campo (CrUX), o que é comum em site pequeno.
  - Sem erro de chave, cota nem cobrança.
- Uso previsto (Fase 3): medir velocidade só dos leads com site real no topo do relatório, não de todos.
- Retomado no D-046 (2026-12-04): entrou no pipeline e alimenta a reforma do site, sem mudar a nota.
## D-026 `cnpj sync` exige o conjunto completo
2026-12-02 · decidido · Arthur (achado ao preparar o 1º sync real)
- A Receita divide Empresas e Estabelecimentos em 10 partes (0 a 9), sem separar por UF. Até aqui o sync aceitava
  qualquer conjunto com pelo menos uma parte de cada tipo. Com partes faltando, o recorte perderia empresas de
  todas as cidades sem nenhum aviso.
- Agora o sync recusa o conjunto se faltar alguma parte de 0 a 9, antes de copiar ou gerar qualquer arquivo, e
  lista as partes que faltam. `--parcial` aceita mesmo assim, avisa na saída e grava as partes faltando no
  `manifest.json` (`partes_faltando`).
## D-027 Leitura dos CSVs do CNPJ: sem paralelismo e com contagem de linhas ilegíveis
2026-12-02 · decidido · Arthur (achado no 1º sync real, versão 2026-11)
- O 1º sync real falhou no `Estabelecimentos0`, linha 8.263.669: "The parallel scanner does not support
  null_padding in conjunction with quoted new lines". O arquivo tem endereço com quebra de linha dentro das aspas.
- Correção: `read_csv(..., parallel=false)`. O leitor sequencial interpreta essas linhas corretamente. Nenhuma linha
  é pulada para contornar o erro.
- Na 2ª tentativa, o `Estabelecimentos8` falhou com "File is not latin-1 encoded": o arquivo tem dois bytes `0x8F`
  (caractere de controle) em 4,7 milhões de linhas, e o decodificador latin-1 do DuckDB recusa a faixa 0x80-0x9F.
  Correção: a extração transcodifica latin-1 para UTF-8 em Python (o latin-1 do Python mapeia todo byte, sem perda),
  e o DuckDB lê UTF-8. Nenhuma linha é descartada por isso.
- `ignore_errors=true` descartava linhas malformadas sem avisar. Agora `store_rejects=true` conta essas linhas por
  arquivo, a saída do sync mostra a contagem e o tipo de erro, e o `manifest.json` grava `linhas_rejeitadas`.
  O conteúdo das linhas rejeitadas não é impresso.
## D-028 E-mail com domínio digitado errado ou de contador
2026-12-02 · decidido · Arthur (após o run de Rio Bonito com o CNPJ)
- O inspetor tentava como site o domínio de todo e-mail que não fosse de provedor gratuito. No run de Rio Bonito
  foram 12 tentativas e **nenhuma** era do negócio:
  - 6 eram domínios digitados errado: `gmil.com`, `gmai.com`, `hotmai.com`, `gmail.conm`, `altlook.com`.
  - 6 eram de escritórios de contabilidade.
- A tentativa que falhava ainda subia a confiança de "sem site" para média, e o relatório mostrava o domínio
  como "Site:".
- Regras novas:
  - **Domínio digitado errado**: domínio a 1 edição de um provedor grande (gmail, hotmail, outlook, yahoo,
    icloud), ou a 2 edições se tiver 10 caracteres ou mais, conta como provedor gratuito. Não vira site nem domínio
    próprio. O e-mail continua como contato, e o relatório avisa: "gmil.com → gmail.com?". Domínios reais
    parecidos com um provedor ficam numa lista de exceções (D-030).
  - **E-mail de contador**: "contab" ou "contador" no usuário ou no domínio. É tratado como contato compartilhado
    (D-010): não vira site, não é o e-mail principal e não conta como contato. O relatório avisa que ele foi
    deixado de lado.
  - O relatório e o CSV só mostram "Site:" quando a inspeção achou um site (real, construtor ou quebrado) ou quando
    a fonte informou um. Uma tentativa que falhou não aparece.
  - O pipeline refaz a inspeção que testou um domínio que a regra atual não testaria mais. Também recalcula o
    contato principal de todos os negócios da cidade antes das notas, então a regra vale sem reimportar.

## D-029 Windows bloqueou a DLL do DuckDB (Controle Inteligente de Aplicativos)
2026-12-02 · registrado · Arthur
- Durante a sessão, o Controle Inteligente de Aplicativos (Smart App Control) do Windows passou para "ativado" e
  bloqueou o `_duckdb` com a mensagem "Uma política de Controle de Aplicativo bloqueou este arquivo". Até minutos
  antes, o mesmo arquivo tinha carregado e o sync de 2026-11 terminou. As outras bibliotecas nativas
  (rapidfuzz, selectolax, pydantic) continuam carregando.
- **Não foi contornado.** A configuração de segurança é do Arthur. Desligar o Controle Inteligente de Aplicativos
  não tem volta sem reinstalar o Windows.
- Mudança no código: o DuckDB só é importado quando é usado. Se ele não carregar, a fonte `cnpj_receita` fica
  desligada com aviso e o pipeline segue com as outras fontes. O `radar cnpj sync` falha com mensagem clara. Os
  negócios já importados continuam no banco SQLite, que não depende do DuckDB.
- Enquanto o bloqueio durar, os 3 testes do sync que usam DuckDB falham no ambiente. Eles passavam antes do
  bloqueio.
- O `radar.exe` do venv também passou a ser bloqueado (não é assinado). A CLI roda pelo `python.exe` do venv, que
  é assinado: `.venv\Scripts\python.exe -m radar_leads.cli`.
- **Pendência (Arthur decide):** sem DuckDB, não dá para rodar `radar cnpj sync` nem consultar o recorte em
  Parquet, então negócios novos do CNPJ não entram. Duas saídas:
  1. **Python puro com SQLite.** O sync lê os CSVs da Receita com o módulo `csv` (streaming, latin-1, filtro de
     UF e situação na leitura) e grava o recorte numa tabela SQLite com índice por município e CNAE, em vez de
     Parquet. A fonte `cnpj_receita` consulta essa tabela. Não depende de DLL de terceiros. Custo: reescrever
     `sync.py` e a consulta da fonte, refazer os testes, e um sync mais lento que o do DuckDB (quanto, não
     foi medido). O recorte atual em Parquet não é lido sem DuckDB, então seria preciso refazer o sync
     a partir dos zips.
  2. **Arthur libera a biblioteca.** A decisão e o ajuste são dele, nas configurações do Windows, sem tentar
     contornar o bloqueio. Com o DuckDB carregando de novo, nada no código precisa mudar.
- 2026-12-03: o DuckDB voltou a carregar neste ambiente e os 3 testes do sync passaram. Nada foi mudado no
  Windows por este projeto. A pendência fica aberta até o Arthur confirmar o que mudou e se o bloqueio pode voltar.

## D-030 Lista de exceções do detector de digitação errada
2026-12-02 · decidido · Arthur
- O detector da D-028 marcava `hotmart.com` como erro de `hotmail.com` (2 edições, 11 caracteres). Hotmart é um
  domínio real.
- `NAO_SAO_ERRO_DE_DIGITACAO`, em `radar_leads/normalize/address.py`, lista domínios reais que ficam perto de
  um provedor grande. A lista começa com `hotmart.com`.
- A comparação é exata. `hotmai.com` e `hotmial.com` continuam marcados como erro.
- Para um domínio da lista, o relatório não mostra aviso de digitação. O e-mail segue a regra normal de domínio
  próprio. Hoje nenhum negócio no banco tem e-mail `@hotmart.com`. Hotmart é uma plataforma, então se um aparecer,
  o inspetor testaria `hotmart.com` como site do negócio. Nesse caso, vale tratar o domínio como "não é do
  negócio", como os provedores gratuitos.
- Teste: `test_excecoes_do_detector_de_digitacao`.

## D-031 Negócio que só o CNPJ conhece: "site não verificado"
2026-12-02 · decidido · Arthur
- A Receita não informa site, e nenhuma outra fonte procurou o site desses negócios. "Não encontrei site" era
  enganoso.
- Regra: quando as fontes do negócio são só `cnpj_receita` e a inspeção deu "sem site", o motivo vira
  **"site não verificado"** (chave `site_nao_verificado` no breakdown). O peso é o de `sem_site` com
  multiplicador de confiança **baixa** (0,6 → +24), seja qual for a confiança da inspeção.
- O relatório mostra "Site não verificado (só CNPJ)" com confiança baixa. O CSV também limita a confiança a baixa.
- Com qualquer outra fonte (OSM, Google Maps) a regra antiga vale. Um negócio que aparece no Maps sem site passa a
  "não encontrei site" com confiança alta.
- Simulação antes de aplicar (dados de 2026-12-02): nenhuma nota nem posição mudou, porque os 691 só-CNPJ já
  estavam com confiança baixa depois da D-028. Muda o motivo em 8 dos 10 primeiros. A regra protege contra palpites
  errados: antes da correção, 10 dos 12 palpites errados eram só-CNPJ com confiança média (+34 em vez de +24).
- Versão do score: `2026.12-v2`.
- Testes: `test_so_cnpj_sem_site_vira_site_nao_verificado_com_confianca_baixa`,
  `test_so_cnpj_aparece_como_site_nao_verificado`.
Ampliado pelo D-052 (2026-12-07, nota `2026.12-v3`): o OpenStreetMap também não informa site, e a lista dessas
fontes fica em `scoring.fontes_sem_verificacao_de_site`.

## D-032 Desempate de nota por sinais reais de contato
2026-12-02 · decidido · Arthur
- Com notas iguais, a ordem no relatório e no CSV é:
  1. mais sinais reais de contato;
  2. depois o id.
- Sinais reais de contato (0 a 2):
  - **telefone válido**: o telefone principal passa na validação do `phonenumbers`. O contato principal já exclui
    telefones compartilhados (D-010).
  - **e-mail do próprio negócio**: o e-mail principal não é de contador e não tem domínio digitado errado (D-028).
    Gmail ou Hotmail do próprio negócio contam. Nesta regra, "próprio" quer dizer do negócio, não domínio próprio.
- Teste: `test_desempate_de_nota_por_sinais_reais_de_contato`.

## D-033 Instagram, Linktree e agenda online nunca são site próprio
2026-12-02 · decidido · Arthur
- O spike do Apify (D-024) mostrou que o campo `website` do Google Maps traz Instagram e plataformas de
  agendamento (appbarber, cashbarber, salonsoft/agendeonline).
- Regras:
  - **Rede social e Linktree** (`linktr.ee`) são `so_rede_social`. Não são visitados (D-015).
  - **Agenda online de terceiros** é a nova classe `plataforma_agendamento`, com confiança média, e também não é
    visitada. A lista fica em `HOSTS_AGENDAMENTO` (inclui subdomínios): appbarber, cashbarber e salonsoft (vistos
    no spike), mais trinks, booksy, fresha, simplesagenda, calendly e doctoralia.
  - Na ingestão, o "site" informado pela fonte que for rede, Linktree, `wa.me` ou agenda online não vira
    `site_url`. Vira rede, contato de WhatsApp ou `redes.agendamento`. Isso vale para todas as fontes.
  - O relatório nunca mostra esses links como "Site:".
  - O pipeline refaz inspeções antigas que trataram rede ou agenda online como site.
  - Um e-mail no domínio de uma plataforma não vira palpite de site.
- Score: o peso inicial de `plataforma_agendamento` é 28. Fica entre construtor gratuito (24) e só rede social
  (32): já existe presença online, mas não há site. O peso é ajustável no `config.yaml` e entra na
  `avaliacoes_altas_presenca_fraca`.
- Rascunho: "vi que os agendamentos de vocês são feitos por uma agenda online, mas não encontrei um site próprio".
- Banco: a migração `0002` recria a tabela `inspections` com a nova classe no CHECK. Os dados são preservados.
- Testes: `test_linktree_e_agenda_online_nunca_sao_site_proprio`,
  `test_site_da_fonte_que_e_rede_whatsapp_ou_agenda_nao_vira_site`,
  `test_relatorio_nao_mostra_rede_ou_agenda_como_site`,
  `test_migracao_0002_aceita_plataforma_agendamento_e_preserva_inspecoes`.

## D-034 Validação por presença com o Apify (Google Maps) em Rio Bonito
2026-12-02 · preparado, aguardando OK do Arthur para rodar
- Faz uma busca por categoria-alvo na cidade (`"<termo>"` em `"Rio Bonito, RJ, Brasil"`). Os termos ficam em
  `fontes.apify.termos`, por exemplo "salão de beleza" e "oficina mecânica" em vez da primeira palavra da categoria.
  São até 10 lugares por busca.
- **Dry-run** (`radar run --fonte apify --dry-run`):
  - mostra as buscas, os lugares esperados, o custo estimado, o teto da execução, o saldo do mês no ledger e o uso
    da conta;
  - faz só consultas grátis: a tabela de preços do actor e os limites da conta. Nada é executado nem cobrado.
- **Estimativa conservadora**: usa o maior preço entre as faixas e conta o start 4 vezes. O spike cobrou 4 eventos
  de start numa execução, porque o start é cobrado por GB de memória.
- **Tetos**: US$ 0,50 por execução (`maxTotalChargeUsd`, cobrado pela própria Apify) e US$ 3,60 por mês (limite de
  4,00 no ledger menos a margem). Acima de US$ 0,50 a fonte para e pede aprovação.
- **Casamento** com os negócios já no banco, na ordem:
  1. CNPJ (o Maps não traz CNPJ);
  2. telefone normalizado (não compartilhado);
  3. nome com rapidfuzz (`token_sort_ratio` ≥ 88). Quando os dois têm endereço, também é preciso endereço ≥ 70.
- **Atualizações**:
  - site, só quando o negócio não tem um e só se for site próprio;
  - Instagram e outras redes, por união;
  - agenda online, em `redes.agendamento`;
  - telefone, como contato. Celular vira WhatsApp provável na reinspeção, e `wa.me` vira WhatsApp.
- Os extras pagos (contatos e perfis sociais) continuam desligados. O Instagram só vem quando o próprio `website`
  do Maps aponta para ele.
- Todo negócio tocado pelo Maps no run é reinspecionado logo em seguida, para que a classe e a confiança reflitam
  os dados novos.
- Teste: `test_maps_casa_por_telefone_e_nome_e_atualiza_site_rede_agenda_e_whatsapp`,
  `test_apify_dry_run_mostra_buscas_lugares_e_custo_sem_executar`.

## D-035 Casamento só por nome abaixo de 90: candidato, nada aplicado
2026-12-03 · decidido · Arthur
- O dedupe casa por nome a partir de 88 (`token_sort_ratio`). Para aplicar dados de outra fonte (site, telefone,
  redes, ligação da fonte ao negócio), um casamento **só por nome** precisa de **90 ou mais**
  (`dedupe.limiar_nome_aplicar`).
- Entre 88 e 90, o registro vira candidato em `candidatos_casamento` (migração `0003`), com o nome na fonte, a
  similaridade e os dados que viriam. O negócio não muda e não ganha a fonte, então a confiança de "sem site" também
  não muda. Re-leituras atualizam o candidato sem duplicar e mantêm o status (pendente, confirmado ou recusado).
- Todo casamento aplicado guarda no payload da fonte como casou (`casamento: {camada, similaridade}`), para conferir
  depois. A contagem do run separa os casamentos por CNPJ, telefone, nome e candidatos.
- Confirmado pelo Arthur (D-032): "e-mail do próprio negócio" inclui Gmail que não seja de contador nem tenha
  domínio digitado errado.
- O ledger do Apify guarda na nota o id da execução, o status e os eventos cobrados, para conferir com a conta.
- Teste: `test_casamento_so_por_nome_abaixo_de_90_vira_candidato_sem_aplicar`.

## D-036 Nome do Google Maps sem propaganda
2026-12-03 · decidido · Arthur
- No Maps o dono escreve propaganda no nome. Exemplo (nome fictício): "Exemplo Burger | Hamburgueria e Pizzaria em Rio Bonito".
  Com isso o `token_sort_ratio` despencava e o primeiro run do Apify criou duplicatas de negócios que já estavam no
  banco.
- Nas fontes do Maps (`dedupe.fontes_mapa`: apify, google_places, outscraper), `limpar_nome_maps` corta:
  - o texto depois do 1º separador ("|", " - ", " / ", "•"). O hífen precisa de espaço de pelo menos um lado, então
    "Auto-Peças" fica inteiro;
  - um parêntese no fim;
  - "em <cidade>" no fim, com UF opcional;
  - uma lista de tipos no fim ("Hamburgueria e Pizzaria"), só quando o começo já diz o tipo ("Exemplo Burger").
- Não corta o que faz parte do nome (exemplos fictícios): "Petiscos do Exemplo Bar e Restaurante", "Hamburgueria e
  Pizzaria do Exemplo", "Fulano Burger Lanches", "Burguer Exemplo Rio Bonito". Um corte que deixaria só palavras
  de tipo ("Barbearia em Rio Bonito") é desfeito.
- O nome limpo vira o nome do negócio e é o usado para casar. O nome original fica no payload da fonte
  (`nome_maps`).
- Para comparar, a chave dos dois lados também perde a cidade no fim (com ou sem "em") e a lista de tipos no fim
  (`chave_de_casamento`).
- Teste: `test_limpa_propaganda_dos_nomes_reais_do_maps`, `test_nao_corta_o_que_faz_parte_do_nome`,
  `test_chave_de_casamento_tira_cidade_e_lista_de_tipos_dos_dois_lados`.

## D-037 Casamento do Maps: aplica só com nome e endereço; o duvidoso vira candidato
2026-12-03 · decidido · Arthur
- Nas fontes do Maps, a camada de nome é mais exigente que a de CNPJ e OSM. CNPJ e telefone continuam antes e não
  mudaram.
  - **Aplica**: nome limpo ≥ 90 (`limiar_nome_aplicar`) **e** endereço compatível. Os dois lados precisam ter
    endereço, com `token_set_ratio` ≥ 70.
  - **Candidato, nada aplicado**:
    - nome ≥ 88 com endereço fraco ("endereço diferente") ou sem endereço de um lado ("sem endereço para
      comparar");
    - nome entre 88 e 90;
    - um nome contém o outro (`token_set_ratio` ≥ 90, `dedupe.limiar_nome_conjunto`), desde que o nome menor tenha
      alguma palavra além de tipo de negócio. Assim, "Barbearia" sozinho no banco não puxa toda barbearia do Maps.
  - Aplicar ganha de candidato.
- O candidato guarda o motivo, a similaridade do endereço e o registro inteiro da fonte. Se não for o mesmo negócio,
  ele pode entrar como novo sem outra consulta paga.
- CNPJ e OSM seguem a regra antiga (D-035). Nome igual sem endereço ainda casa ali.
- Teste: `test_mapa_aplica_com_nome_limpo_e_endereco_compativel`,
  `test_mapa_nome_alto_com_endereco_fraco_ou_ausente_vira_candidato`,
  `test_mapa_um_nome_contido_no_outro_vira_candidato_so_se_o_menor_identifica`,
  `test_mapa_aplicar_ganha_de_candidato_e_fontes_comuns_seguem_a_regra_antiga`.

## D-038 Categoria conferida pela categoria do Google Maps
2026-12-03 · decidido · Arthur
- A busca "clínica de estética" trouxe dentistas, clínica de vacina, dermatologista e fisioterapeuta, todos gravados
  como estética. Agora a categoria do Maps (a principal primeiro) confere o tipo:
  - cada categoria-alvo tem `gmaps` no config, com os termos do Maps que a confirmam (começo de palavra, sem
    acento, pontuação como espaço);
  - `fora_do_alvo.categorias_maps` lista o que tira do alvo: odontologia, dentista, vacina, dermatologia,
    fisioterapia, médico, laboratório e similares;
  - na 1ª categoria do Maps que casar com alguma lista, ganha o termo mais longo;
  - outra categoria-alvo ganha → **reclassifica** (ex.: "Barbearia" vinda da busca de salão);
  - fora do alvo ganha → categoria vazia, fora do alvo;
  - nenhuma decide (ex.: "Clínica especializada") → palavra de `fora_do_alvo.nomes` no nome tira do alvo
    (ex.: "vaccine"); sem ela, fica a categoria da busca.
- A decisão fica no payload (`categoria_maps: {decisao, base, busca}`).
- Fora do alvo fica no banco e no CSV, mas não entra no relatório (`relatorio.so_categorias_alvo`). Sem a categoria
  certa, o negócio também não ganha "categoria-alvo" no score.
- Teste: `test_categoria_do_maps_confirma_reclassifica_ou_tira_do_alvo`,
  `test_item_do_maps_de_dentista_vem_fora_do_alvo_com_decisao_no_payload`.

## D-039 Possível MEI/EI pelo nome, sem CNPJ
2026-12-03 · aprovado em 2026-12-03 · Arthur
- Negócio sem CNPJ (veio só do Maps ou do OSM) não tem natureza jurídica, então a regra de MEI/EI (D-008) não o
  pega. Quando o nome parece de pessoa física, ele passa a ser tratado como possível MEI/EI e sai do relatório como
  os MEI do CNPJ. A regra fica em `nome_de_pessoa`:
  - qualquer `termos_de_negocio` no nome ("Espaço", "Lanches", "Clínica", "Salão") → é negócio, não pessoa;
  - começa com título (`titulos`: Dr., Dra., Prof.) → pessoa;
  - nome + profissão (`profissoes`: cabeleireira, mecânico, nail designer…), e o resto só letras → pessoa.
- Nome sem título nem profissão (ex.: "Exemploburguer", "Garage Exemplo") não conta como pessoa. Sem uma lista de nomes
  próprios não dá para separar marca de nome.
- Usa o nome original da fonte (`nome_maps`), que tem a propaganda e ajuda a ver se é negócio.
- Aprovada pelo Arthur em 2026-12-03 e ligada (`nome_de_pessoa.omitir_sem_cnpj: true`). Na projeção, pegou 6 dos
  57 negócios novos do Maps em Rio Bonito (4 por nome + profissão, 2 por título) e nenhum do OSM.
- Conta em "MEI/EI omitidos" e também à parte ("pelo nome, sem CNPJ").
- É heurística: nome de pessoa com termo de negócio ("Salão de Beleza Fulana") continua no relatório, e nome de
  pessoa sem título nem profissão não é detectado.
- Teste: `test_regras_de_nome_de_pessoa`, `test_nome_de_pessoa_sem_cnpj_sai_do_relatorio_so_com_a_chave_ligada`.

## D-040 Recasar com os dados já pagos (`radar recasar`)
2026-12-03 · decidido · Arthur
- `radar recasar --cidade X [--uf] [--fonte apify] [--dry-run]` refaz o casamento dos negócios que só a fonte
  trouxe, a partir do banco. Não consulta a fonte e não gasta cota.
  1. Remonta o registro com o que a fonte trouxe (nome original, telefones, site informado, endereço, avaliação,
     categorias). Deixa de fora o que a inspeção do site achou.
  2. Aplica o nome limpo e a categoria conferida a todos.
  3. Casa pela regra atual contra o resto do banco.
  4. O que casou ou ficou duvidoso sai como negócio próprio e volta pela ingestão normal, num run com origem
     "recasar": é mesclado no existente ou vira candidato. Depois vêm a reinspeção e o score.
  5. No fim, confere o que foi gravado contra a prévia.
- Faz backup do banco antes (`data/radar.db.antes-recasar-<data>`). O `--dry-run` faz tudo numa transação e desfaz,
  então a prévia é o que seria gravado.
- Só mexe na cidade informada. Em Rio Bonito (2026-12-03), recasou os 56 lugares do run #8 (o 57º novo, em
  Tanguá, ficou de fora):
  - 3 duplicados desfeitos: uma hamburgueria, uma barbearia e um restaurante;
  - 4 candidatos: 2 com endereço diferente e 2 porque um nome contém o outro;
  - 7 fora do alvo.
- O par que o Arthur pediu para conferir com o "Pesqueiro" do banco ficou fora: o Maps põe o lugar em Tanguá, e a
  camada de nome só compara negócios da mesma cidade.
- Teste: `test_recasar_desfaz_duplicado_deixa_duvidoso_como_candidato_e_tira_dentista_do_alvo`.

## D-041 Conferência dos candidatos (`radar candidatos`)
2026-12-03 · decidido · Arthur
- Nenhum candidato é aplicado sozinho. A decisão é sempre do Arthur:
  - `radar candidatos listar [--status pendente|confirmado|recusado|todos]` mostra cada par: nome na fonte, nome no
    banco, similaridade do nome e do endereço, motivo e os dois endereços;
  - `radar candidatos confirmar <id>` diz que é o mesmo negócio. O registro guardado é mesclado no negócio do banco
    (site, telefone, redes e nome sem propaganda) e a fonte é ligada com `casamento.camada = "confirmado"`. Depois
    vêm a reinspeção e o recálculo da nota, num run com origem "candidato_confirmado". Outros pares pendentes do
    mesmo registro viram recusados;
  - `radar candidatos recusar <id>` diz que são negócios diferentes. O registro entra como negócio próprio, é
    inspecionado e pontuado (origem "candidato_recusado"), e o negócio do banco não muda.
- Par recusado não volta: a busca de casamento ignora o par, tanto na ingestão quanto no `radar recasar`.
- Migração `0004`: o candidato passa a ser um par único (fonte, registro, negócio). Antes era único por registro,
  então um par novo do mesmo registro sobrescreveria a recusa.
- Teste: `test_candidatos_listar_confirmar_e_recusar_sem_nada_aplicado_sozinho`,
  `test_migracao_0004_candidato_por_par_preserva_dados`.

## D-042 Oportunidade de venda de cada lead (site, reforma ou automação)
2026-12-03 · implementado em 2026-12-03 · ativado no relatório em 2026-12-03 · Arthur
- Objetivo: indicar a oferta mais provável de cada lead (site, reforma do site, automação de atendimento e
  agendamento pelo WhatsApp, IA de atendimento). É um rótulo à parte: **a nota não muda**. Nenhum peso do scoring
  foi tocado e a oportunidade não entra no `breakdown`.
- Tipos (`radar_leads/report/oportunidades.py`):
  - `site_novo`: sem site, só rede social, só agenda online, construtor gratuito ou site fora do ar;
  - `reforma_site`: site próprio no ar com problema medido: sem HTTPS, não adaptado ao celular ou lento
    (`reforma_site.lento_ms`, 3000);
  - `automacao_atendimento`: WhatsApp e movimento no Google Maps (`avaliacao_min` 4,5 e `avaliacoes_min` 50), sem
    agenda online. Agenda online reconhecida (plataforma ou link de agendamento) **enfraquece** a automação: ela
    nunca é a principal e fica só como secundária;
  - `nenhuma`: nada acima foi medido, por exemplo site sem problema e agenda online.
- Principal e secundárias: valem todas as que forem medidas. A principal é a primeira de `oportunidades.prioridade`
  (padrão: site_novo, automacao_atendimento, reforma_site) que não está enfraquecida; as outras são secundárias.
- Só fatos medidos: o motivo e o rascunho citam a classe do site, o endereço testado, a rede social encontrada, o
  link de WhatsApp, a agenda online e a nota e as avaliações do Google Maps. Celular sem link `wa.me` conta como
  provável WhatsApp (`aceitar_celular_como_whatsapp`), mas o texto nunca diz "vocês atendem pelo WhatsApp": diz que
  o contato é por celular. Negócio só do CNPJ aparece como "não conferido no Google Maps".
- Fora desta versão, por não serem medidos: PageSpeed (D-025 ainda não roda no pipeline) e versão do CMS (o
  inspetor grava o nome do CMS, não a versão).
- Rascunhos por oportunidade em PT e EN (`rascunho_oportunidade_pt/en`): 5 linhas, um fato medido, a oferta, "sem
  compromisso", assinatura e opt-out ("responder SAIR"; em inglês, "reply STOP"). Sem promessa de resultado: os
  testes recusam "mais clientes", "garantir", "aumentar" e equivalentes em inglês.
- Exibição: o campo `oportunidade_principal` (com motivo e secundárias) existe sempre no lead. O CSV ganhou
  `oportunidade_principal`, `oportunidade_motivo` e `oportunidades_secundarias`; os dois últimos ficam em branco
  para quem pediu opt-out, como os contatos. Relatório e rascunhos por oportunidade só com
  `oportunidades.mostrar_no_relatorio: true`.
- Projeção em Rio Bonito (2026-12-03), 118 leads que passam nos filtros: principal `site_novo` 110 (81 só do CNPJ,
  site não conferido), `automacao_atendimento` 3, `reforma_site` 1, `nenhuma` 4. Automação aparece como
  secundária em 11. Dos 118, só 4 têm link de WhatsApp; 28 têm celular. Sem contar o celular, a automação cairia
  para 1 lead; com 100 avaliações mínimas, para 8.
- Ativada no relatório em 2026-12-03 (`oportunidades.mostrar_no_relatorio: true`), depois de o Arthur conferir a
  projeção. A nota geral e a ordem do relatório de Rio Bonito não mudaram.
- Teste: `tests/test_oportunidades.py`.
Em parte substituído pelo D-052 (2026-12-07): as secundárias viram o "também", a automação passa a exigir canal
público e sinal de demanda medidos (sem nota mínima) e o rascunho cita um único fato.

## D-043 Nomes normalizados, candidato por endereço + categoria e "tipo não verificado"
2026-12-03 · implementado e aplicado em Rio Bonito em 2026-12-03 · Arthur
- Origem: na conferência manual, uma barbearia do Maps com apóstrofo no nome não casou com o CNPJ e escapou do
  filtro de MEI/EI. O apóstrofo não era a causa: o registro do CNPJ é um MEI no nome do dono, sem nome fantasia,
  quase no mesmo endereço (95). Nenhuma normalização de nome junta os dois. Por isso a decisão tem três partes.
- Normalização de nomes (`normalizar_nome`), aplicada aos dois lados do casamento:
  - o "'s" sai inteiro ("Zeca's" = "Zeca"), também com apóstrofo curvo e com acento agudo solto ("Zeca´s"); os
    outros apóstrofos somem sem separar a palavra ("D'Água" = "dagua");
  - M.E. e E.P.P. com ponto contam como sufixo; ltda, eireli e epp saem de qualquer parte do nome; me, mei, sa e
    cia continuam saindo só do fim, porque podem ser palavra do nome;
  - os nomes já gravados são recalculados (`Repo.renormalizar_nomes`) no começo de cada run, para as cidades do
    run, e no começo do `radar recasar`. Em Rio Bonito, 7 nomes mudaram.
  - a lista de redes (D-021) compara com o "s" do possessivo (`chave_de_rede`): "Bob's" continua rede e "Bar do
    Bob" continua não sendo.
- Candidato por endereço + categoria (`dedupe.candidato_por_endereco`): lugar do Maps que não casou nem virou
  candidato pelo nome, na mesma rua e número de um negócio com CNPJ da mesma categoria-alvo, vira candidato com o
  motivo "mesmo endereço e categoria". Nunca aplica.
  - rua e número: a rua antes da 1ª vírgula, sem o tipo de via, e o número logo depois dela, nos formatos do Maps
    e do CNPJ. A rua precisa de `limiar_rua` (85, token_set_ratio) e o número tem de ser igual. Sem número (S/N,
    0, CEP no lugar) a regra não vale.
  - mesma categoria: a mesma categoria, ou o CNAE principal do CNPJ é um dos CNAEs da categoria do lugar (o CNAE
    9602501 serve a barbearia e a salão, e o CNPJ escolhe uma só).
  - `radar candidatos listar` e `radar recasar` mostram quando o CNPJ do par é MEI ou empresário individual: se o
    Arthur confirmar, o lugar sai do relatório pelo filtro de MEI/EI.
- Aviso "tipo não verificado (pode ser MEI)": lead sem CNPJ casado e sem nome de pessoa (D-039) segue no
  relatório, com o aviso no card e a contagem no resumo. Não muda a nota nem a ordem.
- Aplicação em Rio Bonito (2026-12-03, `radar recasar`, com backup do banco antes): 49 lugares só do Maps
  avaliados, 0 casamentos novos pelo nome e 14 candidatos novos por endereço + categoria (11 com MEI no CNPJ, 2 com
  empresário individual e 1 com PJ). Como no D-040, o lugar que vira candidato sai do banco até a decisão do Arthur;
  recusado, volta como negócio próprio (D-041). No relatório com `--todos`, 108 leads passam nos filtros (eram
  118): 8 saíram do top 30, todos agora candidatos, e entraram 8. Os que ficaram têm a mesma nota e a mesma ordem.
- Teste: `tests/test_casamento_endereco.py`, `tests/test_normalize.py` e `tests/test_report.py`.

## D-044 MEI e empresário individual com o canal público do negócio
2026-12-04 · decidido e ligado · Arthur
- Substitui em parte o D-008: MEI/EI deixa de ficar sempre fora do relatório. Substitui também a frase do D-043 de
  que o candidato confirmado com MEI/EI sai do relatório. O pedido citou o D-040; o `radar recasar` em si não muda.
- Chave `relatorio.mei_canal_publico` no `config.yaml`, ligada em 2026-12-04. Desligada, volta a valer o D-008.
- Regra para negócio com CNPJ de MEI ou empresário individual:
  - nunca saem no relatório, no CSV nem nos rascunhos: nome do dono, razão social, CNPJ, e-mail, telefone e
    endereço do cadastro, nem a data de abertura;
  - o nome exibido é o do Maps ou o do OSM;
  - canais que podem aparecer: telefone trazido pelo Maps ou pelo OSM; WhatsApp (link do Maps, wa.me no site
    público ou celular público); redes e site trazidos pelo Maps ou pelo OSM; o que a inspeção achou no site
    público. E-mail nunca aparece;
  - o negócio só entra com pelo menos um desses canais. Sem canal, continua omitido;
  - o filtro de nome de pessoa (D-039: nome próprio sem termo de negócio, "Dr.", "Dra.") vale também para quem tem
    canal;
  - aviso "negócio individual: use só o canal público do negócio" no card do relatório e na coluna `aviso` do CSV;
  - o opt-out vale para tudo. Ele é conferido com o cadastro completo, então um pedido feito pelo CNPJ, pelo
    telefone ou pelo e-mail do cadastro também suprime o canal público.
- Separação por origem do dado:
  - cada contato guarda todas as fontes que o trouxeram (`business_contacts.fontes`, migração `0005`). Antes só a
    primeira ficava, e um telefone do CNPJ que o Maps também trouxe parecia ser só do CNPJ.
  - a migração copia `fonte` para `fontes`. Quando o negócio casou com o Maps pelo telefone e tem um telefone só,
    ela marca esse telefone também com a fonte do Maps. Antes da migração foi feito um backup do banco
    (`data/radar.db.antes-0005-2026-12-04`).
  - fontes públicas: as do Maps (`dedupe.fontes_mapa`), o OSM e o Foursquare. O CNPJ e a inspeção não contam. O que
    a inspeção achou só conta se ela abriu o site público, porque ela recebe os telefones e e-mails do cadastro.
  - a origem também é só a pública. As fontes mostradas, o "encontrei vocês ..." do rascunho, a oportunidade e a
    nota usam só as fontes públicas. A nota de MEI/EI no relatório e no CSV é refeita sem o e-mail e sem a data de
    abertura do cadastro, e os motivos somam a nota. A nota gravada no banco não muda.
  - o CSV mascara MEI/EI sempre, com a chave ligada ou não. Sem nome público, o nome sai vazio.
  - `radar candidatos listar` e `radar recasar` mostram "(MEI #id, nome do cadastro oculto)" no lugar do nome do
    banco. A listagem de candidatos continua mostrando o endereço, porque é com ele que o Arthur decide o par.
- Rascunhos: todo rascunho em português cita "responder SAIR". O de lead fora do Brasil, em inglês, cita "reply
  STOP".
- Aplicação em Rio Bonito (2026-12-04, `radar report --todos`):
  - entrou 1 MEI/EI, só com o telefone do Maps, em 12º lugar com nota 70;
  - seguem omitidos 585 (582 com CNPJ de MEI/EI e 3 pelo nome, sem CNPJ);
  - saiu do top 30 o 30º anterior. Os outros mantêm a nota e a ordem.
- Os 4 candidatos por endereço com MEI no CNPJ da conferência do D-043 seguem pendentes. Numa simulação numa cópia
  do banco, com a rede bloqueada, os 4 confirmados entrariam com telefone e WhatsApp do Maps.
- Varredura do banco real: nenhum valor do cadastro dos 583 MEI/EI aparece no HTML, no Markdown nem na linha do
  próprio MEI/EI no CSV. Dois e-mails e dois telefones do cadastro de MEI apareciam na linha de uma PJ, como contato
  do cadastro dessa PJ: é o mesmo valor em dois CNPJs (contador ou mesmo dono). A regra abaixo os esconde.
- Contato de PJ que também é de MEI/EI (2026-12-04, decidido pelo Arthur):
  - em negócio com CNPJ que não é MEI/EI, o e-mail ou telefone que também é contato de um MEI/EI conta como
    compartilhado, como o do contador (D-010). Vale para contato de qualquer fonte;
  - o compartilhado não conta como contato do negócio, não vira contato principal, não soma pontos e não sai no
    relatório, no CSV nem nos rascunhos;
  - a regra é `Repo.contato_compartilhado`. Ela é usada na escolha do contato principal e nos contatos que a
    inspeção recebe. A PJ que fica sem contato próprio sai do relatório por falta de contato;
  - no próprio MEI/EI, nada muda. A camada de telefone do casamento também não muda, porque CNPJs diferentes nunca
    se fundem por ela;
  - em Rio Bonito, 4 PJs perdem o contato principal: 2 o telefone e 2 o e-mail. Nenhuma tinha WhatsApp tirado
    desses números. Se uma inspeção antiga tivesse tirado, ele só seria refeito na reinspeção.
- Teste: `tests/test_mei_publico.py` e `tests/test_db_config_logging.py`. O detector de `test_mei_publico.py`
  procura nome do dono, CPF, CNPJ, e-mail, telefones, endereço e data de abertura no HTML, no Markdown, no CSV, nos
  rascunhos e nas telas de candidatos, também com o candidato confirmado.
- Correção da ordem (2026-12-04):
  - MEI/EI entra na ordem e no corte do topo pela nota pública, a mesma que o relatório mostra. O desempate usa
    os contatos públicos.
  - Antes, a ordem usava a nota gravada, que conta o e-mail e a abertura do cadastro. Um MEI com nota pública 70
    aparecia acima de leads com 72.
  - Em Rio Bonito, esse MEI foi do 15º para o 20º lugar. Entre os empatados com 87, a ordem mudou pelo
    desempate público.
  - Teste: `test_mei_entra_na_ordem_pela_nota_publica`.

## D-045 CNAE de estética compatível com salão na regra de endereço + categoria
2026-12-04 · decidido e aplicado · Arthur
- O CNAE 9602502 (estética e outros cuidados com a beleza) passa a contar como compatível com salão de beleza e com
  clínica de estética na regra de candidato por endereço + categoria do D-043. Na clínica de estética ele já era o
  CNAE da categoria; a mudança vale para o salão.
- Config: `dedupe.cnaes_compativeis` (`salao_beleza: ["9602502"]`). O validador do config junta essa lista aos
  CNAEs de cada categoria só para essa regra.
- Só gera candidato, nunca aplica sozinho. A categoria do CNPJ não muda, e os outros casamentos (CNPJ, telefone,
  nome) também não mudam.
- Aplicação em Rio Bonito (2026-12-04): o `radar recasar` em prévia mostrou 2 candidatos novos, os dois pela regra
  de mesmo endereço e categoria e os dois com CNPJ de MEI. Depois o recasar foi gravado, com backup do banco antes.
  Nenhum foi confirmado: os 2 ficam pendentes para o Arthur conferir. Como todo duplicado que vira candidato, o
  lugar do Maps sai do relatório até a decisão (um deles estava no top 10).
- Conferência (2026-12-04, decidida pelo Arthur): um dos 2 foi confirmado. Os dois tinham a mesma rua e o mesmo
  número dos dois lados. O confirmado entra só com o canal público do negócio (D-044), em 3º lugar com nota
  pública 87, e fica com a categoria do CNPJ (clínica de estética). O outro segue pendente. Backup do banco antes
  da confirmação.
- Teste: `tests/test_casamento_endereco.py`, com negócios fictícios.

## D-046 PageSpeed no pipeline, alimentando a reforma do site
2026-12-04 · decidido e ligado · Arthur
- Retoma o D-025. A API é gratuita, mas cada chamada passa pelo ledger e pelo guard (`cotas.pagespeed`: 200
  requisições por dia, 180 com a margem). Uma chamada por medição, sem retry.
- Quem é medido: os leads mais bem colocados, na ordem do relatório e com os já reportados, que têm site próprio no
  ar (`classe_site = site_real`). São no máximo `fontes.pagespeed.topo` (30).
  - Não é o top 30 do relatório: ter site baixa a nota, então o topo do relatório quase nunca tem site. A fila pega
    os mais bem colocados entre os que têm.
  - MEI/EI entra com o site público, como no relatório (D-044).
- Limites:
  - teto de chamadas por run: `fontes.pagespeed.max_por_run` (10). O ledger ainda limita por dia;
  - a mesma URL não é medida de novo antes de `remedir_apos_dias` (30), nem depois de um erro;
  - medição só no celular (`strategy=MOBILE`).
- Erros:
  - chave recusada, cota esgotada no Google ou pedido de cobrança param o passo, com aviso. Cobrança nunca é
    contornada;
  - cota do ledger esgotada para o passo antes da chamada;
  - robots.txt do site que não permite: registra o erro, não chama a API e não gasta cota;
  - outro erro da API ou falha de rede: registra e segue com o próximo;
  - sem `PAGESPEED_API_KEY`, o passo não roda.
- Uso do resultado, só na oportunidade:
  - cada limite passado vira um problema do site e leva à `reforma_site`. Os limites ficam em
    `oportunidades.reforma_site` e o padrão é a faixa "ruim" do Google: nota de desempenho abaixo de 50, LCP acima
    de 4 s, CLS acima de 0,25 e TBT acima de 600 ms;
  - só vale a medição sem erro do próprio site do lead (mesmo host);
  - a nota do lead não muda;
  - o rascunho da reforma cita os números medidos ("no teste de velocidade do Google (PageSpeed) no celular ...").
- Onde roda: passo 3b do `radar run`, depois da nota e antes do relatório, com a fonte ligada. Também roda sozinho
  com `radar pagespeed`; `--dry-run` mostra a fila sem chamar a API.
- Banco: tabela `pagespeed` (migração `0006`), com nota, LCP, CLS, TBT, resumo, erro e data de cada medição.
- Aplicação em Rio Bonito (2026-12-04):
  - 7 leads com site próprio no ar, do 104º ao 110º na ordem completa. Os 7 foram medidos: 7 chamadas, 0 falhas,
    saldo de 173 no ledger do dia;
  - 4 passaram a ter `reforma_site`. Em 2, que não tinham oportunidade, ela virou a principal. Em 2 ela é
    secundária, depois da automação de atendimento (uma hamburgueria e uma barbearia);
  - 2 já tinham `reforma_site` por falta de HTTPS. Em um deles o motivo ganhou o LCP lento;
  - 1 ficou sem problema medido.
- Testes: `tests/test_pagespeed_pipeline.py`, com negócios e sites fictícios e a API simulada. Um fixture de
  `tests/conftest.py` tira as chaves do ambiente em todos os testes, para nenhum teste chamar API de verdade.

## D-047 Primeira mensagem curta para WhatsApp
2026-12-04 · decidido e aplicado · Arthur
- Substitui o formato dos rascunhos do D-042 e o rascunho antigo, por classe de site.
- Formato: "Oi, tudo bem? Aqui é o <primeiro nome>, de <cidade>. Pesquisei <negócio> no Google e <fato medido>.
  Eu faço <oferta curta>. Posso te mostrar uma ideia rápida? Se preferir não receber mensagens minhas, é só
  responder SAIR." Em inglês, a mesma estrutura ("I looked up <negócio> on Google and ..."), com "reply STOP".
- Ajuste do mesmo dia, pedido pelo Arthur: a primeira versão dizia "Aqui é o <primeiro nome>, aqui de <cidade>.
  Vi <negócio> no Google e reparei que <fato>". Virou "de <cidade>" e "Pesquisei <negócio> no Google e <fato>".
- O nome do negócio entra como está, sem artigo de gênero. "Pessoal da/do" saiu. O primeiro modelo pedido tinha
  "Vi a <negócio>", mas o "a" é artigo de gênero, por isso o nome vem sem artigo.
- O fato medido vem só do que o sistema mediu, ligado à oportunidade principal. Ele é dito em primeira pessoa,
  para seguir "Pesquisei ... e": "não encontrei um site", "vi que ...", "tentei abrir ...".
  - site novo, só com o Instagram como único canal online encontrado (sem site próprio): "vi que vocês não têm
    site, só o Instagram". Com outra rede ou mais de uma: "não encontrei um site, só o Facebook";
  - site novo, sem site: "não encontrei um site". Agenda online, construtor gratuito e site fora do ar citam o que
    foi visto;
  - reforma: "vi que o site ...", com no máximo dois problemas. "O site demora para abrir no celular" só vem do
    PageSpeed (D-046). A demora medida pelo inspetor vira "levou cerca de N segundos para abrir quando eu testei";
  - automação: número de avaliações e nota. "Atendem pelo WhatsApp" só com link wa.me, nunca com um celular;
  - sem fato medido, a frase "e <fato>" sai inteira. Isso vale para a oportunidade "nenhuma" e para o
    negócio que só o CNPJ conhece (D-031: ninguém procurou o site).
- Origem: "Pesquisei <negócio> no Google" só quando uma fonte do Maps trouxe o negócio. Das outras fontes: "Achei
  <negócio> no OpenStreetMap" (ou no Foursquare, ou no cadastro público de CNPJ), para não repetir o "encontrei"
  do fato.
- Remetente:
  - a primeira mensagem leva só o primeiro nome. Sobrenome, marca, link e e-mail ficam fora;
  - `remetente.cidade` dá o "de <cidade>". Vazia, a frase sai sem a cidade;
  - `remetente.assinatura_completa` é a assinatura da segunda mensagem, se a pessoa responder. Aceita {nome},
    {marca}, {site}, {email} e {whatsapp}. O relatório a mostra uma vez, no topo;
  - os dois ficam no `config.local.yaml`, que não vai para o git.
- O rascunho é o mesmo com `oportunidades.mostrar_no_relatorio` ligada ou desligada. O "sem formulário de contato"
  do rascunho antigo não é mais citado, porque não é fato da oportunidade.
- Mantido: opt-out em todo rascunho e o teste que proíbe promessa de resultado.
- Em Rio Bonito (relatório de 2026-12-04, `--todos`, depois do ajuste e da confirmação do D-045): 30 rascunhos.
  - 24 começam com "Pesquisei ... no Google" e citam um fato: 16 "não encontrei um site", 4 agenda online,
    3 "só o Instagram" e 1 site fora do ar.
  - 6 começam com "Achei ... no cadastro público de CNPJ" e saem sem fato: são negócios que só o CNPJ conhece.
  - Nenhum tem sobrenome, link, e-mail ou "pessoal da/do".
- Testes: `tests/test_oportunidades.py`, `tests/test_report.py`, `tests/test_pagespeed_pipeline.py` e
  `tests/test_mei_publico.py`.

## D-048 Cidade em qualquer país (`--pais`), com privacidade por país
2026-12-04 · decidido e aplicado · Arthur
- O que existia antes: o `radar run` tinha só `--cidade` e `--uf`, sem país. O país vinha de `busca.pais` (BR).
  - O Apify escrevia "Brasil" no local da busca e só tinha termos em português.
  - O OSM procurava o município sem filtro de país, no nível 8, com desempate pelo código do IBGE.
  - O `cnpj_receita` já não buscava fora do Brasil, mas aparecia no dry-run.
  - O opt-out já valia para todos os países. Um telefone sem DDI, porém, era lido como brasileiro.
- `--pais` no `radar run`: código ISO de 2 letras (BR, PT, ES, FR, DE, GB, US, CA...); `UK` vale como `GB`. Sem
  `--pais`, BR, e o Brasil continua igual (mesma consulta, mesmos termos, mesmo cache). O código é validado pela
  lista de regiões da biblioteca de telefones, a mesma que lê os números locais. `--uf` ganhou o apelido
  `--regiao`, para estado ou província fora do Brasil.
- Fontes fora do Brasil: `busca.fontes_fora_do_br` (`osm_overpass` e `apify`). O `cnpj_receita` nunca roda fora do
  Brasil: pedido em `--fonte` com cidade de outro país, o run para antes de qualquer consulta. Outra fonte pedida
  pelo nome (ex.: Foursquare) roda.
- Termos por idioma: `categorias.*.termos` com pt, en, es, fr e de para as seis categorias. Eles substituem
  `fontes.apify.termos`, e o `recasar` acha a categoria pelo termo em qualquer idioma. O idioma vem de
  `paises.*.idioma`; idioma sem termo usa o inglês. As respostas do Apify seguem em pt-BR (`fontes.apify.idioma`)
  para a validação pela categoria do Maps (D-038) valer em qualquer país.
- Local da busca: "<cidade>, <região>, <país>", com o país como em `paises.*.nome` (ex.: "Lisboa, Portugal"). País
  fora da tabela usa o próprio código. O Foursquare usa o mesmo nome do país e, fora do Brasil, o termo no idioma.
- OSM fora do Brasil: o município é procurado só dentro da área do país (`ISO3166-1`), nos níveis 4 a 8
  (`admin_levels_fora_do_br`). Com mais de um lugar com o mesmo nome, vale o de nível mais local (ex.: o
  município, e não o distrito). Empate no mesmo nível é ambíguo e pede `osm_relation_id`.
  - O wiki do OSM não dá, de forma conferível, o nível do município de cada país, por isso não há nível por país
    no config. `paises.<XX>.admin_levels` troca a lista quando um país precisar.
  - A consulta com área do país e a regra do nível mais local ainda não rodaram contra a API: só o dry-run foi
    feito. Confirmar no primeiro run real.
- Telefones: sem DDI, lidos com a região do país da busca, na ingestão e na inspeção do site.
- Rascunho por idioma: `Idioma` em `report/drafts.py`, com saudação, origem, fato, oferta, pergunta e opt-out.
  `IDIOMAS` tem pt e en prontos; es, fr e de estão registrados sem texto e saem em inglês. País sem idioma
  suportado também sai em inglês. O relatório diz "Rascunho (inglês; espanhol ainda sem tradução)". O rascunho em
  português é o do Brasil, inclusive para Portugal. Todo idioma precisa terminar com o opt-out (teste).
- Privacidade por país (`privacidade` no config). É um aviso de risco, não aconselhamento jurídico:
  - br (LGPD): interesse legítimo B2B, só o canal público do negócio, opt-out. Nenhum canal marcado;
  - uk (UK GDPR e PECR): e-mail para empresa limitada com identificação e opt-out; pessoa física, sole trader e
    partnership exigem consentimento; ligação, conferir TPS/CTPS. Todos os canais marcados, porque o relatório não
    sabe o tipo do negócio;
  - ue (GDPR e ePrivacy, os 27 países): e-mail e mensagem para pessoa física exigem consentimento; para empresa e
    ligação, varia por país. Todos os canais marcados;
  - us (CAN-SPAM): identificação, endereço postal e opt-out no e-mail. O rascunho não tem endereço postal, e o
    aviso diz isso. WhatsApp e telefone marcados (TCPA e leis estaduais);
  - ca (CASL): mensagem eletrônica exige consentimento. E-mail e WhatsApp marcados;
  - outros: país sem perfil, todos os canais marcados.
- Relatório: no topo, o aviso de cada perfil presente, com "Aviso de risco, não aconselhamento jurídico". Fora do
  Brasil, o card repete o aviso, e cada canal marcado leva "checar regra local antes de abordar". O CSV ganhou
  `privacidade` e `checar_regra_local`. O aviso antigo "REVISAR CONFORMIDADE" saiu: o perfil o substitui.
- Só no Brasil: CNPJ, MEI/EI pelo cadastro, data de abertura, `--aberta-desde`, candidato por endereço com CNAE
  (D-043, D-045) e o aviso "tipo não verificado", que não aparece fora do Brasil. O palpite de WhatsApp por celular
  usa a regra do celular brasileiro. O filtro de nome de pessoa (D-039) vale em todo país.
- Opt-out global: a supressão é por contato (telefone, e-mail, domínio, CNPJ), sem país. `radar optout --pais PT`
  lê um telefone local sem DDI; com `+` não precisa. CNPJ só é reconhecido com a região do Brasil.
- Dry-run de Lisboa (2026-12-04, sem execução paga): idioma pt, perfil União Europeia, fontes `osm_overpass` e
  `apify` (`cnpj_receita` fora). OSM: até 2 requisições, grátis. Apify: 6 buscas ("barbearia @ Lisboa,
  Portugal"...), até 60 lugares, estimativa de US$ 0,2402 pela tabela de preços (maior faixa), dentro do teto de
  US$ 0,50 por execução. Sem precisar de aprovação.
- Testes: `tests/test_paises.py` e `tests/test_pipeline_cli.py` (optout com `--pais`).

## D-049 Overpass ocupado, município certo fora do Brasil e o primeiro teste real do OSM no exterior
2026-12-04 e 2026-12-07 · decidido e aplicado · Arthur
- O que aconteceu no primeiro run real de Lisboa: a consulta dos lugares voltou 502 do `overpass-api.de` e a fonte
  falhou. O cliente HTTP genérico tentava de novo depois de 2 s e 4 s, cedo demais para um servidor cheio, e só a
  primeira tentativa entrava na cota.
- Agora a fonte `osm_overpass` cuida sozinha do servidor ocupado (429, 502, 503 ou 504):
  - até `tentativas_ocupado` (4) tentativas, esperando `espera_ocupado_s` (30 s), depois 60 s e 120 s;
  - se o servidor mandar `Retry-After`, vale esse tempo, até 10 minutos;
  - **cada tentativa conta como requisição** no ledger, com a cota de 200 por dia;
  - esgotadas as tentativas, a fonte para com o erro do servidor e o resto do run segue.
- Município fora do Brasil: em Toronto, a regra do D-048 ("o nível mais local vence") escolheu a relação errada.
  Havia duas "Toronto":
  - 324211, nível 6, `place=city`, Wikidata Q172: a cidade de verdade;
  - 12030531, nível 8, sem `place` nem Wikidata. A consulta dos lugares nessa área voltou vazia, sem erro.
- Regra nova, só fora do Brasil:
  - primeiro os candidatos que se marcam como lugar (`place` = city, town, village ou municipality);
  - sem nenhum desses, os com `wikidata`;
  - sem nenhum dos dois sinais, todos;
  - entre os que sobram, o nível mais local, e empate no mesmo nível continua ambíguo.
  Em Lisboa a escolha não muda: o distrito (2897141, nível 6, Q207199) não tem `place`, e o município (5400890,
  nível 7, `place=city`, Q597) ganha.
- Área sem nenhum lugar agora gera um aviso no log, com o número da relação, pedindo para conferir o município ou
  fixar `osm_relation_id`.
- Teste real só com OSM (`--fonte osm_overpass --sem-relatorio`, custo zero), com a liberação do robots.txt do
  D-007. "Do OSM" são os lugares com nome que a consulta devolveu; "gravados" são os que entraram no banco, com o
  teto de 300 negócios novos por run (`app.max_novos_por_run`):

| País | Cidade | Relação escolhida | Do OSM, por categoria | Gravados (teto de 300) |
|---|---|---|---|---|
| PT | Lisboa | 5400890, nível 7 (descartado o distrito 2897141, nível 6) | 3.827: restaurante 2.693, salão 594, hamburgueria 292, oficina 117, barbearia 106, estética 25 | 300: restaurante 253, hamburgueria 22, oficina 13, salão 9, barbearia 2, estética 1 |
| ES | Madrid | 5326784, nível 8 (candidato único) | 7.866: restaurante 4.865, salão 1.389, hamburgueria 1.068, oficina 401, barbearia 107, estética 36 | 300: restaurante 256, hamburgueria 33, salão 9, oficina 2 |
| CA | Toronto | 324211, nível 6, `place=city` (antes da correção: 12030531, nível 8, 0 lugares) | 8.960: restaurante 3.641, hamburgueria 2.842, salão 1.697, oficina 421, barbearia 240, estética 119 | 300: restaurante 131, hamburgueria 118, salão 24, oficina 22, barbearia 3, estética 2 |

- O que o teste mostrou:
  - o 502 aparece de verdade: derrubou o primeiro run de Lisboa e, em Madri, a espera nova recuperou 3 vezes;
  - o teto de 300 enche na ordem em que o OSM devolve, quase só com restaurantes. As outras categorias entram nos
    runs seguintes ou com `--categoria`;
  - em cidade grande, lugares com o mesmo nome se juntam pela camada de nome + cidade. Em Madri foram 26 junções,
    quase todas filiais de rede (Burger King ×11, Vips ×6, McDonald's ×5, Telepizza ×4, Ginos ×3, KFC ×2) e um nome
    repetido que pode ser de dois negócios diferentes. Em Toronto foram 85 (83 pelo nome, 2 pelo telefone): Pizza
    Pizza ×22, Subway ×21 e outras redes, mais 17 pares que podem ser homônimos. As coordenadas ainda não entram
    nessa regra;
  - o `--fonte` filtra só a descoberta: a inspeção dos sites (150 por run, robots.txt respeitado) e o PageSpeed
    (até 10 chamadas por run, grátis, no ledger) rodaram também.
- Testes em `tests/test_sources.py`:
  - `test_overpass_ocupado_espera_e_tenta_de_novo_contando_cada_requisicao`;
  - `test_overpass_ocupado_desiste_depois_das_tentativas`;
  - `test_osm_fora_do_brasil_prefere_quem_se_diz_municipio`, com as tags reais de Toronto e de Lisboa;
  - `test_overpass_area_sem_nenhum_lugar_avisa`.

## D-050 Rotina diária (`radar diario`) e limpeza para publicação
2026-12-07 · decidido e aplicado · Arthur
- `radar diario` roda as cidades de `agendamento.cidades` (no `config.local.yaml`) com um plano de cotas:
  1. fontes grátis todo dia (`agendamento.fontes_gratis`: `cnpj_receita` e `osm_overpass`). O `cnpj_receita` só
     no Brasil (D-048); cada fonte segue com a própria cota no ledger;
  2. Apify só com `agendamento.apify.ligado` e `fontes.apify.enabled`, e em volume baixo:
     - `buscas_por_dia` (1), cada uma uma categoria de uma cidade, com `lugares_por_busca` (10) lugares;
     - a mesma categoria na mesma cidade só volta depois de `refazer_apos_dias` (30). Quem decide são os runs do
       banco: conta todo run com o Apify ativo, que não seja dry-run, mesmo que tenha falhado. Run sem `--cidade`
       vale para `busca.cidades`, sem `--categoria` vale para todas;
     - teto do dia `max_usd_por_dia` (US$ 0,10), somado no ledger em UTC, e o teto do mês (`cotas.apify`). O que
       sobra do teto do dia, nunca acima de `max_usd_por_execucao`, vira o `maxTotalChargeUsd` da execução. Depois
       de cada busca o teto é recalculado; acabou, o resto fica para o dia seguinte;
     - a rotina nunca aprova nada: estimativa acima de `aprovar_acima_usd` não roda;
  3. relatório novo no fim, só com leads ainda não reportados.
- Uma cidade que quebra não para as outras. Saída: 0 tudo certo, 1 alguma cidade falhou, 2 configuração errada
  (ex.: `agendamento.cidades` vazio). Sem console (Agendador), o texto com acento não derruba a rotina.
- Log de execução: uma linha com data e hora por passo em `<app.data_dir>/logs/diario.log` (`agendamento.log`
  troca o caminho), além do `radar.log`. No dry-run nada é gravado.
- `osm_relation_id` e DDD também valem para as cidades da rotina (`Config.cidades_conhecidas`).
- Agendador de Tarefas: a tarefa chama o `python.exe` do venv (`-m radar_leads.cli diario`), com a pasta do
  projeto como diretório de trabalho, todo dia às 7h30, `-StartWhenAvailable`, limite de 2 h e sem duas
  instâncias ao mesmo tempo. Registrar é decisão do Arthur: o comando está no README e não foi executado.
- Limpeza para publicação:
  - nomes reais de negócio nos testes, nos comentários e neste arquivo trocados por fictícios ("Exemplo Burger",
    "Barbearia Beltrano Exemplo", "Restaurante Exemplo 58", "Restaurante do Cunhado"), assim como e-mails com cara
    de pessoa (`fulana.sicrana@gmail.com`);
  - `config.example.yaml` só com placeholders. O `radar init` copia esse modelo para o `config.local.yaml`;
  - relatório de exemplo em `docs/exemplo/`, gerado por `scripts/gerar_relatorio_exemplo.py` com dados 100%
    fictícios pelo mesmo código do relatório real. Telefones só nas faixas reservadas para ficção (EUA/Canadá
    555-01xx, Londres 020 7946 0xxx); negócios do Brasil só com e-mail `.example` (RFC 2606);
  - o aviso de privacidade não repete mais o nome da lei que já está no rótulo.
- Testes: `tests/test_diario.py` (pipeline falso, sem rede).

## D-051 Painel web local (`radar painel`)
2026-12-08 · decidido e aplicado · Arthur
- `radar painel` abre um painel no navegador para buscar e revisar leads sem o terminal. Feito em cinco etapas
  (A: Início e Leads; B: detalhe, status e SAIR; C: Nova busca; D: candidatos, histórico e cotas; E: README,
  demonstração e esta decisão). Dependências à parte, no extra `[painel]` (FastAPI, uvicorn, python-multipart),
  sem build e sem nada carregado de fora (CSS e JS do próprio pacote).
- Segurança, igual em todas as telas:
  - só escuta em 127.0.0.1 (`exigir_local` recusa qualquer outro endereço) e confere o Host de todo pedido, para
    barrar DNS rebinding;
  - toda ação que grava é POST com token CSRF e origem local; as páginas abrem o banco com `PRAGMA query_only`;
  - CSP `'self'`, sem frame, sem referrer para fora, sem cache;
  - nenhuma rota envia mensagem: o rascunho é para copiar e o link `wa.me` é aberto por você no navegador.
- Sem regra nova: a tabela de leads é a mesma seleção do relatório (com todos os status, filtrada por canal), o
  detalhe usa os mesmos fatos medidos, motivos e rascunho, e o SAIR usa a mesma lógica do `radar optout`
  (`radar_leads/optout.py`). O status "descartado" só entra pelo SAIR. MEI/EI segue com só o canal público.
- Nova busca: o plano é o dry-run do pipeline e a execução é o mesmo `executar` do `radar run`, com as mesmas
  fontes, cotas e ledger. O painel acrescenta:
  - fontes da tela: `cnpj_receita` (só no Brasil), `osm_overpass` e `apify`. O Apify começa desmarcado;
  - teto do Apify de US$ 0,50 por busca e US$ 3,60 no mês pelo ledger, mesmo que o config permita mais. O que
    sobra vira o `maxTotalChargeUsd` da execução. Executar com Apify pede a confirmação explícita do custo e o
    saldo do mês é conferido de novo na hora;
  - executar exige o plano feito antes: token de uso único, válido por 15 minutos;
  - PageSpeed começa desmarcado. O relatório não é gerado: a revisão é no painel;
  - países pelo nome em português (`paises.<código>.rotulo` no `config.yaml`), em ordem alfabética, com o padrão
    primeiro.
- Uma busca por vez (`radar_leads/trava.py`): lock do sistema operacional em `<app.data_dir>/busca.lock`,
  compartilhado entre o painel e os comandos que gravam um run (`run`, `diario`, `inspecionar-pendentes`,
  `recasar`, `candidatos confirmar|recusar`). Quem chega depois recebe a mensagem de quem está rodando; o dry-run só
  lê e não trava. Se o processo morrer, o sistema solta o lock.
- Candidatos: a mesma decisão do `radar candidatos confirmar|recusar`, um par por vez, dentro da trava. Nada é
  aplicado sem o clique. Nome e endereço de MEI/EI ficam ocultos na tela.
- Histórico de buscas: cada run com a origem (terminal, painel, rotina diária, recasar, candidato, nota refeita),
  parâmetros, números por fonte, erros sem e-mail nem CNPJ, e o consumo de cota da própria busca.
- Cotas: consumo do dia e do mês de cada fonte pelo ledger e os últimos registros agrupados por busca e fonte
  (registros, quantidade, custo e até 3 notas), em vez de uma linha por página. URL de site nas notas aparece
  como "(endereço do site)".
- Demonstração e captura: `scripts/demo_painel.py` sobe o painel numa pasta temporária com dados 100% fictícios
  (nomes inventados, domínios `.example`, celulares (21) 90000-00xx, faixas reservadas dos EUA e de Londres e
  CNPJs de exemplo), sem rede: a Nova busca e a decisão de candidato usam versões de demonstração e o Apify fica
  desligado. `--captura` grava `docs/exemplo/painel-exemplo.png` pelo Edge sem janela (perfil temporário,
  apontado só para o painel local).
- Testes: `tests/test_painel.py`, `tests/test_painel_busca.py`, `tests/test_painel_registros.py` e
  `tests/test_demo_painel.py` (sem rede, banco temporário).

## D-052 Oportunidade principal e "também", automação só com sinais medidos e nota v3
2026-12-07 · decidido e aplicado · Arthur
- Cada lead tem uma oportunidade principal e um "também" com as outras que valem. O pacote site novo + automação é
  aceito: com a prioridade padrão, o site novo é a principal e a automação fica no "também".
- Automação de atendimento (`oportunidades.automacao_atendimento`), só com sinais medidos, nunca presumidos:
  - canal público medido: link `wa.me`, celular (no Brasil, provável WhatsApp, não confirmado) ou telefone
    publicado. Sem canal, não há automação;
  - sinal forte de demanda, que permite ser a principal: categoria em que agenda e atendimento importam
    (`categorias_agenda`: barbearia, salão de beleza, clínica de estética, oficina mecânica) ou 50 avaliações ou
    mais no Google Maps (`avaliacoes_min`);
  - restaurante e hamburgueria com horário publicado no OpenStreetMap (`categorias_pedidos`) é sinal fraco: a
    automação fica só no "também", nunca na principal;
  - agenda online já em uso (D-033, D-034) e site ainda não inspecionado também deixam a automação só no "também";
  - o motivo lista os sinais medidos, incluindo horário publicado e "site sem link de WhatsApp nem formulário de
    contato" (só para site próprio inspecionado);
  - saem da regra do D-042 a nota mínima no Maps (4,5) e a chave `aceitar_celular_como_whatsapp`.
- Nota v3 (`scoring.versao: 2026.12-v3`, `scoring.fontes_sem_verificacao_de_site: [cnpj_receita, osm_overpass]`):
  "sem site" de negócio que só o CNPJ e/ou o OpenStreetMap conhecem é "site não verificado", com confiança baixa
  (40 × 0,6 = 24), seja qual for a confiança da inspeção. As notas v2 continuam no banco para comparar, porque a
  tabela `scores` só cresce. A v2 volta com `versao: 2026.12-v2` e `fontes_sem_verificacao_de_site: [cnpj_receita]`.
- "Não verificado" é o lead sem medição do site: o "sem site" ou o "só rede social" que só essas fontes conhecem, ou
  o site ainda não inspecionado. Ele fica com confiança baixa, ganha a etiqueta "não verificado" no painel e no
  relatório e a coluna `nao_verificado` no CSV, e o rascunho não afirma nada sobre o site (nem "vocês não têm site,
  só o Instagram"). A nota de "só rede social" (32) não mudou.
- Rascunhos (o formato do D-047 continua):
  - um único fato medido por mensagem;
  - "WhatsApp" só aparece quando um link `wa.me` foi medido, em qualquer país e em qualquer parte do texto. Com só
    telefone medido, o fato diz "telefone" e a oferta vira "atendimento automático por mensagem";
  - fato da automação, nesta ordem: link `wa.me`, número de avaliações no Maps, site sem formulário de contato nem
    botão de mensagem, telefone publicado;
  - sem promessa de ganho, terminando com "responder SAIR" (em inglês, "reply STOP").
- Painel e relatório mostram a principal e o "também" (tabela, Início e detalhe). O filtro de oportunidade acha o
  lead quando ela é a principal ou está no "também".
- `radar inspecionar-pendentes` (`--limite`, `--dry-run`):
  - inspeciona só os leads da tabela do painel nunca inspecionados, sem descoberta nova. Primeiro os que têm site
    informado pela fonte, depois os demais, na ordem do relatório;
  - lote de até `app.max_inspecoes_por_run` (150) por execução, com robots.txt, pausa por domínio e a cota diária
    do `site_inspector` no ledger. A cota atingida para o lote;
  - depois do lote refaz a nota de todos com a versão atual. Sem PageSpeed (segue nos 30 primeiros e 10 por busca,
    D-046), sem relatório e sem custo. Cada lote fica nos runs com `modo: inspecionar_pendentes`.
- Nenhuma regra de privacidade mudou e nenhum custo de API aumentou.
- Testes: `tests/test_oportunidades.py` (cada sinal, o caso não verificado e os rascunhos),
  `tests/test_pendentes.py`, `tests/test_painel.py`, `tests/test_report.py` e `tests/test_scoring.py`.
- Aplicado em 2026-12-07, depois de um backup (`data/radar.db.antes-d052-2026-12-07`):
  - `inspecionar-pendentes` em 3 lotes (runs #23, #24 e #25): 395 de 395 inspecionados, sem erro, 419 das 2.700
    páginas do dia. Só os 101 com site informado gastaram páginas; os outros 245 não tinham URL nem e-mail
    corporativo para testar e saíram como "sem site" (244) ou "só rede social" (1), todos "não verificado", só do
    OpenStreetMap, com confiança baixa;
  - a v3 não mudou nenhuma nota já existente: os 345 "sem site" só do CNPJ, do OSM ou dos dois já estavam com 24,
    porque a inspeção deles já dava confiança baixa. Mudou o motivo ("site não verificado" em vez de "sem site"), a
    etiqueta e o rascunho. Toda mudança de nota veio das 395 inspeções novas (1.655 notas v3 gravadas);
  - tabela do painel, 978 leads, antes → depois:

    | | Site novo | Automação | Reforma | Nenhuma medida |
    |---|---:|---:|---:|---:|
    | Principal | 492 → 811 | 3 → 8 | 34 → 44 | 449 → 115 |
    | "Também" | 0 → 0 | 10 → 170 | 3 → 4 | |

  - "não verificado": antes, 106 com o rótulo da época (só CNPJ), além de 395 nunca inspecionados; depois, 723,
    e nenhum lead sem inspeção;
  - restaurantes e hamburguerias com automação como principal: 2, os dois com mais de 500 avaliações no Google
    Maps. Outros 126 ficam com a automação só no "também";
  - dos 101 sites testados, 25 viraram "site quebrado": 13 sem DNS, 2 com erro de SSL, 2 com 404, 3 com 403 e 5 com
    status 200 e página quase vazia. Os 8 últimos podem abrir para uma pessoa (robô bloqueado ou site feito em
    JavaScript). A regra de "site quebrado" é anterior a esta decisão e ficou como está, para o Arthur decidir. O
    Arthur decidiu no mesmo dia (seção abaixo).
- Site quebrado, agregadores e redes (decidido e aplicado em 2026-12-07):
  - a causa do "site quebrado" decide quanto ele vale. DNS inexistente, erro de SSL e domínio estacionado são falha
    medida. 404 (e 410), outro erro HTTP e falta de resposta são falha com confiança menor. 403 (e 401 e 429) e
    página quase vazia viram "não verificado": o site pode estar bloqueando robôs ou depender de JavaScript;
  - a etiqueta desses é "não verificado: pode estar bloqueando robôs ou depender de JavaScript", e o rótulo do site
    é "Site não verificado (pode estar bloqueando robôs ou depender de JavaScript)";
  - rascunho: site que não abre diz só "o endereço do site que encontrei não abre (endereço)", nunca "vocês não
    têm site". Com 403 ou página quase vazia o rascunho não afirma nada sobre o site;
  - nota v4 (`scoring.versao: 2026.12-v4`, `scoring.confianca_site_quebrado`). O peso do site quebrado (30) segue a
    confiança da causa: inteiro na falha medida, 30 × 0,85 = 25,5 com confiança menor e 30 × 0,6 = 18 no "não
    verificado". As notas v3 continuam no banco; sem a chave `confianca_site_quebrado` a regra volta a ser a da v3;
  - a inspeção nova grava a causa: o status HTTP, ou `pagina_vazia` e `estacionado` no campo `erro` quando a página
    respondeu 200. Inspeção antiga com 200 e sem causa gravada conta como página quase vazia: na dúvida, "não
    verificado";
  - agregadores e diretórios (`fontes.site_inspector.agregadores`: Foursquare, TripAdvisor, Yelp, Google Maps,
    TheFork, Just Eat, SkipTheDishes, Páginas Amarelas e outros) não são site do negócio. O endereço deles no campo
    "site" não é visitado e vale como se a fonte não informasse site; endereço que redireciona para um deles também.
    Também não aparece como site no relatório nem no CSV. Instagram e Facebook já eram rede social;
  - lista de redes do D-021 ampliada com 84 redes de Portugal, da Espanha e do Canadá;
  - sem PageSpeed e sem nenhuma chamada paga. Backup antes: `data/radar.db.antes-d052b-2026-12-07`;
  - testes: `tests/test_inspection.py` (causa de cada falha, agregadores e redirecionamento),
    `tests/test_scoring.py` (peso por causa e a v3 para comparar), `tests/test_oportunidades.py` (motivo, etiqueta
    e rascunho), `tests/test_report.py` e `tests/test_painel.py`.
- Aplicado em 2026-12-07 (segunda parte):
  - 4 leads tinham um agregador no lugar do site (Foursquare, Páginas Amarelas, Just Eat e SkipTheDishes) e foram
    reinspecionados com a regra nova (runs #26 e #27, 4 páginas grátis do `site_inspector`). Os 4 viraram "Site não
    verificado (só OpenStreetMap)";
  - nota v4 de todos refeita no run #28 (1.655 notas). 23 leads da tabela mudaram de nota: 12 de 30 para 18 no peso
    do site (403 ou página quase vazia), 7 de 30 para 25,5 (404 ou sem resposta) e os 4 dos agregadores de 30 para 24;
  - 16 leads da tabela mudaram de rótulo: 12 com "não verificado: pode estar bloqueando robôs ou depender de
    JavaScript" (7 por 403, 5 por página quase vazia) e os 4 dos agregadores. Os 35 sites que não abrem por DNS
    (25), SSL (3), 404 (6) ou falta de resposta (1) seguem como falha medida, só com o motivo novo;
  - 66 leads de 51 redes saíram da tabela (Toronto 36, Madri 17, Lisboa 13): de 978 para 912 leads. Nenhuma
    oportunidade principal mudou entre os que ficaram;
  - tabela do painel, 978 → 912 leads:

    | | Site novo | Automação | Reforma | Nenhuma medida |
    |---|---:|---:|---:|---:|
    | Principal | 811 → 758 | 8 → 7 | 44 → 43 | 115 → 104 |
    | "Também" | 0 → 0 | 170 → 158 | 4 → 3 | |

  - "não verificado": 723 → 691 (as redes saíram e 16 entraram). Restaurantes e hamburguerias com automação como
    principal seguem 2, os dois em Rio Bonito com mais de 500 avaliações.

## D-053 Rascunho na variante do país, e-mail de domínio inexistente e busca por nome no painel
2026-12-07 · decidido e aplicado · Arthur
- Rascunho fora do Brasil. No teste do painel, os leads de Lisboa saíam em português do Brasil e com a cidade do
  remetente:
  - cada texto é uma variante (`VARIANTES` em `report/drafts.py`): português do Brasil (pt-BR), português de
    Portugal (pt-PT), inglês (en, en-US, en-CA, en-GB) e espanhol da Espanha (es-ES). O país do negócio escolhe a
    variante "<idioma>-<país>" quando ela existe; senão, a padrão do idioma (pt: Brasil; en: inglês geral; es:
    Espanha, também no México). Francês e alemão ainda saem em inglês;
  - EUA e Canadá usam o mesmo texto em inglês; o Reino Unido muda só a saudação ("Hi, hope you're well.");
  - as regras do D-047 e do D-052 valem em todas: um único fato medido, sem promessa de ganho, "WhatsApp" só com
    link `wa.me` medido e opt-out no fim ("responder SAIR" em português, "reply STOP" em inglês, "responder BAJA"
    em espanhol);
  - Portugal: "Olá, tudo bem? Sou o <nome>.", telemóvel, contacto, marcações, encomendas e "Posso mostrar-vos uma
    ideia rápida?". Espanha: "Hola, ¿qué tal? Soy <nome>.", o negócio tratado por "ustedes", móvil, reseñas e
    "¿Puedo enseñarles una idea rápida?". Das fontes que não são o Google, "Dei com" e "Di con", para não repetir o
    "encontrei" do fato;
  - localidade de quem escreve: `remetente.cidade` só nos rascunhos de negócios do país do remetente
    (`remetente.pais`, padrão BR). Nos outros países vale `remetente.cidade_exterior`, vazia por padrão: a frase sai
    sem localidade;
  - o painel e o relatório mostram a variante real no título do rascunho ("português de Portugal", "inglês do
    Canadá", "espanhol da Espanha"). Idioma sem texto continua como "inglês; francês ainda sem tradução".
- E-mail de domínio inexistente. Quando o site do lead falhou por DNS, o e-mail do mesmo domínio (ou de um
  subdomínio dele) é marcado "domínio inexistente":
  - aparece riscado, com o aviso, no detalhe do painel e no relatório, e não é oferecido como canal de abordagem;
  - não conta como canal: na tabela, no filtro "Canal público", na contagem "com canal", no "exigir contato" do
    relatório e no desempate de nota (D-032). No CSV, coluna `email_dominio_inexistente`;
  - a nota não muda: o "tem e-mail" (+3) desses leads fica até a próxima versão da nota (feito no D-054,
    nota v5);
  - limite: a inspeção guarda só o endereço testado. Se ele redirecionar para outro domínio que não existe, o
    e-mail do endereço testado também é marcado.
- Busca por nome na tela Leads (`busca`): sem diferenciar maiúsculas e acentos; com várias palavras, todas precisam
  estar no nome. Combina com os outros filtros e continua na ordenação e na paginação.
- Testes: `tests/test_paises.py` (variante por país, localidade, as regras em todas as variantes, "y" que vira
  "e"), `tests/test_painel.py` (e-mail de domínio inexistente, busca por nome, título do rascunho) e
  `tests/test_report.py`.
- Conferido em 2026-12-07 nos dados reais, só leitura e sem chamada externa: dos 912 leads da tabela, 269 têm
  rascunho em pt-PT (Portugal), 276 em es-ES (Espanha), 200 em en-CA (Canadá) e 167 em pt-BR (Brasil). Nenhum
  rascunho fora do Brasil leva a cidade do remetente ou sai em português do Brasil. 2 leads têm e-mail de domínio
  inexistente; nenhum dependia só dele, e "com canal" segue em 371.

## D-054 Nota v5: e-mail de domínio inexistente não soma
2026-12-07 · decidido e aplicado · Arthur
- Fecha a pendência do D-053. O e-mail de um domínio que não existe no DNS (o site desse domínio, ou do domínio
  acima dele, falhou no DNS) não chega, então não é contato:
  - não soma o "tem e-mail" (+3);
  - não conta como contato na nota: se era o único, vale o "sem forma de contato" (−40), como em qualquer lead
    sem canal. Nos dados reais nenhum lead está nesse caso.
- Nota v5 (`scoring.versao: 2026.12-v5`, `scoring.email_de_dominio_inexistente_conta: false`). Sem a chave no
  config, a regra volta a ser a da v4. As notas v1 a v4 continuam no banco para comparar.
- A regra que marca o e-mail é a mesma do D-053 (`email_dominio_inexistente`, agora em `normalize/address.py`) e
  vale igual para a nota, o relatório, o CSV e o painel.
- Aplicado em 2026-12-07, sem nenhuma chamada externa. Backup antes: `data/radar.db.antes-v5-2026-12-07`. A nota
  v5 de todos foi refeita no run #29 (1.655 notas):
  - dos 912 leads da tabela, 2 mudaram, os mesmos 2 do D-053: de 43 para 40, do 34º e 35º lugar para o 99º e
    102º;
  - os outros mantêm a ordem entre si, e "com canal" segue em 371.
- Ficam para depois, como limitação conhecida no README: rascunho em francês e alemão (sai em inglês) e espanhol
  do México (usa o texto da Espanha).
- Teste: `tests/test_scoring.py` (sinal, v5 com e sem outro canal, v4 para comparar).

## D-055 Categoria a conferir: selo sem tirar da tabela e sem mudar a nota
2026-12-09 · decidido e aplicado · Arthur
- Motivo: leads do CNPJ cuja categoria parece errada. A fonte do CNPJ já filtra pelo CNAE principal, então nenhum
  lead tem CNAE principal de comércio, serviço financeiro ou lazer; os sinais vêm do nome, dos CNAEs secundários e
  da categoria que outra fonte deu.
- Selo "categoria a conferir" no painel (tabela, detalhe e Início) e no relatório (HTML e Markdown), com o motivo.
  O lead fica na tabela e a nota não muda. Sinal forte, que dá o selo:
  - CNAE principal fora dos CNAEs da categoria. Os `dedupe.cnaes_compativeis` contam como da categoria (ex.:
    estética num salão);
  - palavra de outra atividade no nome, por começo de palavra e sem acento (`categoria_a_conferir.nome`: comércio,
    serviço financeiro, lazer e eventos);
  - CNAE secundário de serviço financeiro (divisões 64 a 66) ou de lazer (90 a 93), menos `exceto_cnae`
    (6462000, holdings de instituições não financeiras).
- CNAE secundário de comércio (45 a 47) fora do ramo da categoria é só uma dica no detalhe, sem selo. O do mesmo
  ramo é normal (`categoria_a_conferir.ramo`): bebidas e alimentos num restaurante, peças e lubrificantes numa
  oficina, cosméticos num salão.
- MEI/EI segue o D-044: nada do cadastro chega ao lead, nem os CNAEs. Só o nome público pode dar o selo.
- Os 2 restaurantes com CNAE principal de lanchonete (categoria vinda do OpenStreetMap) ficam como estão, com o
  selo.
- `categoria_a_conferir.ocultar` (desligado): ligado, os leads com selo saem da tabela do painel e do relatório,
  continuam no banco e no CSV e aparecem em "Fora da tabela". No painel há também o filtro "Categoria a conferir".
- Campo novo `cnaes_secundarios` no registro do CNPJ, só com dado público da Receita:
  - a descoberta já grava o campo;
  - `radar cnpj secundarios` completa os registros antigos pelo recorte local, sem rede e sem custo, dentro da
    trava de uma busca por vez. `--dry-run` só conta;
  - a descrição dos CNAEs nos motivos vem da tabela `cnaes` do recorte; sem ela, sai só o código.
- Aplicado em 2026-12-09, sem nenhuma chamada externa. Backup antes: `data/radar.db.antes-d055-2026-12-09`.
  - `radar cnpj secundarios`: 704 registros do CNPJ completados, 356 com algum CNAE secundário, nenhum fora do
    recorte 2026-11. Nada mais mudou no banco: notas, contatos e demais campos iguais ao backup;
  - dos 912 leads da tabela, 15 com selo: restaurante 8, hamburgueria 5, oficina mecânica 1, clínica de estética 1.
    Pelo sinal: CNAE principal 2, nome 8, secundário de lazer 5, secundário financeiro 0 (o único era holding).
    Mais 16 só com a dica de comércio de outro ramo. Um lead pode ter mais de um sinal.
- Testes: `tests/test_categoria_conferir.py` (regra, relatório, painel, ocultar, MEI/EI, descoberta e o comando);
  a fixture do CNPJ em `tests/test_sources.py` ganhou CNAEs secundários.
