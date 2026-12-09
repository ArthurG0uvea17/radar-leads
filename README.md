# radar-leads

Radar pessoal de prospecção de negócios locais (uso próprio, não comercial). Ele encontra negócios com presença
digital fraca, como sem site, só com rede social, em construtor gratuito, com site quebrado ou lento. Depois
inspeciona os sites e dá a cada negócio uma nota explicável. No fim, gera um relatório com **rascunhos** de
primeira mensagem.

**O sistema nunca envia nada.** Não há envio de WhatsApp, e-mail, SMS nem DM. Você lê o relatório, revisa o
rascunho e decide se manda, pelo seu próprio WhatsApp ou e-mail.

**Fontes e termos de uso.** A fonte Apify (Google Maps) é opcional e vem desligada por padrão
(`fontes.apify.enabled: false`): só roda se você ligar e tiver um token próprio. Usar o radar respeitando os
termos de cada fonte (Google, Apify, OpenStreetMap, Foursquare e os sites inspecionados) é responsabilidade de
quem o roda.

Veja um relatório de exemplo, gerado com dados 100% fictícios pelo mesmo código do relatório real:
[docs/exemplo/relatorio-exemplo.md](docs/exemplo/relatorio-exemplo.md) (versão HTML ao lado). Para buscar e
revisar sem o terminal, há um [painel local](#painel) no navegador.

## Visão geral

- **Descoberta em várias fontes**, todas no mesmo banco SQLite:
  - CNPJ da Receita Federal (dados abertos, recorte local);
  - OpenStreetMap (Overpass);
  - Google Maps via Apify (opcional, desligado por padrão, pago por lugar);
  - Foursquare (opcional).
- **Dedupe em camadas:** CNPJ, telefone, nome + endereço. Casamento duvidoso nunca é aplicado sozinho: vira
  candidato para conferir.
- **Inspeção de sites** com robots.txt respeitado:
  - HTTPS, celular, velocidade, formulário, WhatsApp;
  - construtor gratuito, rede social no lugar de site;
  - PageSpeed do celular para os leads do topo.
- **Nota explicável:** cada ponto tem um motivo e os pesos ficam no `config.yaml`. Cada lead recebe também uma
  **oportunidade de venda** (site novo, reforma do site ou automação de atendimento).
- **Relatório HTML e Markdown** com contatos, motivos e um rascunho curto por lead, mais um export CSV.
- **Qualquer país** com `--pais`, com idioma, fontes e aviso de privacidade por país.
- **Custo sob controle:** toda fonte paga ou com cota passa por um ledger e um guard antes de cada chamada. Sem
  cota configurada, a fonte não roda.
- **Rotina diária** (`radar diario`) para o Agendador de Tarefas do Windows, com plano de cotas.
- **Painel local** (`radar painel`) em 127.0.0.1: leads, Nova busca, candidatos, histórico e cotas. Não envia nada.

## Arquitetura

```text
             radar run / radar diario  (cli.py, diario.py)
                          │
     ┌────────────────────┼────────────────────┐
     ▼                    ▼                    ▼
 cnpj_receita        osm_overpass        apify_gmaps / foursquare      sources/  (descoberta)
     └──────────┬─────────┴──────────┬─────────┘
                ▼                    ▼
        normalize/ (nome, endereço,  quota/ (ledger + guard: teto por dia,
        telefone, e-mail, dedupe)    mês e execução, antes de cada chamada)
                ▼
          ingest.py ──► SQLite (db/, migrations/)
                ▼
        inspection/ (site, tecnologia, WhatsApp, PageSpeed)  ── http.py (robots.txt, pausa, User-Agent)
                ▼
          scoring/ (nota com motivos)
                ▼
          report/ (seleção, privacidade por país, rascunhos, HTML/MD, CSV)
```

| Pasta ou arquivo | O que faz |
|---|---|
| `radar_leads/sources/` | Uma classe por fonte, com custo e cota declarados. `cnpj_receita/` também tem o `sync` dos zips |
| `radar_leads/normalize/` | Nome (tira slogan do Maps), endereço, telefone (E.164 por país), e-mail, nome de pessoa e dedupe |
| `radar_leads/ingest.py`, `candidatos.py`, `recasar.py` | Grava o que veio da fonte, casa com o banco e guarda os casamentos duvidosos |
| `radar_leads/inspection/` | Rastreia o site (até 3 páginas), classifica a presença, detecta construtor e WhatsApp, chama o PageSpeed |
| `radar_leads/scoring/` | Nota por pesos do `config.yaml`, com o detalhamento gravado junto |
| `radar_leads/report/` | Seleção dos leads, grandes e redes, oportunidade, privacidade por país, rascunhos, templates e CSV |
| `radar_leads/quota/` | Ledger de consumo (`quota_events`) e guard que bloqueia antes de passar do teto |
| `radar_leads/http.py` | Cliente HTTP com robots.txt, pausa por domínio, tentativas e User-Agent identificável |
| `radar_leads/paises.py` | Código de país, fontes por país e o que só existe no Brasil |
| `radar_leads/diario.py` | Rotina diária: fontes grátis, Apify dentro do teto, relatório novo e log |
| `radar_leads/painel/` | Painel local (FastAPI): telas, segurança (127.0.0.1, Host, CSRF), Nova busca e registros |
| `radar_leads/trava.py` | Uma busca por vez entre o painel e os comandos que gravam um run |
| `config.yaml` | Tudo que é regra: categorias, pesos, cotas, fontes, países, privacidade. Sem segredo nenhum |
| `docs/decisions.md` | Registro das decisões (D-001 a D-055), com spikes e números reais |

## Instalação

Requisitos: Windows 10/11 (também roda em Linux e macOS) e Python 3.12 (`py install 3.12` no Windows). O CNPJ
pede alguns GB de disco para os zips da Receita; o recorte de uma UF fica bem menor.

```powershell
py -3.12 -m venv .venv
```

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

```powershell
.\.venv\Scripts\radar.exe init
```

Se o Windows bloquear o `radar.exe` (Controle Inteligente de Aplicativos), rode pelo Python do venv, que é
assinado: troque `.\.venv\Scripts\radar.exe` por `.\.venv\Scripts\python.exe -m radar_leads.cli` em todos os
comandos deste README. Não é preciso mexer na configuração do Windows.

O `radar init`:

- cria `data/` com banco, cache, relatórios, logs e exports;
- aplica as migrações;
- cria o `config.local.yaml` a partir do [config.example.yaml](config.example.yaml);
- diz se cada chave do `.env` está **presente ou ausente**, sem mostrar o valor.

### Configuração

Há três camadas, e só a primeira vai para o git:

| Arquivo | Conteúdo | No git? |
|---|---|---|
| `config.yaml` | Regras e padrões seguros: fontes pagas desligadas, robots.txt respeitado, tetos de custo | sim |
| `config.local.yaml` | O que é seu: remetente, fontes ligadas, cidades da rotina diária. Mesclado por cima do `config.yaml` | **não** |
| `.env` | Chaves de API (`.env.example` tem os nomes, vazios) | **não** |

Preencha o `remetente` no `config.local.yaml`. A primeira mensagem usa só o primeiro nome e a `cidade`; a
`assinatura_completa` fica para a segunda mensagem, se a pessoa responder (D-047). O **site** entra no
User-Agent do robô (D-018). Enquanto houver placeholder, o relatório mostra um aviso.

Copie `.env.example` para `.env` e preencha só as chaves que for usar. Fonte sem chave fica desligada, com aviso no
log, e o resto do pipeline segue.

## Dados do CNPJ (download manual)

O servidor da Receita (`arquivos.receitafederal.gov.br`) tem `robots.txt` com `Disallow: /`, então o radar **não
baixa nada de lá sozinho** (D-004). Você baixa pelo navegador:

1. Abra https://arquivos.receitafederal.gov.br/index.php/s/gn672Ad4CF8N6TK, entre em `Dados/` e depois na pasta
   do mês mais recente. O caminho pode mudar; procure a pasta do CNPJ com os zips.
2. Baixe numa pasta com o mês no nome, por exemplo `C:\cnpj\2026-11\`:
   - obrigatórios: `Estabelecimentos0.zip` … `Estabelecimentos9.zip`, `Empresas0.zip` … `Empresas9.zip`
     e `Municipios.zip`;
   - recomendados: `Simples.zip` (identifica MEI), `Cnaes.zip` e `Naturezas.zip`;
   - **não precisa** de `Socios*.zip`: o radar não usa dados de sócios (D-006).
3. Gere o recorte. O comando copia os zips para `data/cnpj/<versão>/raw/` (D-005). Ele confere o layout e grava
   em parquet só as empresas **ativas** das UFs do config (`--ufs RJ,SP` para mudar):

```powershell
.\.venv\Scripts\radar.exe cnpj sync --origem C:\cnpj\2026-11
```

Repita todo mês, quando a Receita publicar uma nova carga.

## Uso

### Uma cidade no Brasil

```powershell
.\.venv\Scripts\radar.exe run --cidade "Niterói" --uf RJ --dry-run
```

O `--dry-run` mostra o plano, as buscas, a cota projetada e o custo estimado, sem rede e sem escrita. Depois:

```powershell
.\.venv\Scripts\radar.exe run --cidade "Niterói" --uf RJ
```

```powershell
.\.venv\Scripts\radar.exe candidatos listar
```

```powershell
.\.venv\Scripts\radar.exe report --todos
```

- **Candidatos:** `candidatos confirmar <id>` diz que é o mesmo negócio. O site e os dados do Maps vão para o
  negócio do banco, que é reinspecionado e recebe nota nova. `candidatos recusar <id>` diz que são diferentes:
  o lugar entra separado e o par não volta.
- **Relatório:** sai em `data/reports/AAAA-MM-DD_HHMM.html` (e `.md`), com cópia em `data/reports/ultimo.html`.
  Cada lead tem a nota com os motivos, os contatos, o rascunho com botão de copiar e, quando há celular, o link
  `wa.me`. O link só abre o WhatsApp com o texto preenchido; o envio é você que faz.
- **Sem `--cidade`:** o `radar run` usa as cidades e categorias de `busca` no config.

### Fora do Brasil

Use `--pais` com o código ISO de 2 letras (`UK` também vale). Rode sempre o `--dry-run` antes: ele mostra o
idioma, o perfil de privacidade, as fontes, as buscas, o máximo de lugares e o custo estimado em US$.

```powershell
.\.venv\Scripts\radar.exe run --cidade Lisboa --pais PT --dry-run
```

```powershell
.\.venv\Scripts\radar.exe run --cidade Madrid --pais ES --fonte osm_overpass
```

```powershell
.\.venv\Scripts\radar.exe run --cidade Lyon --pais FR --dry-run
```

```powershell
.\.venv\Scripts\radar.exe run --cidade Berlin --pais DE --dry-run
```

```powershell
.\.venv\Scripts\radar.exe run --cidade Manchester --pais GB --dry-run
```

```powershell
.\.venv\Scripts\radar.exe run --cidade Toronto --regiao ON --pais CA --fonte osm_overpass
```

```powershell
.\.venv\Scripts\radar.exe run --cidade Springfield --regiao IL --pais US --dry-run
```

O que muda fora do Brasil (D-048):

- **Fontes:** `osm_overpass` e `apify` (`busca.fontes_fora_do_br`). O `cnpj_receita` nunca roda, nem pedido em
  `--fonte`.
- **Maps:** termos de busca no idioma do país (`categorias.*.termos`: pt, en, es, fr, de), local
  "<cidade>, <região>, <país>".
- **OSM:** o município é procurado dentro do país, em vários níveis administrativos. Entre candidatos com o mesmo
  nome, ganha quem se marca como lugar (`place=city`, `town`...) ou, sem isso, quem tem Wikidata. Entre esses,
  vence o nível mais local (D-049). Empate no mesmo nível para o run e pede `osm_relation_id`. Área sem nenhum
  lugar gera um aviso.
- **Telefone:** sem DDI, é lido como do país da busca.
- **Rascunho:** sai em português ou inglês. Espanhol, francês e alemão têm a estrutura pronta, sem tradução, e
  saem em inglês.
- **Só no Brasil:** CNPJ, MEI/EI pelo cadastro, data de abertura, `--aberta-desde` e o palpite de WhatsApp pelo
  celular brasileiro.

### Comandos

| Comando | O que faz |
|---|---|
| `radar init` | Cria pastas, banco e `config.local.yaml`; mostra a presença das chaves e as fontes ligadas |
| `radar run` | Descoberta, dedupe, inspeção, nota e relatório. Opções: `--cidade`, `--uf`/`--regiao`, `--pais`, `--categoria`, `--fonte` (fontes de descoberta, separadas por vírgula), `--dry-run`, `--sem-relatorio`, `--aberta-desde` (só CNPJ aberto desde `AAAA-MM-DD` ou `"12 meses"`; D-022) |
| `radar diario` | Rotina diária para o Agendador de Tarefas (veja abaixo). `--dry-run` mostra o plano do dia |
| `radar report` | Relatório com os leads ainda não reportados. `--todos` inclui os já reportados |
| `radar candidatos listar\|confirmar\|recusar` | Conferência dos casamentos duvidosos. Nada é aplicado sem você (D-041) |
| `radar recasar --cidade <c>` | Refaz o casamento dos lugares do Maps com os dados já pagos, sem nova consulta. `--dry-run` antes |
| `radar status <id> <status>` | Funil: `novo`, `revisado`, `contatado`, `descartado`, `cliente`. Opção `--nota` |
| `radar optout <valor>` | Descadastra telefone, e-mail, CNPJ ou domínio, em todos os países. `--pais PT` lê telefone local sem DDI |
| `radar quota` | Consumo, teto e saldo de cada fonte com cota |
| `radar painel` | Painel no navegador, só em 127.0.0.1 (veja [Painel](#painel)). `--porta`, `--sem-navegador` |
| `radar pagespeed` | Mede o site dos leads do topo no PageSpeed. `--dry-run` mostra a fila (D-046) |
| `radar inspecionar-pendentes` | Inspeciona só os leads da tabela nunca inspecionados, sem descoberta: com site informado primeiro, até 150 por execução, com robots.txt e a cota diária do inspetor; depois refaz a nota. `--limite`, `--dry-run` (D-052) |
| `radar export --formato csv` | CSV (`;`, UTF-8 com BOM, abre no Excel). Opt-out sai em branco e MEI/EI sai mascarado |
| `radar cnpj sync --origem <pasta>` | Importa os zips do CNPJ baixados à mão e gera o recorte local |
| `radar cnpj secundarios` | Completa os CNAEs secundários dos registros do CNPJ já gravados, pelo recorte local, sem rede. `--dry-run` só conta (D-055) |
| `radar spike foursquare\|apify\|pagespeed` | Teste mínimo de uma fonte com chave, com consumo real no ledger. `spike apify --so-estimar` só estima |

## Painel

Um painel no navegador para buscar e revisar leads sem o terminal (D-051). Ele só atende neste computador e nunca
envia mensagem.

![Lista de leads do painel, com dados fictícios](docs/exemplo/painel-exemplo.png)

*Captura com dados 100% fictícios, gerada por `scripts/demo_painel.py --captura`.*

Instale o extra do painel uma vez e abra:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[painel]"
```

```powershell
.\.venv\Scripts\radar.exe painel
```

O navegador abre em http://127.0.0.1:8765. `--porta` troca a porta, `--sem-navegador` não abre o navegador e
Ctrl+C para o painel.

As telas:

- **Início:** leads por cidade, oportunidades por tipo, status do funil, cotas, a última busca, os candidatos
  pendentes e os leads com categoria a conferir.
- **Leads:** a mesma seleção do relatório, com filtros (nome, cidade, categoria, oportunidade, score, status,
  canal público e categoria a conferir), ordem por coluna e páginas.
- **Detalhe do lead:** oportunidade, fatos medidos, motivos da nota, contato, rascunho para copiar, status no
  funil e "Pediu para sair", que faz o mesmo que o `radar optout`. Com o selo "categoria a conferir", mostra o
  motivo.
- **Nova busca:** cidade, país, categorias e fontes. Primeiro vem o plano (dry-run: nada gravado nem cobrado),
  depois você executa e acompanha o progresso na tela.
- **Candidatos:** os casamentos duvidosos lado a lado, para confirmar ou recusar um por vez.
- **Histórico:** cada busca com a origem, os parâmetros, os números por fonte, os erros e o consumo de cota.
- **Cotas:** consumo do dia e do mês de cada fonte e os últimos registros, agrupados por busca e fonte.

Segurança e custo:

- **Só 127.0.0.1**, com o Host conferido em todo pedido. Toda ação que grava pede token CSRF; as páginas só leem
  o banco.
- **Nada é enviado.** O rascunho é para copiar e o link `wa.me` é você quem abre.
- **Apify começa desmarcado** na Nova busca. Marcado, o teto é US$ 0,50 por busca e US$ 3,60 no mês (pelo
  ledger), e executar pede a confirmação do custo. O PageSpeed também começa desmarcado.
- **Uma busca por vez.** Enquanto o painel busca, `radar run`, `radar diario`, `inspecionar-pendentes`,
  `recasar` e `candidatos confirmar|recusar` não começam, e vice-versa. Quem chega depois vê quem está rodando.

Para ver o painel sem o seu banco, com dados fictícios e sem rede (a pasta temporária é apagada ao sair):

```powershell
.\.venv\Scripts\python.exe scripts\demo_painel.py
```

## Rotina diária (Agendador de Tarefas do Windows)

`radar diario` roda as cidades de `agendamento.cidades` (no `config.local.yaml`) com este plano de cotas (D-050):

1. **Fontes grátis todo dia** (`agendamento.fontes_gratis`: `cnpj_receita` e `osm_overpass`), cada uma com a
   própria cota no ledger. Fora do Brasil, só o OSM.
2. **Apify só se você ligar** `agendamento.apify.ligado` e `fontes.apify.enabled`, e em volume baixo:
   - `buscas_por_dia` buscas (padrão 1), cada uma uma categoria de uma cidade, com `lugares_por_busca` lugares
     (padrão 10);
   - a mesma categoria na mesma cidade só volta depois de `refazer_apos_dias` (padrão 30), contado pelos runs
     do banco;
   - teto do dia `max_usd_por_dia` (padrão US$ 0,10) e teto do mês do ledger (`cotas.apify`). O que sobra do
     teto vira o `maxTotalChargeUsd` da execução;
   - a rotina nunca aprova nada: estimativa acima de `aprovar_acima_usd` não roda.
3. **Relatório novo** no fim, só com leads ainda não reportados.

Cada passo vira uma linha com data e hora em `data/logs/diario.log`, além do log JSON de sempre
(`data/logs/radar.log`). O comando sai com código 0 quando tudo rodou, 1 quando alguma cidade falhou (as outras
seguem) e 2 quando a configuração está errada.

```yaml
# config.local.yaml
agendamento:
  cidades:
    - {nome: Niterói, uf: RJ}
    - {nome: Lisboa, pais: PT}
  apify:
    ligado: false
```

Confira o plano sem rede, sem escrita e sem custo:

```powershell
.\.venv\Scripts\python.exe -m radar_leads.cli diario --dry-run
```

Para registrar a tarefa (todo dia às 7h30, só com o seu usuário logado, sem privilégio de administrador), rode
na pasta do projeto:

```powershell
$repo = (Resolve-Path .).Path
$acao = New-ScheduledTaskAction -Execute "$repo\.venv\Scripts\python.exe" -Argument "-m radar_leads.cli diario" -WorkingDirectory $repo
$quando = New-ScheduledTaskTrigger -Daily -At 7:30
$regras = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "radar-leads diario" -Action $acao -Trigger $quando -Settings $regras -Description "radar-leads: rotina diaria (so rascunhos; nada e enviado)"
```

- `-StartWhenAvailable` roda depois se o computador estava desligado na hora.
- `-MultipleInstances IgnoreNew` impede duas rotinas ao mesmo tempo.
- O resultado aparece no Agendador, em "Último Resultado da Execução".

Rodar uma vez agora:

```powershell
Start-ScheduledTask -TaskName "radar-leads diario"
```

Remover a tarefa:

```powershell
Unregister-ScheduledTask -TaskName "radar-leads diario" -Confirm:$false
```

## Como a nota funciona

Pesos e versão ficam em `scoring` no `config.yaml`. Cada nota é gravada com o detalhamento por motivo e a versão
dos pesos.

- **Presença fraca soma:** `sem_site`, `so_rede_social`, `construtor_gratuito`, `site_quebrado`. Um site real e
  moderno subtrai.
- **"Sem site" é inferência** e tem confiança (baixa, média ou alta), que multiplica o peso (D-009).
- **Problema de site real soma:** sem HTTPS, não adaptado ao celular, lento, sem formulário de contato.
- **Contato acionável soma:** WhatsApp, celular ou e-mail. Sem contato nenhum, a nota cai bastante. E-mail de
  domínio inexistente não soma nem conta como contato (nota v5, D-054).
- **Também somam:** categoria e cidade-alvo, empresa aberta há pouco, e muitas avaliações boas com presença fraca.

A **oportunidade de venda** é um rótulo à parte e não muda a nota (D-042). Cada lead tem uma principal e um
"também" com as outras que valem (D-052):

- `site_novo`: sem site, só rede social, construtor gratuito ou site fora do ar;
- `reforma_site`: site no ar com problema medido, PageSpeed incluído (D-046);
- `automacao_atendimento`: canal público medido (WhatsApp ou telefone) e um sinal de demanda medido. Pode ser a
  principal com categoria de agenda ou 50+ avaliações no Maps. Restaurante com horário publicado, agenda online já
  em uso ou site ainda não inspecionado deixam a automação só no "também".

Lead sem medição do site ("sem site" que só o CNPJ ou o OpenStreetMap conhecem, site ainda não inspecionado, ou
site que respondeu 403 ou uma página quase vazia ao robô) leva a etiqueta **"não verificado"**, com confiança baixa
(D-031, D-052). Site que não abre por DNS inexistente ou erro de SSL é falha medida; 404, falha com confiança menor.
Endereço de agregador ou diretório (Foursquare, TripAdvisor, Yelp, Google Maps...) no lugar do site não conta como
site (lista `fontes.site_inspector.agregadores`). E-mail do domínio cujo site não existe no DNS aparece como
"domínio inexistente" e não conta como canal (D-053).

O rascunho é curto, para WhatsApp (D-047): "Oi, tudo bem? Aqui é o <primeiro nome>, de <cidade>. Pesquisei
<negócio> no Google e <fato medido>. Eu faço <oferta curta>. Posso te mostrar uma ideia rápida?", com o opt-out
no fim. Cita um único fato, só do que foi medido, e só diz "WhatsApp" com um link `wa.me` medido (D-052). Site que
não abre vira só "o endereço do site que encontrei não abre", nunca "vocês não têm site". Fora do Brasil, o
rascunho sai na variante do país: português de Portugal, inglês (EUA, Canadá e Reino Unido) e espanhol da Espanha,
com o opt-out no idioma ("reply STOP", "responder BAJA"). Sua cidade (`remetente.cidade`) só entra nos rascunhos do
seu país (`remetente.pais`); nos outros vale `remetente.cidade_exterior`, vazia por padrão (D-053).

## Fontes

| Fonte | Custo | Padrão no `config.yaml` |
|---|---|---|
| `cnpj_receita` | grátis (dados abertos) | ligada; precisa do recorte (`radar cnpj sync`). Só no Brasil |
| `osm_overpass` | grátis, com limite de uso (cota de 200 requisições/dia) | ligada, mas **respeita o robots.txt** do Overpass, que bloqueia `/api/`, então começa parada (D-007) |
| `site_inspector` | grátis | ligado. Sempre respeita robots.txt; 1 requisição a cada 2 s por domínio; até 3 páginas |
| `pagespeed` | grátis, com cota | ligado com chave. Até 10 sites por run, só dos leads do topo com site (D-025, D-046) |
| `apify` (Google Maps) | pago por lugar | **desligada**. Teto de US$ 0,50 por execução cobrado pelo próprio Apify e US$ 4,00 por mês no ledger (D-024) |
| `foursquare` | com cota | desligada; mesmo ligada, só roda pedida pelo nome (D-023) |
| google_places, outscraper | pagas | desligadas, não implementadas |

## Custos reais

Somados no ledger durante o desenvolvimento:

| Fonte | Uso real | Custo |
|---|---|---|
| Apify (Google Maps) | 2 execuções: teste (US$ 0,02) e uma cidade pequena com 6 categorias × 10 lugares, 60 lugares (US$ 0,24) | **US$ 0,26** |
| OpenStreetMap (Overpass) | 13 requisições, com as novas tentativas: município e lugares em 4 cidades de 4 países (Brasil, Portugal, Espanha, Canadá) | US$ 0 |
| PageSpeed Insights | 40 chamadas | US$ 0 (cota grátis) |
| Foursquare | 18 chamadas no spike | US$ 0 (cota grátis) |
| site_inspector, CNPJ | páginas de sites e dados abertos | US$ 0 |

No Apify, cada lugar custa cerca de US$ 0,004. Os tetos padrão são US$ 0,50 por execução e US$ 4,00 por mês
(US$ 3,60 com a margem de 10% do guard). Na rotina diária, o padrão é 1 busca de 10 lugares por dia, com teto de
US$ 0,10 por dia. Rodar `radar recasar` e conferir candidatos não custa nada, porque usa os dados já pagos.

## Decisões principais

O registro completo está em [docs/decisions.md](docs/decisions.md). O essencial:

- **Robots.txt e fontes oficiais.**
  - Os zips do CNPJ são baixados à mão, porque a Receita bloqueia robôs (D-004).
  - O Overpass bloqueia `/api/` no robots.txt. Liberar a API é decisão de cada instalação, no
    `config.local.yaml`, e nunca vale para os sites dos negócios (D-007, D-016).
  - O cliente HTTP usa User-Agent identificável sem e-mail pessoal (D-018).
- **Minimização de dados.**
  - Sócios não são lidos (D-006).
  - CPF embutido na razão social é removido.
  - Redes sociais nunca são acessadas: a URL do perfil é registrada, não aberta (D-015).
- **Custo fail-closed.** Toda chamada paga passa pelo guard antes. Fonte com custo e sem cota não roda. Cota
  incerta usa o menor limite publicado (D-012, D-023, D-024).
- **Dedupe conservador.**
  - CNPJs diferentes nunca se fundem (D-013).
  - Casamento só por nome, abaixo do limiar, vira candidato e nada é aplicado (D-035, D-037, D-041).
  - Os dados pagos podem ser recasados de graça (D-040).
- **Nota com incerteza.** "Sem site" tem confiança (D-009). Negócio que só o CNPJ ou o OpenStreetMap conhecem
  aparece como "site não verificado" (D-031, D-052). Instagram, Linktree e agenda online nunca contam como site próprio (D-033).
- **Relatório útil e limpo.** Só leads com contato (D-020). A categoria é conferida pelo Google Maps (D-038).
  Grandes e redes podem sair do topo (D-021). Há também o rótulo de oportunidade de venda, com principal e
  "também" (D-042, D-052).
- **MEI e empresário individual** são dado pessoal, tratados pela origem do dado (D-008, D-044). Detalhes na seção
  de privacidade.
- **Qualquer país** com fontes, idioma e aviso de privacidade por país (D-048).
- **Overpass ocupado** (429/502/503/504): espera 30 s, 60 s e 120 s, e cada tentativa conta na cota. Fora do
  Brasil, o município precisa se marcar como lugar ou ter Wikidata antes de o nível mais local decidir. Testado de
  verdade em Lisboa, Madri e Toronto (D-049).
- **Rotina diária** com fontes grátis todo dia e Apify só dentro do teto do dia e do mês (D-050).
- **Painel local** só em 127.0.0.1, com CSRF, sem envio, Apify desmarcado e uma busca por vez (D-051).
- **Categoria a conferir:** selo no painel e no relatório quando a categoria parece errada (CNAE principal de
  outra categoria, nome de outra atividade, CNAE secundário financeiro ou de lazer). Não tira da tabela nem muda a
  nota; `categoria_a_conferir.ocultar` esconde, desligado por padrão (D-055).

## Limitações

- **CNPJ não traz site.** Negócio que só o CNPJ conhece fica "site não verificado" até outra fonte confirmar (D-031).
- **Overpass bloqueado por padrão** (D-007). Uma instalação nova não recebe nada do OSM até você decidir liberar.
  Liberado, o servidor público às vezes fica ocupado e a consulta de uma cidade grande pode levar minutos (D-049).
- **Teto de 300 negócios novos por run** (`app.max_novos_por_run`). Numa cidade grande, o OSM devolve milhares de
  lugares; os que passam do teto entram nos runs seguintes.
- **Mesmo nome na mesma cidade vira um negócio só** quando falta endereço para separar. Numa cidade grande, isso
  junta as filiais de rede: em Madri, 11 lugares "Burger King" do OSM viraram um só; em Toronto, 22 "Pizza Pizza".
  Dois negócios diferentes com o mesmo nome também podem se juntar. As coordenadas ainda não entram nessa regra.
- **Categoria a conferir é heurística** (D-055): palavra no nome e CNAE secundário podem marcar um negócio
  certo, e uma categoria errada sem nenhum desses sinais passa. As listas ficam em `categoria_a_conferir` no
  `config.yaml`.
- **Filtro de nome de pessoa é heurística** (D-039) e pode errar nos dois sentidos. As listas ficam em
  `nome_de_pessoa` no `config.yaml`.
- **Casamento duvidoso depende de você.** Enquanto o candidato não é conferido, o lugar do Maps fica fora do banco.
- **Grandes e redes por sinais simples** (D-021): lista de redes (com redes comuns do Brasil, de Portugal, da
  Espanha e do Canadá), o mesmo nome em 3 ou mais endereços, 1000 ou mais avaliações. Rede fora da lista e com uma
  unidade só passa.
- **Fora do Brasil:**
  - a busca no OSM foi testada de verdade em Portugal, Espanha e Canadá; o Apify fora do Brasil só no dry-run;
  - limitação conhecida, para depois: rascunho em francês e alemão ainda sai em inglês, e o do México usa o
    espanhol da Espanha (D-053, D-054);
  - os avisos de privacidade são um resumo, não aconselhamento jurídico.
- **Sem expiração automática** dos dados no banco. Apague `data/` quando não precisar mais.
- **Nenhum envio:** por desenho, o radar não manda mensagem. Abordar ou não é sempre decisão de quem lê o relatório.

## Privacidade, LGPD e GDPR

O radar trata dados de empresas para prospecção B2B: o contato comercial que o próprio negócio publicou (Google
Maps, OpenStreetMap, site) ou que está nos dados abertos do CNPJ.

- **Base legal pretendida: interesse legítimo** (LGPD art. 7º, IX; GDPR art. 6(1)(f)), para oferecer um serviço
  ao negócio pelo canal comercial que ele mesmo divulga. Por isso:
  - só se guarda contato comercial;
  - sócios não são lidos (D-006);
  - nada é enviado automaticamente;
  - toda primeira mensagem identifica o remetente, diz onde o negócio foi visto e oferece opt-out ("responder
    SAIR").
- **Opt-out global** (D-017, D-048). `radar optout <telefone|e-mail|CNPJ|domínio>` suprime o negócio inteiro de
  todo relatório e export, em qualquer país. Vale o pedido feito por qualquer contato, do cadastro ou público. Um
  SAIR, STOP ou outro pedido de descadastro basta.
- **MEI e empresário individual pela origem do dado** (D-008, D-044). Para a LGPD, o MEI se confunde com a
  pessoa física, então:
  - nada do cadastro do CNPJ de um MEI/EI sai no relatório, no CSV ou nos rascunhos: nome do dono, razão social,
    CNPJ, e-mail, telefone, endereço e data de abertura;
  - cada contato guarda as fontes que o trouxeram. Só o que o Maps ou o OSM trouxe conta como canal público do
    negócio;
  - com `relatorio.mei_canal_publico: true`, o MEI/EI entra só se tiver canal público próprio (telefone do Maps,
    wa.me, Instagram ou site). Ele aparece com o nome público, o aviso "negócio individual: use só o canal
    público do negócio" e a nota refeita só com dados públicos;
  - sem canal público, ou com nome de pessoa (D-039), o negócio fica fora;
  - o CSV mascara MEI/EI sempre.
- **Perfil de privacidade por país** (D-048): Brasil (LGPD), Reino Unido (UK GDPR e PECR), União Europeia (GDPR e
  ePrivacy), Estados Unidos (CAN-SPAM) e Canadá (CASL). Os demais países usam um perfil genérico.
  - O relatório mostra o aviso de cada país presente.
  - Fora do Brasil, os canais em que a regra local é restritiva (por exemplo, e-mail e telefone em parte da
    Europa) saem marcados "checar regra local antes de abordar".
  - O CSV traz as colunas `privacidade` e `checar_regra_local`.
- **Esses avisos são um lembrete de risco, não aconselhamento jurídico.** Antes de abordar alguém, principalmente
  fora do Brasil, confira a regra local.
- **Segredos e dados locais:** chaves só no `.env`; dados, relatórios e logs só em `data/`. Os três ficam fora do
  git, e o log mascara segredos.

```powershell
.\.venv\Scripts\radar.exe optout "910 000 001" --pais PT
```

## Solução de problemas

| Sintoma | Causa provável e o que fazer |
|---|---|
| `nenhum recorte local do CNPJ` no log | Rode `radar cnpj sync --origem <pasta>` com os zips baixados |
| `faltam zips em ...` | Falta um obrigatório (Estabelecimentos, Empresas, Municipios) |
| `esperava N colunas` no `cnpj sync` | A Receita mudou o layout. Registre em `docs/decisions.md` antes de ajustar `layout.py` |
| `osm_overpass` desligada por robots.txt | Esperado (D-007). Liberar é decisão sua: `respeitar_robots_txt: false` em `fontes.osm_overpass` no `config.local.yaml` |
| `overpass 502`/`504` ou `servidor ocupado` | O Overpass público está cheio. O radar espera e tenta de novo (D-049); se desistir, rode mais tarde |
| `município ambíguo no OSM` | Dois lugares com o mesmo nome no mesmo nível: fixe `osm_relation_id` na cidade, em `busca.cidades` ou `agendamento.cidades` |
| `nenhum lugar na área da relação` | Quase sempre o OSM escolheu o limite errado. Procure a relação do município no openstreetmap.org e fixe `osm_relation_id` na cidade |
| `QuotaExceeded` no log | O teto do período acabou. A fonte para e o resto segue. Veja `radar quota` |
| Aviso de remetente com placeholder | Preencha o `remetente` no `config.local.yaml` |
| `agendamento.cidades está vazio` | Liste as cidades da rotina diária no `config.local.yaml` |
| Ver o que aconteceu | `data/logs/radar.log` (JSON, segredos mascarados), `data/logs/diario.log` e a tabela `runs` do banco |

## Desenvolvimento

```powershell
.\.venv\Scripts\python.exe -m pytest
```

```powershell
.\.venv\Scripts\python.exe -m ruff check .
```

Os testes rodam **sem rede** (`pytest-socket`). Todo HTTP usa `httpx.MockTransport` e fixtures em `tests/fixtures/`.
O relatório de exemplo é refeito com `.\.venv\Scripts\python.exe scripts\gerar_relatorio_exemplo.py`, sem banco,
sem `config.local.yaml` e sem rede. A captura do painel é refeita com
`.\.venv\Scripts\python.exe scripts\demo_painel.py --captura docs\exemplo\painel-exemplo.png` (precisa do
Microsoft Edge), também só com dados fictícios.
