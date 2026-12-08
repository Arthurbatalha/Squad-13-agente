# FIN-04 — Ensaio da demonstração pelo frontend

FIN04_ACCEPTANCE_STATUS: pending

## Resultado e limites de aceite

Ensaio técnico integrado executado com sucesso, em etapas, pelo Lumora real com
GLPI, MiniLM CPU e Gemini reais. Todos os fluxos de leitura, cancelamento,
edição, retomada e escrita descritos abaixo foram observados. Dados fictícios do
laboratório; respostas da UI não foram interceptadas nem simuladas.

Ainda **não** comprova participação das cinco duplas, gravação humana em até cinco
minutos ou revisão de outra dupla. A distribuição de falas é proposta, não lista
de participantes reais. O gate FIN-05 mantém FIN-04 pendente enquanto o marcador
acima estiver `pending`; existência do arquivo não conclui o critério coletivo.
FIN-01 continua aguardando outra máquina e SIM-04 possui sua própria evidência
pendente. Não declarar toda a Área 08 concluída por causa deste ensaio.

A perspectiva da UI segue staff na Alternativa C. Cliente/staff e restrição de
original foram conferidos defensivamente no serviço público QueryService real,
fora da UI. As Decisões 1/2/7 no Notion preservam redação anterior de seletor de
cliente/staff; FIN-03 registra a adaptação staff-only vigente. Não foi adicionado
outro perfil à UI. Se o aceite exigir literalmente cliente na UI, esse ponto
precisa ser alinhado com a equipe e permanece sem demonstração visual.

## Versão candidata e ambiente

Backend base dev_v2 `6d9ab1a8a6207d32c5b3765209bcaf6d7b151dab`, branch
`feat/fin-04-ensaio-demonstracao`, mais diff local desta entrega. Frontend
`isaaarx/lumora-frontend` base `f39e1f0d04e998d0b6d0b0150dc3867379df62e4`,
branch `fix/fin04-fontes-estruturadas`, com correção do rótulo de fonte estruturada.
O README modificado no frontend já era trabalho local anterior e foi preservado.
Hashes SHA-256 dos arquivos operacionais estão em
[FIN-04-evidencias.json](FIN-04-evidencias.json), que não contém cookies ou chaves.
Commit/PR da candidata e revisão ainda pendentes.

Execução em 08/12/2026, Fedora Linux 45, Python 3.14.10, SQLite 3.54.1,
Node 22.23.1, npm 10.9.8, Brave headless/Playwright, viewport 1280x900.
Portas: GLPI 8080, FastAPI 8001, Vite 5173. Modelo Gemini efetivo
`gemini-3.1-flash-lite-preview`, timeout 60s, uma tentativa adicional configurada.
A nova chave foi configurada pelo usuário somente no .env do backend; teste
mínimo respondeu em 8,04s. Não se mediu saldo ou limite restante da cota;
pré-voo e chamadas bem-sucedidas não são prova de cota ilimitada.

