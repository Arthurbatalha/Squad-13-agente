# CON-03 | Validação de consultas staff, escopo, erros e generalização

A CON-03 valida de forma integrada as consultas estruturadas, limites de escopo `staff`, tratamento de erros e roteamento misto entregues nas CON-01, CON-02, CON-04, CON-05 e AUTH-01.

Conforme o escopo vigente da **Alternativa C** (`plano-execucao-alternativa-c-squad13.md` e `contexto-ia-equipe-alternativa-c.md`), os testes de perfil duplo (`client`/`staff`) foram substituídos por **variantes de perguntas `staff`, limites de escopo `staff`, erros, generalização e paráfrases**, mantendo intacto `docs/perguntas-de-referencia.md` como bateria de avaliação (sem hardcode no agente).

## Arquivos entregues

- `tests/test_queries.py`: suíte automatizada determinística (sem LLM nem rede) com oráculo independente sobre fixtures sintéticas, paginação real HTTP `206`/`200` via `GLPIClient`, relógio congelado e fuso (`America/Fortaleza` e `GLPI_SOURCE_TIMEZONE`), eventos `date`/`date_solve`/`date_close` (ignorando `date_creation`), limites de dias/meses e teto de 366 dias, distinção **estão abertos** vs **foram abertos**, **estados históricos sem evidência**, bateria das perguntas 8–13 em `staff` + variações/composições, falha de coleta/página incompleta sem virar zero ou total parcial, prova de ausência de contagem por similaridade de texto e perguntas mistas com falha parcial no `RealChatBackend`.
- `tests/test_query_permissions.py`: suíte automatizada de limites de escopo `staff`, projeções mínimas e isolamento de sessões, cobrindo exclusão da lixeira (`is_deleted`), descarte fail-closed de registros malformados, respostas indistinguíveis sem leitura de `/Timeline` para lixeira/malformados/inexistentes, não vazamento na resolução de nomes, acompanhamentos privados restritos ao `staff` integrante do `team` do chamado (e sem flag `is_private` sempre omitido), projeção mínima de `assignees` e resumo compacto na listagem, bloqueio de `ranking_global` e ferramentas desabilitadas (`disabled_tools`), rejeição de escalonamento via argumentos ou prompt injection, revogação sem cache e isolamento entre dois personagens `staff` e troca de personagem no `RealChatBackend`.
- `scripts/validar_con03.py`: script somente leitura com modos separados para integração real `staff` com o GLPI (`--mode glpi`), ensaio real com Gemini + GLPI (`--mode gemini`) ou ambos (`--mode all`), com suporte a exportação JSON (`--output-json`).

## Evidências por nível de validação

Commit base verificado: `2b8fcbb` · Ambiente: Python `3.14.3`, `APP_TIMEZONE=America/Fortaleza`, `GLPI_SOURCE_TIMEZONE=None`.

### 1. Testes automatizados simulados (sem LLM e sem rede)

```bash
python -m pytest -q tests/test_queries.py tests/test_query_permissions.py
python -m pytest -q tests/test_queries.py tests/test_query_permissions.py tests/test_query_dates.py tests/test_ticket_statistics.py tests/test_ticket_details.py tests/test_ticket_listing.py test/test_query_contracts.py test/test_con02_routing.py
```

- `tests/test_queries.py` + `tests/test_query_permissions.py`: **20 passed** (1.37s).
- Suíte consolidada da Área 05 (`CON-01`..`CON-05`): **85 passed** (1.80s).
- Os testes de perguntas mistas em `tests/test_queries.py` usam planejador determinístico (`PlannedAdapter`) para validar roteamento, contratos e falha parcial no backend; **não são apresentados como prova de interpretação do Gemini real**.

### 2. Integração real com GLPI (sem LLM)

```bash
python -m scripts.validar_con03 --mode glpi
```

- Referência UTC do ensaio: `2026-11-30T01:34:14.731436+00:00` (`APP_TIMEZONE=America/Fortaleza`, `GLPI_SOURCE_TIMEZONE=None`).
- Coleta paginada real: **300 chamados em 12 páginas** (`complete=True`), universo `staff=300`.
- Todas as **15 verificações** coincidiram com o oráculo independente calculado sobre a mesma coleta:

