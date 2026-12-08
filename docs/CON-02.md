# CON-02 — Roteamento e perguntas mistas

## Escopo implementado neste snapshot

- Gemini propõe rotas por pergunta: `articles`, `structured` e `cases`.
- O backend não recebe seletor de rota do navegador. A proposta é validada; consultas estruturadas passam pelos contratos `DetailQuery`, `ListQuery` e `StatisticsQuery` e pelo `QueryService`.
- `articles` reaproveita RAG-01/RAG-05, recuperando evidências publicadas e validando citações antes de apresentar a resposta.
- `structured` consulta o GLPI atual e produz envelope com escopo, filtros/completude e `generated_at`; a resposta inclui fonte separada com escopo e atualização.
- Perguntas mistas combinam resultados na mesma resposta. Falha parcial é identificada sem preencher o ramo ausente com dados inventados.
- O fluxo usa somente operações de leitura e não cria POST de chamados nem acompanhamentos.
- `cases` é reconhecida no plano, mas responde indisponibilidade explícita. Coleta de `Solution` e índice de casos dependem de SIM-01..05 e não estão integrados neste ZIP.

## Arquivos alterados

- `src/model/gemini_adapter.py`: contrato `ToolPlan` e `plan_tools()` com validação do formato e nomes de rota.
- `src/api/real_backend.py`: orquestração de rotas, execução de ramos, composição de respostas, fonte estruturada e falha parcial.
- `src/api/schemas.py`: `Source.source_type` também aceita `structured`.
- `tests/test_con02_routing.py`: testes de plano misto, argumentos estruturados e rejeição de rotas/filtros inválidos.

## Frontend

O ZIP não contém o React; `docs/UI-02.md` aponta para o repositório externo `lumora-frontend`. A API devolve `sources[]` com `source_type=structured`, `reference` (escopo e atualização) e `excerpt` (resultado), mas a renderização deste tipo no React não foi alterada nem validada neste snapshot.

## Validação executada

- `python -m compileall src`: passou.
- `python -m pytest -q tests/test_con02_routing.py test/test_query_contracts.py`: 13 passaram.
- Tentativa de suíte API/UI: bloqueada por dependências ausentes neste ambiente (`langchain`, `html2text`). Não declara validação integrada com Gemini/GLPI.
- Não foram ensaiadas paráfrases reais com Gemini nem chamadas ao GLPI.

## Pendências para aceite completo

1. Integrar a apresentação de fontes `structured` no repositório React e exibir escopo e atualização separados dos artigos.
2. Integrar SIM-01..05 para que a rota `cases` execute busca real.
3. Ensaiar perguntas mistas e paráfrases com Gemini e GLPI, registrar plano, rotas, fontes, timestamp e resultado/falha de cada ramo.
4. Executar os testes completos em ambiente instalado conforme `requirements-api.txt`.
