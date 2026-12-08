# Instalação da stack vigente — Alternativa C

O guia executável é o [README](../README.md). Use CPython 3.14 de 64 bits e
instale requirements.txt junto com requirements-api.txt no mesmo ambiente.
As dependências diretas estão fixadas; a instalação ainda resolve transitivas.
Evidências e limitações por máquina estão em [FIN-01](FIN-01.md).

A preparação usa html2text. MiniLM roda em CPU e seus pesos são carregados sob
demanda, nunca apenas pela importação dos módulos da aplicação. O comando
`python -m scripts.verificar_embeddings --download` baixa a revisão registrada
antes da primeira indexação. O cache pode ser reutilizado depois.

LangChain/Gemini e LangGraph/SQLite estão integrados e permitidos na Alternativa C.
A antiga proibição geral de frameworks e a orientação de instalar BeautifulSoup
manualmente não representam o fluxo atual. Chroma não é dependência do MVP.
A recuperação usa matriz NumPy + catálogo; manifesto registra gerações; SQLite
armazena fluxo, ações e registros operacionais, conforme ING-03/05 e ACO-04.

Copie .env.example da raiz para .env na raiz, preenchendo credenciais somente
no arquivo privado. lab/.env configura o Docker e não substitui o .env do chatbot.
O frontend obrigatório está em isaaarx/lumora-frontend; use npm ci a partir do
package-lock.json daquele repositório. CLI operacional não é entrega extra.
