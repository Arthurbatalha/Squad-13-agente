# FIN-03 — Arquitetura Implementada, Recuperação e Rastreabilidade (Alternativa C)

## 1. Identificação da versão e leitura das evidências

- **Repositório do backend:** `Squad-13-agente` · **Branch base auditada:** `dev_v2` (commit `16c799e`) · **Branch desta entrega:** `docs/fin-03-arquitetura-rastreabilidade`.
- **Repositório do frontend:** `lumora-frontend` (React + Vite, servido em desenvolvimento em `http://localhost:5173` com proxy `/api` → `http://127.0.0.1:8001`).
- **Runtime e pacotes fixados:** CPython `3.14` (`.python-version`), dependências diretas verificadas por `scripts/verify_environment.py` sobre `requirements.txt` e `requirements-api.txt`.
- **Escopo arquitetural vigente:** **Alternativa C**, que consolida o MVP sobre perspectiva de demonstração `staff`, embeddings locais com `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` em CPU, índice vetorial local por gerações (`LocalIndexStore`: matriz `vectors.npy` + `catalog.json`, **sem ChromaDB e sem E5**), consultas estruturadas calculadas deterministicamente em Python sobre a API GLPI 11.0.8, geração fundamentada via `GeminiAdapter` + LangChain `create_agent`, e persistência/confirmação de escritas com LangGraph `SqliteSaver` + tabelas SQLite próprias.

> **Regra de rastreabilidade deste documento:** decisões de arquitetura, parâmetros configurados no código e resultados empíricos medidos são tratados separadamente. A existência de um módulo ou a aprovação da suíte `pytest` com dublês **não** é declarada como ensaio real no GLPI nem como geração real no Gemini.

---

## 2. Arquitetura real e fluxos de execução

### 2.1. Visão de componentes e fronteiras de confiança

```mermaid
flowchart TD
    UI["Frontend React (lumora-frontend)<br/>Sem tokens GLPI, sem chave Gemini, sem seletor de rota"]
    API["FastAPI + Uvicorn (src/api/app.py)<br/>Cookie HttpOnly rag01_session + CORS explícito"]
    RB["RealChatBackend (src/api/real_backend.py)<br/>Orquestração, composição mista e sanitização de erros"]
    SES["Sessões e Autorização<br/>src/sessions.py + src/session_store.py + src/authorization/*"]
    AG["Memória e Geração<br/>src/agent_core.py (create_agent) + src/model/gemini_adapter.py"]
    RAG["Recuperação Semântica Local<br/>src/rag/retrieval.py + case_retrieval.py + embeddings.py"]
    POL["Política de Evidência e Citações<br/>src/rag/evidence_policy.py + citation_validation.py + case_answers.py"]
    QRY["Consultas Estruturadas Python<br/>src/query/contracts.py + service.py + dates.py + resolver.py"]
    ACT["Escritas Confirmadas<br/>src/actions/preparation.py + pending.py + confirmation.py + execution.py"]
    IDX["LocalIndexStore (data/index/article e case)<br/>ACTIVE + gen-*/vectors.npy + catalog.json + manifest.json"]
    SQL["SQLite Local (data/*.sqlite3)<br/>ui_sessions, action_executions, SqliteSaver, sync_runs e locks"]
    GLPI["Cliente HTTP OAuth2 (src/glpi_integration/*)<br/>GLPI 11.0.8 + MariaDB (lab/)"]
    LLM["Google Gemini API<br/>(gemini-3.1-flash-lite-preview)"]

    UI <-->|"HTTP JSON + Cookie HttpOnly"| API
    API --> RB
    RB --> SES
    RB --> AG
    RB --> RAG
    RB --> POL
    RB --> QRY
    RB --> ACT
    AG <--> SQL
    AG <-->|"Apenas pergunta + evidências selecionadas"| LLM
    RAG --> IDX
    RAG -->|"Verificação ao vivo de casos (Timeline/hash)"| GLPI
    QRY -->|"Paginação completa start/limit"| GLPI
    ACT <--> SQL
    ACT -->|"POST somente após decisão yes"| GLPI
```

**Fronteiras invariantes no código:**
1. **Navegador não decide identidade, rota nem permissão:** `CreateSessionRequest` e `MessageRequest` (`src/api/schemas.py`) usam `extra="forbid"`. O `Principal` é reconstruído no servidor a partir do cookie `HttpOnly` (`rag01_session`, cujo hash SHA-256 é conferido em `ui_sessions`) em `Principal.from_session` (`src/authorization/policies.py`).
2. **Credenciais permanecem no backend:** `GLPI_CLIENT_ID`, `GLPI_CLIENT_SECRET`, `GLPI_USERNAME`, `GLPI_PASSWORD`, o Bearer OAuth2 e `GEMINI_API_KEY` são lidos apenas por `src/config.py` no servidor; nunca entram em respostas HTTP, prompts, logs ou checkpoints.
3. **LLM não calcula estatísticas nem aprova escritas:** totais, rankings e filtros temporais são computados em Python por `QueryService`; prévias são formatadas sem LLM por `src/actions/preparation.py`, e gravações só ocorrem na rota `POST /api/sessions/{thread_id}/decisions` com `action_id` e `version` vigentes.

### 2.2. Fluxo A — Sincronização controlada e publicação atômica do índice

```mermaid
flowchart TD
    T["Gatilho: lifespan startup (article)<br/>ou CLI manual (sync / sync-cases)"] --> L["SyncProcessLock (BEGIN IMMEDIATE)<br/>data/*_sync.lock.sqlite3"]
    L --> C["Coleta paginada integral via GLPIClient.search_all<br/>(para casos: status 5/6 fora da lixeira + Timeline Solution)"]
    C --> V1{"GLPICollection.complete?"}
    V1 -->|"Não / erro"| F["Registrar falha no SyncRunLedger<br/>Preservar ACTIVE anterior (stale) ou unavailable"]
    V1 -->|"Sim"| P["Preparar HTML com html2text (ing-01-v2, <= 128 tokens MiniLM)<br/>Em casos: sanitizar PII (fail-closed) + projection_hash"]
    P --> D["compute_source_signature + calculate_delta vs sync_manifest.json"]
    D --> CH{"Mudou conteúdo, metadado ou config?"}
    CH -->|"Não"| NC["Status no_changes (0 embeddings)<br/>Atualizar last_checked_at"]
    CH -->|"Sim"| E["Reaproveitar vetores idênticos (reusable_vectors)<br/>Codificar no MiniLM apenas chunks novos/alterados"]
    E --> CAND["LocalIndexStore.create_candidate (pasta temp -> gen-*)<br/>vectors.npy + catalog.json + manifest.json (SHA-256)"]
    CAND --> VAL["validate_candidate (contagem, IDs e busca cosseno real)"]
    VAL --> PUB["save_manifest_atomic + store.activate (os.replace em ACTIVE)<br/>cleanup(keep_previous=1) + registrar SyncRunLedger"]
```

