# Relatório de Correção e Adequação (`fix/`)

**Task:** `fix/CON-02` — Correção de Regressões no `RealChatBackend`, Tratamento de Erros de Consulta Estruturada e Refinamento de `plan_tools()` (Alternativa C)  
**Área:** 05 — Consultas estruturadas e roteamento  
**Objetivo:** Corrigir as 12 regressões introduzidas na integração do roteamento em `src/api/real_backend.py` (commit `7918907`), alinhar o tratamento de exceções e apresentação de fuso horário das consultas estruturadas (`CON-01`/`CON-04`/`CON-05`) e refinar o prompt de planejamento da Decisão 6 em `src/model/gemini_adapter.py`.

---

## 1. Motivação do `fix/`

Durante a validação da Área 05 (`CON-03`) sobre a base após os commits `b898444` (CON-02) e `7918907`, a execução da suíte completa do repositório revelou **12 falhas** em `tests/test_rag_graph.py` e `tests/integration/test_graph_resume.py`, além de lacunas no fluxo de consultas estruturadas:

1. **Código morto e quebra do fluxo RAG-01/RAG-05 em `src/api/real_backend.py`:** `handle_message()` retornava na linha 625 deixando `retrieve_excerpts()` e o tratamento `except (ModelAdapterError, PromptBudgetExceeded)` inalcançáveis (linhas 627–712). Com isso, o modo `response_mode="excerpts"` deixou de funcionar sem Gemini (2 falhas) e erros do provedor Gemini deixaram de ser sanitizados para HTTP 503 (6 falhas).
2. **Classificação incorreta de `answer_status` e separador literal:** respostas `no_evidence`, `rejected` e `access_denied` do ramo `articles` estavam sendo convertidas em `index_unavailable` (4 falhas), e a composição de ramos usava `"\\n\\n"` literal em vez de quebras de linha reais.
3. **Tratamento incompleto de exceções e fuso horário nas consultas estruturadas:**
   - `QueryContractError` levantada por `graph.plan_tools()` não era capturada em `handle_message()`.
   - `QueryAmbiguousError` caía junto com erro genérico de contrato em vez de pedir esclarecimento (`ClarificationReply`), e `AccessDenied`/`ToolDenied` caía em `except Exception` como indisponibilidade do GLPI.
   - `startup()` criava `AuthorizationService(None, ...)` sem conectar o cliente GLPI em execução real, e a camada de resposta ainda não convertia timestamps/períodos para `APP_TIMEZONE` (ponto registrado em `docs/CON-05.md`).
4. **Prompt de `plan_tools()` sem regras explícitas da Decisão 6:** o prompt em `src/model/gemini_adapter.py` não orientava o Gemini sobre as convenções de status (`abertos`, `não fechados`, `solucionados`, `fechados`), eventos temporais (`date`, `date_solve`, `date_close`, nunca `date_creation`) nem sobre a recusa (`routes=[]`) para perguntas de estado histórico sem evidência.

---

## 2. Alterações Realizadas

### 2.1. Correção de regressões e integração estruturada em `src/api/real_backend.py`

* **O que foi alterado:**
  * Removido integralmente o bloco de código morto em `handle_message()` e restaurado o fluxo dedicado de `response_mode="excerpts"` antes de `plan_tools()`, garantindo zero chamadas ao modelo nesse modo.
  * Restaurado o tratamento `except (ModelAdapterError, PromptBudgetExceeded)` tanto no planejamento (`plan_tools`) quanto na geração (`respond`), convertendo falhas do provedor em `ChatBackendError` (HTTP 503 sanitizado) com preservação do rollback do turno.
  * Preservado o `answer_status` individual de cada ramo (`answered`, `no_evidence`, `index_unavailable`) na tupla de resultados, evitando que ausência de evidência, citação rejeitada ou acesso negado virem `index_unavailable`.
  * Corrigido o separador literal `"\\n\\n"` para `"\n\n"` na junção dos ramos e no aviso de falha parcial; suprimida a emissão de fonte `structured` quando o ramo estruturado falha.
  * Adicionado tratamento específico para:
    * `QueryContractError` em `plan_tools()` → resposta controlada `TextReply(..., answer_status="no_evidence")` sem erro 500.
    * `QueryAmbiguousError` no ramo estruturado → `ClarificationReply` (quando rota única) ou aviso claro de ambiguidade (em pergunta mista).
    * `AccessDenied` / `ToolDenied` → mensagem explícita de falta de autorização (`answer_status="no_evidence"`), distinta de indisponibilidade do GLPI.
  * Adicionados `_format_local_timestamp()` e apresentação de período/atualização convertidos para `APP_TIMEZONE` (`America/Fortaleza`) em `_render_structured()` e em `Source.reference`.
  * Ajustado `startup()` para inicializar condicionalmente o cliente GLPI quando em modo real (`CHAT_CHARACTER_SOURCE=glpi` e sem `session_service_factory` injetada), mantendo fallback seguro para `None` caso o GLPI esteja indisponível no arranque.

