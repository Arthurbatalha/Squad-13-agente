# FIN-05 — Fechamento de Regressões Críticas, Versão de Apresentação e Plano de Recuperação

## 1. Identificação da versão candidata e configuração congelada

- **Repositório backend:** `Squad-13-agente` · **Base:** `dev_v2` @ `2c700aa` · **Branch desta entrega:** `fix/fin-05-regressoes-versao-apresentacao`.
- **Repositório frontend:** `lumora-frontend` (React + Vite em `http://localhost:5173`, proxy `/api` → `http://127.0.0.1:8001`).
- **Runtime e dependências:** CPython `3.14` (`.python-version`), `18` pacotes diretos e `18` imports verificados por `scripts/verify_environment.py` sobre `requirements.txt` e `requirements-api.txt`, sem pacotes quebrados em `pip check`.
- **Árvore de dados de runtime:** `tracked_runtime_data_files = []` (`data/` integralmente fora do índice do Git).

### Parâmetros e contratos congelados para a apresentação (Alternativa C)

| Item | Valor congelado no código | Referência |
| --- | --- | --- |
| **Perspectiva de demonstração na UI** | `staff` (`ana.ribeiro`, `bruno.tavares`, `carla.menezes`, `diego.fontes`, `elisa.moraes` resolvidos em `/Administration/User`; cookie `HttpOnly` `rag01_session`) | `src/sessions.py`, `src/api/app.py` |
| **Preparação e índice local** | `PREPARATION_VERSION = "ing-01-v2"` (`html2text`, `body_width=0`), `FORMAT_VERSION = "ing-03-v1"` (`LocalIndexStore`: `vectors.npy` + `catalog.json` + `manifest.json` + `ACTIVE`, sem ChromaDB e sem pickle) | `src/rag/chunk_contract.py`, `src/rag/local_index.py` |
| **Modelo de embeddings** | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, revisão `e8f8c211226b894fcb81acc59f3b34ba3efd5f42`, CPU, `128` tokens (com especiais, overlap `0`), `384` dims `float32`, norma L2 = `1.0` | `src/rag/embeddings.py` |
| **Limites de recuperação (`articles` e `cases`)** | `candidates_per_collection = 8`, `max_chunks = 4`, `max_chunks_per_source = 2`, `context_max_tokens = 640`, `min_similarity = 0.45` (provisório, calibrado e discutido na `RAG-02`) | `src/rag/retrieval.py`, `src/rag/case_retrieval.py` |
| **Orçamento e geração LLM** | `GEMINI_MODEL = gemini-3.1-flash-lite-preview` (em `.env.example`), `RAG_MAX_PROMPT_TOKENS = 8192`, `max_evidence = 4`, `RAG_MAX_HISTORY_MESSAGES = 20`, evidências marcadas como `untrusted_data` | `src/config.py`, `src/model/gemini_adapter.py` |
| **Consultas estruturadas** | `query_detail`, `query_list`, `query_statistics` calculadas em Python com paginação integral e fuso `APP_TIMEZONE = America/Fortaleza` (`get_ticket`, `list_tickets`, `ticket_statistics` em `DISABLED_TOOLS`) | `src/query/*`, `src/api/real_backend.py` |
| **Escritas habilitadas vs. bloqueadas** | Habilitadas com prévia + `POST /api/sessions/{thread_id}/decisions`: `open_ticket` (`staff`) e `add_public_followup` (`is_private=False`). Bloqueadas em `BLOCKED_TOOLS`: `ranking_global`, `update_ticket`, `assign_technician`, `add_solution`, `add_private_followup` | `src/authorization/policies.py`, `src/actions/*` |

---

## 2. Regressões críticas corrigidas e revalidadas

### 2.1. Correções aplicadas nesta entrega