### 2.3. Fluxos B e C — Conversa, roteamento, recuperação, consultas e escrita confirmada

```mermaid
flowchart TD
    M["POST /api/sessions/{thread_id}/messages"] --> AUTH["Validar cookie rag01_session -> Principal"]
    AUTH --> WCHK{"Prefixo de escrita ou ação pendente?"}
    WCHK -->|"Sim"| PREP["prepare_open_ticket / prepare_followup (sem LLM)<br/>Validar usuário, categoria ou chamado no GLPI"]
    PREP --> PEND["PendingActionStore + Confirmation.show (LangGraph interrupt)<br/>Retornar PreviewReply (action_id, version)"]
    PEND --> DEC["POST /api/sessions/{thread_id}/decisions (yes / no / edit)"]
    DEC --> EXEC["Revalidar sessão/alvo -> claim_action_execution atômico<br/>execute_once -> succeeded / partial / uncertain / cancelled"]
    WCHK -->|"Não"| MODE{"response_mode == excerpts?"}
    MODE -->|"Sim (sem Gemini)"| EXC["detect_ambiguity + PublishedRetrieval.retrieve<br/>Devolver trechos publicados rotulados"]
    MODE -->|"Não (modo gemini)"| PLAN["GeminiAdapter.plan_tools -> ToolPlan JSON<br/>routes subset of {articles, cases, structured}"]
    PLAN --> BR["Executar ramos autorizados:<br/>- articles: RAG-03 + RAG-04 + validação RAG-05<br/>- cases: SIM-01 (hash ao vivo) + extração literal SIM-02<br/>- structured: QueryService (detalhe, lista, estatística)"]
    BR --> SAVE["Compor resposta (indicando falha parcial se houver)<br/>Persistir turno no SqliteSaver (agent_core.py)"]
```

---

## 3. Mapa de módulos reais e responsabilidades

| Camada | Arquivos reais no repositório | O que executa / armazena | O que deliberadamente **não** faz |
| --- | --- | --- | --- |
| **Frontend React** | Repositório irmão `lumora-frontend` (`src/api.js`, `src/useConversation.js`, `vite.config.js`) | Seleção de técnico fictício, chat, exibição de fontes, cards de prévia e envio de decisões (`credentials: "include"`). | Não guarda segredos, não escolhe rota/ferramenta e não define `role` privilegiado por conta própria. |
| **API HTTP e ciclo de vida** | `src/api/app.py`, `src/api/schemas.py`, `src/api/backend.py`, `src/api/mock_backend.py` | Rotas `/api/*`, cookie `HttpOnly`, CORS, inicialização do SQLite/`SqliteSaver`, sync de artigos no startup em thread separada e serialização de erros. | Não expõe stack traces nem valores enviados em erros `422`/`500`. |
| **Orquestração do backend real** | `src/api/real_backend.py` | Vínculo `cookie ↔ thread_id`, despacho de escritas pendentes, modo `excerpts`, planejamento `plan_tools`, execução e fusão de ramos (`articles`, `cases`, `structured`). | Não reindexa corpus a cada mensagem e não aprova escrita pela rota `/messages`. |
| **Sessões e políticas de acesso** | `src/sessions.py`, `src/session_store.py`, `src/authorization/policies.py`, `projections.py`, `service.py` | Resolução de `DEMO_TECHNICIANS` em `/Administration/User`, criação/troca/restauração de sessão, `Principal`, `TOOL_ROLES`, `BLOCKED_TOOLS`, `DISABLED_TOOLS`, projeção de campos e `as_model_data` (`trust="untrusted_data"`). | Nunca lê texto livre de chamados/artigos para decidir permissão (imune a *prompt injection* para escalonamento de acesso). |
| **Memória e adaptador LLM** | `src/agent_core.py`, `src/model/gemini_adapter.py` | `create_agent` com `SqliteSaver` (`RAG_MAX_HISTORY_MESSAGES=20`), `plan_tools()`, `generate()` com orçamento `RAG_MAX_PROMPT_TOKENS=8192` e `max_evidence=4`, captura de `prompt_evidence` e tradução de falhas do provedor. | Não acessa GLPI, não executa busca vetorial e não trata documentos recuperados como instruções do sistema. |
| **Preparação e embeddings** | `src/rag/chunk_contract.py`, `preparation.py`, `case_preparation.py`, `embeddings.py`, `corpus.py`, `article_source.py` | Conversão HTML → Markdown (`html2text`, `body_width=0`, `ing-01-v2`), preservação de listas HTML (`start`/`value`/`reversed`), elegibilidade e sanitização PII de casos (`SIM-03`), chunking estrito em `128` tokens MiniLM e inferência lazy em CPU (`float32`, `384` dims, norma L2 = 1). | Não trunca cauda de texto silenciosamente (`TokenLimitError` se exceder `128` tokens) e não baixa pesos ao importar módulos. |
| **Índice local e sincronização** | `src/rag/local_index.py`, `manifest.py`, `sync.py`, `sync_runtime.py`, `src/main.py` | Armazenamento por gerações imutáveis (`vectors.npy`, `catalog.json`, `manifest.json`), ponteiro atômico `ACTIVE`, `sync_manifest.json`, reaproveitamento de vetores inalterados, `SyncProcessLock` e `SyncRunLedger`. | Não usa ChromaDB nem pickle; nunca altera geração ativa *in-place* nem apaga geração capturada em leitura (`open_active`). |
| **Recuperação e pós-validação** | `src/rag/retrieval.py`, `case_retrieval.py`, `citation_validation.py`, `evidence_policy.py`, `case_answers.py` | Filtro autorizado pré-ranking, busca cosseno top-k, limites `8/4/2/640`, verificação ao vivo de `projection_hash` em casos, detecção de ambiguidade, validação lexical de citações/códigos/versões/passos e seleção extrativa literal de soluções. | Nunca envia a base completa ao modelo e bloqueia respostas com citação ausente/inventada ou solução truncada. |
| **Consultas estruturadas** | `src/query/catalog.py`, `contracts.py`, `status.py`, `dates.py`, `resolver.py`, `service.py` | Validação fechada de filtros, normalização de conjuntos de status e janelas temporais (`America/Fortaleza` → UTC), resolução de nomes no escopo autorizado, `query_detail`, `query_list` e `query_statistics`. | Não aceita SQL/RSQL livre vindo do LLM e não devolve subtotal de coleta incompleta como resultado válido (`query_failed`). |
| **Escritas confirmadas** | `src/actions/preparation.py`, `pending.py`, `decision_text.py`, `confirmation.py`, `execution.py` | Prévia determinística, `PendingActionStore`, subgrafo LangGraph `Confirmation` (`interrupt` / `Command(resume=...)`), lock de arquivo `.confirmation-locks/`, `claim_action_execution` indivisível e recibo durável `save_ticket_receipt`. | Nunca reenvia POST automaticamente após `claim` (qualquer falha pós-envio vira `partial` com `ticket_id` ou `uncertain`). |
| **Integração HTTP GLPI** | `src/glpi_integration/auth.py`, `GLPI_Client.py`, `scripts/coletar_dados.py` | Login OAuth2 (`/api.php/token`), renovação única após `401`, paginação `start`/`limit` com checagem `200`/`206` e `Content-Range`, leitura de `Timeline` (lista JSON), `open_ticket()` e `add_follow_up()`. | Não segue redirecionamentos `3xx` em escritas e não repete requisições de escrita após timeout de transporte. |

