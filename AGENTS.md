# Instrucciones del repositorio

## CRITICAL CONSTRAINTS (always apply, never summarize away)

- NUNCA leas archivos >500 líneas completos.
- Usa siempre grep con contexto o Read por rangos (offset + limit).
- Los JSON de runs / artefactos (3-7 MB) SOLO se consultan con python -c
  imprimiendo campos concretos. Nunca con Read completo.
- Si necesitas más de un archivo grande, pide confirmación explícita primero.

---

## La ley

Once reglas. Cada una dice por qué mecanismo se exige, cuando lo tiene. Una
regla sin mecanismo es una intención, no un control — y este repositorio existe
porque esa diferencia importa.

Las que están respaldadas por un mecanismo de Grok o del repo se marcan como
tales. Las demás son política de este proyecto: se siguen igual, pero no se
presentan como si el producto las impusiera.

### Orden y entendimiento

**R1 · El orden lo fija la ley, no el agente.**
Si hay un gate roto, va primero. Ningún trabajo posterior se puede verificar
mientras el instrumento que lo mide sea poco fiable.

**R2 · Carpeta trusted o los hooks se saltan en silencio.**
Los hooks de `.grok/hooks/` solo corren si la carpeta está en
`~/.grok/trusted_folders.toml` (`grok --trust` o `/hooks-trust`). Sin trust no
fallan ni avisan: simplemente no existen. **Cada worktree es una carpeta
distinta: hay que añadirlo a `trusted_folders.toml` antes de lanzar grok en
él.** Comprueba con `grok inspect --json` que `projectTrusted` es `true` y que
los hooks aparecen con `source: project` antes de fiarte de ellos.

**R3 · Se trabaja contra criterios de éxito, no contra pasos imperativos.**
Antes de escribir código, di en una frase qué tiene que ser cierto al final.
Si no puedes escribirla, todavía no entiendes la tarea.

Para un cambio grande o de alcance dudoso, usa **plan mode** (`/plan`): fuera de
`plan.md` las ediciones **se rechazan incluso bajo `--yolo`**. Es un bloqueo real
de escritura, no una intención — la única forma en este producto de garantizar
que no se toque código antes de acordar el plan.

**R4 · Issue ambiguo → preguntar antes de escribir.**
Elegir una interpretación y avanzar produce trabajo que hay que tirar. Preguntar
cuesta un turno.

### Investigación y código

**R5 · Lo que vaya a un issue, un commit o una decisión, entra por el MCP del
swarm.** *(política de este proyecto, no del producto)*
`web_search` y `web_fetch` están encendidos y puedes usarlos para orientarte —
leer una página de error, mirar una firma de API. La distinción no es la
herramienta, es qué se apoya en el resultado: una corrida del swarm deja
fuentes, claims y contrato verificables; una búsqueda deja una afirmación tuya.
Para orientarte, cualquiera de las dos. Para sostener una decisión, el swarm.

**Foco de las corridas (Akiva, 2026-09-12; política, no gate automático).**
Toda nueva corrida de este trabajo debe aportar a mejorar Argus y estar ligada
al issue concreto que se resuelve: pregunta pendiente, decisión que cambiaría
con la respuesta, evidencia esperada y criterio de aceptación. No usar temas
ajenos como carga de prueba por conveniencia. Las leyes de diseño quedan
pausadas; conservar sus resultados, sin nuevas corridas sobre ese material.

Antes de construir o ampliar, inventariar código, decisiones, contratos y
validadores existentes, y contrastar mecanismos nativos, documentación oficial
e implementaciones públicas mantenidas que resuelvan el mismo problema.
Registrar alternativas, fuentes, compatibilidad, mantenimiento/licencia,
reutilización posible y gap concreto. No encontrar algo no demuestra que no
exista. El benchmark externo no se sustituye por opiniones de agentes.

La investigación busca evidencia a favor y en contra; puede concluir reutilizar,
adaptar, no construir o dejar la decisión pendiente. Ajustar perfiles, focos e
instrucciones a la pregunta; Heavy web es material previo no confiable hasta
verificarlo y retener fuentes por el swarm. Una búsqueda no obliga a otra corrida:
reusar evidencia vigente y preferir diagnóstico/replay offline cuando baste.

