# CON-04 | Filtros e estatísticas de chamados

A CON-04 evolui `QueryService` e o catálogo da CON-01. Listagem e estatística usam a mesma coleção autorizada e o mesmo filtro. O serviço usa a paginação do cliente GLPI a partir de zero e verifica a completude. Falha na coleta ou dado temporal malformado devolve `query_failed`, `data: null` e `completeness.complete: false`.

- `src/query/contracts.py`, `catalog.py` e `status.py` validam os argumentos e normalizam status.
- `src/query/dates.py` calcula períodos e compara instantes em UTC.
- `src/query/resolver.py` e `service.py` resolvem nomes, aplicam filtros e agregam por ID.
- `src/authorization/service.py` confere o total informado pelo cliente antes de aceitar a coleção. As regras de acesso seguem a AUTH-01.
- `src/config.py` e `.env.example` incluem a configuração do fuso da origem.
- `tests/test_query_dates.py`, `tests/test_ticket_statistics.py` e `test/test_query_contracts.py` cobrem as regras e regressões.
- `scripts/validar_con04.py` compara a apuração do serviço com uma contagem independente sobre a mesma coleta.

## Chamadas

Injete o cliente comum em `AuthorizationService`. Em produção, o chamador recebe o `Principal` da sessão validada no servidor.

```python
from scripts.coletar_dados import create_client
from src.authorization.service import AuthorizationService
from src.query import QueryService

service = QueryService(AuthorizationService(create_client()))

abertos = service.statistics(principal, {
    "resource": "ticket", "metric": "count", "filters": {"status": "abertos"},
})

listagem = service.list(principal, {
    "resource": "ticket",
    "filters": {
        "category_id": "Rede e Conectividade",
        "date_event": "date",
        "period": "last_60_days",
    },
    "limit": 10, "offset": 0,
})

carga = service.statistics(principal, {
    "resource": "ticket", "metric": "by_assignee",
    "filters": {"status": "não fechados"},
})
```

## Regras e retorno

- `abertos` = 1–4, `não fechados` = 1–5, `solucionados` = 5, `fechados` = 6. O GLPI usa o código do dropdown expandido quando presente. O filtro aceita código ou rótulo conhecido da CON-01, isolado ou em lista. Rótulos desconhecidos levantam `QueryContractError`.
- Status múltiplos formam alternativas. Status, categoria, responsável e período se combinam por AND. A contagem usa todos os resultados e a listagem só recorta a página na apresentação.
- Use `date_event` como `date` (abertura), `date_solve` (solução) ou `date_close` (fechamento). Datas explícitas usam `date_from` e/ou `date_to` no formato `YYYY-MM-DD`, com ambos os dias incluídos. A diferença máxima da CON-01 é 366 dias entre as datas, ou até 367 datas de calendário contando as duas pontas.
- `month: "2024-02"` usa o início do mês e o início do próximo mês no fuso da aplicação. `period: "last_60_days"` usa a janela móvel `[referência UTC − 60×24h, referência UTC)`. A Decisão 6 e o plano detalhado não foram encontrados no repositório. O relógio é injetável e a resposta informa o evento, os limites em UTC, o fuso e a referência em `period`.
- `APP_TIMEZONE` assume `America/Fortaleza`. Datas do GLPI com offset são convertidas diretamente para UTC. Configure `GLPI_SOURCE_TIMEZONE` com um fuso IANA apenas após confirmar a origem de datas sem offset. Solução e fechamento ausentes ficam fora do período. Abertura ausente em um chamado autorizado interrompe a consulta por data de abertura. Valor malformado, data sem offset e sem fuso configurado, ou horário de origem ambíguo/inexistente interrompe a consulta temporal. Status atual combinado com data de abertura descreve o estado atual dessa coorte.
- Cliente consulta seus chamados como solicitante. Staff consulta chamados legíveis fora da lixeira. A resolução de nomes usa somente esse universo. Um universo vazio mantém a resposta `empty` da CON-01. `query_statistics/by_assignee` usa esse escopo e `ranking_global` segue bloqueada.
- `groups` contém `id`, `name` e `count`. ID nulo corresponde a “Sem categoria” ou “Sem responsável”. `leaders` contém todos os IDs reais empatados em primeiro, na ordem de ID. Os grupos são ordenados por contagem decrescente e, nos empates, por ID crescente com ID nulo por último. O mapa legado `values` mantém totais por rótulo, inclusive somando rótulos iguais. Para distinguir IDs, consuma `groups`.
- Só conta como técnico o membro `assigned` do tipo `User`. Cada técnico conta uma vez em cada chamado. Um chamado pode contribuir com várias atribuições, então a soma pode superar `total_matching`.

O catálogo e os métodos públicos estão prontos para o consumidor da CON-02. O agente atual usa `create_agent(..., tools=[])` e a API não expõe a execução de `QueryService`. O roteador deve montar o serviço com o cliente comum e passar o `Principal` da sessão, despachando `query_detail`, `query_list` e `query_statistics` aos respectivos métodos. O backend valida argumentos, aplica permissões e calcula os totais.

## Validação

```bash
python -m pytest -q tests/test_ticket_statistics.py tests/test_query_dates.py test/test_query_contracts.py
python -m pytest -q test tests
python -m pip check
python -m scripts.validar_con04
```

Base antes da edição em `6648f0a`: 23 testes passaram em `test/test_query_contracts.py` e `test/test_glpi_pagination.py`.

Com Python 3.14.10, os testes focados passaram (35), a suíte completa passou
(619) e `pip check` retornou `No broken requirements found`.

O primeiro ensaio recebeu `ConnectionRefusedError` porque os contêineres
GLPI e MariaDB estavam parados e não havia serviço escutando na porta 8080.
Após `docker compose -f lab/docker-compose.yml start --wait`, a consulta de
leitura passou com o cliente comum. A versão instalada, consultada pelo
console da instância, era GLPI 11.0.8.

No ensaio de 28/11/2026 às 22:05:40 em Fernando de Noronha, com referência
`2026-11-29T00:05:40.144559+00:00`, foram recebidas 12 páginas completas com
300 chamados. Todos os 300 entraram no universo staff. A aplicação usou
`America/Fortaleza` e `GLPI_SOURCE_TIMEZONE` ficou sem configuração. As 300
datas de abertura, 218 de solução e 176 de fechamento presentes tinham
offset UTC explícito. As demais datas de solução e fechamento eram nulas.
A listagem trouxe status e categoria em dropdowns com `id` e `name`, além
de 300 vínculos `requester/User` e 268 vínculos `assigned/User` em `team`.

A apuração independente sobre a mesma coleta confirmou:

- 82 abertos (status 1–4).
- 0 aberturas na janela de `2026-09-30T00:05:40.144559+00:00` até a referência.
- Seis categorias com 102, 69, 43, 37, 31 e 18 chamados.
- Cinco técnicos com 61, 57, 55, 55 e 40 atribuições, mais 32 chamados sem responsável.