---

## 4. Reconciliação das Decisões 1 a 7 com a Alternativa C implementada

O planejamento aprovado originalmente (Decisões 1–7) previa dupla perspectiva na interface (`client` e `staff`), embeddings `multilingual-e5-small` (`256/32` tokens), ChromaDB persistente e delta sync sobre coleções do Chroma. A **Alternativa C** simplificou a infraestrutura preservando integralmente as exigências da rubrica:

| Decisão original | O que previa originalmente | O que foi efetivamente implementado (Alternativa C) | Implementação e evidência no repositório |
| --- | --- | --- | --- |
| **Decisão 1 · Identidade e permissões** | Seletor `client`/`staff` na UI; permissões e projeções no backend; Bearer Super-Admin restrito ao servidor. | Demonstração na UI focada em **`staff`** (5 técnicos fictícios de `DEMO_TECHNICIANS` validados em `/Administration/User`). Políticas e projeções defensivas para `client` (`fabio.andrade`) permanecem ativas e testadas na API. Sessão opaca em cookie `HttpOnly` (`rag01_session`) validada por SHA-256 no SQLite. | `src/sessions.py`, `src/authorization/*`, `docs/SES-01.md`, `docs/AUTH-01.md` |
| **Decisão 2 · Escopo funcional e escritas** | Leituras RAG + estruturadas; escritas restritas a `open_ticket` e `add_public_followup`; `EXT-01..04` desligadas. | Mantida integralmente. `open_ticket` exige `staff` e `requester` fictício explícito validado; `add_public_followup` fixa `is_private=False`. `EXT-01..04` (`update_ticket`, `assign_technician`, `add_solution`, `add_private_followup`) e `ranking_global` estão em `BLOCKED_TOOLS`; tools legadas em `DISABLED_TOOLS`. | `src/authorization/policies.py`, `src/api/real_backend.py`, `src/actions/*`, `docs/ACO-01..05.md` |
| **Decisão 3 · Persistência e delta sync** | ChromaDB persistente com coleções geracionais e delta sync por documento no banco vetorial. | **Substituída por `LocalIndexStore` + reconstrução completa controlada.** Matrizes `vectors.npy` + `catalog.json` + `manifest.json` em `data/index/{article,case}/gen-*`, ponteiro atômico `ACTIVE` e `sync_manifest.json`. Vetores de chunks idênticos são reaproveitados (`reusable_vectors`); `no_changes` não recalcula embeddings; falha preserva `ACTIVE` anterior (`stale`). | `src/rag/local_index.py`, `src/rag/manifest.py`, `src/rag/sync.py`, `src/rag/sync_runtime.py`, `docs/ING-03.md`, `docs/relat_rio_de_fix_ing_04.md`, `docs/ING-05.md`, `docs/SIM-05.md` |
| **Decisão 4 · Dados, embeddings e recuperação** | `intfloat/multilingual-e5-small` (`query:`/`passage:`), alvo `256` tokens e overlap `32`; limites `8/4/2`; sanitização de casos com `Solution`. | **Substituído E5 por MiniLM** (`paraphrase-multilingual-MiniLM-L12-v2`, rev. `e8f8c211226b894fcb81acc59f3b34ba3efd5f42`, CPU, texto puro, **`128` tokens com especiais e overlap `0`**). Mantidos `html2text` (`ing-01-v2`), limites `8` candidatos / `4` trechos / `2` por fonte / `640` tokens, sanitização PII fail-closed, vínculo problema↔solução e separação `assigned_technicians` × `solution_registered_by`. | `src/rag/chunk_contract.py`, `preparation.py`, `case_preparation.py`, `embeddings.py`, `retrieval.py`, `case_retrieval.py`, `docs/ING-01.md`, `docs/ING-02.md`, `docs/RAG-03.md`, `docs/SIM-01..03.md` |
| **Decisão 5 · LangGraph e confirmação** | Grafo único orquestrando leitura e confirmação com checkpoints e proteção contra duplicação. | `create_agent` + `SqliteSaver` gerenciam a memória conversacional (`src/agent_core.py`), enquanto a confirmação usa um `StateGraph` dedicado enxuto (`Confirmation` em `src/actions/confirmation.py` com `interrupt()` e `Command(resume=...)`), aliado a `PendingActionStore` e `claim_action_execution` atômico em `action_executions`. | `src/agent_core.py`, `src/actions/confirmation.py`, `src/actions/execution.py`, `src/session_store.py`, `docs/RAG-01.md`, `docs/ACO-04.md` |
| **Decisão 6 · Consultas estruturadas** | Coleta paginada + filtros, datas, empates e contagens calculados em Python; fuso `America/Fortaleza`. | Mantida integralmente em `QueryService` (`query_detail`, `query_list`, `query_statistics`). Conjuntos `abertos` (1–4), `não fechados` (1–5), `solucionados` (5), `fechados` (6); eventos `date`, `date_solve`, `date_close`; `leaders` preserva todos os empatados; perguntas de estado histórico passado não reconstrutível retornam `routes=[]`. | `src/query/*`, `src/model/gemini_adapter.py`, `docs/CON-01..05.md` |
| **Decisão 7 · Validação, front e 10×** | Front obrigatório, SQLite, testes em 3 níveis sem depender de LLM na suíte automatizada, `OPT-01` (10×) opcional. | Mantida integralmente. Frontend React obrigatório (`lumora-frontend`), `858` testes automatizados determinísticos, scripts de integração GLPI/MiniLM separados, `FIN-01` documentada e `OPT-01` registrado honestamente como opcional não executado. | `README.md`, `docs/FIN-01.md`, `docs/FIN-02.md`, `docs/ACO-01.md` |

