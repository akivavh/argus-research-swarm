"""Host loop that decides the next turn and when to stop.

The executor cannot satisfy the stop condition by writing more tests.
Frozen issues are snapshotted at start. The cheap gate is the suite; the
expensive gate is a live canary, required when run-producing code changed.
"""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence


SCHEMA_VERSION = "loop.v1"

RUN_AFFECTING_PREFIXES: tuple[str, ...] = (
    "research_swarm/controller.py",
    "research_swarm/provider.py",
    "research_swarm/lots.py",
    "research_swarm/intake.py",
    "research_swarm/local_sources.py",
    "research_swarm/service.py",
    "research_swarm/models.py",
    "research_swarm/routing.py",
    "research_swarm/retention.py",
    "research_swarm/live_execution.py",
    "research_swarm/multilingual_recall.py",
    "research_swarm/grok_isolation.py",
    "research_swarm/research_record.py",
)

TERMINAL_STATES = frozenset({"awaiting_akiva", "blocked_instrument"})


class LoopError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class LoopDecision:
    action: str
    stop_reason: str | None = None
    issue: int | None = None
    kind: str | None = None
    objective: str | None = None


def should_isolate_worktree(paths: Sequence[str]) -> bool:
    return any(
        str(path).replace("\\", "/").endswith("research_swarm/self_loop.py")
        for path in paths
    )


def new_ledger(
    *,
    issues: Sequence[Mapping[str, Any]],
    max_turns: int,
    stagnation_k: int,
) -> dict[str, Any]:
    if max_turns < 1:
        raise LoopError("INVALID_MAX_TURNS", "max_turns must be >= 1")
    if stagnation_k < 1:
        raise LoopError("INVALID_STAGNATION_K", "stagnation_k must be >= 1")
    frozen = [_freeze_issue(item) for item in issues]
    numbers = [item["number"] for item in frozen]
    if len(numbers) != len(set(numbers)):
        raise LoopError("DUPLICATE_ISSUE", "frozen set contains duplicate numbers")
    return {
        "schema_version": SCHEMA_VERSION,
        "started_at": _now(),
        "max_turns": int(max_turns),
        "stagnation_k": int(stagnation_k),
        "frozen_issues": frozen,
        "issue_state": {str(item["number"]): "open" for item in frozen},
        "turns": [],
        "status": "running",
        "stop_reason": None,
    }


def _freeze_issue(item: Mapping[str, Any]) -> dict[str, Any]:
    number = int(item["number"])
    title = str(item.get("title") or "").strip()
    body = str(item.get("body") or "")
    return {"number": number, "title": title, "body": body}


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _posix(path: str) -> str:
    return str(path).replace("\\", "/")


def affects_run_output(paths: Sequence[str]) -> bool:
    for raw in paths:
        posix = _posix(raw)
        if posix.startswith("tests/"):
            continue
        if posix in RUN_AFFECTING_PREFIXES:
            return True
    return False


def record_turn(
    ledger: Mapping[str, Any],
    *,
    issue: int,
    objective: str,
    kind: str,
    paths: Sequence[str],
    cheap_gate: str,
    expensive_gate: str,
    hypothesis_fingerprint: str | None = None,
    terminal: str | None = None,
    ceded: bool = False,
) -> dict[str, Any]:
    value = json.loads(json.dumps(ledger))
    paths = [str(item) for item in paths]
    required = affects_run_output(paths)
    if required and expensive_gate == "not_required":
        expensive_gate = "required_not_run"
    turn = {
        "index": len(value["turns"]) + 1,
        "issue": int(issue),
        "objective": objective,
        "kind": kind,
        "paths": paths,
        "cheap_gate": cheap_gate,
        "expensive_gate": expensive_gate,
        "affects_run_output": required,
        "hypothesis_fingerprint": hypothesis_fingerprint,
        "ceded": bool(ceded),
        "terminal": terminal,
        "at": _now(),
    }
    value["turns"].append(turn)
    key = str(issue)
    if terminal in TERMINAL_STATES and not ceded:
        value["issue_state"][key] = terminal
    elif kind == "instrument" and not ceded:
        value["issue_state"][key] = "blocked_instrument"
    return value


def _pickable(ledger: Mapping[str, Any]) -> list[int]:
    return [
        item["number"]
        for item in ledger["frozen_issues"]
        if ledger["issue_state"].get(str(item["number"]), "open") not in TERMINAL_STATES
    ]


