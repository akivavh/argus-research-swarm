#!/usr/bin/env python3
"""Separa las skills que nadie usa en dos montones muy distintos.

`medir_skills.py` dice cuales nunca se activaron. Pero "nunca activada" tiene
dos causas opuestas:

  - la skill no hace falta            -> sobra
  - la skill tiene una `description`
    que no la dispara nunca           -> es util y esta rota

Borrarlas en bloque tira las del segundo montón. Este script las separa
puntuando la `description`, que es literalmente el mecanismo de activacion:
lo unico que queda cargado en contexto de todas las skills, siempre.

Criterios (de la spec de Agent Skills y de lo que documenta el fallo):
  - dice CUANDO usarla, no solo que hace
  - tiene palabras que un usuario escribiria
  - no esta en primera persona
  - no es vaga ("Helps with PDFs" es el mal ejemplo del propio spec)
  - cabe en el limite y existe

Uso:  python scripts/auditar_descripciones.py [--solo-sin-usar]
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

RAICES = [
    Path.home() / ".grok" / "skills",
    Path.home() / ".grok" / "bundled" / "skills",
    Path.home() / ".claude" / "skills",
    Path.home() / ".claude" / "plugins",
]

DISPARADORES = ("use when", "usar cuando", "when the user", "cuando el usuario",
                "trigger", "invoke", "activate", "use this", "usa esto", "para cuando")
VAGAS = ("helps with", "ayuda con", "utilities for", "tools for", "various",
         "general purpose", "misc")


def descripcion(md: Path) -> str | None:
    try:
        txt = md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.search(r"^---\s*$(.*?)^---\s*$", txt, re.S | re.M)
    if not m:
        return None
    d = re.search(r"^description:\s*(.+?)(?=^\w+:|\Z)", m.group(1), re.S | re.M)
    if not d:
        return None
    return " ".join(d.group(1).split())


def puntuar(desc: str) -> tuple[int, list[str]]:
    """Devuelve (puntos sobre 5, problemas)."""
    p, malos = 0, []
    bajo = desc.lower()

    if any(t in bajo for t in DISPARADORES):
        p += 2
    else:
        malos.append("no dice CUANDO usarla")

    if len(desc) >= 60:
        p += 1
    else:
        malos.append(f"demasiado corta ({len(desc)} chars)")

    if not re.match(r"^(i |my |me |yo |mi )", bajo):
        p += 1
    else:
        malos.append("en primera persona")

    if not any(v in bajo for v in VAGAS):
        p += 1
    else:
        malos.append("formula vaga tipo 'helps with X'")

    if len(desc) > 1024:
        malos.append(f"excede el limite de 1024 ({len(desc)})")
    return p, malos


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--solo-sin-usar", action="store_true",
                    help="solo las que medir_skills.py reporta como nunca activadas")
    args = ap.parse_args()

    sin_usar: set[str] = set()
    if args.solo_sin_usar:
        import json
        import subprocess
        r = subprocess.run([sys.executable, str(Path(__file__).parent / "medir_skills.py"),
                            "--json"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        try:
            sin_usar = set(json.loads(r.stdout)["nunca_usadas"])
        except Exception:
            print("no se pudo leer medir_skills.py --json", file=sys.stderr)
            return 1

    filas = []
    for raiz in RAICES:
        if not raiz.exists():
            continue
        for md in raiz.rglob("SKILL.md"):
            nombre = md.parent.name
            if sin_usar and nombre not in sin_usar:
                continue
            d = descripcion(md)
            if d is None:
                filas.append((0, nombre, "(sin frontmatter description)", ["sin description"]))
                continue
            p, malos = puntuar(d)
            filas.append((p, nombre, d, malos))

    filas.sort(key=lambda f: (f[0], f[1]))
    rotas = [f for f in filas if f[0] <= 2]
    sanas = [f for f in filas if f[0] >= 4]

    print(f"{len(filas)} skills analizadas\n")
    print(f"=== DESCRIPCION ROTA ({len(rotas)}) — no se activan por como estan "
          f"escritas, no por inutiles ===")
    for p, n, d, malos in rotas:
        print(f"  [{p}/5] {n}")
        print(f"        {d[:110]}")
        print(f"        ! {' · '.join(malos)}")
    print(f"\n=== DESCRIPCION SANA ({len(sanas)}) — si no se usan, es que "
          f"realmente no hacen falta aqui ===")
    for p, n, d, _ in sanas:
        print(f"  [{p}/5] {n}: {d[:90]}")
    medias = len(filas) - len(rotas) - len(sanas)
    print(f"\n({medias} en el medio, 3/5)")
    print("\nEl primer montón se arregla reescribiendo la description.")
    print("El segundo es el único que se puede sacar sin perder nada.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
