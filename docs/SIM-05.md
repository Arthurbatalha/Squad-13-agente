# SIM-05 — Publicação de casos técnicos solucionados

A partir da raiz, com o ambiente Python do projeto e as credenciais GLPI configuradas, execute:

```bash
.venv/bin/python -m src.main sync-cases
```

O comando imprime o resumo operacional em JSON e retorna 1 em falha. Para artigos o comando continua sendo `python -m src.main sync`. O startup da ING-05 atualiza artigos. A publicação de casos é manual. Mensagens consultam as gerações publicadas por meio de `build_published_retrieval` e não acionam coleta integral nem reconstrução.

## Coleções e leitura

Cada coleção possui seu próprio diretório em `data/index/{article,case}/`, com `ACTIVE`, `sync_manifest.json` e diretórios imutáveis `gen-*` contendo manifesto, catálogo e matriz. Os bancos operacionais ficam em `data/{article,case}_sync_runs.sqlite3` e os locks entre processos em `data/{article,case}_sync.lock.sqlite3`. No reinício a recuperação abre o ponteiro de cada coleção. Consulte `collections.case` no resultado para identificar a geração efetivamente lida e o estado da atualização.

O cliente comum coleta os tickets paginados e consulta a Timeline dos candidatos pela SIM-03. Status 5/6, lixeira explicitamente falsa, solução válida e sanitização são obrigatórios. Reabertura, exclusão e ausência confirmada de solução retiram o ticket. Uma página incompleta, identidade duplicada, solução malformada ou verificação de sanitização inconclusiva interrompem a publicação. O ledger registra o tipo do erro. A atribuição de pessoas e a Timeline bruta não fazem parte do catálogo.

Cada trecho contém problema e solução juntos enquanto couberem em 128 tokens, incluindo os especiais. Trechos separados compartilham source_id, solution_id e projection_hash. O SHA-256 cobre a projeção técnica sanitizada (ID do chamado, título, problema, solução), identidade, status e datas da solução selecionada e versão da sanitização. Esse valor integra a assinatura da ING-04 juntamente com os IDs e conteúdos dos trechos. Trocar a solução por outra de texto idêntico muda a geração e permite reaproveitar o vetor. O reuso exige mesma configuração MiniLM, versão de preparação, chunk_id e texto efetivamente codificado.

Antes do ranking, a recuperação verifica ferramenta, escopo e acesso ao original. Na mesma leitura da Timeline, recalcula a projeção e compara com o hash da geração capturada. Um caso alterado, revogado, ilegível ou sem vínculo verificável fica fora do resultado mesmo quando a última atualização falhou.

## Evidências

Base `f6e90f8`. Testes com GLPI sintético, encoder espião e stores reais em diretório temporário:

```bash
python -m pytest -q tests/test_case_preparation.py test/integration/test_sync_publication.py tests/integration/test_local_index.py tests/test_retrieval_contract.py
python -m pytest -q tests/integration/test_case_sync.py
python -m pytest -q test tests
```

Base inicial: 115 passaram. Teste novo: 1 passou. A fixture exerce edição sem alteração de date_mod, troca de ID com texto idêntico, remoção, bloqueio de conteúdo sensível, falha antes da ativação, artigo publicado durante indisponibilidade da Timeline e leitura das gerações reabertas.

Ensaio MiniLM real em CPU, com os pesos locais da revisão `e8f8c211226b894fcb81acc59f3b34ba3efd5f42`, float32 normalizado com 384 dimensões: duas fontes sintéticas elegíveis geraram dois trechos, uma terceira sem solução foi excluída. Reprodução em índice temporário:

```bash
HF_HUB_OFFLINE=1 .venv/bin/python - <<'PY'
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
from src.rag.embeddings import EmbeddingService
from src.rag.sync_runtime import build_case_sync_coordinator

fixture = run_path("tests/integration/test_case_sync.py")["FixtureGLPI"]
with TemporaryDirectory() as tmp:
    job = build_case_sync_coordinator(Path(tmp) / "index", fixture,
                                      EmbeddingService(local_files_only=True))
    print(job.run("manual"))
PY
```

O primeiro ensaio real encontrou `ConnectionRefusedError` (errno 111) durante a autenticação. Os contêineres existentes do MariaDB e do GLPI estavam parados. A partir da raiz, o comando `docker compose -f lab/docker-compose.yml start` iniciou ambos com os volumes existentes.

Após a recuperação, o cliente comum leu o laboratório em localhost:8080. A publicação em índice temporário com MiniLM real em CPU terminou com status `published`, 218 fontes e 218 trechos. Para reproduzir o ensaio acima com o cliente real, substitua a construção de job por `job = build_case_sync_coordinator(Path(tmp) / "index", encoder=EmbeddingService(local_files_only=True))`. Edições e remoções foram exercitadas com fixtures. Não houve ensaio Gemini.

Com o laboratório ativo, `python -m pytest -q tests/integration/test_case_sync.py` passou em 0,79 s e `HF_HUB_OFFLINE=1 python -m pytest -q test tests` terminou com **690 testes aprovados em 34,72 s**, sem falhas ou skips. A revisão de outra dupla está pendente.
