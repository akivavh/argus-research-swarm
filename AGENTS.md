# Instrucciones del repositorio

## CRITICAL CONSTRAINTS (always apply, never summarize away)

- NUNCA leas archivos >500 líneas completos.
- Usa siempre grep con contexto o Read por rangos (offset + limit).
- Los JSON de runs / artefactos (3-7 MB) SOLO se consultan con python -c
  imprimiendo campos concretos. Nunca con Read completo.
- Si necesitas más de un archivo grande, pide confirmación explícita primero.
