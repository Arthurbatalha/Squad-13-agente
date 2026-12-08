# ACO-01 — Validação de escrita protegida e retomada

## Base e escopo

Validação executada em 08/12/2026 sobre `dev_v2` no commit `8e402ed`, na branch
`test/aco-01-validacao-escrita`. Dependências ACO-02/04/05 já integradas.
Alternativa C preservada. A validação exercita backend real, grafo de confirmação,
checkpoint e registro SQLite. Nenhuma alteração funcional foi necessária.
Commit/PR desta entrega e revisão de outra dupla ainda pendentes.

## Arquivos

- `tests/test_write_guards.py`: HTTP público, cookies reais do TestClient,
  ausência/ambiguidade, negativa, edição/versionamento, confirmação de outra
  sessão, troca de técnico/papel, payload exato e alvo revogado/ilegível.
- `tests/integration/test_write_resume.py`: fecha a aplicação e reabre o mesmo
  SQLite por nova instância; verifica pendência, resultado completo/parcial/incerto,
  resposta HTTP perdida, executing com recibo e confirmações simultâneas com
  conexões independentes.
- `docs/ACO-01.md`: evidência, reprodução e limites.

Os testes reutilizam AppFactory, GLPI espião e helpers já adotados pelo projeto.
Todas as identidades e dados dos testes automatizados são fixtures. Os testes
não fazem requisições ao laboratório ou ao Gemini. A autenticação GLPI é uma
operação separada das escritas e é validada nas regressões do cliente.

## Garantias verificadas

A prévia não envia escrita. A espera sem resposta mantém a pendência. Mensagens
ambíguas ou mesmo `sim` enviado diretamente à rota messages não aprovam uma
versão. O Lumora converte uma decisão textual explícita em chamada a decisions,
vinculada ao action_id e à versão exibida. Decisão ausente/inválida retorna 422.
Negativa cancela sem escrita. Edição incrementa a versão e exige nova decisão;
a antiga retorna 409. Cookie de outra sessão e thread revogada são recusados.
Troca de staff para outro técnico ou client invalida a aprovação anterior.
A UI continua demonstrando somente staff; client é cobertura defensiva da API.

O spy comprova exatamente título, descrição com quebras de linha e acentos,
categoria, prioridade e requester da versão aprovada. Para acompanhamento,
comprova o ticket e corpo exatos; as regressões de transporte verificam
`is_private=false`. Alvo na lixeira e falha de leitura após a prévia impedem envio.

Duas confirmações simultâneas em aplicações/conexões independentes resultam em
uma criação e uma associação de requester. Isso corresponde a duas operações
externas distintas, não duas criações. Após resultado persistido, repetir a
confirmação recupera o resultado sem novas chamadas. Uma nova instância recupera
preview pendente e estados succeeded/partial/uncertain. Executing com ticket_id
conhecido retorna uncertain, preserva o ID e não reenvia.

Falha de associação usa o método real `GLPIClient.open_ticket`, que produz
`TicketRequesterAssignError.ticket_id`; o executor conserva o ID em partial.
Timeout depois de registrar a tentativa de envio é simulado e gera uncertain.
Nenhum desses testes anuncia sucesso nem tenta reparar/recriar automaticamente.
As regressões também cobrem claim de ação apenas confirmada, extensões bloqueadas,
401 com renovação após rejeição explícita, timeout sem retry e redirect sem replay.

SQLite impede novo envio local da mesma ação/versão. Não garante exactly-once
externo: o GLPI pode aplicar um POST cuja resposta se perdeu. Em uncertain,
confira título, solicitante, intervalo de horário e Timeline antes de criar outra
operação. Em partial, confira o ticket_id e requester; não recrie o chamado.

## Resultados automatizados observados

Ambiente: Python 3.14.10, SQLite 3.54.1, LangGraph 1.2.12,
langgraph-checkpoint-sqlite 3.1.2, FastAPI 0.162.4 e pytest 9.1.1.

Na raiz do backend:

```bash
HF_HUB_OFFLINE=1 .venv/bin/python -m pytest -q tests/test_confirmation_graph.py tests/test_execution_registry.py tests/test_open_ticket.py tests/test_public_followup.py
HF_HUB_OFFLINE=1 .venv/bin/python -m pytest -q tests/test_write_guards.py tests/integration/test_write_resume.py tests/test_confirmation_graph.py tests/test_execution_registry.py tests/test_open_ticket.py tests/test_public_followup.py test/test_glpi_auth_client.py
HF_HUB_OFFLINE=1 .venv/bin/python -m pytest -q test tests
.venv/bin/python -m pip check
git diff --check
```

