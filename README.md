# Lumora — Squad 13

Chat de suporte sobre artigos, chamados e soluções técnicas do GLPI. O frontend
React é obrigatório na demonstração do MVP. Os comandos de CLI abaixo são
operações de preparação/diagnóstico; não constituem uma entrega extra de chat.

## Arquitetura vigente — Alternativa C

Python executa autorização, paginação, filtros, datas, contagens e agrupamentos.
O LLM propõe argumentos validados e gera respostas apoiadas nas fontes permitidas;
não calcula totais nem concede permissões. A API v2 admite RSQL em contratos
específicos, mas o MVP coleta a coleção completa e calcula em Python. As formas
antigas de parâmetros ignoradas não comprovam ausência geral de filtros.

- Preparação: html2text; MiniLM `paraphrase-multilingual-MiniLM-L12-v2` em CPU,
  revisão `e8f8c211226b894fcb81acc59f3b34ba3efd5f42`, 128 tokens com especiais,
  vetores float32 de 384 dimensões normalizados.
- Vetores: matriz `vectors.npy` + catálogo `catalog.json` por geração local.
  **Chroma e E5 pertencem à arquitetura anterior e não são usados.**
- Manifestos: configuração, assinaturas, hashes e identidade da geração.
  O ponteiro `ACTIVE` publica uma candidata validada sem misturar gerações.
- SQLite: sessões, checkpoint LangGraph, ações/versões/resultados e ledgers
  operacionais. Não guarda os vetores. Não garante exactly-once no GLPI externo.
- LangChain integra Gemini; LangGraph controla pausa/retomada. A antiga proibição
  de frameworks foi substituída pela Alternativa C.

## 1. Requisitos e repositórios

Use CPython **3.14 de 64 bits** (série em `.python-version`), Git, Docker Engine
com Compose v2, Node.js 22 e npm. Dependências diretas Python estão fixadas nos
dois requirements; transitivas continuam resolvidas pelo pip. O frontend usa seu
próprio package-lock.json com `npm ci`. A combinação observada e a situação da
segunda máquina estão em [docs/FIN-01.md](docs/FIN-01.md).

Clone os dois repositórios como pastas irmãs. Comandos a partir da pasta pai:

```bash
git clone --branch dev_v2 https://github.com/Arthurbatalha/Squad-13-agente.git
git clone https://github.com/isaaarx/lumora-frontend.git
cd Squad-13-agente
```

Para revisar uma branch antes do merge, use o nome da branch do PR no lugar de
`dev_v2`. Registre `git rev-parse HEAD` em ambos os repositórios.

## 2. Instalar o backend

Linux/macOS (substitua python3.14 pelo executável local dessa série):

```bash
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu
python -m pip install -r requirements.txt -r requirements-api.txt
python --version
python -m pip check
python scripts/verify_environment.py
```

