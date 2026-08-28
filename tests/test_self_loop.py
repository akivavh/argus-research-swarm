"""Issue #13: the host loop. Exit cannot be satisfied by writing more tests."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from research_swarm.self_loop import (
    LoopError,
    affects_run_output,
    collect_turn_outcome,
    grok_runner,
    grok_turn_argv,
    judge_canary,
    new_ledger,
    plan_next,
    record_turn,
    run_loop,
    should_isolate_worktree,
)


def _issues() -> list[dict[str, str | int]]:
    return [
        {"number": 7, "title": "BATCHES claims", "body": "Lots must produce claims."},
        {"number": 15, "title": "retain collision", "body": "Duplicate fetch aborts."},
    ]


def test_empty_frozen_set_stops_immediately() -> None:
    ledger = new_ledger(issues=[], max_turns=8, stagnation_k=2)
    decision = plan_next(ledger)
    assert decision.action == "stop"
    assert decision.stop_reason == "frozen_set_exhausted"


def test_frozen_set_reject_extra_issue_on_existing_ledger(tmp_path: Path) -> None:
    path = tmp_path / "ledger.json"
    ledger = new_ledger(issues=_issues(), max_turns=8, stagnation_k=2)
    path.write_text(json.dumps(ledger), encoding="utf-8")
    with pytest.raises(LoopError) as captured:
        run_loop(
            ledger_path=path,
            issues=_issues() + [{"number": 99, "title": "scope creep", "body": "no"}],
            max_turns=8,
            runner=lambda **_: None,
        )
    assert captured.value.code == "FROZEN_SET_MUTATION"


def test_writing_tests_does_not_satisfy_expensive_gate() -> None:
    assert affects_run_output(["tests/test_batches_lots.py"]) is False
    assert affects_run_output(["research_swarm/controller.py"]) is True
    assert affects_run_output(["research_swarm/research_record.py"]) is True
    assert affects_run_output(["PROGRESO.md"]) is False


def test_new_engine_module_requires_canary() -> None:
    """Issue #28: default is expensive. compiler.py was the measured miss."""

    assert affects_run_output(["research_swarm/contracts/compiler.py"]) is True
    assert affects_run_output(["research_swarm/host_fetch.py"]) is True
    assert affects_run_output(["research_swarm/self_loop.py"]) is False
    assert affects_run_output(["research_swarm/__init__.py"]) is False


def test_run_affecting_change_requires_canary_before_awaiting_akiva() -> None:
    ledger = new_ledger(issues=_issues()[:1], max_turns=8, stagnation_k=2)
    ledger = record_turn(
        ledger,
        issue=7,
        objective="fix lots",
        kind="fix",
        paths=["research_swarm/lots.py"],
        cheap_gate="pass",
        expensive_gate="required_not_run",
    )
    decision = plan_next(ledger)
    assert decision.action == "turn"
    assert decision.kind == "canary"
    assert decision.issue == 7


def test_docs_only_turn_does_not_demand_canary() -> None:
    ledger = new_ledger(issues=_issues()[:1], max_turns=8, stagnation_k=2)
    ledger = record_turn(
        ledger,
        issue=7,
        objective="note the gap",
        kind="fix",
        paths=["PROGRESO.md"],
        cheap_gate="pass",
        expensive_gate="not_required",
        terminal="awaiting_akiva",
    )
    decision = plan_next(ledger)
    assert decision.action == "stop"
    assert decision.stop_reason == "frozen_set_exhausted"


def test_two_failed_hypotheses_then_instrument() -> None:
    ledger = new_ledger(issues=_issues()[:1], max_turns=8, stagnation_k=2)
    fingerprint = "lots.py:ASSIGNED_empty"
    for _ in range(2):
        ledger = record_turn(
            ledger,
            issue=7,
            objective="try a fix",
            kind="fix",
            paths=["research_swarm/lots.py"],
            cheap_gate="pass",
            expensive_gate="fail",
            hypothesis_fingerprint=fingerprint,
        )
    decision = plan_next(ledger)
    assert decision.action == "turn"
    assert decision.kind == "instrument"
    assert decision.issue == 7


