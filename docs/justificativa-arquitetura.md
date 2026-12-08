# Arquitetura: decisão vigente e histórico

A Alternativa C substitui as escolhas históricas abaixo. O MVP usa html2text,
MiniLM multilíngue em CPU, vetores normalizados e índice local de matriz + catálogo
por geração (sem Chroma). LangChain integra o Gemini e LangGraph controla o fluxo
com checkpoint SQLite. O SQLite também registra sessões, confirmações e resultados;
não armazena os vetores. Manifestos e ACTIVE identificam gerações publicadas.

A recuperação atual usa similaridade de cosseno sobre vetores autorizados;
não declarar busca híbrida ou qualidade de ranking validada só pela PoC histórica.
Filtros e estatísticas do MVP são determinísticos em Python após autorização.
O Gemini recebe somente o contexto selecionado pelo servidor; portanto a frase
histórica sobre processamento estritamente local não descreve a geração atual.

Instalação vigente: [README](../README.md). Arquitetura e rastreabilidade: [FIN-03](FIN-03.md). Evidência de reprodução: [FIN-01](FIN-01.md).

## Histórico anterior à Alternativa C

### 3.3 - Escolha da Técnica de Recuperação

A técnica de recuperação selecionada para o núcleo do sistema *Retrieval-Augmented Generation* (RAG) é a Busca Híbrida. Esta abordagem consiste na combinação sinérgica entre a busca lexical (baseada em correspondência exata de palavras-chave) e a busca semântica (baseada em vetores densos). A adoção de um método isolado apresenta limitações críticas no contexto de suporte técnico: enquanto a busca puramente semântica pode falhar ao tentar recuperar identificadores precisos (como IDs de chamados, siglas de hardware ou códigos de erro específicos), a busca puramente lexical falha ao lidar com sinônimos ou descrições contextuais de um problema. A Busca Híbrida resolve esse paradigma, garantindo alta precisão no resgate de termos exatos e, simultaneamente, compreendendo o contexto da solicitação.

No que tange à implementação, optou-se pela construção de uma arquitetura baseada em bibliotecas nativas especializadas, notadamente `sentence-transformers` para a geração das representações vetoriais (embeddings) e `scikit-learn` para a execução dos cálculos métricos, como a similaridade de cosseno. Esta decisão técnica exclui deliberadamente o uso de *frameworks* de abstração de alto nível, como LangChain ou LlamaIndex. A justificativa para essa escolha fundamenta-se em três pilares: (I) o controle absoluto e granular sobre o fluxo de dados e paginação, essencial para a integração com a API customizada do GLPI; (II) a eliminação do *overhead* computacional inerente a *frameworks* genéricos, otimizando o tempo de resposta; e (III) a segurança da informação, garantindo que todo o processamento e a geração de embeddings ocorram estritamente em ambiente local, sem o tráfego não intencional de dados sensíveis corporativos para APIs externas não homologadas.

### 4.2 - Justificativa Técnica baseada na Prova de Conceito (PoC)

A escolha pela arquitetura de busca híbrida e pelo desenvolvimento *in-house* foi integralmente validada pelos testes executados durante a *sprint* atual e pelos resultados empíricos da Prova de Conceito (PoC). O ambiente de validação simulou o fluxo completo de atendimento, submetendo o sistema a dados reais extraídos da base de conhecimento e do histórico de tickets.

A PoC demonstrou, de forma inequívoca, a eficácia do sistema ao processar casos com alta ambiguidade informacional. Em cenários reais de suporte, é padrão que o usuário final (leigo) relate incidentes utilizando um vocabulário informal e desprovido de jargões de TI. Durante os testes, o componente de busca vetorial foi capaz de projetar essas descrições ambíguas em um espaço vetorial de alta dimensionalidade, mapeando com precisão a intenção subjacente do usuário para a documentação técnica correspondente e para os procedimentos padronizados de resolução. A validação comprova que a topologia híbrida escolhida não apenas recupera a informação correta, mas atua como uma camada de tradução semântica entre o problema relatado pelo colaborador e a solução técnica armazenada no GLPI.