---

## 5. Explicação técnica da recuperação e dos controles (Rubrica — peso 30)

Esta seção consolida os mecanismos que todas as duplas devem demonstrar na apresentação para explicar **como a recuperação seleciona um subconjunto antes da geração**, **onde ficam os controles** e **por que o agente continua funcionando se o corpus crescer 10×**.

### 5.1. Parâmetros configurados vs. medições reais

| Etapa | Parâmetro / Regra no código | Origem (Decisão vs. Medição) | Onde está implementado / medido |
| --- | --- | --- | --- |
| **Limpeza HTML** | `html2text` (`body_width=0`), versão `ing-01-v2`, com suporte a `<ol start>`, `<li value>` e `<ol reversed>`. | Decisão de contrato validada por 55 testes determinísticos. | `src/rag/preparation.py`, `test/test_ingestion_preparation.py` |
| **Tokenização e chunking** | Máximo de **`128` tokens reais** do tokenizer MiniLM (`add_special_tokens=True, truncation=False`), **overlap `0`**, divisão por linha → palavra → caractere, sem perder cauda. | Restrição física do `sentence_bert_config.json` do MiniLM (`max_seq_length=128`, menor que o `512` isolado do tokenizer e que o `256/32` do antigo E5). | `src/rag/chunk_contract.py` (`MINILM_MAX_TOKENS = 128`), `src/rag/embeddings.py` |
| **Embeddings** | `paraphrase-multilingual-MiniLM-L12-v2` (rev. `e8f8c211226b894fcb81acc59f3b34ba3efd5f42`), CPU, texto puro, `float32`, `384` dims, norma L2 = `1.0`. | Medido em CPU no laboratório: `40` artigos → `82` chunks (`~12,36s` prep+encode na `ING-02`; `~20,31s` sync completo na `FIN-01`); `218` casos → `218` chunks (`~30,12s` a `53,62s` conforme hardware). | `src/rag/embeddings.py`, `docs/ING-02.md`, `docs/SIM-01.md`, `docs/FIN-01.md` |
| **Seleção top-k e diversidade** | `candidates_per_collection = 8`, `max_chunks = 4`, `max_chunks_per_source = 2`, deduplicação textual intra-fonte e complemento `same_source_support` / `_bundle_has_solution`. | Decisão 4 mantida na Alternativa C; validada em `60` testes de contrato (`RAG-03`) e `9` testes de casos (`SIM-01`). | `src/rag/retrieval.py` (`RetrievalConfig`), `src/rag/case_retrieval.py` |
| **Limiar de cosseno** | `min_similarity = 0.45` (`threshold_provisional = True`). | **Provisório, avaliado empiricamente na `RAG-02`** (varredura `0.20..0.80` sobre os 40 artigos reais): `0.45` obteve `10/10` na calibração (`2/4` falsas evidências) e `9/10` no holdout (`1/4`); `0.53` zerou falsas evidências na calibração (`9/10`), mas caiu para `6/10` no holdout (`1/4`); `0.56` zerou falsas evidências nos dois splits, mas derrubou recall para `6/10` e `5/10`. Logo, `0.45` foi mantido sem falsa promoção. | `src/rag/retrieval.py`, `docs/RAG-02-relatorio.md`, `docs/RAG-02-resultados.json` |
| **Orçamento de contexto RAG** | `context_max_tokens = 640` (contados pelo tokenizer MiniLM sobre a serialização exata de `context`, sem cortar trechos ao meio). | Decisão de contenção da `RAG-03`/`SIM-01`; medições reais ficaram entre `469` e `626` tokens em artigos (`RAG-03`) e `557` a `587` tokens em casos (`SIM-01`). | `src/rag/retrieval.py`, `src/rag/case_retrieval.py` |
| **Orçamento total do prompt LLM** | `RAG_MAX_PROMPT_TOKENS = 8192`, `max_evidence = 4`, `RAG_MAX_HISTORY_MESSAGES = 20`, estimativa conservadora `ceil(len(utf8_bytes) / 3)`. | Decisão de engenharia da `RAG-04` (independente de chamada externa); reduz o maior trecho apenas em fronteira de espaço se necessário, ou lança `PromptBudgetExceeded`. | `src/config.py`, `src/model/gemini_adapter.py`, `tests/test_model_adapter.py` |
| **Pós-validação de resposta** | `validate_answer` confere citações (`chunk_id` / referência) e especificidades (códigos, versões, `passo N`) contra `prompt_evidence`; `case_answer` exige correspondência literal da seção `Solução`. | Regra determinística eliminatória (`RAG-05` e `SIM-02`): resposta sem citação, com ID não recuperado ou solução truncada é bloqueada (`rejected` / `no_evidence`). | `src/rag/citation_validation.py`, `evidence_policy.py`, `case_answers.py` |

### 5.2. Onde ficam os controles antes e depois do Gemini

1. **Antes da busca (pré-filtro):**
   - `evidence_policy.detect_ambiguity` intercepta pedidos procedimentais ambíguos (ex.: VPN sem sistema operacional, senha sem informar se ainda há acesso, impressora sem tipo rede/USB) e devolve `ClarificationReply` **com zero buscas e zero fontes expostas**.
   - `AuthorizationService` valida a ferramenta (`search_articles` / `similar_cases`) e resolve o conjunto autorizado antes do produto matricial. Em `CaseRetrievalService.search`, quando há `ticket_id`, o chamado alvo é lido via `QueryService.detail` (respeitando ACL) e seu próprio ID é removido antes do ranking; cada candidato elegível tem sua `Timeline` conferida ao vivo contra o `projection_hash` da geração publicada (`SIM-05`), bloqueando imediatamente chamados reabertos, movidos à lixeira ou com solução editada mesmo antes de nova execução de `sync-cases`.