1. **Indisponibilidade do GLPI em `CaseRetrievalService.search(description=...)` (`src/rag/case_retrieval.py`):**
   - *Problema anterior:* enquanto buscas por `ticket_id` já devolviam `status="source_unavailable"` (`incomplete=True`) quando o GLPI estava fora do ar, buscas por descrição engoliam erros de transporte/autenticação em todos os casos do índice e retornavam `reason="empty_authorized_scope"`, fazendo `case_answers.py` exibir falsamente ao técnico `staff`: *"A consulta de casos está restrita para esta sessão."* (`no_evidence`) em vez de sinalizar indisponibilidade (`index_unavailable`).
   - *Correção:* `_load_live_case_metadata` e `_resolve_allowed_case_ids` agora distinguem falha de conectividade/autenticação/5xx do servidor GLPI (`_GLPISourceUnavailableError`, interrompendo na 1ª falha com `status="source_unavailable", incomplete=True` → `answer_status="index_unavailable"`) de ausência ou perda individual de elegibilidade (`404`/`403`/lixeira/reabertura/hash divergente → `reason="insufficient_evidence"` quando o GLPI respondeu normalmente e restaram zero casos válidos, reservando `empty_authorized_scope` apenas para restrição efetiva de escopo).
2. **Resiliência de conexão OAuth2 no `RealChatBackend` (`src/api/real_backend.py`):**
   - *Problema anterior:* se o Uvicorn subisse enquanto o contêiner Docker do GLPI ainda estava inicializando, `self.authorization._glpi` ficava permanentemente `None`; além disso, se o laboratório fosse recriado (`docker compose down -v && up -d`), invalidando também o `refresh_token`, o cliente permanecia preso em `GLPIAuthenticationError` até reiniciar o servidor.
   - *Correção:* `_ResilientGLPIClient` encapsula a fábrica padrão `create_client` em `CHAT_CHARACTER_SOURCE=glpi`, conectando sob demanda quando necessário e refazendo login uma única vez **apenas em operações de leitura (`GET`)** caso o `refresh_token` seja rejeitado. Em **operações de escrita (`POST`)**, invalida a sessão expirada sem jamais repetir o envio automaticamente.
3. **Higiene do estado mutável em `data/` (`git rm --cached data/agent_state.sqlite3` + `.gitignore`):**
   - *Problema anterior:* embora `data/` tivesse sido adicionado ao `.gitignore`, `data/agent_state.sqlite3` já constava no índice do Git e continuava versionando sessões e checkpoints locais.
   - *Correção:* arquivo removido do índice do Git (`tracked_runtime_data_files == []`, coberto por teste automatizado), mantendo a criação automática do banco por `create_app()`/`init_db()`.

### 2.2. Checklist de falhas críticas revalidadas (`tests/test_fin05_critical_regressions.py`)

| Falha crítica auditada | Resultado verificado | Cobertura automatizada |
| --- | --- | --- |
| Token Bearer expirado (`HTTP 401`) e falha após refresh | Renova 1× via `renovar_token` sem expor segredos em log; `401` persistente levanta `GLPIAuthenticationError` sem loop; reconexão pós-reset restrita a leituras `GET`. | `test_oauth_401_refresh_and_resilient_client_reconnects_reads_never_retries_writes` |
| Paginação `HTTP 200`/`206` e coleta incompleta | `206` multipágina com `Content-Range` íntegro retorna `complete=True`; `200` truncado ou queda na 2ª página aborta com `query_failed` (`data=None`, `complete=False`), sem subtotal parcial. | `test_pagination_200_206_and_incomplete_collection_never_returns_partial_count` |
| Indisponibilidade do GLPI ou do Gemini (`503`/`429`/timeout) | Queda do GLPI em `cases` retorna `index_unavailable` na 1ª falha; erros do Gemini viram `HTTP 503` sanitizado (`model_timeout`, `model_rate_limited`, `model_unavailable`) sem vazar chave. | `test_glpi_and_gemini_outages_produce_controlled_errors_not_false_permission_denial` |
| Candidata falha na sincronização e citação fabricada | Falha no encoder durante `run_sync` preserva `ACTIVE` anterior intacta; artigo inexistente (`artigo 999`), código sem lastro (`VPN-HACK-999`) e resposta sem citação são bloqueados (`no_evidence`, `sources=[]`). | `test_failed_candidate_preserves_active_generation_and_blocks_fabricated_citations` |
| Bloqueio de escrita, concorrência, `partial`/`uncertain` e isolamento | `EXT-01..04` e `ranking_global` negadas; confirmação simultânea executa `1` única criação; falha de vínculo preserva `ticket_id` em `partial`; reinício em `executing` com recibo retorna `uncertain` sem novo POST. | `test_write_guards_extensions_blocked_concurrency_partial_uncertain_and_profile_isolation` |
| Ausência de estado mutável rastreado e gate de aceite | `git ls-files data` vazio; `evaluate_release_gate` bloqueia `Done` com pendências obrigatórias e mantém `EXT-01..04` e `OPT-01` fora do gate. | `test_runtime_sqlite_state_is_not_tracked_in_git`, `test_release_gate_blocks_missing_mandatory_evidence_and_keeps_ext_and_10x_outside_gate` |

