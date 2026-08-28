#!/usr/bin/env python3
"""Oculta las copias sobrantes de skills duplicadas, sin borrar nada.

El problema medido: 29 nombres de skill aparecen en 70 archivos. `context7-mcp`
cuatro veces, todo `understand-*` tres (cachés de dos versiones distintas del
mismo plugin, mas el marketplace). Las colisiones de nombre fuerzan nombres
cualificados y son una causa documentada de que una skill no se active.

La solucion nativa es `[skills] ignore` en `~/.grok/config.toml`: oculta rutas
sin tocar los archivos. Reversible quitando la linea.

Lo que NO funciona, y por eso este script existe: ignorar `plugins/cache/**` y
`plugins/marketplaces/**` enteros. Medido — dejaria **53 skills sin ninguna
copia**, incluidas `brainstorming` y `dispatching-parallel-agents`, que este
workflow usa. Muchas skills SOLO viven ahi.

Asi que se ignoran rutas exactas: de cada nombre duplicado se conserva una y se
ocultan las demas.

Uso:
    python scripts/ocultar_skills_duplicadas.py            # muestra el plan
    python scripts/ocultar_skills_duplicadas.py --aplicar  # escribe la config
"""
from __future__ import annotations

import argparse
import hashlib
import re
from collections import defaultdict
from pathlib import Path

RAICES = [
    Path.home() / ".grok" / "skills",
    Path.home() / ".grok" / "bundled" / "skills",
    Path.home() / ".claude" / "skills",
    Path.home() / ".claude" / "plugins",
]
CONFIG = Path.home() / ".grok" / "config.toml"


def prioridad(p: Path) -> tuple:
    """Menor es mejor. Decide cual copia se queda."""
    s = str(p).replace("\\", "/")
    # 1. las que el usuario puso a mano ganan siempre
    if "/plugins/" not in s:
        capa = 0
    # 2. lo instalado (cache) por encima del catalogo (marketplace)
    elif "/cache/" in s:
        capa = 1
    elif "/marketplaces/" in s:
        capa = 2
    else:
        capa = 3
    # dentro de la misma capa, la version mas alta primero
    ver = re.findall(r"/(\d+)\.(\d+)\.(\d+)/", s)
    orden_ver = tuple(-int(x) for x in ver[-1]) if ver else (0, 0, 0)
    return (capa, orden_ver, str(p))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--aplicar", action="store_true")
    args = ap.parse_args()

    ubic: dict[str, list[Path]] = defaultdict(list)
    for raiz in RAICES:
        if not raiz.exists():
            continue
        for md in raiz.rglob("SKILL.md"):
            ubic[md.parent.name].append(md.parent)

    # Mismo nombre NO significa duplicado. `access` de Discord, de iMessage y de
    # Telegram son tres skills DISTINTAS que colisionan en nombre: ocultar dos
    # perderia esas capacidades. Solo se oculta lo que es literalmente la misma
    # skill en otra ruta — cache de otra version, copia del marketplace.
    dups: dict[str, list[Path]] = {}
    colisiones: dict[str, list[Path]] = {}
    for nombre, rutas in sorted(ubic.items()):
        if len(rutas) < 2:
            continue
        firmas = {}
        for r in rutas:
            try:
                cuerpo = (r / "SKILL.md").read_text(encoding="utf-8", errors="replace")
            except OSError:
                cuerpo = str(r)
            firmas.setdefault(hashlib.sha256(cuerpo.encode()).hexdigest(), []).append(r)
        # grupos con contenido identico y mas de una copia -> duplicados de verdad
        repetidos = [v for v in firmas.values() if len(v) > 1]
        sobrantes = [r for grupo in repetidos for r in grupo]

        # Segundo caso, con contenido DISTINTO pero igual de sobrante: la misma
        # skill del mismo plugin en dos versiones cacheadas (superpowers 5.1.0 y
        # 6.2.0). La vieja no aporta: es basura de instalacion, no una skill
        # alternativa.
        por_plugin: dict[str, list[Path]] = defaultdict(list)
        for r in rutas:
            m = re.search(r"[\\/]cache[\\/]([^\\/]+)[\\/]([^\\/]+)[\\/]", str(r))
            if m:
                por_plugin[f"{m.group(1)}/{m.group(2)}"].append(r)
        for versiones in por_plugin.values():
            if len(versiones) > 1:
                sobrantes.extend(versiones)

        if sobrantes:
            dups[nombre] = list(dict.fromkeys(sobrantes))
        # colision legitima: contenido distinto y NO son versiones del mismo plugin
        if len(firmas) > 1 and not any(len(v) > 1 for v in por_plugin.values()):
            colisiones[nombre] = rutas

    ocultar: list[Path] = []
    conservadas: dict[str, Path] = {}
    for nombre, rutas in sorted(dups.items()):
        ordenadas = sorted(rutas, key=prioridad)
        conservadas[nombre] = ordenadas[0]
        ocultar.extend(ordenadas[1:])

    if colisiones:
        print(f"COLISIONES DE NOMBRE (contenido distinto — NO se ocultan): "
              f"{len(colisiones)}")
        for n, rutas in list(colisiones.items())[:5]:
            print(f"   {n} ×{len(rutas)} — skills distintas; Grok las cualifica con "
                  f"prefijo de scope")
        print()

    print(f"{len(ubic)} skills por nombre · {len(dups)} duplicados · "
          f"{len(ocultar)} copias a ocultar\n")
    for nombre in sorted(dups)[:8]:
        print(f"  {nombre}")
        print(f"     SE QUEDA  {str(conservadas[nombre]).replace(str(Path.home()), '~')}")
        for p in sorted(dups[nombre], key=prioridad)[1:]:
            print(f"     se oculta {str(p).replace(str(Path.home()), '~')}")
    if len(dups) > 8:
        print(f"  … y {len(dups)-8} nombres más")

    # comprobacion: ningun nombre puede quedarse sin copia visible
    ocultos = {str(p) for p in ocultar}
    huerfanas = [n for n, rutas in ubic.items()
                 if all(str(r) in ocultos for r in rutas)]
    print(f"\nskills que quedarian sin ninguna copia: {len(huerfanas)}"
          f"{' — ' + ', '.join(huerfanas) if huerfanas else ' (correcto)'}")
    if huerfanas:
        print("ABORTADO: el plan dejaria skills inaccesibles")
        return 1

    if not args.aplicar:
        print("\n(ejecuta con --aplicar para escribir la config)")
        return 0

    texto = CONFIG.read_text(encoding="utf-8")
    if "[skills]" in texto:
        print("\nYa existe una seccion [skills]: reviso a mano antes de tocar")
        return 1
    lineas = ",\n".join(f'  "{str(p).replace(chr(92), "/")}"' for p in sorted(ocultar))
    bloque = ("\n\n# Copias duplicadas de skills, ocultas sin borrar los archivos.\n"
              "# 29 nombres aparecian en 70 archivos (caches de versiones viejas y\n"
              "# copias de marketplace). Las colisiones de nombre rompen la activacion.\n"
              "# Se conserva una copia de cada nombre; quitar una linea revierte.\n"
              f"[skills]\nignore = [\n{lineas},\n]\n")
    CONFIG.write_text(texto.rstrip() + bloque, encoding="utf-8")
    print(f"\naplicado: {len(ocultar)} rutas en [skills] ignore de {CONFIG}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