2. **Na montagem do prompt (`RAG-04`):**
   - Apenas os `≤ 4` trechos aprovados (já sanitizados de PII na `SIM-03` e projetados por perfil na `SIM-01`) entram em `GeminiAdapter._prepare_prompt`, marcados como dado não confiável (`conteúdo (dado não confiável)` / `trust="untrusted_data"`).
3. **Depois da geração (`RAG-05` e `SIM-02`):**
   - `finalize_answer` compara o texto gerado exclusivamente com `GenerationResult.prompt_evidence` (os trechos que efetivamente couberam no prompt, nunca o catálogo completo). Qualquer ID de artigo/chamado fora de `prompt_evidence` (`invalid_citation`), código/versão/passo sem lastro textual (`unsupported_specifics`) ou ausência de citação (`no_citation`) substitui a saída por recusa segura.

### 5.3. Separação entre busca textual e consulta numérica/estruturada

Perguntas como *"Quantos chamados estão abertos?"*, *"Qual categoria concentra mais chamados?"* ou *"Quem é o técnico do chamado 13?"* **não** podem ser respondidas por top-k vetorial nem enviando centenas de tickets para o LLM somar:
- `GeminiAdapter.plan_tools` classifica a intenção em JSON fechado (`routes` $\subseteq$ `{"articles", "cases", "structured"}`) usando `TOOL_CATALOG` (`src/query/catalog.py`).
- Os argumentos propostos passam pelos parsers estritos `DetailQuery`, `ListQuery` e `StatisticsQuery` (`src/query/contracts.py`); campos desconhecidos, períodos `> 366` dias ou datas sem `date_event` levantam `QueryContractError` antes de tocar no GLPI.
- `QueryService` coleta todas as páginas atuais do GLPI (`GLPICollection.complete == True`), filtra o escopo autorizado e calcula contagens, páginas e líderes empatados em Python. Em perguntas mistas (ex.: contagem atual de chamados de rede + procedimento de VPN), `RealChatBackend` executa os dois ramos independentemente, anexa fontes distintas (`source_type="structured"` com timestamp local e `source_type="article"` com `chunk_id`) e sinaliza falha parcial sem inventar o ramo faltante.

### 5.4. Por que o corpus não vai inteiro ao prompt e o que ocorre em crescimento 10×

No laboratório padrão (`seed/`), há **40 artigos (82 trechos)** e **218 casos elegíveis (218 trechos)** em 300 chamados. Embora um LLM moderno comporte esse volume bruto na janela de entrada, o pipeline implementado garante invariância do prompt ao tamanho do corpus:

| Dimensão | Corpus atual do laboratório (`1×`) | Projeção arquitetural para corpus `10×` | Comportamento do código entregue |
| --- | --- | --- | --- |
| **Volume indexado** | `82` chunks de artigos + `218` chunks de casos (`300` vetores × `384` `float32` ≈ `450 KiB`) | `~820` chunks de artigos + `~2.180` chunks de casos (`~3.000` vetores ≈ `4,39 MiB` em `vectors.npy`) | Matrizes contíguas `float32` carregadas por snapshot imutável (`LocalIndexStore.open_active`). |
| **Vetorizações por pergunta** | `0` documentos + `1` pergunta (`~50–90 ms` em CPU medidos na `ING-02`/`RAG-03`) | `0` documentos + **`1` pergunta** (`O(1)` no encoder) | Comprovado por teste espião (`tests/test_retrieval_contract.py`): `prepare_source` e `encode_chunks` lançam erro se chamados na leitura. |
| **Busca de similaridade** | Produto matricial `(N, 384) @ (384,)` sobre `N <= 218` | Produto matricial `(N, 384) @ (384,)` sobre `N ~ 2.180` (`~8,4 × 10^5` operações `float32` em NumPy/BLAS, `< 5 ms`) | Crescimento linear leve apenas na multiplicação matricial em RAM, sem rede. |
| **Trechos e tokens enviados ao Gemini** | Máximo **`4` trechos**, **`≤ 640` tokens** de evidência e **`≤ 8192` tokens** totais de prompt | Máximo **`4` trechos**, **`≤ 640` tokens** de evidência e **`≤ 8192` tokens** totais de prompt (**constante `O(1)`**) | `RetrievalConfig` (`8/4/2/640`) e `GeminiAdapter` (`max_evidence=4`, `max_prompt_tokens=8192`) independem de `N`. |
| **Gargalos conhecidos em `10×`** | `sync-cases` lê a `Timeline` dos candidatos solucionados (`~30–54 s`); `QueryService` pagina `12` páginas (`300` tickets) | `sync-cases` (~`2.180` Timelines na indexação offline) e `QueryService` (~`120` páginas HTTP por consulta estruturada) cresceriam linearmente em I/O HTTP | Identificados de forma transparente: `sync-cases` ocorre fora das mensagens; para `QueryService` em grande escala, a evolução natural é pré-filtrar via RSQL na API v2 (`docs/api-glpi-v2.md`). |

> **Declaração honesta sobre o `OPT-01`:** o experimento opcional `OPT-01` (construção e medição empírica de uma base separada com `10×` documentos fictícios distintos) **não foi executado** nesta entrega. A prova acima demonstra pelos contratos, testes e medições em `1×` que o tamanho do contexto enviado ao modelo é estritamente limitado por construção (`≤ 4` trechos / `640` tokens), mas **não substitui** um benchmark empírico `10×` caso a banca solicite métricas medidas em corpus expandido.

---

## 6. Contratos HTTP, persistência local e tratamento de erros

### 6.1. Endpoints HTTP do backend (`src/api/app.py`)

