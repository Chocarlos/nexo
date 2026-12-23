# Benchmark GraphRAG / retrieval arquitectonico

🌐 **Español** · [English](graphrag-benchmark.en.md)

Reproducible con: `python benchmarks/bench_retrieval.py [--json out.json --md out.md]`.
Validado por `tests/test_bench_retrieval.py`. Local, sin red ni modelo.

## Pregunta

La auditoria pide medir si consultas arquitectonicas tipo "que modulos dependen de
`risk_policy.py`" mejoran con el grafo de codigo frente a retrieval lexico/BFS
tradicional (Vista B).

## Metodo (corregido 24-10-2026, issue #0053)

- **Ground truth**: importadores REALES del modulo objetivo, con parseo AST exacto
  (`import` / `from-import`, incluidos relativos). Determinista.
- **Inventario fresco garantizado**: `refresh(force=True)` re-indexa completo. El
  refresh incremental reutiliza entradas del indice en `.chatbot_data` cuando el
  mtime no cambia; sobre un checkout con indice stale el grafo se construia
  incompleto y las metricas caian (0.20/0.067) sin que el grafo hubiera cambiado.
- **Metrica con score alineada**: `CodeKnowledgeGraph.get_import_dependents`
  (solo aristas IMPORTS) contra ground truth de importadores puro.
  `get_dependents` (IMPORTS+CALLS heuristicas, la primitiva de la vista C de
  impacto) se reporta como recuento suplementario sin score: mide otra cosa
  (dependientes reales, incluidas llamadas), no es comparable contra el ground
  truth de importadores.
- **Baseline lexico**: archivos cuyo texto contiene el token del modulo (lo que
  daria un grep/retrieval por palabra) — ruidoso por substrings/comentarios.
- Se reportan precision, recall y latencia de cada metodo contra el ground truth.

## Correcciones incluidas (por que cambiaron los numeros)

1. **Inventario stale**: corridas anteriores sobre el checkout principal reusaban
   el indice incremental de `.chatbot_data` (parcial/desactualizado) y produjeron
   precision 0.20 / recall 0.067. Con re-index completo el mismo grafo, sin cambios
   de codigo, mide 1.0/1.0.
2. **Ground truth con falso positivo**: el patron regex anterior cruzaba lineas
   (`\s` matchea `\n`) y contaba como importador de `risk_policy` a un archivo que
   solo asignaba una variable homonima (`risk_policy = getattr(...)`), inflando el
   GT de 26 a 27 y castigando el recall. El GT ahora se parsea con AST.
3. **Metrica desalineada**: `get_dependents` agrega aristas CALLS heuristicas
   (correcto para impacto pre-patch, sesgado como sustituto de "quien importa").
   La metrica con score usa el scope IMPORTS; la vista C mantiene `get_dependents`.

## Resultado medido (este repo, 24-10-2026, backend NetworkXBackend)

| Metodo | Precision (avg) | Recall (avg) | Latencia ms (avg) |
|---|---:|---:|---:|
| Grafo (`get_import_dependents`) | **1.0** | **1.0** | ~1.7 |
| Lexico (baseline) | 0.42 | 1.0 | ~272 |

Por consulta el grafo da 1.0/1.0 en las cinco; el lexico cae a 0.11-0.67 segun la
genericidad del token (misma recall: todo archivo importador menciona el token).
Los "dependientes reales" (imports+calls) coinciden con los importadores en las
cinco consultas de este repositorio: a nivel archivo, quien llama tambien importa.

Vista C: cambiar `nexo/jobs.py` afecta 114 dependientes directos y 61 tests
(riesgo CRITICAL) en ~7 ms.

## Recomendacion (honesta, basada en evidencia)

- **Vista A (substrate estructural) ON**: ya lo esta por defecto
  (`NEXO_GRAPH_ENABLED=1`) y aporta dependientes precisos y baratos. Mantener.
- **Vista C (impacto pre-patch)**: util y barata; ya integrada.
- **GraphRAG (Vista B, capa LLM de comunidades) puede seguir OFF por defecto**
  (`NEXO_GRAPHRAG_ENABLED=0`): el valor demostrado aqui (dependientes precisos) lo
  da el substrate estructural sin coste de modelo. Activar GraphRAG ON solo aporta
  cuando se necesitan resumenes arquitectonicos en lenguaje natural para intent
  `architecture`/`function`; es un coste de modelo que el operador puede habilitar
  explicitamente. No hay evidencia para forzarlo ON por defecto.

Las cifras son reproducibles; si el grafo o el repo cambian, re-ejecutar el benchmark
actualiza la recomendacion (la logica de decision vive en `_recommendation`).