def test_max_turns_stops_even_if_issues_remain() -> None:
    ledger = new_ledger(issues=_issues(), max_turns=2, stagnation_k=5)
    ledger = record_turn(
        ledger,
        issue=7,
        objective="a",
        kind="fix",
        paths=["README.md"],
        cheap_gate="pass",
        expensive_gate="not_required",
    )
    ledger = record_turn(
        ledger,
        issue=15,
        objective="b",
        kind="fix",
        paths=["README.md"],
        cheap_gate="pass",
        expensive_gate="not_required",
    )
    decision = plan_next(ledger)
    assert decision.action == "stop"
    assert decision.stop_reason == "max_turns"


def test_stagnation_stops_when_expensive_gate_does_not_improve() -> None:
    ledger = new_ledger(issues=_issues()[:1], max_turns=8, stagnation_k=2)
    ledger = record_turn(
        ledger, issue=7, objective="a", kind="canary",
        paths=["research_swarm/controller.py"],
        cheap_gate="pass", expensive_gate="fail",
    )
    ledger = record_turn(
        ledger, issue=7, objective="b", kind="canary",
        paths=["research_swarm/controller.py"],
        cheap_gate="pass", expensive_gate="fail",
    )
    decision = plan_next(ledger)
    assert decision.action == "stop"
    assert decision.stop_reason == "stagnation"


def test_ceded_turn_is_not_a_finished_title() -> None:
    ledger = new_ledger(issues=_issues()[:1], max_turns=8, stagnation_k=2)
    ledger = record_turn(
        ledger,
        issue=7,
        objective="died",
        kind="fix",
        paths=["research_swarm/lots.py"],
        cheap_gate="ceded",
        expensive_gate="not_required",
        ceded=True,
    )
    decision = plan_next(ledger)
    assert decision.action == "turn"
    assert decision.issue == 7
    assert decision.kind == "fix"


def test_isolate_worktree_only_when_loop_modifies_itself() -> None:
    assert should_isolate_worktree(["research_swarm/self_loop.py"]) is True
    assert should_isolate_worktree(["research_swarm/lots.py"]) is False


def test_demo_runner_two_iterations_stop_themselves(tmp_path: Path) -> None:
    """Dry-run contract: two real iterations, stop by the loop's own reason."""

    work = tmp_path / "work"
    ledger_path = tmp_path / "ledger.json"
    issues = [
        {"number": 101, "title": "demo one", "body": "Write the first marker."},
        {"number": 102, "title": "demo two", "body": "Write the second marker."},
    ]
    result = run_loop(
        ledger_path=ledger_path,
        issues=issues,
        max_turns=8,
        stagnation_k=2,
        work_dir=work,
        runner="demo",
    )
    assert result["status"] == "stopped"
    assert result["stop_reason"] == "frozen_set_exhausted"
    assert len(result["turns"]) == 2
    assert (work / "turn-1.txt").is_file()
    assert (work / "turn-2.txt").is_file()
    assert "demo one" in (work / "turn-1.txt").read_text(encoding="utf-8")
    assert "demo two" in (work / "turn-2.txt").read_text(encoding="utf-8")
    # Cheap compile check the demo runner actually ran.
    assert "self_loop" in (work / "turn-2.txt").read_text(encoding="utf-8")


def test_grok_argv_uses_fresh_session_id_and_never_continues() -> None:
    argv = grok_turn_argv(
        objective="Reply OK",
        session_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        cwd=Path("/tmp/loop"),
        max_turns=4,
    )
    assert "-c" not in argv
    assert "--continue" not in argv
    assert argv[argv.index("--session-id") + 1] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    assert argv[argv.index("-p") + 1] == "Reply OK"
    assert "--always-approve" in argv
    assert argv[argv.index("--output-format") + 1] == "json"