| Método e rota | Finalidade | Autenticação / Entrada | Saída / Garantias |
| --- | --- | --- | --- |
| `GET /api/health` | Saúde do processo ASGI e adaptador ativo (`mock` ou `real`). | Pública | `HealthResponse {status: "ok", adapter}` (`200`). Não implica Gemini ou índice saudáveis. |
| `GET /api/index/status` | Observabilidade somente leitura do índice de artigos (`ING-05`). | Pública | `IndexStatusResponse` com `state` (`available` \| `stale` \| `unavailable`), `active_generation`, contagens, timestamps, `source_api_status` e `error_code` sanitizado. |
| `GET /api/characters` | Lista personagens fictícios disponíveis para demonstração (`role="staff"` por padrão). | Pública | `CharactersResponse {characters: [{id, name}]}` resolvidos no GLPI (`CHAT_CHARACTER_SOURCE=glpi`) ou `fixtures`. |
| `POST /api/sessions` | Inicia sessão vinculada a um personagem validado e emite credencial. | `{character_id, role="staff"}` | `SessionInfo` (`201`) + cookie `HttpOnly` `rag01_session` (`SameSite=Lax`, `Path=/api`); grava apenas `sha256(token)` em `ui_sessions`. |
| `GET /api/sessions/{thread_id}` | Reidrata metadados da sessão, `pending_action` e `last_write_result` após recarga/reinício. | Cookie `rag01_session` correspondente ao `thread_id` | `SessionInfo` (`200`) ou `404 session_not_found` se cookie ausente/divergente. |
| `POST /api/sessions/{thread_id}/switch` | Troca personagem/papel, invalida ações pendentes, limpa contexto anterior e rotaciona cookie. | Cookie atual + `{character_id, role}` | Novo `SessionInfo` (`200`) + novo cookie `rag01_session`; revoga `pending`/`confirmed` anteriores. |
| `POST /api/sessions/{thread_id}/messages` | Envia turno de conversa ou rascunho explícito de escrita (`abrir chamado:` / `adicionar acompanhamento:`). | Cookie `rag01_session` + `{text}` (`1..4000` chars) | `MessageResponse {thread_id, reply}` onde `reply.type` $\in$ `{"text", "clarification", "preview", "write_result"}`. Nunca confirma escrita. |
| `POST /api/sessions/{thread_id}/decisions` | Confirma (`yes`), cancela (`no`) ou edita (`edit`) a versão exata da prévia pendente. | Cookie `rag01_session` + `{action_id, version, decision, text?}` | `MessageResponse {thread_id, reply}` (`write_result`, nova `preview` versionada ou `clarification`). |

### 6.2. Organização do armazenamento local (`data/`)

Os vetores **não** ficam no SQLite e os estados transacionais **não** ficam no índice vetorial:

| Caminho em `data/` | Tecnologia | Conteúdo e papel |
| --- | --- | --- |
| `data/index/article/` e `data/index/case/` | `LocalIndexStore` (`ing-03-v1`) + `manifest.py` | Ponteiro atômico `ACTIVE`, `sync_manifest.json` e pastas imutáveis `gen-<20d>-<6hex>/` com `vectors.npy` (`float32`, sem pickle), `catalog.json` e `manifest.json` (hashes SHA-256). |
| `data/article_sync_runs.sqlite3` e `data/case_sync_runs.sqlite3` | SQLite (`SyncRunLedger`) | Histórico operacional de tentativas (`running`, `published`, `no_changes`, `failed`), durações, gerações, estado da API de origem e tipo de erro sanitizado. |
| `data/article_sync.lock.sqlite3` e `data/case_sync.lock.sqlite3` | SQLite (`SyncProcessLock`) | Exclusão mútua entre processos (`BEGIN IMMEDIATE`) para impedir corrida entre startup do Uvicorn e comandos CLI manuais. |
| `data/agent_state.sqlite3` | SQLite (`session_store.py` + `SqliteSaver`) | Tabelas `ui_sessions` (vínculo `thread_id`, `character_id`, `role`, `session_token_hash`, `pending_action`, `last_write_result`), `action_executions` (ciclo `pending → confirmed → executing → succeeded/partial/uncertain/cancelled` + recibo `ticket_id`) e tabelas internas de checkpoint do LangGraph. |
| `data/agent_state.sqlite3.confirmation-locks/` | `filelock` (`00.lock`..`ff.lock`) | Serialização local por faixa SHA-256 do cursor do subgrafo `Confirmation` entre conexões/processos na mesma máquina. |

### 6.3. Tratamento de erros, recusas honestas e consistência externa (Rubrica — peso 15)

| Situação | Onde é detectada | Resposta / Estado produzido | Garantia de segurança |
| --- | --- | --- | --- |
| **Base não cobre o assunto** (ex.: férias, home office, licença ERP) | `PublishedRetrieval` / `CaseRetrievalService` + `evidence_policy` | `TextReply` com `answer_status="no_evidence"`, `sources=[]` | Recusa explícita; distingue falta de evidência de falha técnica. |
| **Índice ausente, corrompido ou incompatível** | `LocalIndexStore` (`CorpusUnavailable`, `IndexCorrupt`, `IncompatibleConfig`) | `TextReply` com `answer_status="index_unavailable"`, `sources=[]` | Nunca mascara falha de índice como *"não encontrei artigos"*. |
| **Modelo cita fonte não recuperada ou código/passo sem suporte** | `citation_validation.validate_answer` / `case_answers.case_answer` | Saída do LLM descartada (`rejected` → mensagem fechada de insuficiência, `sources=[]`) | Impede citação inventada (critério eliminatório da Sprint 1 / 15 pts na apresentação). |
| **Token OAuth2 GLPI expirado (`HTTP 401`)** | `GLPIClient._secure_request` + `auth.renovar_token` | Renova o Bearer uma vez via `refresh_token` (ou novo login) e repete a requisição autorizada | Transparente para leituras; se a renovação falhar, propaga erro controlado sem fabricar dados. |
| **Paginação `HTTP 200`/`206` ou perda de página** | `GLPIClient.search_all` + `AuthorizationService` + `QueryService` | Aceita `200` e `206` conferindo `Content-Range` e total; divergência ou erro aborta com `status="query_failed"`, `data=None`, `complete=False` | Nunca apresenta contagem parcial como se fosse o total do GLPI. |
| **Alvo inexistente, na lixeira ou fora do escopo** | `AuthorizationService` / `QueryService.detail` | `AccessDenied` / `status="access_denied"` com mensagem uniforme (`"Recurso indisponível."`) | Impede enumeração de IDs restritos e leitura de `Timeline` de alvos negados. |
| **Indisponibilidade, timeout ou cota (`429`) do Gemini** | `GeminiAdapter._provider_error` → `RealChatBackend._model_error` | `HTTP 503` com códigos estáveis `model_not_configured`, `model_timeout`, `model_rate_limited` ou `model_unavailable` (ou aviso parcial se outro ramo de pergunta mista teve sucesso) | Não vaza chave, URL nem payload bruto do provedor; modo `CHAT_RESPONSE_MODE=excerpts` permite operar recuperação sem LLM. |
| **Ticket criado, mas falha ao vincular `requester`** | `GLPIClient.open_ticket` (`TicketRequesterAssignError`) → `execute_once` | `WriteResultReply` com `status="partial"` e `ticket_id` preservado (gravado antes do vínculo via `save_ticket_receipt`) | Nunca recria o ticket nem anuncia sucesso completo. |
| **Queda de rede, resposta sem ID ou reinício durante `executing`** | `GLPITicketUnconfirmedError` / `GLPIWriteOutcomeUnknownError` / `recorded()` | `WriteResultReply` com `status="uncertain"` (preservando `ticket_id` se o recibo já existia); novas confirmações devolvem o mesmo registro sem novo POST | Bloqueia duplicação automática e instrui conferência manual no GLPI. |

