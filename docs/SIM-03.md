# SIM-03 | Preparação de casos elegíveis e sanitização técnica

A SIM-03 implementa a coleta de Timeline, seleção de soluções válidas, sanitização técnica fail-closed e preparo de casos compatíveis com `ING-01`, `ING-02`, `ING-03` e `ING-04` na **Alternativa C** (`staff`, MiniLM local, sem Chroma/E5 e sem alterações em `lab/` ou `seed/`).

## Arquivos entregues

- `src/glpi_integration/GLPI_Client.py`: método somente leitura `get_timeline(ticket_id)` validando ID inteiro positivo e retornando `GLPICollection` completa de `/Assistance/Ticket/{id}/Timeline`.
- `src/rag/case_preparation.py`: pipeline completo da SIM-03:
  - `is_ticket_candidate(ticket)`: pré-filtro antes de consultar Timeline (`is_deleted` explicitamente falso fail-closed, `status` em `{5, 6}`, `team` bem formado, título e problema não vazios).
  - `select_valid_solution(timeline)`: seleção determinística de `Solution` na Timeline.
  - `html_to_markdown(raw)`: reutiliza o conversor `html2text` (`body_width=0`) da `ING-01`.
  - `sanitize_technical_text(...)` e `verify_sanitization(...)`: limpeza de identificações em título, descrição, solução e links com conferência independente pós-sanitização (fail-closed).
  - `prepare_case(...)`, `prepare_case_chunks(...)` e `collect_eligible_cases(...)`: contrato `PreparedCase` / `PreparedCaseChunks` / `CaseCollectionResult` compatível com `prepare_source(..., source_type="case")`, `validate_chunks()` e `is_source_eligible(..., source_type="case")`.
- `tests/test_case_preparation.py`: suíte automatizada determinística (sem GLPI real nem LLM).
- `scripts/validar_sim03.py`: script de validação real somente leitura contra o GLPI do laboratório.

## Regras adotadas e documentadas

1. **Elegibilidade de chamados:** entram apenas chamados fora da lixeira (`is_deleted` explicitamente falso) com status atual `5` (`Solucionado`) ou `6` (`Fechado`). Chamados abertos (`1`–`4`) são descartados antes da leitura de Timeline e continuam rejeitados mesmo que possuam uma solução antiga na Timeline.
2. **Seleção de `Solution` (contrato observado no GLPI 11.0.8):**
   - Considera exclusivamente entradas com `type == "Solution"` e `item` objeto; `Followup`, `Task` e demais tipos nunca substituem solução.
   - Soluções rejeitadas (`status == 4` / `refused` / `rejeitada`) e soluções vazias após `html2text` são descartadas; status desconhecido falha fechado.
   - Status `1` (`none`), `2` (`waiting` — padrão observado nos 218 casos reais do laboratório), `3` (`accepted`) e `None` são aceitos como não rejeitados.
   - Em caso de múltiplas soluções válidas ou editadas, prioriza aprovadas (`status == 3`) sobre não aprovadas e seleciona a mais recente por `(date_mod ou date_creation em UTC, solution_id, posição na Timeline)`.
3. **Sanitização e retenção fail-closed (`sim-03-v1`):**
   - Remove e-mails, `mailto:`, `/front/user.form.php`, `/Administration/User/`, URLs com credenciais/tokens, caminhos pessoais Windows/Linux/macOS (`C:\Users\...`, `/home/...`, `/Users/...`), CPFs, telefones e nomes/logins de participantes em texto livre, preservando passos, listas, software/versão explícitos (sem inferir versão ausente), links técnicos neutros e termos do domínio como `GLPI`.
   - Casos com conteúdo embutido inseguro (`<script>`, `data:...;base64`), falha na conferência pós-sanitização ou texto vazio/sem conteúdo técnico útil após limpeza são retidos fora do corpus com motivo explícito.
4. **Rastreabilidade, datas e separação de autoria:**
   - Preserva `source_id`, `solution_id`, `solution_created_at` (`Solution.date_creation`) e `solution_updated_at` (`Solution.date_mod`), nunca substituídos por `ticket.date`.
   - Separa explicitamente `assigned_technicians` (`team[].role == "assigned"` e `type == "User"`) de `solution_registered_by` (`Solution.user`, preservando `glpi` quando informado pelo laboratório), sem atribuir executor real por inferência.
   - Casos curtos permanecem inteiros em 1 único chunk com `## Problema` e `## Solução` juntos; casos longos são segmentados pela `ING-01` dentro do teto `MINILM_MAX_TOKENS=128` preservando o vínculo `source_id`/`solution_id`/`chunk_ids`.

## Evidências por nível de validação

Commit base verificado: `9f1032d` · Ambiente: Python `3.14.3` · Gemini não participa desta task (somente coleta, elegibilidade, sanitização e chunking).

### 1. Testes automatizados simulados (sem GLPI real e sem LLM)

```bash
python -m pytest -q tests/test_case_preparation.py
python -m compileall -q src/glpi_integration/GLPI_Client.py src/rag/case_preparation.py tests/test_case_preparation.py scripts/validar_sim03.py
```

- `tests/test_case_preparation.py`: **19 passed** (1.80s) — cobre status 5/6, status aberto com solução antiga, lixeira fail-closed, `Followup` sem `Solution`, `Solution` vazia, múltiplas/editadas/rejeitadas (`status=4` vs `2` vs `3`), sanitização em título/descrição/solução/links, retenção fail-closed, datas e separação de autoria, `GLPIClient.get_timeline()`, coleta sem leitura de Timeline em abertos e integração com `ING-01`/`ING-02`/`ING-04`.
- Suíte completa do repositório (`python -m pytest -q test tests`): **689 passed** (0 falhas).
- `compileall`: passou sem erros.

### 2. Integração real com GLPI 11.0.8 e tokenizer real do MiniLM (sem LLM)

```bash
python -m scripts.validar_sim03
```

- Referência UTC do ensaio: `2026-11-30T02:55:21.552364+00:00` (somente leitura, sem alterar `lab/` nem `seed/`).
- Resultados observados no corpus real do laboratório:
  - Chamados lidos: **300** (`is_complete=True`).
  - Candidatos status 5/6 com Timeline consultada: **218** (os **82** chamados abertos foram retidos antes da leitura de Timeline com motivo `ineligible_status`).
  - Casos elegíveis e aprovados na sanitização (com lista real de identidades de `/Administration/User`): **218 / 218**.
  - Soluções observadas: `{'waiting': 218}` · `solution_registered_by`: `{'glpi': 218}` · `assigned_technicians` por caso: `{1: 218}` (autoria preservada sem confusão entre papéis).
  - Compatibilidade `ING-04` (`is_source_eligible(..., source_type="case")`): **218 / 218**.
  - Segmentação `ING-01` + validação `ING-02` (`validate_chunks`) com o tokenizer local real do MiniLM (`paraphrase-multilingual-MiniLM-L12-v2`, revisão `e8f8c211226b894fcb81acc59f3b34ba3efd5f42`): **218 chunks** (100% em 1 único chunk com problema e solução juntos, máximo observado **50 / 128 tokens**).