def _issue(ledger: Mapping[str, Any], number: int) -> Mapping[str, Any]:
    for item in ledger["frozen_issues"]:
        if item["number"] == number:
            return item
    raise LoopError("UNKNOWN_ISSUE", f"issue {number} is not in the frozen set")


def _objective(issue: Mapping[str, Any], kind: str) -> str:
    heading = f"Issue #{issue['number']}: {issue['title']}"
    if kind == "instrument":
        return (
            f"R8: two hypotheses failed on #{issue['number']}. "
            "Instrument and measure; do not propose a third fix. "
            "Do not close the issue."
        )
    if kind == "canary":
        return (
            f"{heading}\nRun the live canary. Tests you write are not a substitute. "
            "Do not close the issue."
        )
    body = str(issue.get("body") or "")
    return (
        f"{heading}\n\n{body}\n\nCheap gate: the suite. "
        "If you touch run-producing code, a live canary is required. "
        "Do not close the issue."
    )


def plan_next(ledger: Mapping[str, Any]) -> LoopDecision:
    turns = list(ledger.get("turns") or [])
    max_turns = int(ledger["max_turns"])
    stagnation_k = int(ledger["stagnation_k"])
    if len(turns) >= max_turns:
        return LoopDecision(action="stop", stop_reason="max_turns")
    pickable = _pickable(ledger)
    if not pickable:
        return LoopDecision(action="stop", stop_reason="frozen_set_exhausted")
    if len(turns) >= 2:
        last_two = turns[-2:]
        same_issue = last_two[0]["issue"] == last_two[1]["issue"]
        same_print = (
            last_two[0].get("hypothesis_fingerprint")
            and last_two[0].get("hypothesis_fingerprint")
            == last_two[1].get("hypothesis_fingerprint")
        )
        both_fix_fail = all(
            row["kind"] == "fix" and row["expensive_gate"] == "fail" for row in last_two
        )
        if (
            same_issue
            and same_print
            and both_fix_fail
            and last_two[0]["issue"] in pickable
        ):
            issue = _issue(ledger, int(last_two[0]["issue"]))
            return LoopDecision(
                action="turn",
                issue=int(issue["number"]),
                kind="instrument",
                objective=_objective(issue, "instrument"),
            )
    recent = turns[-stagnation_k:] if stagnation_k else []
    if len(recent) >= stagnation_k and all(
        row.get("expensive_gate") == "fail" for row in recent
    ):
        if any(row.get("kind") == "canary" for row in recent):
            return LoopDecision(action="stop", stop_reason="stagnation")
    if turns:
        last = turns[-1]
        if last.get("ceded") and int(last["issue"]) in pickable:
            issue = _issue(ledger, int(last["issue"]))
            return LoopDecision(
                action="turn",
                issue=int(issue["number"]),
                kind="fix",
                objective=_objective(issue, "fix"),
            )
        if (
            last.get("expensive_gate") in {"required_not_run", "required"}
            and int(last["issue"]) in pickable
        ):
            issue = _issue(ledger, int(last["issue"]))
            return LoopDecision(
                action="turn",
                issue=int(issue["number"]),
                kind="canary",
                objective=_objective(issue, "canary"),
            )
    issue = _issue(ledger, pickable[0])
    return LoopDecision(
        action="turn",
        issue=int(issue["number"]),
        kind="fix",
        objective=_objective(issue, "fix"),
    )


def _assert_frozen_unchanged(
    ledger: Mapping[str, Any], issues: Sequence[Mapping[str, Any]]
) -> None:
    have = [int(item["number"]) for item in ledger["frozen_issues"]]
    want = [int(item["number"]) for item in issues]
    if have != want:
        raise LoopError(
            "FROZEN_SET_MUTATION",
            "cannot add or reorder issues after the loop starts",
        )


def demo_runner(
    *,
    issue: Mapping[str, Any],
    kind: str,
    work_dir: Path,
    turn_index: int,
) -> dict[str, Any]:
    """Real I/O runner for the dry run. Not a mock that always 'passes' in memory."""

    work_dir.mkdir(parents=True, exist_ok=True)
    marker = work_dir / f"turn-{turn_index}.txt"
    # Cheap proof the module still imports — not the suite, not a canary.
    import research_swarm.self_loop as loaded

    marker.write_text(
        f"{issue['title']}\nself_loop {loaded.SCHEMA_VERSION} {kind}\n",
        encoding="utf-8",
    )
    return {
        "paths": [str(marker)],
        "cheap_gate": "pass",
        "expensive_gate": "not_required",
        "terminal": "awaiting_akiva",
        "hypothesis_fingerprint": f"demo:{issue['number']}",
        "ceded": False,
    }


