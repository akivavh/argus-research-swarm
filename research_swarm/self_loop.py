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

# Fail-expensive: everything under this root requires a canary unless it is
# named here as not producing a run. A whitelist of engine files goes stale
# the day someone adds a module (issue #28: compiler.py).
RUN_AFFECTING_ROOT = "research_swarm/"
RUN_OUTPUT_INNOCUOUS = frozenset(
    {
        "research_swarm/self_loop.py",
        "research_swarm/eval_gate.py",
        "research_swarm/__init__.py",
        "research_swarm/__main__.py",
    }
)
OFFLINE_EVALUABLE = frozenset(
    {
        "research_swarm/publication.py",
        "research_swarm/research_record.py",
        "research_swarm/proposition_identity.py",
    }
)
OFFLINE_EVALUABLE_PREFIXES = ("research_swarm/contracts/",)
GATE_RECEIPT = ".grok/gate-last.json"

TERMINAL_STATES = frozenset({"awaiting_akiva", "blocked_instrument"})
CANARY_RUN_TERMINAL = frozenset({"COMPLETED", "FAILED", "BLOCKED", "CANCELLED"})
BATCHES_SYNTHESIS_OWNER = "branch:batches-synthesis"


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
    return measurement_for_paths(paths) != "none"


def _is_offline_evaluable(posix: str) -> bool:
    if posix in OFFLINE_EVALUABLE:
        return True
    return any(posix.startswith(prefix) for prefix in OFFLINE_EVALUABLE_PREFIXES)


