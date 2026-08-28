# PROGRESO

## Estado

Issue #15. El instrumento ya no aborta el run cuando dos fetches
comparten `source_id`.

**Evidencia en casa:** `rs_01M13HHHCP8SVGVG9PSTYZEHK3`.
No fue drift de contenido. Fue **colisión de id / retain duplicado**.

Rama: `feat/batches-partitions-and-worker-contracts`.
Commit previo del lote de 7 turnos: `e563f43`. Este turno va en el
siguiente commit.

## Qué tiene que ser cierto (R3)

Dos WebFetch al mismo `source_id` con los mismos bytes convergen.
Bytes distintos quedan como versión `…:drift:…`, estado de cobertura
`drift`, y el run sigue. Un miembro CLIENT_SELECTED que falle al
retener no tira las lentes que ya completaron.

## Qué ocurrió en el run (criterio 1)

En `provider/attempt-727067878ba6cccba36157a3/receipt.json` hay **dos**
WebFetch con:

- `artifact_source_id`: `src:spark-rdd-guide`
- `artifact_sha256`: `1b605c22f5fed33500566154094609c544c5dbe7d57e3133a7188e62cb49349f`

Mismos bytes. En disco, mas y rag dejaron copias idénticas:

- `sources/raw/source-attempt-branch-roster-m-mas-1-s-spark-rdd-14b04584a323.html`
- `sources/raw/source-attempt-branch-roster-m-rag-1-src-spark-r-066fc86db366.html`

sha256 raw y canonical coinciden. El mensaje decía “artifact drift”
porque `_merge_artifacts` comparaba el dict entero (`tool_call_id`
distinto) y lanzaba `SOURCE_ID_COLLISION`. Eso no es un desacuerdo
sobre la página.

El crash fue **dentro de m-rag** (dos artifacts, un id namespaced),
durante `_stage_provider_result`, **antes** de `_block_member_merge_failure`.
Por eso m-mas (COMPLETED, ~45 claims en stdout) no llegó al
`research-record.v1.json`.

## Decisiones

1. **Convergencia si mismos bytes.** No es un fallo del roster. Dos
   tool_call al mismo documento canónico es relevancia. Se conserva el
   primer retain; el segundo entra en coverage `duplicate`.

2. **Drift real (mismos id, bytes distintos) se registra, no aborta.**
   Segunda copia bajo `{source_id}:drift:{sha12}` con
   `version_of_source_id`. Coverage `drift`. La identidad citada sigue
   siendo el primer fetch.

3. **Atomicidad del merge: no aquí.** CLIENT_SELECTED ya aislaba fallos
   de merge (como un lote BATCHES que falla). El agujero era el retain
   en staging, que escapaba a `execute()` y sellaba `FAILED`. Staging
   ahora aísla `ControllerError`/`RetentionError` en CLIENT_SELECTED.
   LEGACY_DYNAMIC sigue fail-closed: no hay roster de hermanos que
   conservar.

## Tests (R7)

`tests/test_source_collision.py` — los tres fallaban con `FAILED`:

- `test_identical_duplicate_artifacts_converge` (el caso del run)
- `test_same_id_different_bytes_records_drift_without_aborting`
- `test_sibling_lens_is_kept_when_duplicate_fetch_used_to_abort`

Gate: `verify_gate.py` stdout vacío. 467 passed, 12 skipped.

## Huecos

- Identidad content-addressed **entre** ramas (mas y rag usaron ids
  locales distintos para el mismo Spark). Eso no tumbó el run; es
  presupuesto duplicado (#11), no este crash.
- No se re-corrió el canario BATCHES de 320 lotes en este turno.
- #13 y #14 no se tocaron.
