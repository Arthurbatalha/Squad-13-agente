# SIM-01 | Recuperação semântica e projeção de casos solucionados

A SIM-01 implementa a busca semântica sobre o índice local publicado da coleção `case` (`LocalIndexStore` + MiniLM local em CPU, entregue pela `ING-02`, `ING-03` e `SIM-05`), aceitando descrição técnica ou ID de chamado e projetando os complementos permitidos antes do envio ao Gemini, alinhada à **Alternativa C** (`staff`, sem Chroma/E5 e sem alterações em `lab/` ou `seed/`).

## Arquivos entregues

- `src/rag/case_retrieval.py`:
  - `CaseRetrievalService`: busca na geração ativa da coleção `case` por `description` ou `ticket_id` (ou ambos), autorizando e lendo o chamado alvo via `QueryService.detail` (`CON-05`) antes de montar a consulta e excluindo o próprio `ticket_id` antes do ranking.
  - Limites da Decisão 4 / Alternativa C: `candidates_per_collection=8`, `max_chunks=4`, `max_chunks_per_source=2`, `context_max_tokens=640` e `min_similarity=0.45`, com verificação ao vivo de elegibilidade e `projection_hash` (`SIM-05`).
  - Preservação do vínculo problema↔solução (`_bundle_has_solution`): em casos divididos em múltiplos trechos, exige a presença do trecho complementar de solução da mesma fonte dentro dos limites configurados; problemas isolados sem solução vinculada não entram no retorno.
  - `project_case_hit(...)` e `render_case_context(...)`: projeção controlada antes do Gemini (`trust="untrusted_data"`), separando datas da solução dos metadados de geração/sincronização do índice e mantendo `original_access_granted=False`.
  - `build_case_retrieval(...)`: fábrica de composição sobre `INDEX_DIR` / `case_sync_runs.sqlite3` sem I/O ou carga de pesos no construtor.
- `tests/test_case_retrieval.py`: testes automatizados determinísticos de busca por descrição, busca por `ticket_id` (aberto e fechado) com exclusão do alvo, ranking por conteúdo semântico vs categoria, limites `8/4/2`, orçamento de contexto, vínculo problema↔solução multi-chunk, conjunto permitido vazio, mutação remota (`projection_hash`), índice não publicado/corrompido e ferramenta desabilitada.
- `tests/test_case_projection.py`: testes automatizados de projeção antes do Gemini para `staff` e proteção defensiva para `client` em casos de terceiros, separação estrita `assigned_technicians` vs `solution_registered_by` (`glpi`), omissão de acompanhamentos privados/dados extras de usuários e não concessão de acesso ao original.
- `scripts/validar_sim01.py`: script somente leitura de avaliação com GLPI 11.0.8 real e pesos locais reais do MiniLM em CPU em diretório temporário.

## Regras de projeção e acesso

- **Perspectiva `staff` (escopo vigente da Alternativa C):** entrega `solution_created_at` (`Solution.date_creation`), `solution_updated_at` (`Solution.date_mod`), `assigned_technicians` (`team[].role == "assigned"` e `type == "User"`, apenas `id` e `name`), `solution_registered_by` (`Solution.user`, preservando `"glpi"` sem inferir autor pelo técnico nem executor real) e `category`.
- **Defesa em profundidade para `client` (Decisão 4):** em casos compartilhados de terceiros, `project_case_hit` e `render_case_context` mantêm apenas o núcleo técnico preparado e `solution_updated_at`, omitindo `solution_created_at`, `assigned_technicians`, `solution_registered_by` e `category`.
- **Fronteira de autorização:** nenhum acompanhamento privado, `requester`, `realname`, `firstname`, `display_name` ou `href` entra no retorno ou no `context` enviado ao modelo; referenciar um caso semelhante nunca concede acesso ao chamado original (`CON-05`).

## Evidências por nível de validação

Commit base verificado: `e81b041` · Ambiente: Python `3.14.3` · Modelo de embeddings: `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (revisão `e8f8c211226b894fcb81acc59f3b34ba3efd5f42`, CPU, `float32`, norma L2). O Gemini não participa desta task (a geração de sugestões fundamentadas pertence à `SIM-02`).

### 1. Testes automatizados simulados (sem GLPI real e sem LLM)

```bash
python -m pytest -q tests/test_case_retrieval.py tests/test_case_projection.py
python -m pytest -q test tests
python -m compileall -q src/rag/case_retrieval.py tests/test_case_retrieval.py tests/test_case_projection.py scripts/validar_sim01.py
```

- `tests/test_case_retrieval.py` + `tests/test_case_projection.py`: **9 passed** (1.93s).
- Suíte completa do repositório (`python -m pytest -q test tests`): **699 passed** (60.35s, 0 falhas).
- `compileall`: passou sem erros.

### 2. Integração real com GLPI 11.0.8 + MiniLM real em CPU (sem LLM)

```bash
python -m scripts.validar_sim01
```

- Referência UTC do ensaio: `2026-11-30T04:04:55.094170+00:00` (índice temporário via `TemporaryDirectory`, sem alterar `lab/`, `seed/` ou `data/`).
- Publicação real em CPU: **218 casos elegíveis / 218 chunks** publicados em `30.12s` (carga local do MiniLM: `18013.4ms`).
- Resultados observados com `min_similarity=0.45` e `context_max_tokens=640`:

| Cenário | Entrada | Status | Tempo (CPU) | Tokens de contexto | Casos selecionados (`#source_id`, categoria, score, `solution_id`) |
| --- | --- | --- | --- | --- | --- |
| Q14 — VPN cai após segundos | `description` | `evidence` | `270.1ms` | `582 / 640` | `#117` (Rede e Conectividade, `0.7621`, `sol=84`), `#286` (Rede e Conectividade, `0.7361`, `sol=206`) |
| Q15 — Papel atolando na impressora | `description` | `evidence` | `274.3ms` | `557 / 640` | `#202` (Impressão, `0.6416`, `sol=142`), `#105` (Impressão, `0.6416`, `sol=76`) |
| Q16 — Parecidos com o chamado 7 | `ticket_id=7` | `evidence` | `410.8ms` | `564 / 640` | `#152` (Impressão, `0.7462`, `sol=110`), `#250` (Impressão, `0.7322`, `sol=180`) — ID `7` excluído |
| Variação semântica (túnel remoto sem citar "VPN") | `description` | `evidence` | `281.6ms` | `587 / 640` | `#34` (Rede e Conectividade, `0.5014`, `sol=23`), `#226` (Rede e Conectividade, `0.5014`, `sol=160`) |
| Fora do domínio (solicitação de férias) | `description` | `no_evidence` | `264.2ms` | `0 / 640` | `[]` (`insufficient_evidence`, abaixo do limiar `0.45`) |