| Caso | Operação | Escopo | Resultado observado | Confere com oráculo |
| --- | --- | --- | --- | --- |
| Q8 — chamados abertos (1–4) | `query_statistics` (`count`) | `global` | `82` | Sim |
| Q9 — categoria líder | `query_statistics` (`by_category`) | `global` | líder ID `1` com `102` (6 categorias) | Sim |
| Q10 — Rede nos últimos 60 dias | `query_statistics` (`count`) | `global` | `status="empty"`, `value=0` | Sim |
| Q11 — status do chamado 42 | `query_detail` (`id=42`) | `global` | `status="Novo"`, `assignee_status="unassigned"` | Sim |
| Q12 — técnico do chamado 13 | `query_detail` (`id=13`) | `global` | `assignee_ids=[8]`, `assignee_status="assigned"` | Sim |
| Q13 — técnico com mais atribuições | `query_statistics` (`by_assignee`) | `global` | líder ID `7` com `61` (6 grupos) | Sim |
| Variação — não fechados (1–5) | `query_statistics` (`count`) | `global` | `124` | Sim |
| Variação — abertos no mês `2026-07` (`date`) | `query_statistics` (`count`) | `global` | `39` | Sim |
| Variação — solucionados no mês `2026-08` (`date_solve`) | `query_statistics` (`count`) | `global` | `218` | Sim |
| Variação — fechados no mês `2026-08` (`date_close`) | `query_statistics` (`count`) | `global` | `176` | Sim |
| Variação — carga de abertos do técnico líder (ID 7) | `query_statistics` (`count`) | `global` | `12` | Sim |
| Variação — listagem paginada Rede + abertos (`limit=5, offset=5`) | `query_list` | `global` | `total_matching=28`, IDs `[61, 67, 73, 74, 77]` | Sim |
| Variação — detalhe sem técnico (ID 4) | `query_detail` (`id=4`) | `global` | `assignees=[]`, `assignee_status="unassigned"` | Sim |
| Escopo `staff` — dois personagens (IDs 7 e 8) | `query_statistics` (`count`) | `global` | `value=82` | Sim |
| Escopo `staff` — ID inexistente (`999999`) | `query_detail` (`id=999999`) | `global` | `status="access_denied"`, `data=None` | Sim |

### 3. Ensaio real com Gemini + GLPI

```bash
python -m scripts.validar_con03 --mode gemini
```

- Resultado observado: `Falha no ensaio Gemini: ModelNotConfigured`.
- Diagnóstico: o pacote `langchain-google-genai` está instalado e o modelo configurado é `gemini-3.1-flash-lite`, porém `GEMINI_API_KEY` não está preenchida no `.env` do ambiente atual.
- Conforme os critérios de aceite da CON-03 e da Decisão 7, o ensaio de interpretação real com Gemini **permanece pendente de execução com chave válida** — não foi substituído por simulação. Assim que `GEMINI_API_KEY` estiver configurada no `.env`, basta rodar `python -m scripts.validar_con03 --mode gemini` (ou `--mode all`) e registrar os resultados observados.

## Achados registrados para o refinamento pós-CON-03

Durante a validação sem alterar `src/`, foram identificadas regressões e melhorias no fluxo `CON-02` para tratar na etapa seguinte de refinamento:

1. **Regressões preexistentes na suíte geral (12 falhas em `tests/test_rag_graph.py` e `tests/integration/test_graph_resume.py`, commit `7918907`)** em `src/api/real_backend.py`:
   - `handle_message` retorna na linha 625 deixando código morto nas linhas 627–712 (`response_mode="excerpts"` inalcançável e `ModelAdapterError`/`PromptBudgetExceeded` não convertidos para `_model_error`).
   - Respostas `no_evidence`/`rejected`/`access_denied` do ramo `articles` estão sendo marcadas como `index_unavailable` na linha 604.
   - Separador literal `"\\n\\n"` em vez de `"\n\n"` nas linhas 594 e 600.
2. **Integração de consultas estruturadas em `src/api/real_backend.py` e `src/model/gemini_adapter.py`:**
   - Capturar `QueryContractError` de `plan_tools()`, diferenciar `QueryAmbiguousError` (pedir esclarecimento) e `AccessDenied`/`ToolDenied` (recusa explícita de escopo), inicializar o cliente GLPI quando aplicável no `startup()` e formatar datas no `APP_TIMEZONE` na camada de resposta (observação registrada na `CON-05.md`).
   - Refinar o prompt de `GeminiAdapter.plan_tools()` com as convenções da Decisão 6 (semântica de status, eventos `date`/`date_solve`/`date_close` e recusa de estados históricos sem evidência).
