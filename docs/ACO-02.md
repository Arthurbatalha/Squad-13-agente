# ACO-02 — Acompanhamento público autorizado e confirmado

## Implementação

- `add_public_followup` aceita sessões `client` e `staff`. A sessão cliente
  desta demonstração está limitada ao personagem `fabio.andrade`; a preparação
  só continua quando o GLPI confirma que ele é o solicitante do chamado.
- Staff mantém o escopo de leitura autorizado pelo backend. `open_ticket`
  permanece restrito a staff nesta task.
- A prévia apresenta alvo, título, status, texto e visibilidade pública. A
  execução reutiliza `GLPIClient.add_follow_up()` exclusivamente após a decisão
  explícita `yes`; payload privado continua impossível.
- Confirmação, edição, cancelamento e execução passam pelo registro durável da
  ACO-04. O claim confere também o papel e o token da sessão. Falha incerta não
  causa repetição automática.
- A operação não atualiza o status do chamado.

## Validação automatizada

Comando executado a partir da raiz do repositório:

```bash
./.venv/bin/python -m pytest -q -p no:cacheprovider \
  tests/test_public_followup.py \
  tests/test_confirmation_graph.py \
  tests/test_execution_registry.py \
  test/test_sessions.py \
  test/test_action_preview.py
```

Resultado: **68 passed**. A cobertura inclui autorização do solicitante,
prévia em chamado fechado, execução pública, cancelamento/edição sem POST e
replay de resultado incerto sem reenvio.

`git diff --check` passou. Os testes HTTP via `TestClient` não foram concluídos
no executor isolado, que bloqueou conexões locais; o ensaio HTTP real descrito
abaixo exercitou as rotas de sessão, mensagem e decisão.

## Integração real com GLPI

Ambiente: laboratório GLPI em `localhost:8080`, anteriormente identificado
como GLPI 11.0.8 em [api-glpi-v2.md](api-glpi-v2.md). Credenciais ficam no
`.env` local e não fazem parte deste registro. Backend executado em modo
`real`, sem Gemini; o ensaio foi feito pelo script local, sem usar o frontend.

Comando executado:

```bash
./.venv/bin/python scripts/verificar_aco02.py
```

Resultado informado no terminal e conferido pelo script:

- Chamado **#126 — Conexão VPN caindo em home office**: fechado antes do envio.
- Prévia conferida: acompanhamento público com o texto
  `Teste ACO-02: validação de gravação de acompanhamento público.`
- Decisão explícita pela API: `succeeded`; ID retornado: **552**.
- A Timeline contém um novo acompanhamento público no alvo correto; o ID da
  Timeline corresponde ao ID retornado pela API.
- Status antes/depois: **6 / 6** (inalterado).
- Gemini não participou. A verificação da Timeline foi somente leitura; o POST
  não foi repetido.

O script aborta antes de confirmar se o chamado, solicitante, status, payload
ou texto da prévia divergirem do alvo aprovado. Em nova execução, detecta o
texto já registrado e interrompe para evitar duplicação.

## Estado da entrega

As mudanças estão na branch `ACO-02`, baseada em `dev_v2` no commit `5925e26`.
Ainda não há commit/PR nem revisão da outra dupla; esses registros e a aprovação
de revisão continuam necessários para marcar a task como concluída no tracker.

O ensaio confirma o caminho real pelo backend HTTP e GLPI, mas não exercitou a
interface React. O frontend local fica em outro repositório e não foi usado
nesta validação.
