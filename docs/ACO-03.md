# ACO-03 — Prévia versionada e decisão textual (parte 1)

## Estado da entrega

**Parcial.** A preparação da prévia e a ação pendente no SQLite estão implementadas e testadas isoladamente. **Ainda não estão ligadas à API nem ao chat**, e nada nesta entrega grava no GLPI.

Base: branch `dev_v2`, commit `036f863`.

## Arquivos novos

- `src/actions/__init__.py`: pacote.
- `src/actions/preparation.py`: valida o rascunho e monta o payload e o texto da prévia.
- `src/actions/pending.py`: ciclo da ação pendente no SQLite.
- `tests/test_action_preview.py`: testes com GLPI simulado e SQLite temporário.

Nenhum arquivo existente foi alterado.

## Preparação da prévia

| Função | Campos do rascunho |
| --- | --- |
| `prepare_open_ticket(glpi, principal, draft)` | `title`, `description`, `category`, `requester`, `priority` (opcional) |
| `prepare_followup(glpi, principal, draft)` | `ticket_id`, `text` |

Cada função devolve:

- `PreparedAction`: operação, payload, `preview_text`, técnico da sessão e chamado de destino, quando houver.
- `NeedsClarification`: campo, pergunta e, em alguns casos, opções. Trata um campo por vez.

Exceções:

- `AccessDenied`: o principal não é staff.
- `ValueError`: o rascunho tem campo não permitido ou não é um mapeamento.
- `PreparationUnavailable`: o GLPI falhou, a leitura veio incompleta ou faltam dados necessários. Nenhuma prévia é criada.

### Regras

- O solicitante é sempre informado, nunca presumido pela sessão. Precisa estar em `DEMO_USERS` (usuários fictícios de `seed/src/catalogo/usuarios.ts`, incluindo técnicos), ativo e fora da lixeira.
- Solicitante e categoria aceitam ID ou nome; o solicitante também aceita login. A busca por nome tenta a correspondência exata e depois a parcial. Mais de um resultado gera esclarecimento.
- Categorias vêm de `/Dropdowns/ITILCategory`, inclusive as que não têm chamado.
- Prioridade de 1 a 5. O padrão é 3, mostrado na prévia como `(padrão)`.
- Título com até 255 caracteres, em uma linha. Descrição e acompanhamento com até 4000.
- O texto livre aparece recuado, para não se passar por um campo da prévia.
- O acompanhamento exige chamado legível e fora da lixeira. O payload leva `is_private=False`.
- A prévia é montada pelo código, sem o Gemini.

Exemplo de prévia:

```text
Abrir chamado
Título: Sem rede
Descrição:
    Cabo ok.
    Sem acesso.
Categoria: Rede e Conectividade (ID 1)
Prioridade: 3 - Média (padrão)
Solicitante: Fábio Andrade (fabio.andrade), ID 12
```

## Ação pendente

`PendingActionStore(db_path)` usa o banco da EST-01, já inicializado por `init_db`. A linha da conversa precisa existir em `ui_sessions`.

- `ui_sessions.pending_action`: prévia atual.
- `action_executions`: registro com versão, payload e estado.

| Método | Efeito |
| --- | --- |
| `current` | Devolve a prévia pendente ou `None` |
| `create` | Cria a ação na versão 1 |
| `revise` | Substitui a prévia e incrementa a versão, sem trocar a operação |
| `confirm` | Muda a versão atual para `confirmed` e retira a prévia pendente |
| `cancel` | Muda a ação pendente para `cancelled` e registra o resultado |
| `invalidate` | Cancela as ações `pending` ou `confirmed` da conversa |

### Garantias

- Uma conversa com ação `pending`, `confirmed` ou `executing` não aceita outra.
- As alterações usam uma transação `BEGIN IMMEDIATE`.
- `create`, `revise`, `confirm` e `cancel` conferem a conversa e o técnico. Decisões também conferem `action_id` e versão.
- Repetir `confirm` ou `cancel` na mesma versão devolve o registro ou resultado já gravado, enquanto o estado não mudar.
- `invalidate` recebe só o `thread_id`: **quem chama deve autorizar a sessão antes**.

### Erros (`ActionError.code`)

`session_not_found`, `action_pending`, `no_pending_action`, `stale_action_version` e `invalid_request`. A tradução para erros HTTP ainda não foi feita.

## Testes

```bash
python -m pytest -q tests/test_action_preview.py
python -m pytest -q tests test
```

Resultado com Python 3.13 (o projeto indica 3.14):

- Testes novos: 34 aprovados.
- Suíte completa: 768 aprovados e 30 ignorados. Antes da entrega: 734 aprovados e 30 ignorados.

Não houve ensaio com GLPI real, Gemini ou front.

## Critérios da task

| Critério | Situação |
| --- | --- |
| Coletar dados faltantes e validar solicitante e categoria | Validação pronta; falta a coleta pelo chat |
| Apresentar todos os campos efetivos | Texto da prévia pronto; falta exibir no fluxo real |
| Uma ação por conversa, com versão e payload exato | Pronto no armazenamento |
| `sim`/`confirmo`, `não`/`cancela`, alteração e ambiguidade | Fluxo real pendente; o front não reconhece `cancela` |
| Troca de identidade, versão ou cancelamento invalida a autorização | Versão e cancelamento prontos; a troca de técnico ainda não chama `invalidate` |
| Front exibe os estados reais | Pendente na integração |
| Confirmação sem reescrita pelo Gemini | O armazenamento preserva o payload; execução pendente |

Sobre o perfil: a task menciona cliente usando o personagem da sessão, mas o plano do MVP define apenas staff. Esta entrega segue o plano; **o squad precisa confirmar**.

## Pendências

1. Ligar `real_backend.py` à criação, edição, decisão e recuperação da pendência (`SessionInfo`).
2. Chamar `invalidate` na troca de técnico, **antes** de `switch_ui_session`, que apaga a linha da sessão.
3. Definir como o chat identifica o pedido de escrita e coleta os dados; o planejador atual não tem essa rota.
4. No front, aceitar `cancela` e tratar o estado após a confirmação.
5. Fazer o roteiro pelo front: confirmar, cancelar, "sim, mas altere" e mensagem ambígua.

## Pontos para alinhar com o squad

- **Após a confirmação:** a ação `confirmed` bloqueia novas escritas até ser executada ou invalidada. A API não tem resposta própria para esse estado. Não ligar o "sim" ao chat antes de combinar execução e contrato (ACO-02, ACO-04 e ACO-05).
- **Execução (ACO-04):** `claim_action_execution` aceita ação ainda `pending` e não confere conversa nem técnico. Recomenda-se aceitar só `confirmed` e validar ambos. Antes do POST, o plano pede revalidar identidade, alvo, versão e permissão.
- **Visibilidade:** `add_follow_up()` envia só `content`. Conferir na API do GLPI se isso garante acompanhamento público, apesar de o payload registrar `is_private=False`.
- **Permissões (SES-02):** a preparação exige staff, mas as operações de escrita não foram incluídas no catálogo de políticas.
