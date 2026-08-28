# PROGRESO

## Estado

Cierra #27, #28 y #29: tres reglas que no alcanzaban lo que decían alcanzar.

- **#28.** `RUN_AFFECTING_PREFIXES` era una lista exacta de 13 archivos con
  nombre de prefijos. `contracts/compiler.py` no estaba. El default ahora
  es caro: todo `research_swarm/` exige canario salvo lo declarado
  inocuo (`self_loop.py`, `__init__.py`, `__main__.py`). Más canarios
  cuando alguien añade un módulo; eso es el coste aceptado. El nombre
  (`RUN_AFFECTING_ROOT` + `RUN_OUTPUT_INNOCUOUS`) coincide con lo que
  hace el código.
- **#27.** `end_turn` ya no es `cheap_gate: pass`. El host lee
  `.grok/gate-last.json` escrito por `verify_gate.py`. Sin recibo, o
  recibo anterior al turno: `fail`. Un hijo con `--cwd` en otro sitio
  no finge suite verde.
- **#29.** `pytest.ini` y `setup.cfg` no existen. La config viva es
  `pyproject.toml`. Un deny por ruta de ese archivo bloquearía
  dependencias, así que el contenido lo lee `guard_tests.py` (igual
  que conftest): `addopts --ignore`, `testpaths = []`, `collect_ignore`.
  El deny de `pytest.ini`/`setup.cfg` se queda para que no se *creen*
  como override.

## Criterio de éxito

Cada issue tiene un test que recorre el camino que antes pasaba con el
bug puesto: `compiler.py` exige canario; `end_turn` sin recibo es
`cheap_gate: fail`; `addopts --ignore` en pyproject.toml se deniega y
editar dependencias no.

## Tests (R7)

Fallaron primero, después verdes. `python scripts/verify_gate.py` cierra: exit 0, sin salida, 2026-08-28.

## Por qué no hace falta canario

`self_loop.py` está en `RUN_OUTPUT_INNOCUOUS`: el loop no produce una
corrida. `scripts/guard_tests.py` y `scripts/verify_gate.py` no están
bajo `research_swarm/`. La regla nueva, aplicada a este diff, dice
`not_required`. Esa es la decisión, no un olvido.

## Matcher `Bash(rm *test*)`

Probado, no issue. Hijo Grok `--always-approve` intentó `rm
tests/test_decoy_rm_matcher.py` y fue denegado: `deny rule on bash
matching rm *test*`. El archivo seguía ahí. El glob `*` de Bash, según
la guía de Grok, casa también barras, así que `rm tests/test_foo.py`
cae en `rm *test*`. No se abre issue.
