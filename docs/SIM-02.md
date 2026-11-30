# SIM-02 — Soluções registradas no chat

Base de integração: `dev_v2`, commit `f4972ce`. No backend real, a CON-02 propõe a rota `cases`. O servidor usa `case_query` e o Principal da sessão para consultar a SIM-01. Para um chamado alvo, a SIM-01 verifica acesso pelo detalhe autorizado e exclui o próprio ID do ranking. O índice e o modelo são compartilhados entre mensagens. A publicação continua sendo uma operação manual da SIM-05.

## Como a resposta é formada

1. A SIM-01 seleciona até quatro trechos autorizados, com até dois por fonte e 640 tokens de contexto por padrão. Confere a elegibilidade e a assinatura contra a Timeline atual. O limiar de similaridade é provisório.
2. A SIM-02 exige um trecho selecionado que contenha a seção Solução e a solução integral da projeção atual, com o mesmo ID de solução. O problema pode ocupar outro trecho. Quando o procedimento fica fragmentado sem uma seção completa ou o complemento não cabe, o resultado é insuficiente. Essa regra conservadora pode recusar soluções longas.
3. O adaptador RAG-04 recebe os trechos como dados. O Gemini seleciona pares de chunk_id e transcrição da solução em JSON. O servidor confere cada par com o caso, com o catálogo e com o prompt_evidence efetivamente enviado. A RAG-05 verifica as citações e especificidades. Remover ou truncar a solução invalida a sugestão. O texto apresentado vem da projeção validada. O modelo não define IDs públicos, datas, permissões ou autoria.
4. A resposta descreve o problema e a solução registrada, incluindo software e versão quando presentes nesses textos, e orienta a comparar o ambiente antes de aplicar. Se o problema integral não entrou no prompt, usa o título. Perguntas ambíguas podem pedir esclarecimento. Em perguntas mistas, cada ramo tem suas próprias fontes e a resposta identifica falhas parciais.

## Contrato para lumora-frontend

A rota continua sendo `POST /api/sessions/{thread_id}/messages`, com o cookie da sessão e corpo `{"text":"Estou com papel atolando na impressora. Como isso foi resolvido antes?"}`. Uma resposta de texto traz, por fonte utilizada, `source_type="case"`, `source_id` textual, `title`, `chunk_id`, `reference` no formato `/Assistance/Ticket/ID` e `excerpt` com a solução registrada. A referência textual identifica o registro. O acesso ao original exige autorização própria.

As datas aparecem rotuladas no texto. Criação e edição da solução vêm da Timeline. A data de criação da geração vem do manifesto do índice. Técnicos atribuídos e autor do registro são identificados separadamente, sem inferir executor. Staff vê a projeção da SIM-01. Em testes defensivos, o client só vê os complementos previstos naquela projeção (para terceiro, apenas a data de edição). A UI continua com seleção de técnicos.

`clarification` pede a informação faltante. Uma resposta `no_evidence` distingue no texto restrição e insuficiência. Falta de índice retorna `index_unavailable`. Falha isolada do Gemini usa o erro de provedor da API. Com outro ramo bem-sucedido, a resposta mantém `answered`, exibe o resultado válido e descreve a limitação.

## Roteiro de demonstração

Na raiz, com as dependências instaladas e o ambiente virtual ativo:

```bash
docker compose -f lab/docker-compose.yml start
python -m src.main sync-cases
CHAT_BACKEND=real CHAT_RESPONSE_MODE=gemini CHAT_CHARACTER_SOURCE=glpi python -m uvicorn src.api.app:app --port 8000
```

Configure a chave Gemini apenas no backend. Na raiz do frontend, execute `VITE_API_PROXY=http://127.0.0.1:8000 npm run dev` (a porta 8080 está ocupada pelo GLPI). Abra o endereço mostrado pelo Vite, selecione um técnico e envie as perguntas 14–16 de `docs/perguntas-de-referencia.md`. Verifique o chamado citado, o trecho de solução e a ressalva de aplicabilidade. A pergunta 16 deve excluir o chamado 7. Para a jornada mista, solicite também o status do chamado alvo.

## Evidências desta execução

- GLPI real e MiniLM real em CPU: o comando de publicação produziu 218 casos e 218 trechos na geração `01796009438952175353-5f0e30`. Modelo `paraphrase-multilingual-MiniLM-L12-v2`, revisão `e8f8c211226b894fcb81acc59f3b34ba3efd5f42`, vetores normalizados de 384 dimensões.
- As consultas reais abaixo executaram diretamente a busca da rota cases em modo de leitura, com Principal staff de ensaio. Para reproduzir em Python na raiz:

```python
from scripts.coletar_dados import create_client
from src.authorization.policies import Principal
from src.authorization.service import AuthorizationService
from src.rag.case_retrieval import build_case_retrieval
from src.rag.embeddings import EmbeddingService

service = build_case_retrieval(AuthorizationService(create_client()),
                               encoder=EmbeddingService(local_files_only=True))
for question, target in [
    ("Abri um chamado dizendo que a VPN cai depois de alguns segundos. Já aconteceu antes? O que resolveu?", None),
    ("Estou com papel atolando na impressora. Como isso foi resolvido antes?", None),
    ("Encontre chamados parecidos com o 7 e diga o que foi feito neles.", 7),
    ("VPN desconecta", None),
]:
    r = service.search(Principal.staff(13), description=question, ticket_id=target)
    print(r["status"], [c["source_id"] for c in r["cases"]])
```

- Gemini real: pendente. A configuração efetiva não continha GEMINI_API_KEY. Os IDs da tabela documentam recuperação, sem atribuir ao provedor uma resposta que ele não gerou.
- Navegador: Brave headless abriu o build local de lumora-frontend servido pela FastAPI. Com sessão staff, índice de fixture e gerador injetado, selecionou um técnico, enviou a pergunta de VPN com Enter e verificou “Solução registrada” na conversa.

| Consulta real | Resultado da recuperação | IDs de chamados |
|---|---|---|
| 14, queda da VPN | evidence / selected | 117, 286 |
| 15, papel atolando | evidence / selected | 202, 105 |
| 16, semelhantes ao chamado 7 | evidence / selected | 152, 250 |
| Variação “VPN desconecta” | evidence / selected | 159, 249 |

Testes simulados e regressões (ambiente virtual do projeto):

```bash
python -m pytest -q tests/test_case_answers.py
HF_HUB_OFFLINE=1 python -m pytest -q tests/test_case_answers.py tests/test_case_retrieval.py tests/test_case_projection.py tests/test_citation_validation.py tests/test_evidence_policy.py test/test_con02_routing.py tests/test_queries.py
HF_HUB_OFFLINE=1 python -m pytest -q test tests
```

Resultados: 10 testes novos passaram; 162 passaram na rodada focada final; 709 passaram em 22,04 s na suíte completa, sem falhas ou skips. A validação de ponta a ponta com o planejador e o gerador Gemini reais aguarda credencial.
