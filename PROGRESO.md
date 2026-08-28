# PROGRESO

## Estado

Runner `grok` implementado y **ejercido en vivo** con un turno trivial.
`--runner grok` ya no lanza `GROK_RUNNER_NOT_LIVE_TESTED`.
El loop **no se dejó corriendo**. #9 y #11 no se tocaron.

## Desde dónde se lanza (criterio 1)

Medido en este turno, no razonado:

- El padre de esta sesión es `GROK_SESSION_ID=01a046c1-2a49-7790-bac7-a9dc385bfedd`.
- Hijo 1: `--session-id 5e19af27-b841-450d-9e10-d1ea35625808`, cwd temporal,
  `GROK_SESSION_ID` limpiado. `stopReason=end_turn`, texto `OK`, ~$0.01.
- Hijo 2: mismo cwd, **heredando** el env del padre, `--session-id`
  `f9179174-2800-4f5f-9afa-58b7d0391d23`. El hijo reportó ese id, no el
  del padre. `--session-id` gana sobre el env.
- Hijo 3: `grok_runner()` de verdad,
  `session_id=f64be6fb-da04-4ec4-803f-81a82389b867`, `stop_reason=end_turn`,
  `ceded=false`, `text=OK`.

**No se midió `-c` a propósito:** `grok --help` dice que `-c` continúa
la sesión más reciente del cwd. Desde dentro de un turno, esa sesión
es el padre. El runner **nunca** pasa `-c`.

Conclusión: el loop **puede** lanzarse desde dentro de un turno de Grok
si cada hijo lleva `--session-id` nuevo y no usa `-c`. Aun así, el
sitio natural es **fuera** (Akiva/Claude en una shell): el `Stop` del
hijo en el repo corre `verify_gate.py` (~67s) y no hay que mezclarlo
con el `Stop` del padre. El runner limpia `GROK_SESSION_ID` y
`GROK_AGENT` del env del hijo.

Cómo se prueba:

```
research-swarm loop --runner grok --max-turns 2 --issues-json @frozen.json
```

desde una shell, no con `-c` sobre esta sesión. `--max-turns` es el
techo. No dejarlo sin techo.

## Qué recoge el runner (criterio 2)

De stdout JSON: `stopReason` / `sessionId` / `text`.
`end_turn` → no ceded. `max_turns` / `no_progress` → ceded.
De `git status --porcelain` en el `--cwd` del hijo: paths.
De `.grok/gate-ceded.jsonl` si existe en ese cwd.

## Tests (R7)

Cuatro tests nuevos de argv / parse / spawn inyectado. 15 en
`test_self_loop.py`. Suite 490 passed, 12 skipped.

## Huecos

- No se lanzó el loop sobre #9/#11 (es el trabajo DEL loop).
- No se midió `-c` anidado (se evitó a propósito).
- Un hijo con `--cwd` en este repo dispara el hook Stop (suite).
  El probe en vivo usó un cwd temporal para no pagar 67s dos veces
  en el padre. El camino con hooks del proyecto no se estrenó en
  este probe.
- `porcelain` no distingue sucio del padre vs sucio del hijo si
  ambos comparten el mismo checkout.