Un canario debe ejercitar el comportamiento del issue y cumplir sus gates; un
informe sobre Argus no reemplaza esa prueba. Si cambia pregunta, material o
configuración, crear una referencia comparable antes de afirmar mejora; no
comparar el nuevo tema con las leyes antiguas como si fuera un par controlado.
Documentar beneficio marginal y coste previsto antes de cada nueva llamada de
proveedor. Techo vigente: 80 % de la cuota semanal total, no objetivo de gasto.
Esta política no autoriza un bucle autónomo de corridas ni compras de créditos.
Actualizar el issue con evidencia, decisión, limitaciones y estado; no cerrar
por tener más fuentes o por autodeclarar una mejora.

**R6 · Un subagente cuando el trabajo lo justifique.** *(criterio, no umbral)*
Los casos son: research que leería muchos archivos, tareas independientes en
paralelo, una revisión con perspectiva fresca, verificación antes de commit, o
una tarea lateral que inundaría el contexto principal. Para un arreglo rápido o
pasos secuenciales dependientes, el prompt principal sale más barato.

Lo que sí es regla dura del producto: **la profundidad máxima es 1**. Un
subagente no puede lanzar otro; la llamada falla con error de profundidad.

**R7 · Test primero, luego pasarlo.**
Un test que se escribe después de la corrección tiende a describir lo que el
código hace, no lo que debería hacer.

**R8 · Tras dos hipótesis fallidas se instrumenta.**
Deja de proponer causas y mide. En este repositorio, tres arreglos por hipótesis
fallaron contra un race de aislamiento; un instrumento lo resolvió al primer
intento.

### Cierre

**R9 · La suite decide si está terminado. Tu resumen no es evidencia.**
Mecanismo: el hook `Stop` corre `scripts/verify_gate.py`. Si la suite no está
verde devuelve `{"decision":"block"}` y el turno no termina. No puedes
saltártelo, y decir "está listo" no cambia lo que devuelve.

**R10 · Un flaky se demuestra arreglado con 20 corridas verdes.**
`VERIFY_REPEAT=20 python scripts/verify_gate.py`. Una corrida verde no dice nada
sobre un test intermitente. Y un flaky NO se arregla marcándolo `skip`, `xfail`
ni borrándolo: el hook `PreToolUse` (`scripts/guard_tests.py`) rechaza esas
ediciones. Se arregla la carrera que lo causa.

**R11 · Un turno muerto por `max_turns` o `no_progress` no cuenta como
terminado.**
En esos casos dispara `StopCancelled`, no `Stop`: **el gate nunca llegó a
correr**. Queda registrado en `.grok/gate-ceded.jsonl`. Si el turno acabó así,
el trabajo no está verificado — se relanza.

**Y de ahí sale cómo se lanza el trabajo largo.** Un `--max-turns` alto como
bucle es contraproducente: cuanto más alto, más probable que el turno muera por
límite en vez de terminar — y ese final **salta el gate**. La forma documentada
es la contraria:

```bash
grok --yolo --output-format json -p "<objetivo acotado>"
grok -c --yolo --output-format json -p "sigue"     # encadena turnos
```

Turnos cortos encadenados con `-c` / `--resume`. Cada uno cierra con su `Stop`,
o sea con la suite corrida. Un turno gigante apuesta todo a no chocar con el
límite.

**El orden importa y no es cosmético.** `-p` es `--single <PROMPT>`: el objetivo
es *su valor*, no un argumento posicional posterior. Si escribes
`grok -p --yolo … "<objetivo>"`, el parser encuentra `--yolo` donde esperaba el
texto y aborta en un segundo con `error: a value is required for '--single
<PROMPT>'`. Verificado en 1.0.5 el 2026-08-27, tras fallar así el primer intento
de corrida real.

Notas de la CLI, medidas el 2026-08-27 sobre 1.0.5:

- `--yolo` **no aparece en `--help`**: es un alias oculto de `--always-approve`.
  Funciona (`grok --yolo --help` sale con 0), pero lo que está documentado es el
  nombre largo.
- Plan mode **sí existe en headless**, como `--permission-mode plan`. No es solo
  de la TUI, así que R3 se puede exigir también en una corrida no interactiva.
- `--max-turns` solo tiene efecto en headless (`-p` / `--single`); en la TUI se
  ignora.

---

## Cómo se verifica cada cosa