- Base curta antes dos testes novos: 35 passed, 19 subtests passed, 1.68 s.
- Dois arquivos exigidos, isolados: 23 passed, 4.52 s.
- Novos testes mais regressões pertinentes: 71 passed, 19 subtests passed, 5.19 s.
- Suíte completa após estabilizar: 858 passed, 19 subtests passed, 36.84 s.
- Sem testes ignorados ou falhas finais. Foram adicionados 23 testes.
- pip check: No broken requirements found. Aviso de cache sem permissão não
  impediu a verificação. diff --check sem erros.
- Rodada inicial dos novos testes tinha duas expectativas incorretas: a rota
  switch retorna 200, não 201. Corrigidos os testes conforme contrato existente.

## Demonstração real pela interface

GLPI do laboratório existente em localhost:8080, contêineres `lab-db-1` e
`lab-glpi-1`, volumes preservados. Iniciado com:

```bash
docker compose -f lab/docker-compose.yml start
```

Foi usada API real em 127.0.0.1:8001, banco isolado
`/tmp/aco01-live-state.sqlite3`, CHAT_CHARACTER_SOURCE=glpi e
CHAT_RESPONSE_MODE=excerpts. Um entrypoint temporário carregou load_settings,
selecionou CHAT_BACKEND=real e chamou create_app(state_file=...). Não houve
sincronização de índice nem necessidade de MiniLM na execução dessas escritas.
Frontend local `/home/anthonny/lumora-frontend` via Vite em localhost:5173;
Brave headless automatizado por Playwright, viewport 1280x900.
Nenhuma simulação de resposta da API foi usada nessa demonstração.

Pelo frontend, selecionado técnico staff, enviado rascunho de abertura,
aguardada a prévia e digitado `sim`. Depois enviado rascunho de acompanhamento
para o ID devolvido, exibida outra prévia e digitado `sim` novamente.

Resultados efetivamente observados e conferidos pelo cliente comum em leitura:

- Chamado criado: **301**; título
  `ACO-01 fixture demonstracao 1796743623573`.
- Requester: **12**, `fabio.andrade`, vínculo `type=User`, `role=requester`.
- Acompanhamento: **552**, no ticket **301**, `is_private=false`.
- Conteúdo: `ACO-01 fixture demonstracao 1796743623573 acompanhamento público confirmado.`
- Timeline: `date_creation=2026-12-08T15:27:09+00:00` (12:27:09 em Fortaleza).
- Ambas as decisões retornaram `write_result/succeeded`.

A Timeline devolve o acompanhamento dentro de `{"type":"Followup","item":{...}}`;
texto e visibilidade foram conferidos no objeto item. O requester foi conferido
com get_team_members(301). Não foi atribuído técnico como substituto do requester.
Os registros fixture foram mantidos no laboratório para revisão.

Artefatos locais: `/tmp/aco01-preview.png`, `/tmp/aco01-result.png` e
`/tmp/aco01-live-receipts.json`. São temporários; os IDs e resultados necessários
à revisão estão registrados acima. Nenhuma credencial foi incluída nesta entrega.
Timeout, parcial e disputa são exclusivamente simulados; não foram provocados
em gravações reais. Não houve ensaio Gemini nesta task.

## Roteiro reproduzível

Com GLPI iniciado e credenciais somente no .env do servidor:

```bash
.venv/bin/python -m uvicorn src.api.app:app --env-file .env --host 127.0.0.1 --port 8001
# Em outro terminal:
cd ../lumora-frontend
npm run dev -- --host localhost --port 5173
```

Configure CHAT_BACKEND=real e CHAT_CHARACTER_SOURCE=glpi. Abra localhost:5173,
selecione um técnico e envie (a cada reprodução use um título fixture único):

```text
abrir chamado: {"title":"ACO-01 fixture revisao","description":"Validação controlada de confirmação no laboratório.","category":"Rede e Conectividade","requester":"fabio.andrade","priority":3}
```

Leia a prévia, confirme com `sim` somente quando quiser criar um registro de
teste, anote o ID retornado e confira o requester no GLPI. Para cancelar, `não`.
Para editar, `editar: descrição corrigida`; confira nova versão antes de `sim`.
Depois, substitua 301 pelo ID da sua execução:

```text
adicionar acompanhamento: {"ticket_id":301,"text":"ACO-01 fixture: acompanhamento público confirmado."}
```

Confira a segunda prévia, confirme e verifique a Timeline e is_private=false.
Não repita uma confirmação incerta como tentativa de reparo. Use os testes
simulados acima para falhas e concorrência. Demonstração não depende da Vercel.

## Pendências de aceite

Validação independente e demonstração local realizadas. Publicação do commit/PR,
anexo de evidência no cartão e revisão de outra dupla ainda precisam ocorrer
antes de Done. O banco de sessões local preexistente não faz parte do diff.