Windows PowerShell, na raiz do backend:

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu
python -m pip install -r requirements.txt -r requirements-api.txt
python --version
python -m pip check
python scripts/verify_environment.py
```

Se a política de execução impedir ativação no Windows, use diretamente
`.\.venv\Scripts\python.exe` no lugar de `python`. O passo PyTorch seleciona a
build CPU; não é necessário CUDA. Imports não baixam pesos do modelo.

## 3. Laboratório GLPI e configuração privada

Na raiz do backend, Linux/macOS:

```bash
cp .env.example .env
cp lab/.env.example lab/.env
docker compose -f lab/docker-compose.yml up -d --build
docker compose -f lab/docker-compose.yml ps
```

PowerShell usa `Copy-Item .env.example .env` e
`Copy-Item lab/.env.example lab/.env`, seguidos dos mesmos comandos Docker.
Não sobrescreva arquivos .env existentes; edite os campos necessários.
O GLPI fica em http://localhost:8080. O login de laboratório é `glpi` / `glpi`.
O banco já vem semeado com dados fictícios; não rode o seed novamente.
Se contêineres existentes estiverem apenas parados, use `docker compose -f
lab/docker-compose.yml start`. Não use `down -v` para resolver conexão recusada:
isso apaga os dados e as gravações de demonstração.

Edite o `.env` **da raiz do backend**, conforme `.env.example`:

```dotenv
CHAT_BACKEND=real
CHAT_RESPONSE_MODE=gemini
CHAT_CHARACTER_SOURCE=glpi
GEMINI_API_KEY=
GEMINI_MODEL=gemini-3.1-flash-lite-preview
GLPI_BASE_URL_V1=http://localhost:8080/api.php
GLPI_BASE_URL_V2=http://localhost:8080/api.php/v2
GLPI_CLIENT_ID=
GLPI_CLIENT_SECRET=
GLPI_USERNAME=glpi
GLPI_PASSWORD=glpi
APP_TIMEZONE=America/Fortaleza
GLPI_SOURCE_TIMEZONE=
RAG01_COOKIE_SECURE=0
```

Preencha client_id e client_secret do laboratório usando
[lab/oauth-client.md](lab/oauth-client.md); chaves reais nunca são copiadas para
documentos, Git ou frontend. `lab/.env` configura o Docker, não o chatbot.
Configure `GLPI_SOURCE_TIMEZONE` somente após conferir o fuso da origem se suas
datas vierem sem offset. Datas com offset preservam o instante; calendário da
aplicação usa America/Fortaleza. Veja [CON-04](docs/CON-04.md).

Para testar sem Gemini, use `CHAT_RESPONSE_MODE=excerpts`: exibe trechos reais,
não uma resposta gerada. `auto` escolhe Gemini se houver chave. Para simular
apenas os estados da UI, `CHAT_BACKEND=mock`; esse modo não comprova GLPI,
recuperação ou Gemini. Personagens `fixtures` também são simulação explícita.

## 4. Modelo e primeira indexação

Com ambiente ativo, laboratório acessível e .env preenchido:

```bash
python -m scripts.verificar_embeddings --download --batch-size 2 --threads 2
python -m src.main sync
python -m src.main sync-cases
```

O primeiro comando permite baixar a revisão fixa, usa fixtures sintéticas e
verifica o MiniLM real em CPU. Não é ensaio GLPI/Gemini. Pode demorar conforme a
rede; os pesos ficam no cache Hugging Face do usuário. Os comandos sync leem o
GLPI pelo cliente comum com paginação completa e publicam arquivos locais.
Retorno 0 significa publicação/no_changes; 1 indica falha. Não há gravação no
GLPI nesses comandos. A ingestão de casos percorre as Timelines elegíveis.

Artigos e casos possuem gerações e estados independentes:

| Local | Finalidade |
| --- | --- |
| `data/index/article/` | Artigos publicados |
| `data/index/case/` | Casos técnicos sanitizados |
| `gen-*/manifest.json`, `catalog.json`, `vectors.npy` | Geração imutável |
| `ACTIVE` e `sync_manifest.json` por coleção | Publicação e assinatura |
| `data/article_sync_runs.sqlite3`, `data/case_sync_runs.sqlite3` | Tentativas e resultados |
| `data/*_sync.lock.sqlite3` | Exclusão entre processos de sincronização |
| `data/agent_state.sqlite3` | Sessões, checkpoints e ações |
| `data/agent_state.sqlite3.confirmation-locks/` | Serialização local de retomada |

O startup da API sincroniza **artigos**. Casos são publicados manualmente com
`sync-cases`. Depois, mensagens consultam a geração publicada e codificam apenas
a pergunta; não sincronizam nem recalculam embeddings de documentos. Uma falha
preserva a geração válida anterior e sinaliza `stale`; sem geração, `unavailable`.
Leituras ainda aplicam autorização e elegibilidade atual dos casos. Não apague o
SQLite ou o índice para tentar resolver resultado parcial/incerto.

## 5. Iniciar API e frontend

Terminal 1, raiz do backend com ambiente ativo:

```bash
python -m uvicorn src.api.app:app --env-file .env --host 127.0.0.1 --port 8001
```

`--env-file .env` carrega CHAT_BACKEND antes de criar o app. Aguarde
`Application startup complete`. Porta 8080 é do GLPI; 8001 é da API.

Terminal 2, a partir da raiz do backend:

```bash
cd ../lumora-frontend
npm ci
npm test
npm run build
npm run dev -- --host localhost --port 5173
```

Se o proxy local for diferente, crie `.env.local` no **frontend** com
`VITE_API_PROXY=http://127.0.0.1:8001` e reinicie o Vite. Não coloque a chave
Gemini no frontend. Abra http://localhost:5173 e escolha um técnico fictício do
laboratório; o servidor atribui o papel staff e a autorização. Não há seleção
livre de privilégios na UI.

Terminal 3, com curl (no Windows use curl.exe):

```bash
curl http://localhost:5173/api/health
curl http://localhost:5173/api/index/status
```

Health deve indicar `adapter=real`. Índice deve estar `available` para o ensaio
normal; `stale` exige registrar a falha da atualização e `unavailable` não é base
vazia. Health sozinho não comprova Gemini, GLPI ou qualidade de resposta.

## 6. Jornadas e confirmação

Teste pela UI:

1. “Como configuro a VPN corporativa no Windows?” — resposta com fontes.
2. “Como configuro a VPN?” — esclarecimento; responda “Windows”.
3. “Quantos chamados estão abertos no momento?” — cálculo no backend Python.
4. “A VPN cai depois de alguns segundos. Já aconteceu antes? O que resolveu?” —
   casos com solução vinculada e referências.
5. “Qual é a política de home office da empresa?” — recusa sem evidência.

Respostas variam com o corpus e precisam ser conferidas nas fontes.
Para demonstrar escrita somente no laboratório, use um título fixture único:

```text
abrir chamado: {"title":"FIN-01 fixture revisao","description":"Teste controlado de confirmação.","category":"Rede e Conectividade","requester":"fabio.andrade","priority":3}
```

Leia a prévia. `não` cancela; `editar: nova descrição` gera nova versão;
`sim` confirma explicitamente a versão exibida. O frontend envia action_id e
version à rota decisions; texto/modelo/evidência não concede aprovação.
Para acompanhamento, substitua ID_DO_TESTE pelo número criado:

```text
adicionar acompanhamento: {"ticket_id":ID_DO_TESTE,"text":"FIN-01 fixture: acompanhamento público."}
```

Confirme somente se desejar gravar e confira o requester e a Timeline no GLPI.
Em `partial`, preserve ticket_id e confira a associação. Em `uncertain`, confira
se o GLPI aplicou a operação antes de iniciar outra ação. Uma nova confirmação
não reenvia nem repara automaticamente. Veja [ACO-01](docs/ACO-01.md) e
[ACO-04](docs/ACO-04.md). Para retomar, reinicie a API preservando o SQLite e
reabra a aba no mesmo navegador/origem; a sessão usa cookie HttpOnly. O contrato
atual não devolve a transcrição completa após recarregar a página.

## 7. Testes e evidência em duas máquinas

Primeiro baixe a revisão fixa conforme seção 4: a avaliação FIN-02 offline usa
MiniLM real com fixtures e gerador determinístico. Com ambiente ativo:

```bash
python scripts/verify_environment.py
python -m pip check
python -m pytest -q tests/test_write_guards.py tests/integration/test_write_resume.py
python -m pytest -q test tests
```

Os testes automatizados usam clientes/geradores injetados e SQLite/índices
temporários. Não comprovam por si só uma resposta Gemini real. A demonstração
real exige laboratório, índice, chave/cota e conferência das fontes; o relatório
FIN-02 histórico não substitui essa conferência integral.

Em **cada máquina**, registre sistema, CPU, Python, Node/npm, Docker/Compose,
commits dos dois repositórios, comandos, códigos de saída, resultados e correções
sem segredos. Use [modelo de registro](docs/FIN-01-registro-maquina.md).
[FIN-01](docs/FIN-01.md) registra o que realmente foi executado; duas venvs na
mesma máquina não satisfazem o requisito de dois integrantes/máquinas.

Se o provedor devolver `model_unavailable` (503) ou `model_timeout`, registre o
erro e o horário. `excerpts` permite conferir recuperação sem geração, mas não
comprova Gemini. Chave ausente, cota e indisponibilidade são situações diferentes;
não altere permissões, corte ou validação de fontes para esconder a falha.

## 8. Publicação e limites

Vercel publica o frontend; `vercel.json` encaminha `/api` para uma API HTTPS.
VITE_API_PROXY vale somente no desenvolvimento. A API publicada precisa ter sua
própria configuração privada, MiniLM, índices e acesso ao GLPI. `localhost:8080`
na nuvem não alcança o laboratório do seu PC. Configure RAG01_COOKIE_SECURE=1
atrás de HTTPS e preserve sessão/índices em armazenamento durável. Arquivos locais
em serviços efêmeros se perdem ao reiniciar; não anuncie retomada durável sem
validar o armazenamento do deploy. O deploy não foi validado pela FIN-01 local.

As telas de listagem/edição do Lumora ainda usam fixtures locais; a conversa
usa a API. Gemini não tem busca livre na internet. O corte de similaridade 0.45
é provisório, sujeito à RAG-02. Extensões de escrita fora de abertura e
acompanhamento público continuam desabilitadas.

## Referências

[Enunciado](docs/enunciado.md), [rubrica](docs/rubrica.md),
[arquitetura e rastreabilidade (FIN-03)](docs/FIN-03.md),
[justificativa de arquitetura](docs/justificativa-arquitetura.md),
[API GLPI](docs/api-glpi-v2.md), [ING-03](docs/ING-03.md),
[ING-05](docs/ING-05.md), [SIM-05](docs/SIM-05.md),
[RAG-01](docs/RAG-01.md), [perguntas de referência](docs/perguntas-de-referencia.md).
Diagnóstico somente leitura: `python -m scripts.coletar_dados --help`.
`seed/` contém o gerador do corpus de laboratório, não é etapa de instalação do chat.

## Ensaio da apresentação (FIN-04)

Roteiro de até cinco minutos, perguntas para copiar, duração técnica observada e
pendências de participação coletiva estão em [FIN-04](docs/FIN-04.md) e no
[roteiro do vídeo](docs/FIN-04-roteiro-video.md). Para preservar as sessões
existentes, é possível selecionar um banco separado antes de iniciar a API:

```bash
CHAT_STATE_FILE=data/fin04-demo.sqlite3 python -m uvicorn src.api.app:app --env-file .env --host 127.0.0.1 --port 8001
```

Use o mesmo arquivo em todo reinício do ensaio. Isso não repara banco corrompido
nem recupera/reenvia ações antigas incertas. Em PowerShell, defina primeiro
`$env:CHAT_STATE_FILE="data/fin04-demo.sqlite3"` e use o comando Python normal.
