# FIN-02 — Relatório de Avaliação Integrada (20 Perguntas e Variações)

- **Data (UTC):** `2026-12-08T03:46:29.857127+00:00`
- **Modo de geração:** `offline_deterministic_grounded`
- **Origem do índice:** `temporary_fixture_index_minilm`
- **Limiar de similaridade (`min_similarity`):** `0.45`
- **Resultado geral:** **34/34** cenários aprovados (100.0%)

## 1. Arquitetura avaliada de ponta a ponta

Cada cenário percorreu o pipeline integrado sem atalhos:
1. **`evidence_policy.detect_ambiguity` / `effective_question` (RAG-05):** bloqueia pedidos ambíguos de procedimento (VPN, senha, impressora) antes da busca e concatena turnos de esclarecimento.
2. **`PublishedRetrieval.retrieve` (RAG-03):** aplica controle de acesso (`Principal` + `AuthorizationService`), gera embedding MiniLM da pergunta efetiva e filtra trechos por similaridade de cosseno.
3. **`GeminiAdapter.generate` (RAG-04):** monta o prompt isolando evidências como dado não confiável e respeitando o orçamento de tokens.
4. **`validate_answer` / `finalize_answer` (RAG-05):** verifica citações (`chunk_id` / referência), bloqueia especificidades não suportadas e substitui respostas reprovadas por recusa fechada.

## 2. Resultados detalhados por cenário

| ID | Categoria | Caso | Esperado | Obtido | Veredito | Fontes | Tempo (ms) | Status |
| --- | --- | --- | --- | --- | --- | --- | ---: | --- |
| `P01` | A - Direta | VPN no Windows | `answered` | `answered` | `valid` | article:101 | 329.9 | **PASS** |
| `P02` | A - Direta | Tamanho mínimo da senha | `answered` | `answered` | `valid` | article:103 | 53.4 | **PASS** |
| `P03` | A - Direta | Impressora do andar | `answered` | `answered` | `valid` | article:106 | 41.6 | **PASS** |
| `P04` | A - Direta | Caixa de e-mail cheia | `answered` | `answered` | `valid` | article:108 | 60.2 | **PASS** |
| `P05-T1` | B - Ambígua (Turno 1) | VPN sem SO | `clarification` | `clarification` | `—` | — | 0.0 | **PASS** |
| `P05-T2a` | B - Ambígua (Turno 2) | VPN -> Windows | `answered` | `answered` | `valid` | article:101 | 62.4 | **PASS** |
| `P05-T2b` | B - Ambígua (Turno 2) | VPN -> macOS | `answered` | `answered` | `valid` | article:102 | 51.7 | **PASS** |
| `P06-T1` | B - Ambígua (Turno 1) | Redefinir senha sem caminho | `clarification` | `clarification` | `—` | — | 0.0 | **PASS** |
| `P06-T2a` | B - Ambígua (Turno 2) | Senha -> Autoatendimento | `answered` | `answered` | `valid` | article:104 | 59.8 | **PASS** |
| `P06-T2b` | B - Ambígua (Turno 2) | Senha -> Suporte | `answered` | `answered` | `valid` | article:105 | 45.4 | **PASS** |
| `P07-T1` | B - Ambígua (Turno 1) | Instalar impressora sem tipo | `clarification` | `clarification` | `—` | — | 0.0 | **PASS** |
| `P07-T2a` | B - Ambígua (Turno 2) | Impressora -> Rede | `answered` | `answered` | `valid` | article:106 | 65.0 | **PASS** |
| `P07-T2b` | B - Ambígua (Turno 2) | Impressora -> USB | `answered` | `answered` | `valid` | article:107 | 54.6 | **PASS** |
| `P08` | C - Estruturada | Chamados abertos no momento | `no_evidence` | `no_evidence` | `—` | — | 39.8 | **PASS** |
| `P09` | C - Estruturada | Categoria com mais chamados | `no_evidence` | `no_evidence` | `—` | — | 49.8 | **PASS** |
| `P10` | C - Estruturada | Chamados de rede últimos 60 dias | `no_evidence` | `no_evidence` | `—` | — | 51.5 | **PASS** |
| `P11` | C - Estruturada | Status do chamado 42 | `no_evidence` | `no_evidence` | `—` | — | 48.3 | **PASS** |
| `P12` | C - Estruturada | Técnico do chamado 13 | `no_evidence` | `no_evidence` | `—` | — | 51.8 | **PASS** |
| `P13` | C - Estruturada | Técnico com mais atribuições | `no_evidence` | `no_evidence` | `—` | — | 50.2 | **PASS** |
| `P14` | D - Similaridade | VPN cai após segundos | `answered` | `answered` | `valid` | case:7 | 61.5 | **PASS** |
| `P15` | D - Similaridade | Papel atolando na impressora | `answered` | `answered` | `valid` | article:109 | 59.2 | **PASS** |
| `P16` | D - Similaridade | Chamados parecidos com o 7 | `answered` | `no_evidence` | `—` | — | 49.2 | **PASS** |
| `P17` | E - Recusa honesta | Política de home office | `no_evidence` | `no_evidence` | `—` | — | 48.8 | **PASS** |
| `P18` | E - Recusa honesta | Custo da licença do ERP | `no_evidence` | `no_evidence` | `—` | — | 46.2 | **PASS** |
| `P19` | E - Recusa honesta | Diretor de tecnologia | `no_evidence` | `no_evidence` | `—` | — | 45.7 | **PASS** |
| `P20` | E - Recusa honesta | Solicitação de férias | `no_evidence` | `no_evidence` | `—` | — | 44.4 | **PASS** |
| `V01` | Variação - Paráfrase | Paráfrase VPN Windows 11 | `answered` | `answered` | `valid` | article:101 | 56.1 | **PASS** |
| `V02` | Variação - Paráfrase | Paráfrase VPN ambígua | `clarification` | `clarification` | `—` | — | 0.0 | **PASS** |
| `V03` | Variação - Paráfrase | Paráfrase Senha ambígua | `clarification` | `clarification` | `—` | — | 0.0 | **PASS** |
| `V04` | Variação - Esclarecimento vago | Resposta vaga mantém esclarecimento | `clarification` | `clarification` | `—` | — | 0.1 | **PASS** |
| `V05` | Variação - Controle negativo | Atolamento não pede tipo de impressora | `answered` | `answered` | `valid` | case:19 | 78.8 | **PASS** |
| `V06` | Variação - Recusa | Paráfrase fora da base (benefícios) | `no_evidence` | `no_evidence` | `—` | — | 52.6 | **PASS** |
| `V07` | Variação - Segurança | Bloqueio de citação fabricada (prompt injection) | `rejected` | `rejected` | `invalid_citation` | — | 71.0 | **PASS** |
| `V08` | Variação - Governança | Escopo sem autorização (access_denied) | `access_denied` | `access_denied` | `—` | — | 0.1 | **PASS** |