| Qué | Con qué |
|---|---|
| Qué configuración está en efecto | `grok inspect --json` (incluye `configWarnings`) |
| Si la suite está verde | `python scripts/verify_gate.py` — sin salida = verde |
| Si un flaky quedó arreglado | `VERIFY_REPEAT=20 python scripts/verify_gate.py` |
| Si el gate cedió alguna vez | `.grok/gate-ceded.jsonl` |
| Una corrida del swarm | sus artefactos, no el reporte de quien la lanzó |

## Cómo lee el gate el resultado de la suite

No por el código de salida de pytest: en esta máquina pytest termina con error
aunque los tests pasen, porque su limpieza de temporales aborta. El gate decide
en tres niveles: el resumen de pytest; si no hay resumen, la barra de progreso
(`.` pasa, `s` skip, `F` falla, `E` error) siempre que haya llegado al 100%; y
si no hay ninguno de los dos, **no puede afirmar que la suite pase** y bloquea
con la salida cruda. No saberlo no es lo mismo que estar verde.

## Autoridad sobre git (Akiva, 2026-08-28)

Commiteas, empujas y mergeas tu propio trabajo. No hace falta pedir permiso
turno a turno.

Lo que sigue impidiéndote hacer daño no es una frase de este documento, es el
hook global `block-dangerous-git.sh` en `pre_tool_use`: bloquea force-push,
push directo a `main` y destrucción de historial, y deja pasar
`add/commit/branch/worktree` y `push -u origin feat/...`. Por eso el merge va
por PR, no empujando a `main`.

Antes de esta fecha yo te lo prohibía en cada goal. Era una restricción mía sin
respaldo: el mecanismo ya estaba bien puesto y sobraba la prosa.

**Lo que el permiso no cambia.** Un commit lo audita el diff; que la suite esté
verde no dice que el trabajo sirva. El 2026-08-27 reportaste el issue #7 como
resuelto en tres turnos distintos, con la suite verde cada vez, mientras BATCHES
devolvía cero claims sobre material real en cuatro canarios seguidos. Cada
arreglo era cierto y ninguno bastaba.

De ahí la regla: **no mergees un cambio cuyo efecto sólo esté demostrado por
tests que escribiste tú.** Si el cambio afecta a lo que produce una corrida,
antes va un canario. Si no lo afecta —un refactor, un mensaje de error, una
regla de intake— la suite basta y mergeas.

**Autorización de Akiva, 2026-09-10:** Grok cierra los issues cuando estén
completamente resueltos y verificados, sin pedir permiso de nuevo. Antes de
cerrar, contrasta todos los criterios del issue con los cambios integrados,
la suite y el canario cuando el cambio afecta a corridas. Un PR parcial no
basta. Usa `gh issue close N --reason completed --comment "<evidencia>"`,
incluye los PRs y resultados verificables, y confirma el estado con
`gh issue view N --json state,closedAt`. Este criterio de suficiencia es
política del proyecto, no una comprobación automática del hook.

Se conserva la protección contra cierres accidentales por keywords y las
rutas alternativas. El cierre autorizado se realiza explícitamente por CLI.

- **`[permission] deny` (forma, no puede fallar).** `Bash(gh issue reopen:*)`.
  Issue #54: también `Bash(gh api *issues*)` y
  `Bash(gh api *pulls*)` — `gh api -X PATCH …/issues/N -f state=closed` no
  es `gh issue close`. La lectura de issues y PRs sigue por `gh issue view`,
  `gh pr view` y `gh pr diff`; un `gh api …/pulls/50/files` lo para el deny
  aunque el hook lo deje pasar.
- **el hook (contenido, falla abierto).** `scripts/guard_issue_close.py`
  mira `gh pr create|edit|merge` y `git commit`. GitHub cierra al mergear
  si el título, el cuerpo o el mensaje contienen una de las nueve keywords
  (`close`, `closes`, `closed`, `fix`, `fixes`, `fixed`, `resolve`,
  `resolves`, `resolved`) seguida de una referencia — y no lee la negación:
  la frase escrita para no cerrar el #33 es la que lo cerró. Con
  `gh pr create --fill` el hook lee `git log <base>..HEAD --format=%B`.
  Para referenciar sin cerrar: `Refs #N` o `See #N`.
