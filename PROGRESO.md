# PROGRESO

## Estado

Issue #11 investigado. El mapa escribible entre workers **no se implementó**.
Se implementó la otra frontera: la forma del lote, no el contenido de los
hermanos.

**Run de este turno:** `rs_01M13HHHCP8SVGVG9PSTYZEHK3`
PANEL (multi-agent architect, RAG, statistician).
**FAILED** en merge: `SOURCE_ID_COLLISION` / artifact drift en
`source:attempt:branch:roster:m-rag:1:src:spark-rdd-guide`.
m-mas COMPLETED (39 claims). m-rag y m-stat FAILED; sus claims no entraron
al ledger. Las decisiones citan solo ids de m-mas.

## Qué tiene que ser cierto (R3)

Un worker BATCHES sabe que su lote es k de n, ve solo las fuentes de su lote,
y no trata las demás como ausentes del mundo. No hay mapa que un hermano
pueda escribir. Dos workers con la misma instrucción siguen diferiendo solo
por el lote (y por números de forma declarados, no por quién terminó primero).

## Decisiones, cada una con claim id

Corrida: `rs_01M13HHHCP8SVGVG9PSTYZEHK3`.

1. **No hay mapa escribible de cobertura entre workers (frontera A rechazada).**
   `claim:attempt:branch:roster:m-mas:1:c:no-writable-coverage-map`
   (not_observed en Hadoop, Spark, LangGraph, AutoGen, CrewAI, Anthropic,
   Magentic-One, blackboard, HTTP, Git, IPFS).
   `…:c:spark-rejects-rw-shared` — Spark: variables RW compartidas entre
   tasks serían ineficientes.
   `…:c:spark-closures-undefined` — mutar estado global desde closures no
   está definido; puede “funcionar” en local por accidente.
   `…:c:blackboard-shares-conclusions` — LbMAS escribe soluciones en el
   board, no hechos de retrieval.
   `…:c:autogen-broadcast-instruction` — GroupChat es canal de conclusiones.
   `…:c:hypothesis-unconfirmed` — “coverage facts sí, conclusiones no”
   sigue siendo hipótesis, no invariante publicado.

2. **La cache de retrieval es del host, de solo lectura (frontera B, no
   implementada en este turno).**
   `…:c:hadoop-distributedcache-readonly`,
   `…:c:spark-broadcast-readonly`,
   `…:c:cache-conclusion-free` (RFC 9111),
   `…:c:git-cas-same-hash`.
   “This URL was retrieved” puede ser conclusion-free si es presencia de
   cache-key / blob (`…:c:url-retrieved-can-be-conclusion-free`).
   **No se implementó.** El run no midió ahorro
   (`…:c:metrics-could-not-tell-dup-fetch`). Implementar un CAS HTTP ahora
   sería adivinar el coste. El hueco que sí deja este run: el host **abortó**
   el merge por artifact drift en un fetch duplicado de Spark — eso es B
   sin hacer, como `lr` en #10.

3. **Sí: forma del reparto, no contenido del hermano (frontera C).**
   `…:c:partition-shape` — Hadoop InputSplit; LangGraph Send.
   `…:c:hadoop-independent-splits` — un mapper ve su split, no un mapa de
   hermanos.
   `…:c:missing-siblings-not-world-gap-hadoop` — tratar otros splits como
   hueco del mundo está fuera del contrato del mapper.
   `…:c:anthropic-task-shape` — Anthropic documenta límites de tarea y
   *no* compartir findings mid-flight.
   `…:c:anthropic-duplicate-without-boundaries` — la duplicación que ellos
   midieron sale de instrucciones vagas, no de falta de un mapa.
   `…:c:langgraph-send-private-state`.

4. **Coordinar no es gratis; no hay número que pague un mapa.**
   `…:c:metrics-could-not-tell-dup-fetch`.
   Anthropic sí da tokens (~15×) y un +90.2% de eval
   (`…:c:metrics-anthropic-tokens`), pero no compara overhead de
   coordinación vs fetch duplicado. Sin ese número no se justifica B ni A
   por ahorro.

5. **Orden de hermanos no puede ser canal de instrucciones.**
   `…:c:langgraph-parallel-unordered` — updates de un superstep paralelo
   pueden no ordenarse.
   `…:c:spark-accumulators-driver-read` — re-ejecutar una stage puede
   aplicar un update más de una vez.
   Por eso `lot_index` sale del orden *declarado* de `lots`, no de quién
   terminó primero.

## Qué se implementó (solo C)

- `build_partition_shape` + overlay en el prompt del lote BATCHES.
- `known_sources` del lote filtrado a las fuentes asignadas (los ids de
  hermanos no aparecen: eso es lo que hizo a m2/m3 reportar “faltan 4 y 5”).
- Síntesis y PANEL no reciben `partition_shape`.

## Tests (R7)

`tests/test_partition_shape.py` — primero `ImportError`; ahora 5 tests.
Suite: 464 passed, 12 skipped. `verify_gate.py` stdout vacío.

## Huecos que este run no cierra

- **SOURCE_ID_COLLISION en este mismo run.** m-rag y m-stat no llegaron al
  ledger. Un fetch duplicado de la guía Spark tumbó el merge. Eso es la
  frontera B sin CAS-por-URL; no se tapó.
- Cuerpo OSDI'04 MapReduce no extraíble (`…:c:mapreduce-abstract-host-runtime`).
- DecentMem no abierto (`…:c:x-signal-only`).
- CrewAI memory-scope no abierto (`…:c:crewai-sequential-context`).
- Nadie midió $ o ms de dos workers pidiendo la misma URL
  (`…:c:metrics-could-not-tell-dup-fetch`).
- #13 no se tocó.