def run_loop(
    *,
    ledger_path: Path,
    issues: Sequence[Mapping[str, Any]],
    max_turns: int,
    stagnation_k: int = 2,
    work_dir: Path | None = None,
    runner: str | Callable[..., dict[str, Any]] = "demo",
) -> dict[str, Any]:
    if ledger_path.exists():
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        _assert_frozen_unchanged(ledger, issues)
    else:
        ledger = new_ledger(issues=issues, max_turns=max_turns, stagnation_k=stagnation_k)
    work = work_dir or ledger_path.parent / "loop-work"
    execute = runner if callable(runner) else _bound_runner(str(runner), work)
    while True:
        decision = plan_next(ledger)
        if decision.action == "stop":
            ledger["status"] = "stopped"
            ledger["stop_reason"] = decision.stop_reason
            _write_ledger(ledger_path, ledger)
            return ledger
        assert decision.issue is not None and decision.kind is not None
        issue = _issue(ledger, decision.issue)
        outcome = execute(
            issue=issue,
            kind=decision.kind,
            work_dir=work,
            turn_index=len(ledger["turns"]) + 1,
        )
        ledger = record_turn(
            ledger,
            issue=int(decision.issue),
            objective=str(decision.objective),
            kind=str(decision.kind),
            paths=list(outcome.get("paths") or []),
            cheap_gate=str(outcome.get("cheap_gate") or "fail"),
            expensive_gate=str(outcome.get("expensive_gate") or "not_required"),
            hypothesis_fingerprint=outcome.get("hypothesis_fingerprint"),
            terminal=outcome.get("terminal"),
            ceded=bool(outcome.get("ceded")),
        )
        _write_ledger(ledger_path, ledger)


def grok_turn_argv(
    *,
    objective: str,
    session_id: str,
    cwd: Path,
    max_turns: int | None = None,
) -> list[str]:
    """Child turns never pass -c: that continues the most recent session in cwd."""

    argv = [
        "grok",
        "--always-approve",
        "--output-format",
        "json",
        "--verbatim",
        "--session-id",
        session_id,
        "--cwd",
        str(cwd),
        "-p",
        objective,
    ]
    if max_turns is not None:
        argv.extend(["--max-turns", str(max_turns)])
    return argv


def _parse_json_object(raw: str) -> dict[str, Any]:
    text = raw.strip()
    try:
        loaded = json.loads(text)
        if isinstance(loaded, dict):
            return loaded
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        loaded = json.loads(text[start : end + 1])
        if isinstance(loaded, dict):
            return loaded
    raise LoopError("GROK_OUTPUT_UNPARSEABLE", text[:200])


def _paths_from_porcelain(porcelain: str) -> list[str]:
    paths: list[str] = []
    for line in porcelain.splitlines():
        if not line.strip():
            continue
        rest = line[3:] if len(line) >= 4 else line.strip()
        if " -> " in rest:
            rest = rest.split(" -> ", 1)[1]
        paths.append(rest.replace("\\", "/").strip())
    return paths


def collect_changed_paths(
    *,
    porcelain: str,
    committed: Sequence[str] = (),
    produced_commits: bool = False,
) -> list[str]:
    """Paths the turn itself produced. Survive commit and merge.

    An empty list after the turn moved HEAD is suspicious: the loop cannot
    tell what was touched, so the safe reading is that it touched everything
    run-affecting.
    """

    paths: list[str] = []
    seen: set[str] = set()
    for raw in [*_paths_from_porcelain(porcelain), *(str(item) for item in committed)]:
        posix = _posix(raw).strip()
        if not posix or posix in seen:
            continue
        seen.add(posix)
        paths.append(posix)
    if produced_commits and not paths:
        return list(RUN_AFFECTING_PREFIXES)
    return paths


