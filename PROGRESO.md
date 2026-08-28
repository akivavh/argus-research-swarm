# PROGRESO

## Estado

Issue #13: el loop. Comando `research-swarm loop`. No se deja corriendo.

## Qué tiene que ser cierto (R3)

Hay un comando que encadena turnos. La parada está escrita. No se
satisface escribiendo tests. Tras dos iteraciones reales, el loop para
solo.

## Decisiones

1. **Qué termina el loop (las tres, en este orden).**
   - `max_turns` (obligatorio en el CLI): techo de presupuesto. Sin él
     es un bucle con tarjeta de crédito.
   - `frozen_set_exhausted`: el conjunto de issues se fija al arrancar
     y no puede crecer (`FROZEN_SET_MUTATION`). Cada issue termina en
     `awaiting_akiva` o `blocked_instrument` — el loop no cierra issues.
   - `stagnation`: k canarios seguidos en fail. Es el oráculo caro; la
     suite verde no cuenta como mejora.

   "Cero errores" no es observable. El conjunto congelado sí lo es.

2. **Qué gate cuándo.** Suite (barato) en cada turno. Canario (caro)
   cuando los paths tocan código que produce una corrida
   (`RUN_AFFECTING_PREFIXES`). Equivocarse hacia el caro: si tocó
   `controller.py` y no corrió canario, el estado queda
   `required_not_run` y el siguiente turno **es** el canario. Escribir
   `tests/` no activa el caro ni cierra el issue.

3. **De dónde sale el objetivo.** Del snapshot de issues al arrancar,
   no de `gh issue list` en vivo (eso crecería). Orden: número menor
   primero, salvo R8 (instrumentar) o un canario pendiente. El loop no
   inventa issues.

4. **Atasco (R8).** Dos `fix` seguidos, mismo issue, mismo fingerprint,
   expensive fail → el siguiente turno es `instrument`, no un tercer
   arreglo. Si los canarios no mejoran, `stagnation` para.

5. **Aislamiento.** `isolation: worktree` solo si el turno toca
   `research_swarm/self_loop.py`. El resto va en la rama. El worktree
   cuesta; un loop que no se reescribe no lo paga.

## Prueba en seco

`research-swarm loop --issues-json @… --max-turns 8 --runner demo`

Dos iteraciones reales (escribió `turn-1.txt` y `turn-2.txt`, importó
el módulo). Paró con `stop_reason=frozen_set_exhausted`. Nadie lo mató.

## Tests (R7)

`tests/test_self_loop.py` — primero `ModuleNotFoundError`. 11 passed.
Suite: 486 passed, 12 skipped. Gate verde.

No cambia el output de una corrida del swarm → la suite basta para
mergear (AGENTS.md).

## Huecos

- **Runner `grok` no está estrenado en vivo.** `--runner grok` falla
  con `GROK_RUNNER_NOT_LIVE_TESTED`. El dry-run usa `demo`. Lanzar
  grok desatendido 8 horas lo decide Akiva.
- **USD no está cableado.** El techo es turnos, no dólares.
- **El canario no se invoca solo en el demo.** El motor exige el
  campo; quien lance con grok tiene que cumplir el caro de verdad.
- Las 13 unidades que no caben (#14) no se tocaron.
