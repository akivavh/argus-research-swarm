#!/usr/bin/env python3
"""Mide que skills se activan de verdad, leyendo las sesiones de Grok.

Grok no expone ningun evento de hook ni metrica para skills: la telemetria
cuenta herramientas (`tool.usage`), y una skill no es una herramienta. Pero el
historial de sesion guarda las dos mitades del dato:

  1. El CATALOGO: Grok inyecta un `<system-reminder>` con las skills
     disponibles (nombre, "Use when", ruta absoluta del SKILL.md).
  2. La ACTIVACION: cuando una skill entra en juego, su cuerpo se inyecta en el
     contexto. Buscando una firma del cuerpo se sabe si ocurrio.

Con eso sale lo unico que importa antes de recortar un roster de 205 agentes y
62 skills: cuales se usaron alguna vez y cuales nunca.

Uso:
    python scripts/medir_skills.py                # todas las sesiones
    python scripts/medir_skills.py --dias 30      # solo las recientes
    python scripts/medir_skills.py --json         # salida para otro proceso
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

SESIONES = Path.home() / ".grok" / "sessions"
# Las skills no viven en un solo sitio: usuario, proyecto, bundled del binario
# y dentro de cada plugin instalado. Mirar solo dos raices deja fuera la mayoria
# (medido: 10 de 224).
RAICES_SKILL = [
    Path.home() / ".grok" / "skills",
    Path.home() / ".grok" / "bundled" / "skills",
    Path.home() / ".claude" / "skills",
    Path.home() / ".claude" / "plugins",
    Path.cwd() / ".grok" / "skills",
    Path.cwd() / ".claude" / "skills",
]


def firmas_de_skills() -> dict[str, tuple[str, ...]]:
    """Para cada skill en disco, lineas del cuerpo que la identifican.

    Se descartan las lineas triviales (encabezados genericos, vinetas cortas):
    una firma que aparece en veinte skills no distingue nada.
    """
    firmas: dict[str, tuple[str, ...]] = {}
    for raiz in RAICES_SKILL:
        if not raiz.exists():
            continue
        for md in raiz.rglob("SKILL.md"):
            nombre = md.parent.name
            try:
                cuerpo = md.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            cuerpo = re.sub(r"^---.*?^---", "", cuerpo, flags=re.S | re.M)  # frontmatter
            candidatas = [
                l.strip() for l in cuerpo.splitlines()
                if 45 <= len(l.strip()) <= 160 and not l.strip().startswith(("#", "|", "-", "*", ">"))
            ]
            if candidatas:
                firmas[nombre] = tuple(candidatas[:4])
    return firmas


def sesiones(dias: int | None) -> list[Path]:
    if not SESIONES.exists():
        return []
    corte = time.time() - dias * 86400 if dias else 0
    return [f for f in SESIONES.rglob("chat_history.jsonl")
            if f.stat().st_mtime >= corte]


def analizar(archivo: Path, firmas: dict[str, tuple[str, ...]]) -> tuple[set[str], set[str]]:
    """Devuelve (disponibles, activadas) en esta sesion."""
    disponibles: set[str] = set()
    activadas: set[str] = set()
    try:
        texto = archivo.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return disponibles, activadas

    for m in re.finditer(r"^\s*-\s+([a-z0-9][\w.-]{2,60}):\s", texto, re.M):
        disponibles.add(m.group(1))
    for m in re.finditer(r"[\\/]skills[\\/]([\w.-]+)[\\/]SKILL\.md", texto):
        disponibles.add(m.group(1))

    for nombre, lineas in firmas.items():
        if any(l in texto for l in lineas):
            activadas.add(nombre)
    return disponibles, activadas


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dias", type=int, default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    firmas = firmas_de_skills()
    archivos = sesiones(args.dias)
    if not archivos:
        print(f"sin sesiones en {SESIONES}", file=sys.stderr)
        return 1

    disp, act = Counter(), Counter()
    for f in archivos:
        d, a = analizar(f, firmas)
        disp.update(d)
        act.update(a)

    en_disco = set(firmas)
    nunca = sorted(en_disco - set(act))
    usadas = act.most_common()

    if args.json:
        print(json.dumps({
            "sesiones": len(archivos),
            "skills_en_disco": len(en_disco),
            "usadas": dict(usadas),
            "nunca_usadas": nunca,
        }, ensure_ascii=False, indent=1))
        return 0

    print(f"{len(archivos)} sesiones · {len(en_disco)} skills con SKILL.md legible\n")
    print(f"USADAS ({len(usadas)}):")
    for n, c in usadas:
        print(f"   {c:4}x  {n}")
    print(f"\nNUNCA ACTIVADAS ({len(nunca)}):")
    for n in nunca:
        print(f"         {n}")
    print(f"\nOfrecidas en el catalogo pero sin SKILL.md legible: "
          f"{len(set(disp) - en_disco)}")
    print("\nLa columna que decide un recorte es la segunda: una skill que nunca")
    print("se activo en ninguna sesion esta pagando contexto en cada arranque")
    print("sin devolver nada. Pero comprueba antes que su descripcion no sea el")
    print("problema: una skill util con mala `description` tampoco se activa.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
