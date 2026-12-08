# FIN-04 — Roteiro do vídeo (máximo 5 minutos)

Meta de fala e navegação: **4min50s**, com 10s de margem. O ensaio técnico em
etapas consumiu 130,73s de interação, sem fala, sem o tempo parado entre etapas e
sem o reinício; não é evidência de vídeo coletivo cronometrado. Casos levaram
64,09s: use a espera para explicar a arquitetura. Se o provedor demorar além da
margem, registre a falha, não anuncie a sequência como concluída em 5 minutos.

## Antes de apertar Gravar

- Front em localhost:5173, API em 8001, GLPI em 8080. Use o banco separado
  `CHAT_STATE_FILE=data/fin04-demo.sqlite3` em todas as reinicializações.
- Faça o pré-voo de FIN-05 e uma chamada de leitura. Não grave .env, chave,
  cookies, tokens ou terminal com variáveis privadas. Nenhuma chave vai para a UI.
- Verifique os índices, o modelo e a disponibilidade/cota no AI Studio privado.
  Presença de chave e uma resposta bem-sucedida não informam saldo de tokens.
- Deixe os comandos de criação/acompanhamento num arquivo de texto para colar.
  Use título fixture único em cada gravação. O ID de chamado muda a cada criação.
- Não resete os dados para recuperar a contagem 83: neste ensaio ela virou 84.
  Consulte o total atual e compare a variação; não decore um valor fixo.
- Use “Novo chat” entre jornadas independentes; mantenha “Windows” na mesma
  conversa da pergunta ambígua e não troque de contexto durante uma prévia.
- As telas de listagem/edição do Lumora ainda usam fixtures: mostre o chat e o
  GLPI real, não a listagem local como prova da gravação.

## Sequência e falas propostas

Distribuição proposta por dupla, sem atribuir nomes ainda não informados.
Se Anthonny gravar sozinho, pode narrar todas as partes; isso não comprova a
participação de todas as duplas exigida no cartão.

| Tempo-alvo | Tela / ação | Fala curta e dupla proposta |
| --- | --- | --- |
| 0:00–0:15 | Lumora, selecionar técnico staff | D1: “O Lumora integra o GLPI. O personagem é fictício e o servidor define o acesso; a conta de integração fica no backend.” |
| 0:15–0:40 | Pergunte **Como configuro a VPN?**, responda **Windows**; mostre procedimento e fontes | D2: “A pergunta ambígua pede esclarecimento. A resposta usa os trechos autorizados, não todo o corpus.” |
| 0:40–0:55 | **Qual é a política de home office da empresa?** | D2: “Sem evidência, o sistema recusa em vez de inventar.” |
| 0:55–1:15 | **Quantos chamados estão abertos no momento?** | D3: “A API coleta os registros completos. O Python aplica escopo e status 1 a 4; o Gemini não calcula esse total.” |
| 1:15–1:40 | **Qual o status do chamado 42 e como configuro a VPN corporativa no Windows?** | D3: “A pergunta mista combina consulta atual do GLPI com artigos e identifica as duas origens.” |
| 1:40–2:55 | **A VPN cai depois de alguns segundos. Já aconteceu antes? O que resolveu?**; mostre caso, solução e ID | D2/D5, durante a espera: “MiniLM CPU codifica a pergunta. Os documentos já estão indexados em matriz e catálogo. A seleção limita candidatos e contexto; solução e citação são verificadas. Referência a caso não concede acesso ao original. Não executamos benchmark 10×.” |
| 2:55–3:20 | Cole rascunho, mostre requester/descrição/prioridade, envie **não** | D4: “A prévia não grava. Cancelar encerra a pendência sem criar chamado.” |
| 3:20–4:10 | Nova prévia, **editar: Descrição corrigida para a demonstração.**; reinicie só a API mantendo o banco e aguarde startup | D4: “A edição gera outra versão. O SQLite guarda a pendência e o checkpoint. Reiniciar não concede aprovação nem reenvia escrita.” |
| 4:10–4:35 | Após startup, confirme **sim**, anote ID; cole acompanhamento, confirme; mostre registro no GLPI | D4: “Uma confirmação vincula ação e versão. O solicitante é requester, não técnico atribuído; o acompanhamento é público.” |
| 4:35–4:50 | Repita **Quantos chamados estão abertos no momento?**, mostre total anterior +1 | D5: “A contagem foi reconferida após a gravação. Partial e uncertain exigem conferência manual; SQLite não garante exactly-once externo.” |

## Textos para copiar

Primeira proposta, para **cancelar**:

```text
abrir chamado: {"title":"FIN-04 fixture VIDEO CANCELAR","description":"Teste controlado para mostrar cancelamento sem gravação.","category":"Rede e Conectividade","requester":"fabio.andrade","priority":3}
```

Envie `não`. Para o teste que será gravado, use título novo/único:

```text
abrir chamado: {"title":"FIN-04 fixture VIDEO NOVO","description":"Teste controlado de criação confirmada.","category":"Rede e Conectividade","requester":"fabio.andrade","priority":3}
```

Envie `editar: Descrição corrigida para a demonstração.`. Confira a versão 2,
reinicie a API com o mesmo banco, espere `Application startup complete` e só então
recarregue a aba ou confirme. O formulário de mensagem aparece após selecionar
um técnico; não inicie outro contexto enquanto demonstra a retomada.

Comando de API sem segredos (Linux, raiz do backend):

```bash
CHAT_STATE_FILE=data/fin04-demo.sqlite3 .venv/bin/python -m uvicorn src.api.app:app --env-file .env --host 127.0.0.1 --port 8001
```

Confirme com `sim`, copie o ID devolvido para o campo numérico abaixo:

```text
adicionar acompanhamento: {"ticket_id":302,"text":"FIN-04 fixture VIDEO: acompanhamento público confirmado."}
```

**302 é o ID do ensaio registrado, não deve ser reutilizado automaticamente para
nova gravação.** Substitua pelo ID que o chat acabou de devolver. Confira prévia
e confirme com `sim`. Abra o chamado no GLPI e confira o solicitante e a Timeline.

## Cliente/staff e restrição de original

A Alternativa C desta versão demonstra somente staff na UI. As permissões de
cliente são cobertura defensiva da API: o conferidor real negou o original #1
para o personagem cliente que não era seu requester. Essa evidência está em
`FIN-04-evidencias.json`; não é uma demonstração de seleção de cliente no front.
Se a banca exigir literalmente os dois perfis na UI, esse critério permanece
pendente de alinhamento do escopo. Não afirme ter demonstrado um seletor inexistente.

## Perguntas técnicas que cada dupla deve saber responder

- Onde são aplicadas permissões? Antes de recuperar, calcular e executar.
- Por que MiniLM e não E5/Chroma? Alternativa C; CPU, matriz normalizada + catálogo.
- Por que há dois bancos/conceitos? Manifesto identifica gerações; SQLite guarda fluxo.
- Se a resposta ao POST se perder? Resultado incerto, conferir GLPI, sem reenvio automático.
- Crescimento de corpus? Contexto selecionado é limitado; desempenho 10× não foi medido.
- O que foi simulado? Falhas e concorrência nos testes; neste ensaio de UI, GLPI,
  MiniLM e Gemini eram reais, com dados fictícios do laboratório.