def test_grok_runner_without_suite_receipt_fails_cheap_gate(tmp_path: Path) -> None:
    """Issue #27: a child cwd with no gate receipt is not a green suite."""

    def spawn(argv: list[str], env: dict[str, str], cwd: str) -> str:
        del argv, env, cwd
        return json.dumps(
            {"text": "OK", "stopReason": "end_turn", "sessionId": "sid-other-cwd"}
        )

    outcome = grok_runner(
        issue={"number": 27, "title": "cheap gate", "body": "ok"},
        kind="fix",
        work_dir=tmp_path / "work",
        turn_index=1,
        spawn=spawn,
        porcelain_fn=lambda: "",
        ceded_fn=lambda: [],
        cwd=tmp_path,
    )
    assert outcome["cheap_gate"] == "fail"


def test_end_turn_without_suite_evidence_is_not_a_pass() -> None:
    """Issue #27: stopReason end_turn is not evidence the suite ran."""

    payload = json.dumps(
        {
            "text": "OK",
            "stopReason": "end_turn",
            "sessionId": "sid-no-suite",
        }
    )
    outcome = collect_turn_outcome(
        payload,
        porcelain="",
        ceded_after=[],
    )
    assert outcome["ceded"] is False
    assert outcome["cheap_gate"] == "fail"


def test_end_turn_is_not_ceded() -> None:
    payload = json.dumps(
        {
            "text": "OK",
            "stopReason": "end_turn",
            "sessionId": "sid-1",
            "num_turns": 1,
        }
    )
    outcome = collect_turn_outcome(
        payload,
        porcelain=" M research_swarm/lots.py\n",
        ceded_after=[],
        suite_passed=True,
    )
    assert outcome["ceded"] is False
    assert outcome["cheap_gate"] == "pass"
    assert outcome["stop_reason"] == "end_turn"
    assert outcome["session_id"] == "sid-1"
    assert "research_swarm/lots.py" in outcome["paths"]


def test_max_turns_is_ceded_from_stop_reason_or_log() -> None:
    payload = json.dumps({"text": "partial", "stopReason": "max_turns", "sessionId": "sid-2"})
    outcome = collect_turn_outcome(payload, porcelain="", ceded_after=[{"razon": "max_turns"}])
    assert outcome["ceded"] is True
    assert outcome["cheap_gate"] == "ceded"
    assert outcome["stop_reason"] == "max_turns"


def test_grok_runner_uses_injected_spawn(tmp_path: Path) -> None:
    from research_swarm.self_loop import grok_runner

    calls: list[list[str]] = []

    def spawn(argv: list[str], env: dict[str, str], cwd: str) -> str:
        calls.append(argv)
        assert "GROK_SESSION_ID" not in env
        assert "-c" not in argv
        return json.dumps(
            {"text": "OK", "stopReason": "end_turn", "sessionId": argv[argv.index("--session-id") + 1]}
        )

    (tmp_path / "touched.md").write_text("x\n", encoding="utf-8")
    outcome = grok_runner(
        issue={"number": 13, "title": "loop", "body": "ok"},
        kind="fix",
        work_dir=tmp_path,
        turn_index=1,
        spawn=spawn,
        porcelain_fn=lambda: " M touched.md\n",
        ceded_fn=lambda: [],
        suite_fn=lambda: {"passed": True},
        cwd=tmp_path,
    )
    assert calls
    assert outcome["ceded"] is False
    assert outcome["cheap_gate"] == "pass"
    assert "touched.md" in outcome["paths"][0] or outcome["paths"] == ["touched.md"]


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "loop-test",
        "GIT_AUTHOR_EMAIL": "loop@test",
        "GIT_COMMITTER_NAME": "loop-test",
        "GIT_COMMITTER_EMAIL": "loop@test",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _init_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "loop-test")
    _git(repo, "config", "user.email", "loop@test")
    _git(repo, "config", "commit.gpgsign", "false")
    controller = repo / "research_swarm" / "controller.py"
    controller.parent.mkdir()
    controller.write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "research_swarm/controller.py")
    _git(repo, "commit", "-m", "init")
    return repo


