# ACO-05 — Validar open_ticket existente e integrar abertura completa

**Escopo:** MVP · **Natureza:** Integração · **Área:** 07 — Escrita confirmada e retomada
**Dependências:** ACO-04, GLPI-02, CON-05
**Situação:** implementado e testado com mocks; falta evidência em integração real e revisão de outra dupla.

## 1. Objetivo

Garantir que a abertura de chamado no GLPI seja segura de ponta a ponta: o solicitante é validado antes de qualquer criação, a resposta do GLPI só é aceita se trouxer um ID válido, e qualquer falha depois da criação preserva o ID do chamado sem nunca recriá-lo.

## 2. Base que já existia

`add_ticket`, `assign_member`, `open_ticket` e `TicketRequesterAssignError` (com o atributo `ticket_id`) já estavam em `GLPI_Client.py`. O executor da ACO-04 (`execution.py`) fazia a sequência `add_ticket` → `assign_member` por conta própria, sem passar por `open_ticket`.

Lacunas encontradas:

| Lacuna | Efeito |
| --- | --- |
| `user_id` não era validado antes da criação | Um solicitante inválido só falhava depois de o chamado já existir. |
| `add_ticket` usava `isinstance(id, int)` | `True` passava como ID 1, porque `bool` é subclasse de `int`. |
| Resposta JSON que não fosse objeto (ex.: lista) | Quebrava com `AttributeError`, sem tratamento. |
| Resposta vazia, inválida ou sem ID virava `ConnectionError` genérico | Não distinguia "falhou" de "pode ter sido criado". |
| Executor não usava `open_ticket` | A sequência ficava duplicada fora do cliente. |

## 3. O que mudou

### `src/glpi_integration/GLPI_Client.py`

- **`_is_positive_int(value)`**: usa `type(value) is int and value > 0`, o que exclui `bool`.
- **`GLPITicketUnconfirmedError`**: nova exceção, subclasse de `GLPIWriteOutcomeUnknownError`. Indica que a criação não devolveu um ID confirmável e que o chamado pode existir.
- **`add_ticket`**: só aceita resposta que seja objeto JSON com `id` inteiro positivo. Todos os campos do retorno são preservados. Resposta vazia, que não seja JSON, que não seja objeto ou sem ID válido levanta `GLPITicketUnconfirmedError`.
- **`open_ticket(..., on_created=None)`**:
  1. valida `user_id` antes de qualquer POST (`ValueError`);
  2. cria o chamado uma única vez com `add_ticket`;
  3. chama `on_created(ticket_id)`, se informado, logo após o ID confirmado;
  4. vincula o solicitante com `assign_member(role="requester")`;
  5. qualquer falha nos passos 3 e 4 levanta `TicketRequesterAssignError` com o `ticket_id`.
- **`get_team_members(ticket_id)`**: leitura dos participantes (`GET /Assistance/Ticket/{id}/TeamMember`), para conferir o estado antes de qualquer correção de vínculo.

### `src/actions/execution.py`

- O executor agora chama `glpi.open_ticket(...)` e passa `on_created` para gravar o recibo (`save_ticket_receipt`) imediatamente após a criação, antes do vínculo.
- `TicketRequesterAssignError` é capturada e o `ticket_id` vem de `exc.ticket_id`. O resultado é registrado como `partial`, com a orientação de não abrir outro chamado.
- Qualquer outro erro vira `uncertain`.
- A confirmação e a política continuam fora do cliente HTTP (`confirmation.py`, sem alteração).

### `tests/test_confirmation_graph.py`

- O GLPI falso (`class GLPI`) ganhou `open_ticket = GLPIClient.open_ticket`, porque o executor agora chama `open_ticket`. O falso reaproveita o método real, que chama o `add_ticket` e o `assign_member` do próprio falso, então a lista `calls` e os testes da ACO-04 continuam verificando o mesmo fluxo.
- Sem essa linha, 5 testes da ACO-04 falhavam (`uncertain` no lugar de `succeeded`/`partial`).

## 4. Desfechos

| Situação | Exceção | Status registrado | Novo POST automático |
| --- | --- | --- | --- |
| `user_id` inválido | `ValueError` | não chega a executar | Não (nenhum POST feito) |
| Resposta vazia, inválida ou sem ID | `GLPITicketUnconfirmedError` | `uncertain` | Não |
| Queda de conexão ou redirecionamento na criação | `GLPIWriteOutcomeUnknownError` | `uncertain` | Não |
| Criado, mas o vínculo falhou | `TicketRequesterAssignError` (`ticket_id` preservado) | `partial` | Não |
| Criado, vínculo com resultado incerto | `TicketRequesterAssignError` (`outcome_uncertain=True`) | `partial` | Não |
| Criado e vinculado | — | `succeeded` | — |

