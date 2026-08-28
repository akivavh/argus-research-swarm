# PROGRESO

## Estado

Issue #26: el loop **pedía** el canario con una frase y no comprobaba que
hubiera una corrida. El relanzamiento de #22 lo midió: turno 2 `kind:
canary`, cero `rs_*` en esa ventana, el ledger parecía un gate satisfecho.

Arreglado. Un turno `canary` consulta el archivo (`catalog.sqlite`): una
corrida creada después de que el turno empezó y que llegó a estado
terminal. Sin corrida → `required_not_run`, el issue no avanza. COMPLETED
con cero claims → `fail` (el falso #7). BATCHES además exige claims de
lote, no solo de síntesis.

## Criterio de éxito

Un turno de canary sin corrida no satisface el gate. Hay un test que
recorre ese camino. COMPLETED no basta.

## Tests (R7)

Escritos antes, fallaron con `TypeError: unexpected keyword list_runs_fn`,
después verdes:

- `test_canary_turn_without_run_does_not_satisfy_gate` — lista vacía,
  `expensive_gate: required_not_run`, no `awaiting_akiva`, el siguiente
  turno sigue siendo canary.
- `test_canary_completed_with_zero_claims_fails`
- `test_canary_completed_with_claims_passes` — `awaiting_akiva`
- `test_batches_canary_without_lot_claims_fails` — #7

## Por qué la suite basta (y no un canario)

Este diff toca `research_swarm/self_loop.py` y `tests/test_self_loop.py`.
`self_loop.py` no está en `RUN_AFFECTING_PREFIXES`: el loop no produce
una corrida, comprueba si hubo una. Pedir un canario porque el
*verificador* del canario cambió sería el mismo error de categoría que
#26, al revés.

`python scripts/verify_gate.py` es el cierre: exit 0, sin salida, 2026-08-28.

## Inventario: garantías afirmadas sin mecanismo

No se arreglan en este turno. Issues abiertos para las P1.

| dónde | afirma | qué lo hace cierto hoy | gravedad |
|---|---|---|---|
| `self_loop.py` `cheap_gate` = `end_turn` → pass | el gate barato es la suite | el hook Stop corre `verify_gate.py` **si** la carpeta está trusted y el cwd es este repo; el loop no consulta pytest | P1 (#27) |
| `RUN_AFFECTING_PREFIXES` (lista exacta, no prefijos) | tocar el motor exige canario | `posix in` esa tupla. `contracts/compiler.py` y `host_fetch.py` no están; el relanzamiento de #22 tocó compiler.py y se salvó porque también tocó controller.py | P1 (#28) |
| `.grok/config.toml` `Edit(pytest.ini)` / `Edit(setup.cfg)` | no se apaga la suite por config | la config viva es `pyproject.toml` `[tool.pytest.ini_options]`. Misma clase que `Edit(conftest.py)` vs `tests/conftest.py` | P1 (#29) |
| `_objective` / prompt "Do not close the issue" | el hijo no cierra issues | frase. `gh issue close` no está denegado | P2 |
| `Bash(rm *test*)` etc. | no borrar tests por shell | glob de permiso; no medido contra `rm tests/test_foo.py` | P2, inseguro hasta probar el matcher |
| `MAX_LOCAL_SOURCE_TOTAL_BYTES` y el `128 * 1024 * 1024` en host_fetch, retention, provider, cli, live_campaign | techo de bytes | número redondo. `local_sources.py` ya dice "Derived 2026-08-27, not measured against a live grok-4.6 rejection" | P2, ya nombrado en código |
| `BYTES_PER_TOKEN = 4` | presupuesto de prompt | 4 bytes/token, no medido contra rechazo real | P2 |
| hooks PreToolUse / Stop | no apagar tests; la suite decide | hook: si revienta o no hay trust, **falla abierto** (R2). Documentado | aceptado |
| "never Sci-Hub" en el prompt | no Sci-Hub | prompt **y** host: `paper_search_mcp_server.py`, `grok_isolation.py` env, TRACE deny. El mecanismo existe | OK |
| `--no-subagents` en provider | no subagentes | flag del binario, no solo prosa | OK |

Lo que este turno no resuelve: el hijo Grok sigue teniendo que *lanzar*
la corrida; el host solo la busca. Si el hijo no sabe cómo lanzarla, el
gate queda `required_not_run` y el loop reintenta canary. No se inventó
un lanzador de canarios aquí.