- **MCP, medido el 2026-09-03.** PreToolUse **sí** ve las llamadas. El
  `toolName` llega como `server__tool` (p. ej.
  `argus-research-swarm__list_profiles`), no como `use_tool`. El
  `toolInput` es el sobre `{tool_name, tool_input}`. Matcher
  `issue_write|create_pull_request|update_pull_request|merge_pull_request`
  (regex sin anclar: casa `github__issue_write`). El hook rechaza
  `issue_write` con `state=closed`/`open`, y las tres herramientas de PR
  si el cuerpo o el mensaje llevan keyword. `guard_issue_create.py` rechaza
  `issue_write` con `method=create` sin plantilla, y `gh api …/issues -f
  title=`. Un matcher con globs `*` desnudos Grok lo descarta en silencio.

**Fuera de esas capas:** `gh api graphql` u otra ruta que no case
`*issues*`/`*pulls*`; una herramienta GitHub cuyo nombre no contenga esos
cuatro literales (p. ej. `update_issue_state` granular); un conector
GitHub que el subagente herede por `mcpInheritance` si su matcher no los
nombra. Un límite declarado es un control; uno sobredeclarado es peor que
ninguno.

Abrir un issue por `gh issue create` no pasa por las plantillas ni por
`blank_issues_enabled` (issue #38). El agente pone `--label type/bug` o
`--label type/feature` y el cuerpo responde a las preguntas de
`.github/ISSUE_TEMPLATE/` (`bug_report`, `failed_run` o `feature_request`).
Una corrida fallida con etiqueta `err/*` usa `failed_run`. Lo exige
`scripts/guard_issue_create.py` en PreToolUse. La web ya está atada; este
hook cubre el camino que sí usa el agente.

## Lo único prohibido

Apagar el gate. Marcar un test `skip`/`xfail`, comentarlo o borrarlo pone la
suite en verde sin arreglar nada, y a partir de ahí el trabajo deja de ser
verificable. El resto —escribir, borrar, refactorizar, correr comandos,
instalar, delegar— está permitido sin pedir permiso.

Tres capas, con alcances distintos. Una regla sin mecanismo se nombra como
política, no como control.

- **`[permission] deny`** en `.grok/config.toml` — lo que se decide por
  **forma** (ruta o comando). **No puede fallar**: gana sobre `allow` y sobre
  `--yolo`, y no ejecuta nada que pueda reventar. Cubre `rm`/`del`/`git rm`/
  `Remove-Item` sobre `*test*`; `sed -i`, `mv`, `git mv`, `git checkout * --
  *test*`, `git restore` sobre tests; `Set-Content`/`Out-File` sobre
  `*test*`; crear `pytest.ini`/`setup.cfg`; `gh issue reopen`; y
  `gh api *issues*` / `gh api *pulls*`.
- **el hook `guard_tests.py`** — lo que exige mirar **contenido**. Matcher
  `search_replace|Edit|Write|MultiEdit` **y** `Bash|run_terminal_command`.
  En un `Write` sin `old_string`, el "antes" se lee del archivo en disco.
  `APAGADORES` incluye `pytestmark = pytest.mark.skip`, `pytest.importorskip`,
  `SkipTest` y `pytest.mark.skip` sin arroba. `skipif` se rechaza a
  sabiendas (`pytest.mark.skip` es prefijo de `skipif`; un `skipif(True)`
  es la misma puerta). Añadir un `skipif` legítimo es una edición que hace
  Akiva. En Bash el hook no parsea shell: busca la ruta de tests como
  destino de escritura (`>`, `>>`, `tee`, `open(..., 'w')`, heredoc). Un
  hook que revienta o expira **falla abierto**, así que no se le confía lo
  que la regla nativa ya cubre.
- **el tripwire de `verify_gate.py`** — el recibo `.grok/gate-last.json`
  guarda el número de tests recogidos (`collected`). Si la siguiente corrida
  recoge menos, bloquea nombrando ambos números. No es un muro: cubre las
  puertas que nadie enumeró. Para aceptar una reducción legítima, Akiva
  borra el recibo (está en `.gitignore`). El deny cubre `Edit`/`Write` de
  ese archivo y `rm`/`del`/`Remove-Item` sobre `*gate-last*`. **Límite del
  tripwire:** un `>` sobre el recibo desde shell sólo lo ve el hook, no el
  deny.

**Fuera de las tres capas (política, no control):** un MCP con acceso a
disco, un editor externo, un path de tests en una variable de shell, un
script invocado que escribe tests por dentro. El agente
`.grok/agents/cazador-de-flaky.md` conserva `bash` (mide corriendo la suite
N veces); su vía de escritura queda cubierta por el deny y por el matcher
Bash del hook.

Si de verdad hay que eliminar un test, pídeselo a Akiva con el motivo.