* **Por que foi feito:**
  * Restaura 100% da compatibilidade com os contratos de RAG-01, RAG-05 e UI-01 sem quebrar o roteamento misto da CON-02.
  * Garante distinção operacional clara entre erro de contrato, ambiguidade, falta de permissão e falha técnica do GLPI, além de atender à apresentação de datas no fuso da aplicação apontada na CON-05.

---

### 2.2. Refinamento do planejador da Decisão 6 em `src/model/gemini_adapter.py`

* **O que foi alterado:**
  * Atualizado o prompt em `GeminiAdapter.plan_tools()` para explicitar:
    * Semântica de status (`abertos`=1–4, `não fechados`=1–5, `solucionados`=5, `fechados`=6).
    * Eventos temporais (`date` para abertura sem restringir status atual em "foram abertos", `date_solve` para solução, `date_close` para fechamento, proibindo `date_creation`).
    * Formatos válidos de período (`period="last_60_days"`, `month="YYYY-MM"`, `date_from`/`date_to="YYYY-MM-DD"`) sempre acompanhados de `date_event`.
    * Instrução para retornar `routes=[]` diante de perguntas sobre estado histórico passado sem histórico de transições.
  * Corrigidas as quebras literais `"\\nPergunta: "` e `"\\nHistórico: "` para `"\nPergunta: "` e `"\nHistórico: "`.

* **Por que foi feito:**
  * Reduz desvios de interpretação nos ensaios reais com Gemini sobre paráfrases, períodos e estados históricos sem evidência, mantendo a validação final sob responsabilidade exclusiva dos contratos Python no backend.

---

### 2.3. Cobertura de regressão em `tests/test_queries.py`

* **O que foi alterado:**
  * Adicionado o teste `test_backend_refinement_handles_contract_error_ambiguity_access_denied_and_local_timezone`, cobrindo rejeição controlada de `QueryContractError` no planejamento, `ClarificationReply` em `QueryAmbiguousError`, recusa explícita (`no_evidence`) quando `query_statistics` está desabilitada e exibição do período/atualização convertidos para `America/Fortaleza` (`-03:00`).

---

## 3. Evidência de Validação

* **Comandos executados:**
  ```bash
  python -m pytest -q tests/test_queries.py tests/test_query_permissions.py
  python -m pytest -q test tests
  python -m compileall -q src tests/test_queries.py tests/test_query_permissions.py scripts/validar_con03.py
  ```
* **Resultados observados:**
  * `tests/test_queries.py` + `tests/test_query_permissions.py`: **21 passed** (1.58s).
  * Suíte completa do repositório (`test` + `tests`): **670 passed** (29.62s, **0 falhas** — todas as 12 regressões preexistentes em `tests/test_rag_graph.py` e `tests/integration/test_graph_resume.py` foram resolvidas).
  * `compileall`: passou sem erros.
* **Classificação do ensaio:**
  * **Testes automatizados (unitários e integração local com SQLite/índices locais em `tmp_path` e GLPI/LLM simulados):** comprovam a correção das regressões no backend, contratos e formatação de fuso horário sem chamadas reais ao Gemini.
  * **Fora deste ensaio:** A avaliação de interpretação real do prompt refinado no Gemini depende de `GEMINI_API_KEY` configurada no `.env` e execução de `python -m scripts.validar_con03 --mode gemini`.

---

## 4. Alinhamento com Próximas Tasks

* **CON-03:** Com as regressões fechadas, a validação completa da Área 05 convive com 100% da suíte do projeto verde (`670 passed`).
* **SIM-01..05:** O ramo `cases` no `RealChatBackend` segue explícito como indisponível até a integração do índice de casos e coleta de `Solution`, preservando a falha parcial limpa nas perguntas mistas.
* **FIN-02 / FIN-04:** Assim que `GEMINI_API_KEY` for configurada, o ensaio real em `scripts/validar_con03.py --mode gemini` validará o prompt atualizado diretamente contra o GLPI 11.0.8 do laboratório.

**Status do `fix/CON-02`:** Concluído e validado com **670 testes aprovados** (0 falhas), pronto para PR e revisão.