def _end_turn_stdout() -> str:
    return json.dumps(
        {"text": "OK", "stopReason": "end_turn", "sessionId": "sid-commit"}
    )


def test_committing_run_affecting_turn_requires_expensive_gate(tmp_path: Path) -> None:
    """Issue #22: paths must survive the turn committing and merging.

    The live loop read `git status --porcelain` after the merge, so a clean
    tree recorded paths=[] and expensive_gate=not_required. This turn does
    the same: commit on a branch, merge to main, working tree clean.
    """

    repo = _init_repo(tmp_path)

    def spawn(argv: list[str], env: dict[str, str], cwd: str) -> str:
        del argv, env
        work = Path(cwd)
        _git(work, "checkout", "-b", "feat")
        (work / "research_swarm" / "controller.py").write_text("x = 2\n", encoding="utf-8")
        _git(work, "add", "research_swarm/controller.py")
        _git(work, "commit", "-m", "touch controller")
        _git(work, "checkout", "main")
        _git(work, "merge", "--no-edit", "-m", "merge feat", "feat")
        return _end_turn_stdout()

    outcome = grok_runner(
        issue={"number": 22, "title": "paths after commit", "body": "ok"},
        kind="fix",
        work_dir=tmp_path / "work",
        turn_index=1,
        spawn=spawn,
        ceded_fn=lambda: [],
        cwd=repo,
    )
    status = _git(repo, "status", "--porcelain")
    assert status.stdout.strip() == ""
    assert "research_swarm/controller.py" in outcome["paths"]
    assert outcome["expensive_gate"] == "required"

    ledger = record_turn(
        new_ledger(issues=[{"number": 22, "title": "paths", "body": "ok"}], max_turns=4, stagnation_k=2),
        issue=22,
        objective="fix",
        kind="fix",
        paths=outcome["paths"],
        cheap_gate=outcome["cheap_gate"],
        expensive_gate=outcome["expensive_gate"],
        terminal=outcome.get("terminal"),
    )
    turn = ledger["turns"][0]
    assert turn["affects_run_output"] is True
    assert turn["expensive_gate"] in {"required", "required_not_run"}
    assert turn.get("terminal") != "awaiting_akiva"
    decision = plan_next(ledger)
    assert decision.action == "turn"
    assert decision.kind == "canary"
    assert decision.issue == 22


def test_commits_with_unreadable_paths_are_suspicious(tmp_path: Path) -> None:
    """A turn that produced commits and reports zero paths touched everything."""

    repo = _init_repo(tmp_path)

    def spawn(argv: list[str], env: dict[str, str], cwd: str) -> str:
        del argv, env
        _git(Path(cwd), "commit", "--allow-empty", "-m", "empty")
        return _end_turn_stdout()

    outcome = grok_runner(
        issue={"number": 22, "title": "empty commit", "body": "ok"},
        kind="fix",
        work_dir=tmp_path / "work",
        turn_index=1,
        spawn=spawn,
        ceded_fn=lambda: [],
        cwd=repo,
    )
    assert outcome["paths"]
    assert outcome["expensive_gate"] == "required"
    assert affects_run_output(outcome["paths"]) is True