---

## 3. Gate de encerramento da Área 08 e pendências abertas

O script `scripts/verificar_release_fin05.py` audita os `32` documentos obrigatórios de evidência e bloqueia o encerramento final quando executado com `--enforce-closure-gate` (código de saída `2`) enquanto houver critério obrigatório sem comprovação completa:

### 3.1. Pendências obrigatórias que bloqueiam marcar toda a Área 08 como `Done`

| Task | Arquivo auditado | Situação atual verificada | Ação necessária antes de `Done` final da Área 08 |
| --- | --- | --- | --- |
| **FIN-01** | `docs/FIN-01-registro-maquina.md` | Formulário da 2ª máquina ainda em branco. | Outro integrante reproduzir o `README.md` em segunda máquina física e preencher o registro. |
| **FIN-01** | `docs/FIN-01.md` | Aceite marcado como **Parcial** (bloqueio externo `HTTP 503/504` do Gemini em `08/12/2026`). | Reexecutar as 5 jornadas na UI com chave Gemini válida e provedor disponível, atualizando o status. |
| **SIM-04** | `docs/sim-04-registro-de-validacao.md` | Tabela de ensaio real pelo front ainda contém marcadores `[preencher]`. | Preencher os resultados reais observados para Q14–Q16 e controles negativos N1–N7. |
| **FIN-04** | `docs/FIN-04.md` | Arquivo ainda não entregue na branch `dev_v2`. | Concluir e revisar o ensaio completo pelo frontend React integrado ao FastAPI/Uvicorn + Gemini. |

### 3.2. Itens mantidos fora do gate obrigatório do MVP (`blocks_mvp_done = False`)

- **`EXT-01..04` (`disabled_by_design`):** `update_ticket`, `assign_technician`, `add_solution` e `add_private_followup` permanecem cadastradas e bloqueadas em `BLOCKED_TOOLS`.
- **`OPT-01` (`not_executed_optional`):** ensaio empírico com corpus ampliado em `10×` permanece opcional (Decisão 7 / Alternativa C). A invariância arquitetural do contexto enviado ao modelo (`≤ 4` trechos / `640` tokens, `1` vetorização por pergunta) está documentada em `docs/FIN-03.md`, registrando-se de forma transparente que um benchmark empírico `10×` não foi executado.

---

## 4. Plano de recuperação e contingência para a demonstração ao vivo

### 4.1. Checklist de pré-voo antes da banca (somente leitura)

```powershell
docker compose -f lab/docker-compose.yml start
.\venv\Scripts\python.exe -m scripts.verificar_release_fin05 --mode preflight
```

Confirme `glpi_ok=True`, `staff=5`, `minilm_ok=True`, `article_idx=available` e `case_idx=available` (e `gemini_key_format_valid=True` no JSON caso utilize `--output-json`). Em seguida, inicie API e frontend:

```powershell
# Terminal 1 (raiz de Squad-13-agente):
.\venv\Scripts\python.exe -m uvicorn src.api.app:app --env-file .env --host 127.0.0.1 --port 8001

# Terminal 2 (raiz de lumora-frontend):
npm run dev -- --host localhost --port 5173
```

### 4.2. Contingência 1 — Indisponibilidade (`503`) ou cota (`429`) da API Gemini durante a apresentação

1. Não desative `citation_validation` nem altere limiares de corte para mascarar a falha.
2. Se o provedor externo permanecer indisponível, ajuste no `.env` do backend:
   ```dotenv
   CHAT_RESPONSE_MODE=excerpts
   ```
   e reinicie o Uvicorn. Nesse modo, o sistema continua demonstrando ao vivo autenticação de sessão `staff`, busca vetorial MiniLM em CPU sobre `LocalIndexStore`, desambiguação em 2 turnos, recusa sem evidência e todo o fluxo de escrita confirmada (`open_ticket` / `add_public_followup`), exibindo trechos recuperados explicitamente rotulados sem síntese generativa.

### 4.3. Contingência 2 — Resultado `partial` ou `uncertain` em escrita ao vivo e reconferência numérica