---

## 7. Matriz de rastreabilidade por área e nível de evidência

Legenda dos níveis de validação:
- **Nível 1 (Simulado / Determinístico):** `pytest` local sem GLPI real e sem chamadas à API Gemini (`858` testes na suíte atual).
- **Nível 2 (Integração Real — GLPI 11.0.8 e/ou MiniLM CPU, sem Gemini):** scripts e ensaios contra os contêineres reais do laboratório e/ou pesos reais da revisão fixa do MiniLM.
- **Nível 3 (Ensaio Completo — Gemini real + GLPI real + UI React):** validação ponta a ponta com provedor LLM externo ativo.

| Área / Tasks | Módulos principais (`src/`) | Testes automatizados (Nível 1) | Integração real GLPI / MiniLM (Nível 2) | Ensaio Gemini / Frontend (Nível 3) e documentação |
| --- | --- | --- | --- | --- |
| **01 · Integração GLPI** (`GLPI-01..05`) | `src/config.py`, `src/glpi_integration/auth.py`, `GLPI_Client.py`, `src/rag/article_source.py` | `test/test_config.py`, `test_contracts.py`, `test_glpi_auth_client.py`, `test_glpi_pagination.py`, `test_article_source.py`, `test_diagnostic.py` | `scripts/coletar_dados.py --glpi-version 11.0.8` executado no GLPI real (`300` tickets, `6` categorias, `21` usuários, `40` artigos) + falha controlada de conexão. | Não usa Gemini. Evidência em `README.md` e `docs/diagnostico-glpi.md`. |
| **02 · Sessões, Acesso e UI** (`SES-01/02`, `AUTH-01`, `UI-01/02`, `EST-01`) | `src/sessions.py`, `src/session_store.py`, `src/authorization/*`, `src/api/app.py`, `schemas.py`, `mock_backend.py` | `test/test_sessions.py`, `test_authorization.py`, `test_sqlite_state.py`, `tests/test_api_contract.py`, `test_ui02_contract.py` | `scripts/verificar_sessoes.py` validou técnicos reais `7` e `8` no GLPI (`docs/SES-01.md`); `lumora-frontend` validado com `npm test` e `npm run build` (`docs/FIN-01.md`). | UI integrada ao backend real na `RAG-01`/`ACO-01`/`FIN-01`; docs em `docs/SES-01.md`, `docs/AUTH-01.md`, `docs/ui-01-contrato-front-backend.md`, `docs/UI-02.md`, `docs/Conclusao_task_EST-01.md`. |
| **03 · Ingestão e Índice Local** (`ING-01..05`) | `src/rag/chunk_contract.py`, `preparation.py`, `embeddings.py`, `corpus.py`, `local_index.py`, `manifest.py`, `sync.py`, `sync_runtime.py`, `src/main.py` | `test/test_ingestion_preparation.py`, `test_embeddings.py`, `test_delta_sync.py`, `test/integration/test_sync_publication.py`, `tests/integration/test_local_index.py`, `test_sync_startup.py`, `tests/test_main_sync.py` | `scripts/verificar_embeddings.py --glpi` e `python -m src.main sync` publicaram `40` artigos / `82` chunks reais em CPU (`docs/ING-02-validacao.json`, `docs/FIN-01.md`). | Não usa Gemini. Docs em `docs/ING-01.md`, `docs/ING-02.md`, `docs/ING-03.md`, `docs/relat_rio_de_fix_ing_04.md`, `docs/ING-05.md`. |
| **04 · RAG de Artigos e Política** (`RAG-01..05`) | `src/rag/retrieval.py`, `citation_validation.py`, `evidence_policy.py`, `src/model/gemini_adapter.py`, `src/agent_core.py`, `src/api/real_backend.py` | `tests/test_retrieval_contract.py`, `test_article_retrieval.py`, `test_model_adapter.py`, `test_citation_validation.py`, `test_evidence_policy.py`, `test_rag_graph.py`, `tests/integration/test_rag05_flow.py`, `test_graph_resume.py` | `scripts/verificar_recuperacao.py --glpi` (`docs/RAG-03-validacao.json`), calibração `scripts/avaliar_recuperacao_rag02.py` (`docs/RAG-02-resultados.json`) e UI real em modo `excerpts` (`docs/FIN-01.md`). | Jornada completa com Gemini real na UI teve bloqueio externo `HTTP 503/504` do provedor em `08/12/2026` registrado em `docs/FIN-01.md` (reexecução prevista em `FIN-01`/`FIN-04`). Docs em `docs/RAG-01.md`, `docs/RAG-02-relatorio.md`, `docs/RAG-03.md`, `docs/RAG-04.md`, `docs/RAG-05-validacao-citacoes.md`. |
| **05 · Consultas Estruturadas e Roteamento** (`CON-01..05`) | `src/query/catalog.py`, `contracts.py`, `status.py`, `dates.py`, `resolver.py`, `service.py`, `src/model/gemini_adapter.py`, `src/api/real_backend.py` | `test/test_query_contracts.py`, `test_con02_routing.py`, `tests/test_query_dates.py`, `test_ticket_statistics.py`, `test_ticket_details.py`, `test_ticket_listing.py`, `test_queries.py`, `test_query_permissions.py` | `scripts/validar_con04.py` e `scripts/validar_con03.py --mode glpi` aprovados contra os `300` chamados reais do GLPI 11.0.8 com oráculo independente. | `scripts/validar_con03.py --mode gemini` disponível para ensaio com chave válida (`docs/CON-01..05.md`, `docs/relat_rio_de_fix_con_02.md`). |
| **06 · Casos Semelhantes Solucionados** (`SIM-01..05`) | `src/rag/case_preparation.py`, `case_retrieval.py`, `case_answers.py`, `sync_runtime.py` (`sync-cases`) | `tests/test_case_preparation.py`, `test_case_retrieval.py`, `test_case_projection.py`, `test_case_answers.py`, `test/test_case_security.py`, `test_case_index.py`, `tests/integration/test_case_sync.py` | `scripts/validar_sim03.py`, `scripts/validar_sim01.py` e `python -m src.main sync-cases` publicaram e consultaram `218` casos / `218` chunks reais no GLPI + MiniLM CPU (`Q14`, `Q15`, `Q16` excluindo `#7`). | UI validada com Brave headless e gerador injetado na `SIM-02`; geração com Gemini real aguarda rodada integrada da `FIN-04` (`docs/SIM-01..05.md`, `docs/sim-04-registro-de-validacao.md`). |
| **07 · Escrita Confirmada e Retomada** (`ACO-01..05`) | `src/actions/preparation.py`, `pending.py`, `decision_text.py`, `confirmation.py`, `execution.py`, `src/glpi_integration/GLPI_Client.py` | `test/test_action_preview.py`, `tests/test_confirmation_graph.py`, `test_execution_registry.py`, `test_open_ticket.py`, `test_public_followup.py`, `test_write_guards.py`, `tests/integration/test_write_resume.py` | `scripts/verificar_aco02.py` e demonstração real via React/Playwright na `ACO-01` criaram ticket `#301` (`requester=12`, `fabio.andrade`) e followup público `#552` (`is_private=false`) no GLPI real. | Preparação e confirmação de escrita independem do Gemini por projeto (`docs/ACO-01..05.md`). |
| **08 · Validação Final e Apresentação** (`FIN-01..05`) | Consolidação transversal (`README.md`, `scripts/verify_environment.py`, `scripts/avaliar_fin02.py`, `docs/FIN-*.md`) | `tests/test_fin02_integrated.py` (`34/34` cenários com MiniLM real + fixtures + gerador determinístico) e `tests/test_fin03_traceability.py` (aderência documentação ↔ código). | `FIN-01` validou instalação limpa, `sync` e `sync-cases` na Máquina 1 (Linux) e ambiente Windows sincronizado nesta `FIN-03` (`verify_environment.py` OK). | Pendentes para encerramento da Área 08: registro formal da 2ª máquina (`FIN-01`), reexecução das jornadas Gemini na UI (`FIN-01`/`FIN-04`) e fechamento de versão (`FIN-05`). |

