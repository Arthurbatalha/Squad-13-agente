# FIN-01 — Instalação reproduzível e validação por máquina

## Situação de aceite

**Parcial: uma máquina validada; segunda máquina e reprodução por outro integrante
pendentes. As jornadas Gemini foram reexecutadas com sucesso na FIN-04.** Não marcar Done apenas por existir README ou por passar em duas venvs.
Aguardam também publicação/revisão do PR desta entrega e evidência da segunda pessoa.

Base: dev_v2 `ebe9df1` (ACO-01 integrada pelo PR #31), branch
`docs/fin-01-instalacao-reproduzivel`. Data da execução: 08/12/2026.
O cartão menciona Chroma por herança; a Alternativa C vigente usa matriz + catálogo.

## Alterações e finalidade

- README consolidado: instalação, dois repositórios, portas, .env, laboratório,
  modelo, primeira indexação, startup/manual, sessões SQLite, confirmação, testes
  e distinção entre simulação e demonstração real.
- requirements-api.txt: versões diretas fixadas (FastAPI 0.162.4, Uvicorn 0.54.0,
  HTTPX 0.28.1); requirements.txt esclarece stack já integrada.
- .env.example: modelo `gemini-3.1-flash-lite-preview`, sem segredos.
- scripts/verify_environment.py: lê ambos os requirements, aceita comentários
  inline e extras (`uvicorn[standard]`), verifica filelock e os imports da API.
- docs/RAG-01.md: exemplos ativos alinhados à porta 8001, --env-file e pasta lumora-frontend.
- docs/api-glpi-v2.md: corrige a conclusão geral de ausência de filtros; MVP
  continua calculando em Python, com RSQL como possibilidade posterior.
- docs/justificativa-arquitetura.md: identifica a decisão atual e preserva o
  histórico de escolhas substituídas sobre frameworks/busca híbrida.
- docs/setup-dependencias.md: elimina instruções ativas incompatíveis com o MVP.
- docs/FIN-01-registro-maquina.md: formulário para outra máquina/pessoa.
- docs/FIN-01-versoes-linux.txt: snapshot das versões efetivamente instaladas;
  evidência Linux, não lock validado em Windows/macOS.

Frontend obrigatório; CLI operacional não é entrega adicional. Matriz guarda
vetores, catálogo identifica fontes/trechos, manifestos/ACTIVE publicam gerações,
SQLite guarda sessões/checkpoints/ações e ledgers. Sem exactly-once externo.

## Máquina 1 — Anthonny, execução local automatizada

Fedora Linux 45 KDE, kernel Linux 7.3.6-300.fc45.x86_64, glibc 2.44;
AMD Ryzen 5 3500U, 8 CPUs lógicas. Python 3.14.10 (64 bits),
Node v22.23.1, npm 10.9.8, Docker 29.10.1, Compose v5.8.1.
Frontend: commit `f39e1f0d04e998d0b6d0b0150dc3867379df62e4`.

A venv `/tmp/fin01-clean` foi criada sem system-site-packages e não reutilizou
pacotes da .venv do projeto. Pip reaproveitou seu cache de downloads. A instalação
ocorreu por PyTorch CPU 2.15.0 e os dois requirements modificados desta entrega.
O snapshot registra torch 2.15.0+cpu e transitivas resolvidas. Os pins diretos
não representam um lock universal das transitivas.

Uma cópia do código base mais os arquivos modificados foi colocada em
`/tmp/fin01-source`. O banco versionado foi separado antes da validação; índice
e SQLite dessa cópia começaram sem dados anteriores. .env privado foi copiado
somente para esse diretório temporário (permissão 0600), nunca para docs/Git.
O laboratório Docker já existia, estava ativo e tinha dados preservados; não foi
recriado do zero. Pesos MiniLM já estavam no cache do usuário. Isso valida primeira
indexação local, não primeiro download de todas as imagens/pesos nem um novo host.

Comandos da seção de instalação foram executados com o Python da venv temporária
no lugar de `python`. `python3.14`/`py -3.14` nos exemplos são instruções de outra
instalação da mesma série; nesta máquina foi usado o interpretador 3.14.10
existente para criar a nova venv. Não se afirma execução Windows/macOS.

## Comandos e resultados observados

| Comando/etapa do README | Resultado |
| --- | --- |
| `python -m venv /tmp/fin01-clean` | Ambiente novo criado |
| `python -m pip install torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu` | Exit 0, torch 2.15.0+cpu |
| `python -m pip install -r requirements.txt -r requirements-api.txt` | Exit 0, instalação completa |
| `python -m pip check` | Exit 0, No broken requirements found |
| `python scripts/verify_environment.py` | Exit 0, versões e imports aprovados no ambiente novo e no existente |
| `python -m scripts.verificar_embeddings --download --batch-size 2 --threads 2` | Exit 0, MiniLM CPU real com fixtures e revisão fixa; cache existente |
| `python -m src.main sync` | Exit 0, published, 40 fontes e 82 trechos, 20.31 s |
| `python -m src.main sync-cases` | Exit 0, published, 218 fontes e 218 trechos, 53.62 s |
| Startup Uvicorn com --env-file .env | API disponível em 8001, sync startup de artigos executado |
| Nova execução manual de sync | Exit 0, no_changes, mesma geração, 11.74 s |
| `npm ci` em cópia limpa do frontend | Exit 0, 0 vulnerabilidades reportadas nessa execução |
| `npm test` | 2 passaram, 0 falhas, 0 skips |
| `npm run build` | Exit 0, 845 ms |
| `npm run dev -- --host localhost --port 5173` | Vite disponível, proxy para 8001 |
| curl pelo frontend: health | HTTP 200, status=ok, adapter=real |
| curl pelo frontend: index/status | HTTP 200, available, source_api_status=available, 40 fontes/82 trechos |
| `python -m pytest -q tests/test_write_guards.py tests/integration/test_write_resume.py` | 23 passed, 1 warning, 4.44 s |
| `python -m pytest -q test tests` no ambiente limpo | 858 passed, 19 subtests passed, 1 warning, 31.93 s |
| `git diff --check` | Sem erros |

Geração de artigos: `01796744935686478568-cb5884`, publicada
`2026-12-08T15:48:55.696050+00:00`, sem geração anterior na primeira publicação.
Geração de casos: `01796745000904406670-5d4404`, publicada
`2026-12-08T15:50:00.937540+00:00`, sem geração anterior.

A suíte automatizada usa GLPI e geradores simulados; FIN-02 carrega MiniLM real
para fixtures. A indexação e as jornadas do navegador são ensaios separados,
com GLPI real do laboratório. Nenhuma gravação GLPI nova é necessária à FIN-01;
a demonstração de escrita e retomada já está registrada em ACO-01.

## Correções/avisos observados

O verificador antigo lia somente requirements.txt e falhava no comentário inline
de filelock. A primeira rodada após incluir a API expôs também a necessidade de
aceitar extras de Uvicorn. Ambos corrigidos e o verificador passou.

A instalação limpa resolveu opentelemetry-api 1.46.1 e FastAPI emitiu um
DeprecationWarning sobre `opentelemetry._logs`; sem falha de teste. Não ocultado.
Houve aviso de cache pip sem permissão em comandos sem rede; não impediu pip check.
A preparação emitiu aviso de contagem de texto maior que 128 tokens antes de
fragmentar; a publicação concluiu com a configuração registrada e os testes de
limites passaram. Não usar esse aviso como prova de truncamento ou de falha.

## Evidência e próxima máquina

Logs locais: `/tmp/fin01-install-torch.log`, `/tmp/fin01-install.log`,
`/tmp/fin01-clean-env.log`, `/tmp/fin01-model.log`, `/tmp/fin01-sync.log`,
`/tmp/fin01-sync-cases.log`, `/tmp/fin01-sync-repeat.log`,
`/tmp/fin01-clean-tests.log`, `/tmp/fin01-front-tests.log`,
`/tmp/fin01-front-build.log`. São temporários; resultados principais estão neste
arquivo e as versões no snapshot anexo.

A segunda pessoa deve seguir somente README, preencher
[registro por máquina](FIN-01-registro-maquina.md) e informar onde precisou de
explicação adicional. Registrar commits, sistema e resultados realmente obtidos.
Não copiar contagens/tempos desta máquina como se fossem nova evidência.
Teste de produção Vercel/Render e instalação em Windows/macOS não realizados.

## Ensaio Gemini e navegador nesta execução

Brave headless com Playwright, viewport 1280x900, frontend instalado por npm ci,
API/GLPI reais e índice novo. Sessões foram criadas pela UI e as cinco jornadas
foram enviadas pelo campo de mensagem (a jornada ambígua teve dois turnos).
Modelo efetivo: gemini-3.1-flash-lite-preview, chave presente no servidor,
timeout 30 s. Não se registrou o valor da chave.

As seis mensagens retornaram HTTP 503 na API: quatro model_unavailable e duas
model_timeout. Uma chamada mínima independente confirmou GoogleAPIError com
code=503, causada por ServerError do provedor; logs HTTP também registraram
503 Service Unavailable e 504 Gateway Timeout em generateContent. Isso é um
bloqueio observado do ensaio real, não aprovação das jornadas. Não houve indicação
de chave ausente ou cota esgotada nessa verificação; não se presume a causa interna
do provedor nem se desativa a validação de fontes para contornar a falha.

A interface exibiu erros controlados. O fluxo completo Gemini da FIN-01 deve ser
reexecutado quando o provedor responder. Evidência sanitizada das respostas:
`/tmp/fin01-chat.json`. Capturas locais `/tmp/fin01-chat-*.png`.

O modo alternativo documentado `CHAT_RESPONSE_MODE=excerpts` foi conferido pelo
mesmo frontend/Brave após reiniciar a API: pergunta de VPN Windows, HTTP 200,
reply=text, answer_status=answered, duas fontes. Captura local:
`/tmp/fin01-excerpts.png`. Essa recuperação usa GLPI/MiniLM/índice reais e não
chama Gemini; não resolve a pendência do ensaio de geração.

## Reexecução com timeout e tentativa adicional

O .env privado do backend foi ajustado para GEMINI_TIMEOUT_SECONDS=60 e
GEMINI_MAX_RETRIES=1, sem alterar o modelo. Uma chamada mínima respondeu em
3.9 s. Depois, API e Lumora foram reiniciados a partir das pastas normais do
projeto, mantendo o estado privado existente; esta rodada não substitui a
instalação limpa nem representa uma segunda máquina.

A suíte completa foi repetida com os novos valores: 858 passed,
19 subtests passed em 36.14 s. Os testes automatizados usam modelos injetados;
a aprovação não comprova estabilidade do provedor real.

Resultado final do navegador nessa reexecução: seis mensagens nas cinco jornadas
(uma com dois turnos), todas HTTP 503 / model_unavailable. Uma consulta de casos
conseguiu planejar com HTTP 200 no provedor, mas a geração posterior falhou em
503. Portanto o ajuste não resolveu a indisponibilidade do fluxo real; o sucesso
isolado da chamada mínima não permite declarar Gemini aprovado. Evidência:
`/tmp/fin01-chat-retry.json` e capturas `/tmp/fin01-chat-retry-*.png`.
API em 8001 e Vite em 5173 foram deixados ativos para teste manual.

## Atualização de evidência pela FIN-04

Em 08/12/2026, a nova chave permitiu as jornadas reais de procedimento,
esclarecimento, recusa, consulta estruturada, pergunta mista e caso semelhante
pelo frontend, todas HTTP 200. Os registros anteriores de 503/504 ficam como
histórico, não como estado atual do ensaio. Resultados e versão candidata em
[FIN-04](FIN-04.md) e [evidências](FIN-04-evidencias.json). Não se promete
disponibilidade futura do provedor. A FIN-01 segue parcial por faltar outra
máquina e a reprodução por outro integrante.