1. **Nunca apague `data/agent_state.sqlite3`** nem envie outro rascunho igual imediatamente após `partial` ou `uncertain`.
2. Em `partial` (`ticket_id` retornado): abra `http://localhost:8080`, localize o `ticket_id` informado e confira o vínculo `requester` antes de qualquer ação manual.
3. Em `uncertain`: verifique no GLPI (por título/horário ou na `Timeline` do chamado alvo) se o POST surtiu efeito antes de iniciar nova proposta.
4. **Atenção às contagens estruturadas (Q8–Q13):** cada abertura confirmada na demonstração aumenta o total de chamados do laboratório (`300 → 301+`). Sempre reconfira os números atuais pela API/oráculo após demonstrar escritas, sem comparar com contagens estáticas anteriores.

### 4.4. Contingência 3 — Reset limpo do laboratório GLPI (`lab/` alterado por testes anteriores)

Para restaurar o corpus original de `300` chamados e `40` artigos:

```powershell
docker compose -f lab/docker-compose.yml down -v
docker compose -f lab/docker-compose.yml up -d --build
Remove-Item data\agent_state.sqlite3* -Force -ErrorAction SilentlyContinue
.\venv\Scripts\python.exe -m src.main sync
.\venv\Scripts\python.exe -m src.main sync-cases
```

---

## 5. Evidências de validação desta entrega (separadas por nível)

### Nível 1 — Testes automatizados determinísticos (sem GLPI real e sem API Gemini)

Ambiente: Windows, CPython `3.14.3`, `pytest 9.1.1`.

```powershell
.\venv\Scripts\python.exe scripts/verify_environment.py
.\venv\Scripts\python.exe -m pip check
.\venv\Scripts\python.exe -m scripts.verificar_release_fin05 --mode offline
.\venv\Scripts\python.exe -m pytest -q tests/test_fin05_critical_regressions.py
.\venv\Scripts\python.exe -m pytest -q test tests
git diff --check
```

- `verify_environment.py` + `pip check`: **`18/18` pacotes e `18/18` imports aprovados**, `No broken requirements found`.
- `verificar_release_fin05 --mode offline`: **exit code `0`** (`fin05_offline_checks_ok=True`, `tracked_data=[]`, `docs=32/32`; com `--enforce-closure-gate`, retorna **exit code `2`** listando as `4` pendências obrigatórias da seção 3.1 e mantendo `EXT-01..04` e `OPT-01` com `blocks_done=False`).
- `tests/test_fin05_critical_regressions.py`: **`7 passed`**.
- Suíte completa (`test` + `tests`): **`869 passed, 19 subtests passed`** (`0` falhas e `0` skips).

### Nível 2 — Preflight real somente leitura (GLPI 11.0.8 + MiniLM CPU + Índices locais, sem Gemini)

```powershell
.\venv\Scripts\python.exe -m scripts.verificar_release_fin05 --mode preflight
```

Executado em `2026-12-08T20:08:14.705588+00:00` (exit code `0`, `read_only=True`):
- **GLPI 11.0.8 (`http://localhost:8080`):** login OAuth2 + `renovar_token` aprovados e paginação completa verificada em `7337.0 ms` — `40/40` artigos (`2` páginas), `300/300` chamados (`12` páginas), `6/6` categorias (`1` página), `21/21` usuários (`1` página) e `5` técnicos `staff` ativos resolvidos (`ana.ribeiro`, `bruno.tavares`, `carla.menezes`, `diego.fontes`, `elisa.moraes`).
- **MiniLM real em CPU (cache local da revisão fixa):** carregado em `2547.9 ms`, codificação de pergunta de sonda em `28.2 ms`, `max_seq_length=128`, `dimension=384`, norma L2 `1.0`.
- **Índices locais publicados em `data/index/`:**
  - `article`: `available`, geração `01796423518169720300-609846` (`40` fontes / `82` trechos).
  - `case`: `available`, geração `01796423557017630800-531be5` (`218` fontes / `218` trechos).

### Nível 3 — Ensaio com Gemini real

- Não executado nesta task (`FIN-05` não substitui `FIN-04` nem a reexecução Gemini da `FIN-01`; o preflight detectou `gemini_key_format_valid=False` na configuração local atual, registrando a pendência sem simular resposta do provedor).
