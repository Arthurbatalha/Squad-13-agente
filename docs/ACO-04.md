# ACO-04 — Confirmação e execução de escritas no GLPI

Base `dev_v2` em `0ba8c9d`. No snapshot, a ACO-03 preparava e armazenava prévias; a rota de decisões já conseguia confirmar no SQLite, mas apenas devolvia texto. A ACO-04 conecta preparação, decisão, execução e reconciliação ao backend real. O SQLite da aplicação guarda as sessões, o registro de execução e os checkpoints LangGraph.

## Caminho pelo chat

Selecione um técnico no Lumora com `CHAT_BACKEND=real`. Para exercitar a preparação de forma determinística, envie um destes formatos em `POST /api/sessions/{thread_id}/messages`:

```text
abrir chamado: {"title":"Impressora offline","description":"Sem resposta pela rede","category":"Rede","requester":"fabio.andrade","priority":3}
adicionar acompanhamento: {"ticket_id":45,"text":"Conectividade verificada."}
```

São exemplos de rascunhos. Use solicitante, categoria e destino válidos na instância. Se faltar um campo, o chat pede esclarecimento; reenvie o rascunho completo. O backend prepara a prévia usando leituras do GLPI. O mesmo caminho funciona sem Gemini. Não foi acrescentado um planejador de escritas em linguagem natural.

O nó `await_decision` entrega em `interrupt()` o objeto da prévia, incluindo o texto exato, o ID e a versão. Reexecutar esse nó não cria pendência nem faz POST. A API responde com `type=preview`. O cliente usa o ID e a versão **que exibiu** em `POST /api/sessions/{thread_id}/decisions`, com o cookie da sessão e, por exemplo, `{"action_id":"<id>","version":1,"decision":"yes"}`. Somente essa decisão explícita autoriza envio. Texto recebido em messages, saída do modelo ou dados recuperados não retomam a escrita.

A rota retoma o checkpoint correspondente a conversa/ação/versão com `Command(resume=...)`. O nó seguinte, `apply_decision`, revalida a sessão staff, o técnico, a operação e a elegibilidade do alvo. O executor lê o payload persistido. O formulário para abrir chamado revalida os IDs de solicitante e categoria; para acompanhar, revalida o chamado legível e fora da lixeira. Falha de leitura impede o envio. Mudança necessária de payload exige nova prévia. Para editar, use `decision=edit` e `text` com o novo texto (descrição do chamado ou corpo do acompanhamento), ou objeto JSON textual com os campos de rascunho a alterar. A edição mantém o action_id, incrementa a versão e pausa de novo. A decisão `no` encerra a pendência como cancelada.

## Estados e reconciliação

| Estado no registro | Comportamento |
|---|---|
| pending | Prévia exibida. Um claim direto falha. GET da sessão recupera a pendência após reinício. |
| confirmed | O usuário aprovou aquela versão. No fluxo novo a prévia continua recuperável até o claim. |
| executing | Uma única transação adquiriu o envio e limpou a prévia. Uma chamada simultânea ou posterior pode ver resultado incerto enquanto o primeiro envio está em andamento. |
| succeeded | Resultado concluído e recuperável, com os IDs conhecidos. |
| partial | Criação confirmada com ticket_id, mas a atribuição do solicitante não foi confirmada. |
| uncertain | Não foi possível determinar o efeito do POST. Uma nova confirmação devolve o resultado registrado. |
| cancelled | Ação encerrada antes do envio. Trocar de conversa revoga pendências e confirmações ainda sem claim. |

O claim do executor usa UPDATE condicional em SQLite por ação e versão confirmada, com vínculo ativo da conversa, papel, técnico e hash da credencial. Esse é o mecanismo de exclusão do envio, inclusive para conexões independentes. Um lock de arquivo por faixa de threads, no diretório adjacente `<state_file>.confirmation-locks/`, também serializa o cursor do checkpoint entre processos locais. É liberado pelo sistema operacional se o processo terminar.

Para abrir o chamado, o executor grava o ID devolvido pelo primeiro POST antes de atribuir o **solicitante**. Se o processo parar entre a resposta e essa gravação, o ID poderá ser desconhecido. Acompanhamentos são enviados com `is_private=false`. O cliente não repete POST após falha de transporte nem segue redirecionamentos de escrita. O caminho comum de renovação permite uma nova tentativa após rejeição explícita por HTTP 401.

O resultado terminal e `ui_sessions.last_write_result` são gravados na mesma transação. `WriteResultReply` preserva `ticket_id` e acrescenta `followup_id` opcional quando a resposta trouxer o ID do acompanhamento. Se a resposta HTTP ao navegador se perder, consulte GET da sessão ou repita a decisão com o mesmo ID e versão. Uma execução interrompida em `executing` permanece reservada: a API a apresenta como `uncertain` e recupera o ID conhecido. Não há reenvio ou reparo automático.

**Conferência manual.** Em resultado parcial, consulte o ticket_id no GLPI e confira a equipe/solicitante. Para acompanhamento incerto, consulte a Timeline pública do chamado e compare texto e horário. Para criação sem ID, pesquise por título, solicitante e janela de tempo no laboratório. A ausência de resposta do GLPI não prova ausência de gravação. Registre a conclusão operacional antes de iniciar outra ação; não há ferramenta de desbloqueio nesta entrega.

## Catálogo

Na entrega da ACO-04, `open_ticket` e `add_public_followup` estavam liberadas a staff. A ACO-02 amplia `add_public_followup` para sessões cliente somente quando o personagem da sessão é solicitante do chamado; `open_ticket` segue staff-only nesta base. As quatro extensões permanecem bloqueadas no catálogo: EXT-01 editar campos do chamado, EXT-02 atribuir técnico, EXT-03 registrar solução e EXT-04 criar acompanhamento privado. Editar uma prévia altera apenas o rascunho local.

## Evidências

Python 3.14.10, SQLite 3.54.1, LangGraph 1.2.12, SqliteSaver 3.1.2 e filelock 4.2.10. Comandos a partir da raiz:

```bash
.venv/bin/python -m pytest -q tests/test_confirmation_graph.py tests/test_execution_registry.py
HF_HUB_OFFLINE=1 .venv/bin/python -m pytest -q test/test_action_preview.py test/test_sqlite_state.py tests/test_rag_graph.py tests/integration/test_graph_resume.py test/test_glpi_auth_client.py
HF_HUB_OFFLINE=1 .venv/bin/python -m pytest -q test tests
```

Os ensaios usaram arquivo SQLite e SqliteSaver reais, sessões staff do backend real, cliente GLPI injetado e diretório fictício. A nova instância reabriu a mesma base após fechar a conexão anterior. O teste verificou prévia inalterada, contagem de envios, confirmação repetida após perda da resposta, retomada antes do claim e bloqueio após claim com ID conhecido. Também houve disputa direta do claim em duas conexões, independente do lock do grafo. Um teste de transporte interceptou o POST real do método do cliente para conferir visibilidade pública e impedir repetição em redirecionamento. Não houve inferência Gemini nem gravação no GLPI do laboratório. A demonstração com confirmação pela interface e conferência posterior no GLPI segue pendente.

Resultados finais: **13 testes novos passaram em 1,57 s**; **80 regressões passaram em 2,96 s**; **811 testes passaram em 19,69 s** nas duas pastas, sem falhas ou testes ignorados. Uma rodada intermediária revelou disputa no cursor do checkpoint entre dois backends; o lock local de checkpoint foi incorporado antes dessas medições. A tentativa inicial isolada no sandbox travou com o TestClient; as regressões e a suíte finais foram executadas com sockets locais habilitados.