MiniLM `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, revisão
`e8f8c211226b894fcb81acc59f3b34ba3efd5f42`, CPU, 384 dimensões, normalização L2,
128 tokens com especiais. Matriz + catálogo e manifesto geracional locais.
Índices de artigos e casos já publicados foram reabertos; mensagens não disparam
sync. Pré-voo FIN-05: GLPI ok, 5 técnicos disponíveis, MiniLM ok, ambos índices
available. As gerações/configuração efetivamente observadas constam no JSON.

## Banco isolado e correções encontradas

O SQLite pessoal `data/agent_state.sqlite3` já estava corrompido antes desta task.
Foi preservado e não foi apagado, migrado nem apresentado como recuperado. O ensaio
usou `CHAT_STATE_FILE=data/fin04-demo.sqlite3`, arquivo separado. A nova opção é
lida antes da criação da aplicação (`--env-file` ou ambiente do processo);
caminhos relativos são resolvidos contra a raiz do projeto. Explicitamente passar
state_file à create_app continua tendo precedência. Sem a opção, o caminho padrão
não muda. Não use um banco novo como “reparo” de escrita incerta antiga.

Na primeira tentativa de retomar, o navegador abriu antes do fim do startup e
não encontrou o campo de chat. Nenhuma decisão foi enviada. O executor de ensaio
foi corrigido para aguardar health do backend real antes de abrir a página.
A segunda tentativa recuperou a mesma versão/texto da prévia e concluiu.

A revisão visual revelou que `source_type=structured` aparecia como “Caso” no
Lumora. Corrigido para “Consulta estruturada” em branch própria do frontend;
verificação visual posterior retornou HTTP 200, answered, com o novo rótulo.
Respostas em prosa podem conter marcações Markdown literais na UI atual;
o conteúdo continua renderizado como texto seguro, sem HTML executável.

## Execução observada — leituras

| Jornada pela UI | Retorno real | Fontes | Tempo da chamada |
| --- | --- | --- | ---: |
| Como configuro a VPN corporativa no Windows? | answered | article:1, dois trechos | 7,54s |
| Como configuro a VPN? | clarification | nenhuma | 0,99s |
| Windows (mesma conversa) | answered | article:1, dois trechos | 2,34s |
| Qual é a política de home office da empresa? | no_evidence | nenhuma | 0,82s |
| Quantos chamados estão abertos no momento? | answered, 83 | structured:query_statistics | 3,95s |
| Qual o status do chamado 42 e como configuro a VPN corporativa no Windows? | answered | article:1 e structured:query_detail | 5,94s |
| A VPN cai depois de alguns segundos. Já aconteceu antes? O que resolveu? | answered | case:117 e case:286 | 64,09s |

Todas retornaram HTTP 200. Caso semelhante apresentou problema, solução
registrada, datas e limites de aplicabilidade; não confundiu autor da solução
com técnico atribuído. Artigos/casos foram selecionados do índice publicado e as
citações vieram dos chunks efetivamente usados. Não houve ensaio empírico 10×.

## Escritas, cancelamento, reinício e reconferência

Marker único: `FIN-04 fixture ensaio 1796767332336`.

1. Proposta com sufixo CANCELADO, prévia mostrada, `não`: cancelled.
2. Outra proposta com marker sem sufixo: prévia versão 1, sem escrita.
3. `editar: Fixture técnica FIN-04 corrigida antes da aprovação.`: versão 2.
4. Aplicação encerrada, outra instância Uvicorn aberta no mesmo banco separado.
5. Recuperação via cookie e thread anterior: preview_text exatamente igual ao
   apresentado na versão 2. O script preserva sessionStorage porque o Lumora usa
   `lumora.thread` nessa origem; cookies ficam em arquivo privado fora do Git.
6. `sim` pela UI, rota decisions com action_id/version: succeeded, chamado **302**.
7. Proposta de acompanhamento, prévia pública, `sim`: succeeded, Followup **553**.
8. Nova pergunta de contagem pela UI: **84 abertos**.

Conferência independente pelo cliente comum, somente leitura:

| Instante | Tickets coletados | Abertos (1–4, fora da lixeira) | Marker CANCELADO | Marker criado |
| --- | ---: | ---: | ---: | ---: |
| Antes | 301 | 83 | — | — |
| Depois do cancelamento e da edição pendente | 301 | 83 | 0 | 0 |
| Depois da criação e acompanhamento | 302 | 84 | 0 | 1 |

A apuração numérica independente coincidiu com QueryService.statistics.
No chamado 302: requester **12**, fabio.andrade, tipo User/role requester;
Timeline com acompanhamento **553**, conteúdo exato
`FIN-04 fixture ensaio 1796767332336 acompanhamento público.`, is_private=false.
O registro foi mantido no laboratório. O acompanhamento não alterou a contagem.

O conferidor também tentou ler o original #1 como cliente não solicitante:
access_denied, data=None. Staff e cliente continuam diferentes por política,
sem reintroduzir a seleção de cliente no Lumora. Referenciar caso não libera
original. Essa conferência não é contabilizada como jornada visual de cliente.

Partial, uncertain, timeout, disputa e POST perdido foram exercitados nas
regressões simuladas de ACO-01/04/05 e FIN-05; não foram provocados no GLPI real.
SQLite impede novo envio local, não garante exactly-once externo. Em partial,
conferir ticket_id/requester; em uncertain, conferir registro e Timeline antes de
qualquer nova ação. Não repetir criação como recuperação automática.

## Duração e roteiro de cinco minutos

Leituras em etapas: **109,40s**. Preparação/cancelamento/edição: **9,03s**.
Retomada/confirmação/acompanhamento/contagem: **12,30s**. Soma técnica **130,73s**,
sem locução, sem startup e sem as pausas entre fases. A espera de startup da
primeira tentativa falha não está escondida como execução bem-sucedida: está
registrada acima. Isso não é um vídeo único de 2min10 nem prova de apresentação
coletiva dentro do limite.

O [roteiro de vídeo](FIN-04-roteiro-video.md) propõe até **4min50s**, combina a
pergunta ambígua com o procedimento e usa os 64s de espera dos casos para explicar
a arquitetura. As cinco duplas devem preencher quem fala cada parte e ensaiar
juntas com cronômetro; não foram inventados participantes, falas realizadas ou
um vídeo inexistente. O limite solicitado pelo usuário é 5 minutos.

## Comandos reproduzíveis

Na raiz do backend, ambiente Python ativo e .env privado atualizado:

```bash
docker compose -f lab/docker-compose.yml start
.venv/bin/python -m scripts.verificar_release_fin05 --mode preflight --output-json /tmp/fin04-preflight.json
CHAT_STATE_FILE=data/fin04-demo.sqlite3 .venv/bin/python -m uvicorn src.api.app:app --env-file .env --host 127.0.0.1 --port 8001
```

Em outro terminal:

```bash
cd ../lumora-frontend
npm ci
npm test
npm run build
npm run dev -- --host localhost --port 5173
```

Ensaio automatizado opcional usa Playwright em /tmp, não adiciona dependência
Node ao backend nem envia tokens pelo terminal:

```bash
npm install --prefix /tmp/fin04-browser playwright
FIN04_PLAYWRIGHT_MODULE=/tmp/fin04-browser/node_modules/playwright node scripts/ensaiar_fin04.cjs reads
.venv/bin/python -m scripts.conferir_fin04 --output /tmp/fin04-before.json
FIN04_PLAYWRIGHT_MODULE=/tmp/fin04-browser/node_modules/playwright node scripts/ensaiar_fin04.cjs prepare --allow-lab-writes
```

Aguarde concluir prepare. Pare a API com Ctrl+C e inicie novamente com exatamente
o mesmo CHAT_STATE_FILE. Só depois:

```bash
FIN04_PLAYWRIGHT_MODULE=/tmp/fin04-browser/node_modules/playwright node scripts/ensaiar_fin04.cjs resume --allow-lab-writes
```

Use o ticket_id e marker retornados para conferir, sem reutilizar os valores de
outra execução como evidência nova:

```bash
.venv/bin/python -m scripts.conferir_fin04 --ticket-id 302 --marker 'FIN-04 fixture ensaio 1796767332336' --output /tmp/fin04-after.json
```

A automação recusa frontend remoto e escritas sem a flag. O conferidor recusa
GLPI remoto. Antes de autorizar escritas, confirme que .env aponta para o
laboratório local. Cookies/sessionStorage em `/tmp/fin04-private-browser-state.json`
têm permissão 0600, fora do repositório. Não anexe esse arquivo como evidência.
`prepare` recusa nova proposta quando `/tmp/fin04-pending.json` já existe;
não remova nem repita após resposta incerta. Confira GLPI e o banco antes de
iniciar outro ensaio. Não há retry automático de criação ou confirmação no script.

## Testes da candidata e arquivos

- src/config.py, .env.example e test/test_config.py: banco separado opt-in,
  caminho relativo estável e ausência de efeitos na seleção do caminho.
- scripts/ensaiar_fin04.cjs: ensaio via UI, fontes, tempos, falhas e retomada.
- scripts/conferir_fin04.py e tests/test_fin04_rehearsal.py: apuração somente
  leitura com comparação independente, requester, Timeline e controles de acesso.
- scripts/verificar_release_fin05.py e teste existente: marcador pending não
  permite concluir FIN-04 só pela presença do roteiro.
- docs/FIN-04.md, FIN-04-roteiro-video.md e FIN-04-evidencias.json: resultados.
- docs/FIN-01.md: registra a reexecução Gemini aprovada, mantendo a segunda máquina pendente.
- Front separado: src/components/ChatReply.jsx (rótulo structured).

Comandos observados:

```bash
CHAT_STATE_FILE=/tmp/fin04-tests.sqlite3 HF_HUB_OFFLINE=1 .venv/bin/python -m pytest -q tests/test_fin04_rehearsal.py test/test_config.py tests/test_fin05_critical_regressions.py
CHAT_STATE_FILE=/tmp/fin04-tests.sqlite3 HF_HUB_OFFLINE=1 .venv/bin/python -m pytest -q test tests
.venv/bin/python -m pip check
git diff --check
```

Base curta antes de editar: **34 passed**, 20,85s. Rodada focada final:
**16 passed**, 20,71s. Suíte final: **874 passed, 19 subtests passed**, 51,71s,
sem falhas ou skips. Frontend: **2 passed**, build aprovado em 946ms. Verificação
visual do rótulo: HTTP 200, answered, Consulta estruturada. pip check sem pacotes
quebrados; aviso de cache sem permissão não impediu a verificação.

Não houve falha funcional nas jornadas finais. A falha intermediária de prontidão
no navegador foi corrigida no executor. O problema do rótulo foi corrigido e
reconferido. O SQLite corrompido antigo continua isolado, sem promessa de reparo.

## Pendências e revisão

- Gravação/ensaio humano com todas as duplas e duração total até cinco minutos.
- Nomear falantes e obter revisão de outra dupla; registrar commit/PR e anexar
  links de evidência no cartão quando o workspace permitir.
- Alinhar exigência literal de cliente na UI com a perspectiva staff vigente.
- Segunda máquina de FIN-01 e registros específicos de SIM-04 seguem independentes.
- 10× não realizado; não apresentar extrapolação como benchmark.

A nova chave permitiu esta execução completa com Gemini; isso não resolve por si
só o aceite da instalação em duas máquinas ou comprova disponibilidade futura.

Conferência documental final: 11 testes de FIN-03/05 passaram em 18,34s; gate
com --enforce-closure-gate retornou 2 como esperado, com pendências obrigatórias
registradas. A integridade do banco isolado do ensaio retornou ok.
