# CON-05 | Detalhes e listagens autorizadas

A CON-05 completa o `QueryService` da CON-01 e da CON-04 para detalhe e listagem. O acesso continua decidido pela `AuthorizationService` (SES-02): o serviço filtra o universo autorizado antes de projetar, paginar ou calcular. Nada é guardado em cache, então uma revogação vale na chamada seguinte.

## O que mudou

- `src/query/service.py`
  - `detail` devolve todos os técnicos do chamado em `assignees` (lista de `id` e `name`) e `assignee_status` (`assigned` ou `unassigned`). O campo `assigned_to` foi mantido.
  - Todos os envelopes (detalhe, listagem e estatísticas, inclusive `access_denied`, `empty` e `query_failed`) informam `scope`: `own` para cliente e `global` para staff. Antes o valor era sempre `authorized`.
  - `list` ordena os registros por ID antes de aplicar `limit` e `offset`, então a paginação não depende da ordem da API.
- `tests/test_ticket_details.py` (novo): 12 testes de detalhe.
- `tests/test_ticket_listing.py` (novo): 12 testes de listagem.

## Já existia (só conferido)

Regras de acesso (SES-02), contratos, filtros e estatísticas (CON-01 e CON-04), leitura paginada com verificação de completude (GLPI-03). A CON-05 reutiliza essas peças e não altera as regras de acesso.

## Regras

**Detalhe (`query_detail`)**

- Cliente só lê chamado em que é solicitante (`requester`), inclusive quando pede o ID diretamente. Staff lê qualquer chamado fora da lixeira.
- ID de outra pessoa, ID inexistente e chamado na lixeira recebem a mesma resposta (`access_denied`, `data: null`). A Timeline do alvo negado não é lida.
- Só conta como técnico o membro `assigned` do tipo `User`. Grupos e outros papéis não entram. Havendo vários, todos são apresentados; sem nenhum, `assignees` é `[]` e `assignee_status` é `unassigned`.
- Os técnicos saem apenas com `id` e `name`. Sobrenome, link e demais dados do usuário não são devolvidos.
- Acompanhamento privado só aparece para staff que integra a equipe do chamado. Acompanhamento sem `is_private` booleano é tratado como privado.
- Falha ao ler a Timeline ou o GLPI devolve `query_failed`, `data: null` e `completeness.complete: false`, sem dados parciais. Falha não é confundida com negação.
- ID ou argumento fora do contrato levanta `QueryContractError`, sem consultar o GLPI.

**Listagem (`query_list`)**

- Usa a mesma coleção autorizada e os mesmos filtros de `query_statistics`. Para os mesmos filtros, `total_matching` é igual ao `value` de `count`.
- A paginação de saída (`limit` de 1 a 100, `offset` não negativo) acontece depois da autorização e dos filtros. `offset` além do fim devolve página vazia com `total_matching` correto.
- Filtros por nome resolvem somente dentro do universo autorizado. Não revelam categorias nem responsáveis de outras pessoas.
- Cada registro é um resumo compacto: `id`, `title`, `status`, `category`, `priority` e `date`. Não traz conteúdo nem pessoas.
- Universo autorizado vazio devolve `empty` com `complete: true`. Coleta falha ou incompleta devolve `query_failed` sem listagem parcial.
- O responsável nunca é inferido pela descrição. Só vale o `team` estruturado.

## Chamadas

```python
from src.authorization.policies import Principal
from src.authorization.service import AuthorizationService
from src.query import QueryService

service = QueryService(AuthorizationService(glpi))
principal = Principal.client(7)  # em produção, vem da sessão validada no servidor

detalhe = service.detail(principal, {"resource": "ticket", "id": 1})
pagina = service.list(principal, {
    "resource": "ticket",
    "filters": {"status": "abertos"},
    "limit": 20, "offset": 0,
})
```

## Decisões e limites

- `assignees` inclui o `id` do técnico, também para cliente. Se o squad preferir expor só o nome ao cliente, a mudança é restrita a `QueryService.detail`.
- `assigned_to` e `assignees` mostram a mesma informação. `assigned_to` segue só com nomes, por compatibilidade.
- O detalhe localiza o chamado na coleção autorizada, como as demais operações, e não por `get_by_id`. Com a base do laboratório (300 chamados) isso é simples e coerente com as estatísticas, mas lê a coleção inteira a cada detalhe.
- O `QueryService` ainda não está ligado ao agente nem à API. Isso é a CON-02.
- A apresentação de datas no fuso da aplicação fica para a camada de resposta.

## Validação

```bash
python -m pytest -q tests/test_ticket_details.py tests/test_ticket_listing.py test/test_query_contracts.py tests/test_ticket_statistics.py
```

Resultado: 46 passed.

Os testes usam GLPI simulado. Não foram executados contra o laboratório real nem com o Gemini.