def measurement_for_paths(paths: Sequence[str]) -> str:
    """Which expensive measurement a turn needs: live, offline, or none."""

    live = False
    offline = False
    for raw in paths:
        posix = _posix(raw).lstrip("./")
        if posix.startswith("tests/"):
            continue
        if posix == RUN_AFFECTING_ROOT.rstrip("/") or posix.startswith(RUN_AFFECTING_ROOT):
            if posix in RUN_OUTPUT_INNOCUOUS:
                continue
            if _is_offline_evaluable(posix):
                offline = True
            else:
                live = True
    if live:
        return "live"
    if offline:
        return "offline"
    return "none"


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
    measurement: str | None = None,
    verdict: str | None = None,
    metrics: Mapping[str, Any] | None = None,
    baseline: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    value = json.loads(json.dumps(ledger))
    paths = [str(item) for item in paths]
    required = affects_run_output(paths)
    if required and expensive_gate == "not_required":
        expensive_gate = "required_not_run"
    if measurement is None:
        measurement = measurement_for_paths(paths)
    turn = {
        "index": len(value["turns"]) + 1,
        "issue": int(issue),
        "objective": objective,
        "kind": kind,
        "paths": paths,
        "cheap_gate": cheap_gate,
        "expensive_gate": expensive_gate,
        "affects_run_output": required,
        "measurement": measurement,
        "verdict": verdict,
        "metrics": None if metrics is None else dict(metrics),
        "baseline": None if baseline is None else dict(baseline),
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
    if kind == "eval":
        return (
            f"{heading}\nRun the offline evaluation against the frozen manifest. "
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
        if any(row.get("kind") in {"canary", "eval"} for row in recent):
            return LoopDecision(action="stop", stop_reason="stagnation")
    if len(recent) >= stagnation_k and all(
        row.get("verdict") == "unchanged" for row in recent
    ):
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
            measurement = last.get("measurement")
            if measurement is None:
                measurement = measurement_for_paths(list(last.get("paths") or []))
            kind = "eval" if measurement == "offline" else "canary"
            return LoopDecision(
                action="turn",
                issue=int(issue["number"]),
                kind=kind,
                objective=_objective(issue, kind),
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
    eval_manifest: Path | None = None,
) -> dict[str, Any]:
    if ledger_path.exists():
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        _assert_frozen_unchanged(ledger, issues)
    else:
        ledger = new_ledger(issues=issues, max_turns=max_turns, stagnation_k=stagnation_k)
    work = work_dir or ledger_path.parent / "loop-work"
    execute = (
        runner
        if callable(runner)
        else _bound_runner(str(runner), work, eval_manifest=eval_manifest)
    )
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
            measurement=outcome.get("measurement"),
            verdict=outcome.get("verdict"),
            metrics=outcome.get("metrics"),
            baseline=outcome.get("baseline"),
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
        return [RUN_AFFECTING_ROOT]
    return paths


def _as_utc_stamp(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if text.endswith("Z") and "." not in text:
        return text[:-1] + ".000000Z"
    return text


def judge_canary(
    runs: Sequence[Mapping[str, Any]],
    *,
    started_at: str,
) -> dict[str, Any]:
    """A canary is a lookup, not a prompt.

    The run must be created at or after the turn started and reach a
    terminal state. COMPLETED with zero claims is the #7 false victory,
    not a pass. BATCHES still requires claims from a lot, not synthesis.
    """

    start = _as_utc_stamp(started_at)
    candidates: list[Mapping[str, Any]] = []
    for run in runs:
        created = _as_utc_stamp(str(run.get("created_at") or ""))
        if not created or (start and created < start):
            continue
        state = str(run.get("state") or "").upper()
        if state in CANARY_RUN_TERMINAL:
            candidates.append(run)
    if not candidates:
        return {
            "expensive_gate": "required_not_run",
            "run_id": None,
            "reason": "no_run",
        }
    chosen = max(candidates, key=lambda row: _as_utc_stamp(str(row.get("created_at") or "")))
    run_id = str(chosen.get("run_id") or "") or None
    state = str(chosen.get("state") or "").upper()
    if state != "COMPLETED":
        return {
            "expensive_gate": "fail",
            "run_id": run_id,
            "reason": f"state_{state.lower()}",
        }
    claims = int(chosen.get("claim_count") or 0)
    topology = str(chosen.get("executed_topology") or "").upper()
    if topology in {"BATCH", "BATCHES"}:
        lot_claims = int(chosen.get("lot_claim_count") or 0)
        if lot_claims < 1:
            return {
                "expensive_gate": "fail",
                "run_id": run_id,
                "reason": "zero_lot_claims",
            }
    elif claims < 1:
        return {
            "expensive_gate": "fail",
            "run_id": run_id,
            "reason": "zero_claims",
        }
    return {"expensive_gate": "pass", "run_id": run_id, "reason": "completed_with_claims"}


def collect_turn_outcome(
    stdout: str,
    *,
    porcelain: str,
    ceded_after: Sequence[Mapping[str, Any]],
    committed: Sequence[str] = (),
    produced_commits: bool = False,
    suite_passed: bool | None = None,
) -> dict[str, Any]:
    payload = _parse_json_object(stdout)
    stop = str(payload.get("stopReason") or payload.get("stop_reason") or "")
    ceded = stop in {"max_turns", "no_progress"} or bool(ceded_after)
    paths = collect_changed_paths(
        porcelain=porcelain,
        committed=committed,
        produced_commits=produced_commits,
    )
    if ceded:
        cheap = "ceded"
    elif suite_passed is True:
        cheap = "pass"
    else:
        cheap = "fail"
    required = affects_run_output(paths)
    measurement = measurement_for_paths(paths)
    return {
        "session_id": payload.get("sessionId") or payload.get("session_id"),
        "stop_reason": stop or None,
        "ceded": ceded,
        "cheap_gate": cheap,
        "expensive_gate": "required" if required else "not_required",
        "measurement": measurement,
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


def _claim_fields(result_json: str | None) -> tuple[int, int, str]:
    if not result_json:
        return 0, 0, ""
    try:
        result = json.loads(result_json)
    except json.JSONDecodeError:
        return 0, 0, ""
    if not isinstance(result, dict):
        return 0, 0, ""
    claims = result.get("claims") or []
    if not isinstance(claims, list):
        claims = []
    lot = sum(
        1
        for row in claims
        if isinstance(row, Mapping)
        and str(row.get("owner_branch_id") or "") != BATCHES_SYNTHESIS_OWNER
    )
    return len(claims), lot, str(result.get("executed_topology") or "")


def _default_list_runs(started_at: str) -> list[dict[str, Any]]:
    """Same lookup a human does: rows in catalog.sqlite created after the turn."""

    from .catalog import default_archive_root

    db_path = default_archive_root() / "catalog.sqlite"
    if not db_path.is_file():
        return []
    import sqlite3

    try:
        connection = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    except sqlite3.Error:
        return []
    try:
        try:
            rows = connection.execute(
                "SELECT run_id, state, created_at, result_json FROM runs "
                "WHERE created_at >= ? ORDER BY created_at DESC LIMIT 20",
                (started_at,),
            ).fetchall()
        except sqlite3.Error:
            return []
    finally:
        connection.close()
    listed: list[dict[str, Any]] = []
    for run_id, state, created_at, result_json in rows:
        claims, lot, topology = _claim_fields(result_json)
        listed.append(
            {
                "run_id": run_id,
                "state": state,
                "created_at": created_at,
                "claim_count": claims,
                "lot_claim_count": lot,
                "executed_topology": topology,
            }
        )
    return listed


def _read_gate_receipt(cwd: Path) -> Mapping[str, Any] | None:
    path = cwd / GATE_RECEIPT
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or "passed" not in data:
        return None
    return data


def _default_suite_receipt(cwd: Path, started_at: str) -> Mapping[str, Any] | None:
    """Host lookup of the cheap gate. Missing or stale is not a pass."""

    data = _read_gate_receipt(cwd)
    if data is None:
        return None
    at = _as_utc_stamp(str(data.get("at") or ""))
    start = _as_utc_stamp(started_at)
    if at and start and at < start:
        return None
    return data


def grok_runner(
    *,
    issue: Mapping[str, Any],
    kind: str,
    work_dir: Path,
    turn_index: int,
    spawn: Callable[[list[str], dict[str, str], str], str] | None = None,
    porcelain_fn: Callable[[], str] | None = None,
    ceded_fn: Callable[[], list[dict[str, Any]]] | None = None,
    list_runs_fn: Callable[[str], list[Mapping[str, Any]]] | None = None,
    suite_fn: Callable[[], Mapping[str, Any] | None] | None = None,
    cwd: Path | None = None,
    session_id: str | None = None,
    max_turns: int | None = None,
    objective: str | None = None,
    eval_manifest: Path | None = None,
    eval_fn: Callable[[], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Launch one Grok turn in a new session. Never continues the parent."""

    del turn_index
    work_dir.mkdir(parents=True, exist_ok=True)
    root = cwd or Path.cwd()
    if str(kind) == "eval":
        return _run_offline_eval(
            work_dir=work_dir,
            root=root,
            suite_fn=suite_fn,
            eval_manifest=eval_manifest,
            eval_fn=eval_fn,
        )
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
    started_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    before = _rev_parse_head(root)
    raw = (spawn or _default_spawn)(argv, env, str(root))
    porcelain = porcelain_fn() if porcelain_fn is not None else _default_porcelain(root)
    after = _rev_parse_head(root)
    produced_commits = before is not None and after is not None and before != after
    committed = _committed_paths(before, after, root) if produced_commits else ()
    ceded_path = root / ".grok" / "gate-ceded.jsonl"
    ceded_rows = ceded_fn() if ceded_fn is not None else _default_ceded(ceded_path)
    receipt = suite_fn() if suite_fn is not None else _default_suite_receipt(root, started_at)
    suite_passed: bool | None
    if receipt is None:
        suite_passed = None
    else:
        suite_passed = bool(receipt.get("passed"))
    outcome = collect_turn_outcome(
        raw,
        porcelain=porcelain,
        ceded_after=ceded_rows,
        committed=committed,
        produced_commits=produced_commits,
        suite_passed=suite_passed,
    )
    if str(kind) == "canary":
        listed = (
            list_runs_fn(started_at)
            if list_runs_fn is not None
            else _default_list_runs(started_at)
        )
        verdict = judge_canary(listed, started_at=started_at)
        outcome["expensive_gate"] = verdict["expensive_gate"]
        outcome["canary_run_id"] = verdict.get("run_id")
        outcome["canary_reason"] = verdict.get("reason")
        if eval_fn is not None and verdict["expensive_gate"] == "pass":
            measured = dict(eval_fn())
            outcome["verdict"] = measured.get("verdict")
            outcome["metrics"] = measured.get("metrics")
            outcome["baseline"] = measured.get("baseline")
            if measured.get("expensive_gate"):
                outcome["expensive_gate"] = measured["expensive_gate"]
        if (
            outcome["expensive_gate"] == "pass"
            and not outcome["ceded"]
            and outcome["cheap_gate"] == "pass"
        ):
            outcome["terminal"] = "awaiting_akiva"
        else:
            outcome["terminal"] = None
        return outcome
    if outcome["ceded"]:
        outcome["terminal"] = None
    elif outcome["cheap_gate"] == "pass" and not affects_run_output(outcome["paths"]):
        outcome["terminal"] = "awaiting_akiva"
    return outcome


def _run_offline_eval(
    *,
    work_dir: Path,
    root: Path,
    suite_fn: Callable[[], Mapping[str, Any] | None] | None,
    eval_manifest: Path | None,
    eval_fn: Callable[[], Mapping[str, Any]] | None,
) -> dict[str, Any]:
    from .eval_gate import expensive_gate_for_verdict

    receipt = suite_fn() if suite_fn is not None else _read_gate_receipt(root)
    cheap = "pass" if receipt is not None and bool(receipt.get("passed")) else "fail"
    measured: Mapping[str, Any]
    if eval_fn is not None:
        measured = eval_fn()
    elif eval_manifest is not None:
        from scripts.eval_frozen_manifest import evaluate

        measured = evaluate(
            Path(eval_manifest),
            runs_dir=root / "runs",
            out_root=work_dir / "eval-out",
        )
    else:
        measured = {
            "verdict": "not_measured",
            "expensive_gate": "required_not_run",
            "metrics": None,
            "baseline": None,
        }
    verdict = str(measured.get("verdict") or "not_measured")
    expensive = str(measured.get("expensive_gate") or expensive_gate_for_verdict(verdict))
    terminal = None
    if cheap == "pass" and expensive == "pass":
        terminal = "awaiting_akiva"
    return {
        "paths": [],
        "cheap_gate": cheap,
        "expensive_gate": expensive,
        "measurement": "offline",
        "verdict": verdict,
        "metrics": measured.get("aggregate") or measured.get("metrics"),
        "baseline": measured.get("aggregate_baseline") or measured.get("baseline"),
        "ceded": False,
        "terminal": terminal,
        "hypothesis_fingerprint": None,
    }


def _bound_runner(
    name: str,
    work: Path,
    eval_manifest: Path | None = None,
) -> Callable[..., dict[str, Any]]:
    if name == "demo":
        return lambda **kwargs: demo_runner(**kwargs)
    if name == "grok":
        return lambda **kwargs: grok_runner(
            eval_manifest=eval_manifest,
            **kwargs,
        )
    raise LoopError("UNKNOWN_RUNNER", f"unknown runner {name}")


def _write_ledger(path: Path, ledger: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ledger, indent=2, sort_keys=True) + "\n", encoding="utf-8")