def test_canary_turn_without_run_does_not_satisfy_gate(tmp_path: Path) -> None:
    """Issue #26: asking in the prompt is not a passed expensive gate.

    The #22 relaunch planned kind=canary, the child returned end_turn, and
    no rs_* run existed in that window. The ledger still looked like a
    canary turn happened. The host must look up the archive.
    """

    def spawn(argv: list[str], env: dict[str, str], cwd: str) -> str:
        del argv, env, cwd
        return json.dumps(
            {"text": "OK", "stopReason": "end_turn", "sessionId": "sid-canary"}
        )

    outcome = grok_runner(
        issue={"number": 26, "title": "canary lookup", "body": "ok"},
        kind="canary",
        work_dir=tmp_path / "work",
        turn_index=2,
        spawn=spawn,
        porcelain_fn=lambda: "",
        ceded_fn=lambda: [],
        cwd=tmp_path,
        list_runs_fn=lambda started_at: [],
    )
    assert outcome["expensive_gate"] == "required_not_run"
    assert outcome.get("terminal") != "awaiting_akiva"

    ledger = record_turn(
        new_ledger(
            issues=[{"number": 26, "title": "canary lookup", "body": "ok"}],
            max_turns=4,
            stagnation_k=2,
        ),
        issue=26,
        objective="canary",
        kind="canary",
        paths=outcome["paths"],
        cheap_gate=outcome["cheap_gate"],
        expensive_gate=outcome["expensive_gate"],
        terminal=outcome.get("terminal"),
    )
    turn = ledger["turns"][0]
    assert turn["expensive_gate"] == "required_not_run"
    assert ledger["issue_state"]["26"] != "awaiting_akiva"
    decision = plan_next(ledger)
    assert decision.action == "turn"
    assert decision.kind == "canary"
    assert decision.issue == 26


def test_canary_completed_with_zero_claims_fails(tmp_path: Path) -> None:
    """COMPLETED is not a pass. Issue #7's canaries did this four times."""

    def spawn(argv: list[str], env: dict[str, str], cwd: str) -> str:
        del argv, env, cwd
        return json.dumps(
            {"text": "ran", "stopReason": "end_turn", "sessionId": "sid-empty"}
        )

    outcome = grok_runner(
        issue={"number": 26, "title": "empty claims", "body": "ok"},
        kind="canary",
        work_dir=tmp_path / "work",
        turn_index=2,
        spawn=spawn,
        porcelain_fn=lambda: "",
        ceded_fn=lambda: [],
        cwd=tmp_path,
        list_runs_fn=lambda started_at: [
            {
                "run_id": "rs_01EMPTYCLAIMS0000000000000",
                "state": "COMPLETED",
                "created_at": "2099-01-01T00:00:00Z",
                "claim_count": 0,
            }
        ],
    )
    assert outcome["expensive_gate"] == "fail"
    assert outcome.get("terminal") != "awaiting_akiva"


def test_canary_completed_with_claims_passes(tmp_path: Path) -> None:
    def spawn(argv: list[str], env: dict[str, str], cwd: str) -> str:
        del argv, env, cwd
        return json.dumps(
            {"text": "ran", "stopReason": "end_turn", "sessionId": "sid-pass"}
        )

    outcome = grok_runner(
        issue={"number": 26, "title": "claims present", "body": "ok"},
        kind="canary",
        work_dir=tmp_path / "work",
        turn_index=2,
        spawn=spawn,
        porcelain_fn=lambda: "",
        ceded_fn=lambda: [],
        suite_fn=lambda: {"passed": True},
        cwd=tmp_path,
        list_runs_fn=lambda started_at: [
            {
                "run_id": "rs_01HASCLAIMS000000000000000",
                "state": "COMPLETED",
                "created_at": "2099-01-01T00:00:00Z",
                "claim_count": 4,
            }
        ],
    )
    assert outcome["expensive_gate"] == "pass"
    assert outcome.get("terminal") == "awaiting_akiva"


def test_batches_canary_without_lot_claims_fails() -> None:
    """#7: COMPLETED BATCHES with no lot claims is not a pass."""

    verdict = judge_canary(
        [
            {
                "run_id": "rs_01ZEROLOTCLAIMS0000000000",
                "state": "COMPLETED",
                "created_at": "2099-01-01T00:00:00Z",
                "claim_count": 1,
                "lot_claim_count": 0,
                "executed_topology": "BATCHES",
            }
        ],
        started_at="2020-01-01T00:00:00Z",
    )
    assert verdict["expensive_gate"] == "fail"
    assert verdict["reason"] == "zero_lot_claims"