def collect_turn_outcome(
    stdout: str,
    *,
    porcelain: str,
    ceded_after: Sequence[Mapping[str, Any]],
    committed: Sequence[str] = (),
    produced_commits: bool = False,
) -> dict[str, Any]:
    payload = _parse_json_object(stdout)
    stop = str(payload.get("stopReason") or payload.get("stop_reason") or "")
    ceded = stop in {"max_turns", "no_progress"} or bool(ceded_after)
    paths = collect_changed_paths(
        porcelain=porcelain,
        committed=committed,
        produced_commits=produced_commits,
    )
    cheap = "ceded" if ceded else ("pass" if stop in {"end_turn", ""} else "fail")
    required = affects_run_output(paths)
    return {
        "session_id": payload.get("sessionId") or payload.get("session_id"),
        "stop_reason": stop or None,
        "ceded": ceded,
        "cheap_gate": cheap,
        "expensive_gate": "required" if required else "not_required",
        "paths": paths,
        "text": payload.get("text"),
        "hypothesis_fingerprint": None,
        "terminal": None,
    }


def _default_spawn(argv: list[str], env: dict[str, str], cwd: str) -> str:
    completed = subprocess.run(
        argv,
        env=env,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode != 0 and not (completed.stdout or "").strip():
        raise LoopError(
            "GROK_TURN_FAILED",
            (completed.stderr or completed.stdout or "")[-500:],
        )
    return completed.stdout or ""


def _git_text(args: Sequence[str], cwd: Path | None) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=None if cwd is None else str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout or ""


def _default_porcelain(cwd: Path | None = None) -> str:
    text = _git_text(["status", "--porcelain"], cwd)
    return text or ""


def _rev_parse_head(cwd: Path | None) -> str | None:
    text = _git_text(["rev-parse", "HEAD"], cwd)
    if text is None:
        return None
    value = text.strip()
    return value or None


def _committed_paths(before: str, after: str, cwd: Path | None) -> list[str]:
    text = _git_text(["diff", "--name-only", f"{before}..{after}"], cwd)
    if text is None:
        return []
    return [_posix(line.strip()) for line in text.splitlines() if line.strip()]


def _default_ceded(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def grok_runner(
    *,
    issue: Mapping[str, Any],
    kind: str,
    work_dir: Path,
    turn_index: int,
    spawn: Callable[[list[str], dict[str, str], str], str] | None = None,
    porcelain_fn: Callable[[], str] | None = None,
    ceded_fn: Callable[[], list[dict[str, Any]]] | None = None,
    cwd: Path | None = None,
    session_id: str | None = None,
    max_turns: int | None = None,
    objective: str | None = None,
) -> dict[str, Any]:
    """Launch one Grok turn in a new session. Never continues the parent."""

    del kind, turn_index
    work_dir.mkdir(parents=True, exist_ok=True)
    root = cwd or Path.cwd()
    sid = session_id or str(uuid.uuid4())
    prompt = objective or (
        f"Issue #{issue.get('number')}: {issue.get('title')}\n\n"
        f"{issue.get('body') or ''}\n\n"
        "Cheap gate: the suite. If you touch run-producing code, a live canary "
        "is required. Do not close the issue."
    )
    argv = grok_turn_argv(
        objective=prompt,
        session_id=sid,
        cwd=root,
        max_turns=max_turns,
    )
    env = {key: value for key, value in os.environ.items() if key not in {"GROK_SESSION_ID", "GROK_AGENT"}}
    before = _rev_parse_head(root)
    raw = (spawn or _default_spawn)(argv, env, str(root))
    porcelain = porcelain_fn() if porcelain_fn is not None else _default_porcelain(root)
    after = _rev_parse_head(root)
    produced_commits = before is not None and after is not None and before != after
    committed = _committed_paths(before, after, root) if produced_commits else ()
    ceded_path = root / ".grok" / "gate-ceded.jsonl"
    ceded_rows = ceded_fn() if ceded_fn is not None else _default_ceded(ceded_path)
    outcome = collect_turn_outcome(
        raw,
        porcelain=porcelain,
        ceded_after=ceded_rows,
        committed=committed,
        produced_commits=produced_commits,
    )
    if outcome["ceded"]:
        outcome["terminal"] = None
    elif outcome["cheap_gate"] == "pass" and not affects_run_output(outcome["paths"]):
        outcome["terminal"] = "awaiting_akiva"
    return outcome


def _bound_runner(name: str, work: Path) -> Callable[..., dict[str, Any]]:
    if name == "demo":
        return lambda **kwargs: demo_runner(**kwargs)
    if name == "grok":
        return lambda **kwargs: grok_runner(**kwargs)
    raise LoopError("UNKNOWN_RUNNER", name)


def _write_ledger(path: Path, ledger: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ledger, indent=2, sort_keys=True) + "\n", encoding="utf-8")