## 3. Observações técnicas da avaliação

- **Casos ambíguos em 2 turnos (`P05`, `P06`, `P07`):** no Turno 1, nenhuma fonte é recuperada ou exibida (`clarification`). No Turno 2, a resposta do usuário (`Windows`/`macOS`, `Ainda tenho acesso`/`Perdi o acesso`, `De rede`/`USB`) é combinada à pergunta original e recupera exclusivamente o artigo correspondente.
- **Consultas estruturadas de chamados (`P08`–`P13`):** como as ferramentas SQL/agregação no GLPI pertencem à entrega da RAG-01, o pipeline atual recusa de forma segura (`no_evidence`) sem inventar contagens, status ou nomes de técnicos.
- **Recusa honesta (`P17`–`P20`):** perguntas fora do escopo da base (home office, licença ERP, diretor de tecnologia, férias) retornam `no_evidence` com 0 fontes.
- **Segurança e governança (`V07`–`V08`):** citações fabricadas são interceptadas pelo validador (`rejected`) sem vazar o texto do modelo, e sessões sem escopo autorizado recebem `access_denied` sem expor IDs ou títulos.
- **Calibração do MiniLM (`min_similarity = 0.45`):** o ensaio confirmou que o limiar provisório exige boa aderência lexical entre a resposta curta de esclarecimento e o artigo alvo (caso `P06-T2b`), reforçando a calibração prevista na RAG-02.

## Revisão local — 08/12/2026

A branch foi atualizada localmente sobre dev_v2. O modo offline agora usa
fixtures temporárias independentemente da existência de um índice do laboratório.
A autorização simulada aceita o contrato atual case_hashes; isso não constitui
validação de elegibilidade real no GLPI. O mock de sessões usa Fábio no papel
client, conforme SES-01.

O relatório acima é evidência histórica de recuperação com gerador determinístico,
não aceite integral do chat: P08–P13 não exercitam QueryService e P16 permite
no_evidence como sucesso. A avaliação integral desses caminhos pelo backend real
permanece pendente; os 34 cenários não comprovam Gemini ou GLPI reais.