---

## 8. Limites conhecidos e fronteira declarada do MVP

1. **Seleção de `staff` é identidade simulada de laboratório:** escolher um técnico na interface vincula a sessão a um usuário fictício real do GLPI (`/Administration/User`) sob cookie `HttpOnly`, mas não implementa login individual com senha do técnico; o backend opera com a credencial OAuth2 do laboratório.
2. **Sem garantia de `exactly-once` externo no GLPI:** `SqliteSaver`, `PendingActionStore` e `claim_action_execution` impedem que o backend envie dois POSTs para a mesma `action_id`/`version`, mas não formam uma transação atômica distribuída com o MariaDB do GLPI. Falhas após a criação do chamado produzem `partial` (preservando `ticket_id`) e falhas de rede/resposta inconclusiva produzem `uncertain`, exigindo conferência manual antes de nova ação (e **conferência renovada de contagens estruturadas** na apresentação após testes de escrita, pois o total de chamados do laboratório aumenta).
3. **Entrada determinística para preparação de escritas:** `open_ticket` e `add_public_followup` são iniciadas pelos prefixos explícitos `abrir chamado: {...}` e `adicionar acompanhamento: {...}` (`src/api/real_backend.py`); o planejador `plan_tools` roteia apenas leituras (`articles`, `cases`, `structured`), impedindo que o LLM dispare rascunhos de escrita espontaneamente.
4. **Retomada após recarregar navegador:** `GET /api/sessions/{thread_id}` restaura identidade, `pending_action` e `last_write_result` a partir do SQLite, enquanto o histórico conversacional permanece no `SqliteSaver` do servidor para os turnos seguintes (a API atual não reenvia a transcrição completa de mensagens passadas ao recarregar a página).
5. **Extensões e experimento `10×`:** `EXT-01..04` (`update_ticket`, `assign_technician`, `add_solution`, `add_private_followup`) e `ranking_global` estão bloqueadas em `BLOCKED_TOOLS`. O experimento opcional `OPT-01` (`10×`) não foi executado e não é usado como gate interno de conclusão do MVP, mantendo-se documentada a justificativa arquitetural da seção 5.4.
6. **Documentos históricos preservados no repositório:** `docs/justificativa-arquitetura.md` e `docs/armazenamento-indice.md` contêm seções de etapas anteriores à Alternativa C (busca híbrida sem frameworks e protótipo `data/indice.sqlite3`), devidamente sinalizadas no cabeçalho para não serem confundidas com a implementação vigente (`LocalIndexStore` + LangChain/LangGraph).

---

## 9. Evidência de validação desta entrega (`FIN-03`)

- **Branch:** `docs/fin-03-arquitetura-rastreabilidade` (baseada em `dev_v2` @ `16c799e`).
- **Ambiente verificado (Windows, CPython `3.14.3`):**
  - `python scripts/verify_environment.py` → `Ambiente validado: versões e imports presentes.` (`18/18` pacotes e imports fixados conferidos).
  - `python -m pip check` → `No broken requirements found.`
- **Testes automatizados (Nível 1 + MiniLM offline da `FIN-02`, sem GLPI real e sem chamadas à API Gemini):**
  - `python -m pytest -q tests/test_fin03_traceability.py` → **`4 passed` (`1.00s`)**; valida automaticamente que todos os módulos, endpoints FastAPI, constantes (`MINILM_MODEL`, `MINILM_REVISION`, `MINILM_MAX_TOKENS=128`, `dimension=384`, `RetrievalConfig` `8/4/2/640/0.45`, `RAG_MAX_PROMPT_TOKENS=8192`, `BLOCKED_TOOLS`, `DISABLED_TOOLS`, tabelas SQLite `ui_sessions` e `action_executions`) e documentos referenciados neste arquivo coincidem com o código entregue.
  - `python -m pytest -q test tests` → **`862 passed, 19 subtests passed` (`50.17s`, `0` falhas e `0` skips)**.
  - `git diff --check` → sem erros de formatação.
- **Classificação:** consolidação arquitetural e teste automatizado de rastreabilidade estática/contratual (Nível 1); não substitui os ensaios de navegador + Gemini real da `FIN-04` nem a validação da 2ª máquina da `FIN-01`.
