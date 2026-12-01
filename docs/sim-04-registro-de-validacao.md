## SIM-04 — Validação de elegibilidade, privacidade e sugestões de casos

> Bloco para anexar a `docs/perguntas-de-referencia.md`. Campos marcados **[preencher]** só podem ser
> preenchidos depois de rodar; não registrar resultado que não foi observado.

### O que cada camada de teste prova (e o que não prova)

| Camada | Arquivo | Prova | Não prova |
| --- | --- | --- | --- |
| Regra | `test/test_case_security.py` | Elegibilidade (status 5/6, lixeira, `Solution` válida), `Followup` não vira solução, solução vazia/rejeitada, edição, autoria × técnico atribuído, remoção de dados pessoais e fail-closed, coleta sem Timeline de inelegíveis, coleta incompleta bloqueada | Qualidade semântica do MiniLM; GLPI real |
| Integração local | `test/integration/test_case_index.py` | `LocalIndexStore` real (geração, ACTIVE, publicação atômica), só elegíveis no índice, próprio ID excluído, mesma categoria/outro problema, ausência de evidência, revogação (lixeira, reabertura, edição, remoção de `Solution`) bloqueada antes da reindexação, falha de publicação preserva a geração anterior, teto único ao combinar artigos e casos | Pesos reais do MiniLM (vetores por marcador, `ModelSpy`); GLPI real; Gemini |
| Ensaio real pelo front | manual | Ver abaixo | — |

Alternativa C: sem Chroma e sem E5. O índice testado é o local (matrizes NumPy + catálogo).

### Perguntas 14–16 e negativos

| # | Pergunta / cenário | Esperado | Observado | Fonte citada |
| --- | --- | --- | --- | --- |
| 14 | **[preencher com o texto de `perguntas-de-referencia.md`]** | Casos com `Solution`, ticket de origem e datas | **[preencher]** | **[preencher]** |
| 15 | **[preencher]** | idem | **[preencher]** | **[preencher]** |
| 16 | **[preencher]** | idem | **[preencher]** | **[preencher]** |
| N1 | Mesma categoria, outro problema | Sem sugestão | **[preencher]** | — |
| N2 | Solução ausente / vazia / rejeitada | Sem sugestão | **[preencher]** | — |
| N3 | `Followup` dizendo "resolvido" | Sem sugestão | **[preencher]** | — |
| N4 | Caso na lixeira | Sem sugestão | **[preencher]** | — |
| N5 | Pedir similares ao próprio ID | Próprio chamado fora | **[preencher]** | — |
| N6 | Solução editada/removida depois de publicar | Bloqueado até reindexar | **[preencher]** | — |
| N7 | Falha de publicação após revogação | Bloqueio mantido; geração anterior ativa | **[preencher]** | — |

### Comandos executados

```text
python -m pytest -q test/test_case_security.py
python -m pytest -q test/test_case_index.py
Resultado: [preencher: passed/failed, data, máquina, versão do Python]
Ensaio real pelo front (Gemini + MiniLM real + GLPI do laboratório): [preencher ou "não realizado"]
```

### Limites declarados

- Testes automatizados usam GLPI e MiniLM simulados; não substituem o ensaio com os pesos reais.
- O ensaio 10× fica apenas no OPT-01; aqui só se mostra o teto de trechos/contexto independente do corpus.
- Gemini não é exercitado nos testes de regra nem de integração.