Regra geral: nenhum erro depois do claim autoriza retry automático. Para resolver um vínculo pendente, o chamado existente é conferido no GLPI (inclusive com `get_team_members`). O chamado nunca é recriado.

## 5. Como validar

```bash
python -m pytest -q tests/test_open_ticket.py
python -m pytest -q tests/test_execution_registry.py tests/test_confirmation_graph.py tests/test_open_ticket.py
python -m pytest -q
```

Resultado obtido (mock): `test_open_ticket.py` com 14 passed e 19 subtests; os três arquivos juntos com 27 passed; suíte completa com **795 passed, 30 skipped, 0 failed**. As dependências precisam estar instaladas (`pip install -r requirements.txt`), senão o pytest aborta na coleta por falta de `html2text`.

`tests/test_open_ticket.py` cobre:

- `user_id` inválido (`None`, `0`, `-1`, `True`, `"7"`, `1.0`) sem nenhum POST;
- nove formas de resposta não confirmada em `add_ticket` (vazia, não JSON, lista, string, sem `id`, `id=True`, `0`, negativo, texto), todas com uma única chamada;
- preservação dos campos do retorno, incluindo `category` como objeto com `id`;
- caminho completo: um POST de criação, um de vínculo com `role="requester"`, e o recibo gravado entre os dois;
- falha no vínculo e vínculo incerto, com `ticket_id` preservado e sem recriação;
- falha ao gravar o recibo, sem perder o ID;
- os quatro desfechos do executor (`succeeded`, `partial`, `uncertain` por resposta sem ID e por queda de conexão).

## 6. Critérios de aceite

| Critério | Como é atendido |
| --- | --- |
| Abertura confirmada cria uma vez e vincula o requester correto | `open_ticket` faz um `add_ticket` e um `assign_member(role="requester")`. Teste de caminho completo. |
| `category` permanece objeto com `id`; técnico assigned não é requisito | `add_ticket` envia `{"category": {"id": ...}}` e `open_ticket` não atribui técnico. |
| Falhas capturadas preservam o ID | `TicketRequesterAssignError.ticket_id` e `partial` no executor. |
| Perda de resposta e queda abrupta ficam incertas, sem POST automático | `GLPITicketUnconfirmedError` e `GLPIWriteOutcomeUnknownError` resultam em `uncertain`, sem retry. |

## 7. Limitações e pendências

- Os testes usam mocks. Não há prova de integração real com o GLPI nesta entrega.
- O endpoint `GET /Assistance/Ticket/{id}/TeamMember` e o formato dos itens devolvidos precisam ser confirmados no laboratório. O `search_all` valida `Content-Range` de forma rigorosa.
- O cliente valida só o formato do `user_id`. A existência e a permissão do solicitante devem ser conferidas na preparação da ação (ACO-04/CON-05).
- O GLPI falso do `test_confirmation_graph.py` (testes da ACO-04) foi alterado para expor `open_ticket`. Outros testes que criem um GLPI falso próprio precisam fazer o mesmo.
- Não há fluxo automático de correção de vínculo. `get_team_members` fica disponível para esse fluxo.

## 8. Evidência (preencher)

- PR/commit: https://github.com/Arthurbatalha/Squad-13-agente/pull/29 (commit `6e357e0`, branch `feat/aco-05-abertura-completa`, base `dev_v2`)
- Versão/configuração: Python 3.14, pytest 9.2.0, dependências de `requirements.txt`; execução local em 02/12/2026
- Comando executado e resultado observado:
  - `python -m pytest -q tests/test_open_ticket.py` → 14 passed, 19 subtests passed
  - `python -m pytest -q tests/test_execution_registry.py tests/test_confirmation_graph.py tests/test_open_ticket.py` → 27 passed, 19 subtests passed
  - `python -m pytest -q` → 795 passed, 30 skipped, 0 failed
- Tipo de execução: (x) mock ( ) integração real no laboratório ( ) ensaio com Gemini
- Link na propriedade Evidência da task: https://github.com/Arthurbatalha/Squad-13-agente/pull/29
- Revisão por outra dupla: pendente
- Teste no laboratório (GLPI real): pendente