# PROGRESO

## Estado

PR #16 mergeado (`70834f7`): BATCHES lots, contratos, valla, recall,
forma del lote, retain #15. Canario post-arreglo
`rs_01M13WBFRK5M9BD8PARQNEQ8Y8` COMPLETED, 54 claims.

Este turno: issue #14, mapa estructural. No se abre #13.

## Qué tiene que ser cierto (R3)

Se mapea un directorio por nombres, tamaños y fechas, sin leer cuerpos.
Cada unidad trae peso. Las que superan el techo se listan en
`over_ceiling` y no se parten. La partición propuesta es JSON editable.

## #14 — lo que el mapa muestra en el corpus real

`research-swarm map-corpus <dir>`

Corpus (1.394 archivos, 166.706.138 bytes):

- 680 unidades
- techo worker: 1.134.464 bytes
- **13 unidades sobre el techo** (12 `claude_session`, 1 `file`)
- la más pesada: `claude:69497080-1a5d-48ec-baec-663e3ba81a1b` —
  32.605.565 bytes, 196 archivos, excess 31.471.101
- 31 lotes propuestos, todos ≤ techo
- `prs/_indice.json` sale en `over_ceiling`, no se trocea

No hay respuesta en este turno para esas sesiones. El mapa las hace
visibles; qué hacer con ellas es de Akiva.

## Tests (R7)

`tests/test_corpus_map.py` — primero `ModuleNotFoundError`. 8 passed,
incluido el corpus real. Gate verde. 475 passed, 12 skipped.

Este cambio no altera lo que produce una corrida (comando de
planificación). La suite basta para mergear, per AGENTS.md.
