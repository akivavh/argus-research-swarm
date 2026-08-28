# PROGRESO

## Estado

Issue #22: el loop leía `git status --porcelain` **después** de que el turno ya
había commiteado y mergeado. Un árbol limpio reportaba `paths: []`, de ahí
`affects_run_output: false` y `expensive_gate: not_required`. Los turnos de
#9 y #11 tocaron `controller.py` / `provider.py` / `service.py` y el canario
no se pidió ninguna de las dos veces.

Arreglado. Paths salen del diff `HEAD` antes…después más el porcelain que
quede. Un turno que movió HEAD y no nombra archivos se trata como si hubiera
tocado **todo** lo run-affecting. `expensive_gate: required` cuando los
paths afectan corridas; el siguiente turno es canary, no `awaiting_akiva`.

## Criterio de éxito

Un turno que commitea (y mergea) un cambio en un archivo de
`RUN_AFFECTING_PREFIXES` deja `expensive_gate: required` aunque el árbol
quede limpio. Un turno que produjo commits y cero paths es sospechoso: la
lectura segura es que tocó todo, no que no tocó nada.

## Tests (R7)

Dos tests nuevos, escritos antes del arreglo, fallaron con `paths: []`:

- `test_committing_run_affecting_turn_requires_expensive_gate` — commit en
  rama, merge a main, porcelain vacío, path de `controller.py` presente,
  `expensive_gate: required`, `plan_next` pide canary.
- `test_commits_with_unreadable_paths_are_suspicious` — commit vacío, HEAD
  se movió, paths no vacíos, gate required.

Los tests viejos pasaban con paths vacíos porque ninguno ejercitaba un
turno que commitea. Por eso el bug entró.

## Por qué la suite basta (y no un canario)

Este diff toca `research_swarm/self_loop.py` y `tests/test_self_loop.py`.
`self_loop.py` **no** está en `RUN_AFFECTING_PREFIXES`: el loop decide
cuándo pedir un canario, no produce una corrida. El fallo de #22 era
exactamente tratar `paths: []` como “no tocó el motor”. Aplicar esa misma
regla al revés aquí —pedir un canario porque el loop cambió— sería
inventar un efecto sobre corridas que este archivo no tiene.

La ironía es el punto: el mecanismo que acabamos de arreglar, aplicado a
este cambio, dice `not_required`. Esa es una decisión, no un olvido. El
gate barato (`python scripts/verify_gate.py`) es el que cierra: exit 0,
sin salida, 2026-08-28.

## Relanzar el loop

Hecho. Frozen set de un solo issue (#9, el único abierto), ledger en
`D:\TEMP\akiva\loop-22-verify\ledger.json`, `--runner grok --max-turns 2`.

Turno 1 (`fix`, 12:51–13:16Z): el hijo commiteó y mergeó PR #24
(`controller.py`, `provider.py`, `contracts/compiler.py`). Paths:

`research_swarm/contracts/compiler.py`, `research_swarm/controller.py`,
`research_swarm/provider.py`, más tests. `affects_run_output: true`,
`expensive_gate: required`, `terminal: null`. Eso es lo que #22 pedía y
la corrida anterior no hizo.

Turno 2 (`kind: canary`): el gate caro **sí se pidió**. El hijo Grok del
canary no dejó una corrida `rs_*` entre 13:16 y 13:20Z (list_runs no
tiene ninguna en esa ventana). No se forzó un segundo canario.

`stop_reason: max_turns` tras esos dos turnos. El canario como *corrida
en vivo del motor* queda anotado: se pidió, no se verificó un `rs_*`
nuevo. No se fuerza.
