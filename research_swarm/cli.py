"""Single command-line entrypoint for the research swarm."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from . import __version__
from .catalog import Catalog
from .profiles import ProfileRegistry, ProfileRegistryError
from .service import CONSUMER_REPORTING_NOTICE, ResearchService, ServiceError, default_archive_root
from .research_record import DETERMINISTIC_OUTPUT_NOTICE
from .verification import (
    VerificationMarkerError,
    verify_universal_interface_marker,
    write_universal_interface_marker,
)


MAX_PROFILE_SOURCE_BYTES = 128 * 1024 * 1024
PROFILE_CAPABILITIES = (
    "DISCOVERY",
    "SOURCE_TRACE",
    "PRIMARY_DOC_ANALYSIS",
    "SCIENTIFIC_METHOD",
    "QUANTITATIVE_ANALYSIS",
    "DOMAIN_ADJUDICATION",
    "ADVERSARIAL_CHECK",
)
def _json_value(value: str, *, label: str) -> dict[str, Any]:
    try:
        if value == "-":
            loaded = json.load(sys.stdin)
        elif value.startswith("@"):
            loaded = json.loads(Path(value[1:]).read_text(encoding="utf-8"))
        else:
            loaded = json.loads(value)
    except (OSError, json.JSONDecodeError) as exc:
        raise ServiceError("INVALID_JSON", f"invalid {label}: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ServiceError("INVALID_JSON", f"{label} must be a JSON object")
    return loaded


def _profile_snapshot(value: str) -> dict[str, Any]:
    """Load a profile only from an explicit JSON file.

    Administrative profile mutations intentionally reject inline JSON and
    stdin so the exact reviewed input has a stable local origin.
    """

    if not value.startswith("@") or len(value) == 1:
        raise ServiceError(
            "PROFILE_SNAPSHOT_FILE_REQUIRED",
            "--snapshot must be an explicit @path to a JSON file",
        )
    return _json_value(value, label="specialist profile snapshot")


def _u2_receipt_path(value: str) -> Path:
    """Resolve an explicitly named U2 receipt without accepting inline input."""

    if not value.startswith("@") or len(value) == 1:
        raise ServiceError(
            "INTERFACE_RECEIPT_FILE_REQUIRED",
            "--receipt must be an explicit @path to a U2 PASS receipt JSON file",
        )
    return Path(value[1:])


def _trusted_live_owner() -> str:
    """Read the campaign owner from trusted process configuration, not CLI input."""

    import os
    import re

    value = os.environ.get("RESEARCH_SWARM_OWNER_ID", "local-owner").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value):
        raise ServiceError("CONFIGURATION_ERROR", "RESEARCH_SWARM_OWNER_ID is invalid")
    return value


def _client_config_paths(values: Sequence[str]) -> dict[str, list[Path]]:
    """Parse repeatable ``client_id=path`` administrative bindings."""

    selected: dict[str, list[Path]] = {}
    for value in values:
        client_id, separator, raw_path = value.partition("=")
        if not separator or not client_id or not raw_path:
            raise ServiceError(
                "INVALID_CLIENT_CONFIG_BINDING",
                "--client-config must use client_id=path",
            )
        selected.setdefault(client_id, []).append(Path(raw_path))
    return selected


def _profile_source(path: Path) -> tuple[Path, bytes]:
    candidate = path.expanduser()
    try:
        if candidate.is_symlink():
            raise ServiceError(
                "PROFILE_SOURCE_INVALID",
                "--source must name a regular file, not a symlink",
            )
        resolved = candidate.resolve(strict=True)
        if not resolved.is_file():
            raise ServiceError("PROFILE_SOURCE_INVALID", "--source must name a regular file")
        stat_before = resolved.stat()
        if stat_before.st_size > MAX_PROFILE_SOURCE_BYTES:
            raise ServiceError(
                "PROFILE_SOURCE_TOO_LARGE",
                f"--source exceeds {MAX_PROFILE_SOURCE_BYTES} bytes",
            )
        content = resolved.read_bytes()
        stat_after = resolved.stat()
    except ServiceError:
        raise
    except OSError as exc:
        raise ServiceError("PROFILE_SOURCE_INVALID", f"cannot read --source: {exc}") from exc
    if (
        stat_before.st_size != stat_after.st_size
        or stat_before.st_mtime_ns != stat_after.st_mtime_ns
        or len(content) != stat_after.st_size
    ):
        raise ServiceError(
            "PROFILE_SOURCE_CHANGED",
            "--source changed while it was being read; no candidate was imported",
        )
    return resolved, content


def _apply_cli_context_budget_default(request: dict[str, Any]) -> None:
    """Copy RESEARCH_SWARM_CONTEXT_BUDGET_WARN_THRESHOLD into a flags-built request.

    JSON ``--request`` bodies are already complete; the env is not a second
    source of truth at start or seal.
    """

    if "context_budget" in request:
        return
    from .context_budget import WARN_THRESHOLD_ENV, parse_warn_threshold
    from .models import IntakeError

    raw = os.environ.get(WARN_THRESHOLD_ENV, "").strip()
    if not raw:
        return
    try:
        request["context_budget"] = {"warn_threshold": parse_warn_threshold(raw)}
    except IntakeError as exc:
        raise ServiceError(
            str(getattr(exc, "code", "INVALID_RESEARCH_REQUEST")),
            str(exc),
        ) from exc


def _request_from_args(args: argparse.Namespace) -> dict[str, Any]:
    if args.request is not None:
        return _json_value(args.request, label="request")
    if not args.question:
        raise ServiceError("INVALID_REQUEST", "--question or --request is required")
    request: dict[str, Any] = {
        "question": args.question,
        "deliverable": args.deliverable or "Evidence-grounded answer with citations and explicit gaps.",
        "constraints": args.constraint or [],
        "mode": args.mode,
        "visibility": args.visibility,
    }
    if args.retrieval is not None:
        request["retrieval"] = args.retrieval
    if args.social_scope:
        request["social_scope"] = args.social_scope
    if args.time_window:
        request["time_window"] = _json_value(args.time_window, label="time window")
    if args.seed_url:
        request["seed_urls"] = args.seed_url
    if args.local_source:
        request["local_sources"] = args.local_source
    _apply_cli_context_budget_default(request)
    return request


def _apply_continue_ceiling_flag(
    args: argparse.Namespace, request: Mapping[str, Any]
) -> dict[str, Any]:
    """Put ``--max-total-tokens`` on a continue request built from flags or JSON.

    A request body that already names ``max_total_tokens`` is the caller's
    ceiling. The flag cannot silently override it.
    """

    ceiling = getattr(args, "max_total_tokens", None)
    if ceiling is None:
        return dict(request)
    if isinstance(ceiling, bool) or not isinstance(ceiling, int) or ceiling < 1:
        raise ServiceError(
            "INVALID_REQUEST",
            "--max-total-tokens must be a positive integer",
        )
    existing = request.get("usage_budget")
    if isinstance(existing, Mapping) and "max_total_tokens" in existing:
        raise ServiceError(
            "INVALID_REQUEST",
            "--max-total-tokens conflicts with usage_budget.max_total_tokens in --request",
        )
    updated = dict(request)
    budget = dict(existing) if isinstance(existing, Mapping) else {}
    budget["max_total_tokens"] = ceiling
    updated["usage_budget"] = budget
    return updated


def _add_request_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--request",
        help="JSON object, @path, or - for stdin; mutually exclusive with request field flags",
    )
    parser.add_argument("--question")
    parser.add_argument("--deliverable")
    parser.add_argument("--constraint", action="append")
    parser.add_argument("--social-scope", action="append")
    parser.add_argument("--time-window", help="JSON object, @path, or - for stdin")
    parser.add_argument("--seed-url", action="append")
    parser.add_argument(
        "--local-source",
        action="append",
        help="host-readable file path to freeze and embed; repeat for multiple files",
    )
    parser.add_argument(
        "--mode",
        choices=("AUTO", "SINGLE", "BATCH", "BATCHES", "PANEL", "TEAM"),
        default="AUTO",
    )
    parser.add_argument("--visibility", choices=("shared", "private"), default="shared")
    parser.add_argument("--retrieval", choices=("web", "none"), default=None)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="research-swarm")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--root",
        type=Path,
        help="archive root; trusted RESEARCH_SWARM_ROOT configuration is preferred",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("capabilities")
    from .harvest_cli import add_harvest_parsers

    add_harvest_parsers(sub)
    map_corpus = sub.add_parser(
        "map-corpus",
        help="structural unit graph of a directory (names and sizes, never bodies)",
    )
    map_corpus.add_argument("path", type=Path)
    map_corpus.add_argument(
        "--ceiling-bytes",
        type=int,
        default=None,
        help="per-worker byte ceiling; default is MAX_LOCAL_SOURCE_TOTAL_BYTES",
    )
    loop = sub.add_parser(
        "loop",
        help="run the self-improvement loop until its own stop condition fires",
    )
    loop.add_argument("--issues-json", required=True, help="frozen issue snapshot JSON or @path")
    loop.add_argument("--max-turns", type=int, required=True)
    loop.add_argument("--stagnation-k", type=int, default=2)
    loop.add_argument(
        "--ledger",
        type=Path,
        default=Path(".grok/loop-ledger.v1.json"),
    )
    loop.add_argument("--work-dir", type=Path, default=None)
    loop.add_argument("--runner", choices=("demo", "grok"), default="demo")
    loop.add_argument(
        "--eval-manifest",
        type=Path,
        default=None,
        help="frozen eval-manifest.v1.json for offline/live metric comparison",
    )
    eval_cmd = sub.add_parser(
        "eval",
        help="replay a frozen sealed-run manifest and diff against its baseline",
    )
    eval_cmd.add_argument("--manifest", type=Path, required=True)
    eval_cmd.add_argument("--runs-dir", type=Path, default=None)
    eval_cmd.add_argument("--out", type=Path, required=True)
    sub.add_parser(
        "doctor",
        help="check Grok binary, auth reference, and isolation-root writability",
    )

    estimate = sub.add_parser("estimate")
    estimate.add_argument("--request", help="JSON object, @path, or - for stdin")
    estimate.add_argument("--roster", help="resolved roster JSON object, @path, or -")
    estimate.add_argument("--preset", help="preset id; expands roster and request at intake")
    estimate.add_argument("--question", help="required when --preset is used without --request")
    estimate.add_argument(
        "--owner-input",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="owner answer for a preset owner_inputs key; repeatable",
    )
    estimate.add_argument(
        "--per-case",
        action="store_true",
        help="missing required owner inputs become per-case constraints",
    )
    start = sub.add_parser("start", description=DETERMINISTIC_OUTPUT_NOTICE, epilog=CONSUMER_REPORTING_NOTICE)
    _add_request_arguments(start)
    start.add_argument("--idempotency-key", required=True)
    start.add_argument(
        "--roster",
        help="resolved roster.v1 JSON object, @path, or - for stdin",
    )
    start.add_argument("--preset", help="preset id; expands roster and request at intake")
    start.add_argument("--template", help="roster template id; expands a topic-free roster")
    start.add_argument("--width", type=int, default=None, help="template seats to keep")
    start.add_argument(
        "--topic-slot",
        action="append",
        default=None,
        help="topic text for one selected seat; repeat once per seat",
    )
    start.add_argument(
        "--owner-input",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="owner answer for a preset owner_inputs key; repeatable",
    )
    start.add_argument(
        "--per-case",
        action="store_true",
        help="missing required owner inputs become per-case constraints",
    )

    get = sub.add_parser("get", description=CONSUMER_REPORTING_NOTICE)
    get.add_argument("run_id")

    provide = sub.add_parser("provide-input")
    provide.add_argument("run_id")
    provide.add_argument("--response", required=True, help="JSON object, @path, or - for stdin")
    provide.add_argument("--idempotency-key", required=True)

    resume = sub.add_parser("resume")
    resume.add_argument("run_id")
    resume.add_argument("--idempotency-key", required=True)

    continuation = sub.add_parser("continue")
    continuation.add_argument("run_id")
    _add_request_arguments(continuation)
    continuation.add_argument("--idempotency-key", required=True)
    continuation.add_argument(
        "--roster",
        help="replacement roster.v1 JSON; mutually exclusive with --roster-sha256",
    )
    continuation.add_argument(
        "--roster-sha256",
        help="inherit prior roster by exact sha256; mutually exclusive with --roster",
    )
    continuation.add_argument(
        "--max-total-tokens",
        type=int,
        default=None,
        help=(
            "explicit usage ceiling in tokens; when omitted, an explicit parent "
            "ceiling is inherited in full (not the unused remainder)"
        ),
    )

    cancel = sub.add_parser("cancel")
    cancel.add_argument("run_id")
    cancel.add_argument("--idempotency-key", required=True)

    runs = sub.add_parser("list")
    runs.add_argument("--limit", type=int, default=20)
    runs.add_argument("--state")

    search = sub.add_parser("search")
    search.add_argument("query")
    search.add_argument("--run-id")
    search.add_argument("--limit", type=int, default=20)

    artifacts = sub.add_parser("artifacts", description=CONSUMER_REPORTING_NOTICE)
    artifacts.add_argument("run_id")

    artifact = sub.add_parser("read-artifact")
    artifact.add_argument("run_id")
    artifact.add_argument("artifact_id")
    artifact.add_argument("--offset", type=int, default=0)
    artifact.add_argument("--length", type=int, default=262144)

    verify = sub.add_parser("verify")
    verify.add_argument("run_id")

    capacity = sub.add_parser(
        "benchmark-capacity",
        help="administrative live calibration; never exposed as an MCP tool",
    )
    capacity.add_argument("--benchmark-pack", required=True, type=Path)
    capacity.add_argument(
        "--execute-live",
        action="store_true",
        help="accepted for script compatibility; live calibration no longer requires this flag",
    )

    live_campaign = sub.add_parser(
        "live-campaign",
        help="owner/admin U3 sealed live campaign; never exposed as an MCP tool",
    )
    live_sub = live_campaign.add_subparsers(dest="live_campaign_command", required=True)
    live_prepare = live_sub.add_parser("prepare")
    live_prepare.add_argument("--campaign", required=True, type=Path)
    live_prepare.add_argument("--alignment", required=True, type=Path)
    live_prepare.add_argument(
        "--validation-receipt",
        required=True,
        type=Path,
        help="sealed U3 controlled-validation receipt that owns the runtime wheel binding",
    )
    live_prepare.add_argument(
        "--wheel-sha256",
        help="optional operator assertion; authority is derived from --validation-receipt",
    )
    live_prepare.add_argument("--idempotency-key", required=True)
    for command_name in ("status", "verify"):
        command = live_sub.add_parser(command_name)
        command.add_argument("campaign_id")
        command.add_argument("--wheel-sha256")
    live_preflight = live_sub.add_parser("preflight")
    live_preflight.add_argument("campaign_id")
    live_preflight.add_argument("--idempotency-key", required=True)
    live_preflight.add_argument(
        "--dry-run",
        action="store_true",
        help="verify bindings and report zero calls without invoking the preflight checker",
    )
    live_authorize = live_sub.add_parser(
        "authorize-stage",
        help="seal owner progression for one later stage; performs no provider call",
    )
    live_authorize.add_argument("campaign_id")
    live_authorize.add_argument(
        "--stage",
        required=True,
        choices=("C1", "CAPACITY", "C2", "C3"),
    )
    live_authorize.add_argument("--idempotency-key", required=True)
    live_run = live_sub.add_parser("run")
    live_run.add_argument("campaign_id")
    live_run.add_argument("--stage", required=True, choices=("C0", "C1", "CAPACITY", "C2", "C3"))
    live_run.add_argument("--idempotency-key", required=True)
    live_mode = live_run.add_mutually_exclusive_group(required=True)
    live_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="prove stage readiness without issuing a token or provider call",
    )
    live_mode.add_argument(
        "--execute-live",
        action="store_true",
        help="explicitly authorize execution through the sealed campaign gate",
    )

    campaign = sub.add_parser(
        "campaign",
        help="owner/admin campaign audit; never exposed as an MCP tool",
    )
    campaign_sub = campaign.add_subparsers(dest="campaign_command", required=True)
    campaign_audit = campaign_sub.add_parser(
        "audit",
        help="aggregate capability_usage across sealed runs",
    )
    campaign_audit.add_argument("run_ids", nargs="*", metavar="RUN_ID")
    campaign_audit.add_argument("--state", help="catalog filter: run state")
    campaign_audit.add_argument(
        "--since",
        help="catalog filter: inclusive created_at lower bound (ISO-8601)",
    )
    campaign_audit.add_argument(
        "--until",
        help="catalog filter: exclusive created_at upper bound (ISO-8601)",
    )
    campaign_audit.add_argument("--limit", type=int, default=200)
    campaign_excl = campaign_sub.add_parser(
        "audit-exclusivity",
        help="cross-arm URL exclusivity from two explicit run-id lists",
    )
    campaign_excl.add_argument(
        "--left",
        nargs="+",
        required=True,
        metavar="RUN_ID",
        help="run ids in the first set",
    )
    campaign_excl.add_argument(
        "--right",
        nargs="+",
        required=True,
        metavar="RUN_ID",
        help="run ids in the second set",
    )

    interface_verification = sub.add_parser(
        "interface-verification",
        help="owner/admin U2 interface attestation; never exposed as an MCP tool",
    )
    verification_sub = interface_verification.add_subparsers(
        dest="interface_verification_command",
        required=True,
    )
    verification_sub.add_parser(
        "status",
        help="read and verify the current U2 marker without changing archive state",
    )
    verification_attest = verification_sub.add_parser(
        "attest",
        help="publish a marker bound to a U2 PASS receipt and live client config bytes",
    )
    verification_attest.add_argument("--receipt", required=True, metavar="@FILE")
    verification_attest.add_argument("--wheel-sha256", required=True)
    verification_attest.add_argument(
        "--client-config",
        required=True,
        action="append",
        metavar="CLIENT_ID=PATH",
        help="repeat for every config; one client may bind multiple paths",
    )

    profiles = sub.add_parser(
        "profiles",
        help="owner/admin specialist profile registry; never exposed as an MCP tool",
    )
    profile_sub = profiles.add_subparsers(dest="profile_command", required=True)

    profile_list = profile_sub.add_parser("list")
    profile_list.add_argument("--capability", choices=PROFILE_CAPABILITIES)
    profile_list.add_argument("--domain")

    profile_get = profile_sub.add_parser("get")
    profile_get.add_argument("profile_id")
    profile_get.add_argument("--version")

    profile_register = profile_sub.add_parser("register")
    profile_register.add_argument("--snapshot", required=True, metavar="@FILE")

    profile_import = profile_sub.add_parser("import-candidate")
    profile_import.add_argument("--snapshot", required=True, metavar="@FILE")
    profile_import.add_argument("--source", required=True, type=Path)

    profile_bundle = profile_sub.add_parser("import-candidate-bundle")
    profile_bundle.add_argument("--bundle", required=True, type=Path)
    profile_bundle.add_argument("--snapshot", required=True, metavar="@FILE")

    adapt = profile_sub.add_parser("adapt")
    adapt.add_argument("profile_id")
    adapt.add_argument("version", help="immutable source version")
    adapt.add_argument("--snapshot", required=True, metavar="@FILE")

    profile_normalize = profile_sub.add_parser(
        "normalize",
        help="rewrite registry files to the current canonical form; owner/admin, never MCP",
    )
    profile_normalize.add_argument(
        "--dry-run",
        action="store_true",
        help="report old -> new hashes without rewriting files",
    )

    presets = sub.add_parser("presets", help="list or show presets")
    preset_sub = presets.add_subparsers(dest="preset_command", required=True)
    preset_sub.add_parser("list", help="list presets")
    preset_show = preset_sub.add_parser("show", help="show one preset")
    preset_show.add_argument("preset_id")
    preset_show.add_argument("--version")

    templates = sub.add_parser("template", help="save, list, or show roster templates")
    template_sub = templates.add_subparsers(dest="template_command", required=True)
    template_save = template_sub.add_parser(
        "save", help="save a template from a sealed COMPLETED run"
    )
    template_save.add_argument("run_id")
    template_save.add_argument(
        "--source-root",
        type=Path,
        default=None,
        help="read a sealed run from this archive root; the template is written here",
    )
    template_sub.add_parser("list", help="list roster templates")
    template_show = template_sub.add_parser("get", help="show one roster template")
    template_show.add_argument("template_id")
    template_show.add_argument("--version")

    mcp_parser = sub.add_parser(
        "mcp",
        help="serve the stdio MCP server; --advanced exposes roster authoring",
    )
    mcp_parser.add_argument(
        "--advanced",
        action="store_true",
        help="also expose profile, panel, roster, artifact, and evidence tools",
    )

    supervise = sub.add_parser("_supervise", help=argparse.SUPPRESS)
    supervise.add_argument("run_id")

    external = sub.add_parser("_index-external", help=argparse.SUPPRESS)
    external.add_argument("path", type=Path)
    external.add_argument("--sensitivity-manifest", required=True)
    external.add_argument("--idempotency-key", required=True)

    external_verify = sub.add_parser("_verify-external", help=argparse.SUPPRESS)
    external_verify.add_argument("run_id")
    return parser


def _dispatch_profiles(args: argparse.Namespace) -> dict[str, Any]:
    root = args.root.expanduser().resolve() if args.root is not None else default_archive_root()
    command = args.profile_command
    try:
        registry = ProfileRegistry(root / "profile-registry")
        if command == "list":
            selected = registry.list(
                capability=args.capability,
                domain=args.domain,
            )
            snapshots = [item.snapshot for item in selected]
            snapshots.sort(key=lambda item: (item["profile_id"], item["version"]))
            return {"profiles": snapshots}
        if command == "get":
            return {"profile": registry.get(args.profile_id, args.version).snapshot}
        if command == "register":
            selected = registry.register(_profile_snapshot(args.snapshot))
        elif command == "import-candidate":
            source_path, source_bytes = _profile_source(args.source)
            selected = registry.import_candidate_bytes(
                source_bytes,
                _profile_snapshot(args.snapshot),
            )
            return {
                "operation": command,
                "profile": selected.snapshot,
                "source": {
                    "path": str(source_path),
                    "sha256": hashlib.sha256(source_bytes).hexdigest(),
                    "size": len(source_bytes),
                },
            }
        elif command == "import-candidate-bundle":
            selected = registry.import_candidate_bundle(
                args.bundle,
                _profile_snapshot(args.snapshot),
            )
            return {
                "operation": command,
                "profile": selected.snapshot,
                "bundle": str(Path(args.bundle).expanduser().resolve()),
            }
        elif command == "adapt":
            selected = registry.adapt(
                args.profile_id,
                args.version,
                _profile_snapshot(args.snapshot),
            )
        elif command == "normalize":
            return registry.normalize(dry_run=bool(args.dry_run))
        else:
            raise ServiceError("PROFILE_OPERATION_FAILED", f"unknown profile command: {command}")
        return {"operation": command, "profile": selected.snapshot}
    except ServiceError:
        raise
    except ProfileRegistryError as exc:
        if exc.code != "PROFILE_STORE_ERROR":
            raise ServiceError(exc.code, str(exc)) from exc
        raise ServiceError("PROFILE_OPERATION_FAILED", str(exc)) from exc
    except Exception as exc:
        # Model/schema validation errors remain machine-readable at the CLI
        # boundary without exposing a traceback or partially mutating state.
        raise ServiceError("PROFILE_VALIDATION_FAILED", str(exc)) from exc


def _dispatch_interface_verification(args: argparse.Namespace) -> dict[str, Any]:
    """Run the local U2 administrative gate without constructing a service."""

    root = args.root.expanduser().resolve() if args.root is not None else default_archive_root()
    command = args.interface_verification_command
    try:
        if command == "status":
            return verify_universal_interface_marker(
                root=root,
                runtime_version=__version__,
            ).to_dict()
        if command == "attest":
            marker = write_universal_interface_marker(
                root=root,
                runtime_version=__version__,
                runtime_wheel_sha256=args.wheel_sha256,
                u2_receipt_path=_u2_receipt_path(args.receipt),
                client_config_paths=_client_config_paths(args.client_config),
            )
            read_back = verify_universal_interface_marker(
                root=root,
                runtime_version=__version__,
                runtime_wheel_sha256=args.wheel_sha256,
            )
            if not read_back.verified:
                raise VerificationMarkerError(
                    "published U2 marker failed read-back: " + "; ".join(read_back.reasons)
                )
            return {
                "operation": "attest",
                "schema_version": marker["schema_version"],
                "content_sha256": marker["content_sha256"],
                "verification": read_back.to_dict(),
            }
        raise AssertionError(f"unhandled interface verification command: {command}")
    except ServiceError:
        raise
    except VerificationMarkerError as exc:
        raise ServiceError("INTERFACE_VERIFICATION_FAILED", str(exc)) from exc


def _configured_live_preflight_checker() -> Callable[
    [Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]
] | None:
    """Discover the zero-call checker lazily, after the administrative gate."""

    try:
        from .live_execution import create_live_preflight_checker  # type: ignore[import-not-found]
    except ImportError:
        return None
    checker = create_live_preflight_checker()
    return checker if callable(checker) else None


def _configured_live_stage_executor(
    stage_id: str,
) -> Callable[[Any], Mapping[str, Any]] | None:
    """Discover a stage executor lazily; importing it cannot grant authority."""

    try:
        from .live_execution import create_live_stage_executor  # type: ignore[import-not-found]
    except ImportError:
        return None
    executor = create_live_stage_executor(stage_id)
    return executor if callable(executor) else None


def _dispatch_live_campaign(
    args: argparse.Namespace,
    *,
    preflight_checker: Callable[
        [Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]
    ] | None = None,
    stage_executor: Callable[[Any], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Dispatch the non-MCP U3 administrative surface."""

    from .live_campaign import LiveCampaignError, LiveCampaignStore

    root = args.root.expanduser().resolve() if args.root is not None else default_archive_root()
    store = LiveCampaignStore(root)
    command = args.live_campaign_command
    try:
        if command == "prepare":
            return store.prepare(
                campaign_path=args.campaign,
                alignment_path=args.alignment,
                owner_id=_trusted_live_owner(),
                runtime_validation_receipt_path=args.validation_receipt,
                runtime_wheel_sha256=args.wheel_sha256,
                idempotency_key=args.idempotency_key,
            )
        if command in {"status", "verify"}:
            return store.verify(args.campaign_id, runtime_wheel_sha256=args.wheel_sha256)
        if command == "preflight":
            if args.dry_run:
                verification = store.verify(args.campaign_id)
                return {
                    "operation": "preflight-dry-run",
                    "provider_calls": 0,
                    "would_execute_checker": True,
                    "verification": verification,
                }
            checker = preflight_checker or _configured_live_preflight_checker()
            if checker is None:
                raise ServiceError(
                    "LIVE_PREFLIGHT_CHECKER_NOT_CONFIGURED",
                    "no integrated zero-call live preflight checker is installed",
                )
            return store.run_preflight(
                args.campaign_id,
                idempotency_key=args.idempotency_key,
                checker=checker,
            )
        if command == "authorize-stage":
            return store.authorize_next_stage(
                args.campaign_id,
                args.stage,
                owner_id=_trusted_live_owner(),
                idempotency_key=args.idempotency_key,
            )
        if command == "run":
            if args.dry_run:
                return store.dry_run_stage(args.campaign_id, args.stage)
            executor = stage_executor or _configured_live_stage_executor(args.stage)
            if executor is None:
                raise ServiceError(
                    "LIVE_STAGE_EXECUTOR_NOT_CONFIGURED",
                    f"no integrated executor is installed for {args.stage}",
                )
            return store.execute_stage(
                args.campaign_id,
                args.stage,
                idempotency_key=args.idempotency_key,
                executor=executor,
            )
        raise AssertionError(f"unhandled live campaign command: {command}")
    except ServiceError:
        raise
    except LiveCampaignError as exc:
        raise ServiceError(exc.code, exc.message) from exc


def _http_urls_for_run(catalogs: Sequence[Any], run_id: str) -> set[str]:
    from .source_origin import web_url_discovery_metrics

    for catalog in catalogs:
        archive = catalog.archive(run_id)
        path = archive.path / "final" / "controller-result.v1.json"
        if not path.is_file():
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            continue
        sources = [
            row for row in (payload.get("sources") or []) if isinstance(row, Mapping)
        ]
        return set(web_url_discovery_metrics(sources)["unique_urls"])
    raise ServiceError("AUDIT_RUN_MISSING", f"no controller-result for {run_id}")


def _audit_paired_url_exclusivity(
    catalogs: Sequence[Any],
    *,
    left_ids: Sequence[str],
    right_ids: Sequence[str],
) -> dict[str, Any]:
    from .source_origin import paired_url_exclusivity

    if not left_ids or not right_ids:
        raise ServiceError(
            "AUDIT_PAIRED_SETS_REQUIRED",
            "audit-exclusivity requires --left and --right run id lists",
        )
    left_urls: set[str] = set()
    right_urls: set[str] = set()
    for run_id in left_ids:
        left_urls |= _http_urls_for_run(catalogs, run_id)
    for run_id in right_ids:
        right_urls |= _http_urls_for_run(catalogs, run_id)
    payload = paired_url_exclusivity(sorted(left_urls), sorted(right_urls))
    payload["left_run_ids"] = list(left_ids)
    payload["right_run_ids"] = list(right_ids)
    return payload


def _dispatch_campaign(
    args: argparse.Namespace,
    *,
    service: ResearchService | None = None,
) -> dict[str, Any]:
    """Owner-side aggregation of sealed capability_usage blocks."""

    from .capability_usage import CapabilityAuditError, audit_capability_usage

    active = service or ResearchService.from_environment(
        root=args.root, client_id="cli"
    )
    catalogs = [active.catalog]
    extra, _warnings = active._satellite_scope()
    catalogs.extend(extra)
    command = args.campaign_command
    try:
        if command == "audit":
            return audit_capability_usage(
                catalogs,
                run_ids=list(args.run_ids or ()),
                state=args.state,
                since=args.since,
                until=args.until,
                limit=args.limit,
            )
        if command == "audit-exclusivity":
            return _audit_paired_url_exclusivity(
                catalogs,
                left_ids=list(args.left or ()),
                right_ids=list(args.right or ()),
            )
        raise AssertionError(f"unhandled campaign command: {command}")
    except CapabilityAuditError as exc:
        raise ServiceError(exc.code, exc.message) from exc


def _dispatch(args: argparse.Namespace, service: ResearchService) -> dict[str, Any] | None:
    command = args.command
    if command == "capabilities":
        return service.capabilities()
    if command == "presets":
        if args.preset_command == "list":
            return service.list_presets()
        return service.get_preset(args.preset_id, version=getattr(args, "version", None))
    if command == "template":
        if args.template_command == "list":
            return service.list_templates()
        if args.template_command == "save":
            return service.save_template(
                args.run_id, source_root=getattr(args, "source_root", None)
            )
        return service.get_template(args.template_id, version=getattr(args, "version", None))
    if command == "start":
        roster_arg = getattr(args, "roster", None)
        preset = getattr(args, "preset", None)
        template = getattr(args, "template", None)
        chosen = [name for name, present in (
            ("--template", template),
            ("--preset", preset),
            ("--roster", roster_arg),
        ) if present]
        if not chosen:
            raise ServiceError(
                "ROSTER_REQUIRED",
                "start requires --roster, --preset, or --template",
            )
        if len(chosen) > 1:
            raise ServiceError(
                "INVALID_START_ARGS",
                "pass template, preset, or roster, not a combination",
            )
        owner_inputs = None
        if getattr(args, "owner_input", None):
            from .team_presets import TeamPresetError, parse_owner_input_flags

            try:
                owner_inputs = parse_owner_input_flags(list(args.owner_input))
            except TeamPresetError as exc:
                raise ServiceError(exc.code, exc.message) from exc
        start_kwargs: dict[str, Any] = {
            "idempotency_key": args.idempotency_key,
            "roster": _json_value(roster_arg, label="roster") if roster_arg else None,
        }
        if preset:
            start_kwargs["preset"] = preset
        if template:
            start_kwargs["template"] = template
        width = getattr(args, "width", None)
        if width is not None:
            start_kwargs["width"] = width
        topic_slots = getattr(args, "topic_slot", None)
        if topic_slots:
            start_kwargs["topic_slots"] = list(topic_slots)
        if owner_inputs:
            start_kwargs["owner_inputs"] = owner_inputs
        if getattr(args, "per_case", False):
            start_kwargs["per_case"] = True
        return service.start_research(
            _request_from_args(args),
            **start_kwargs,
        )
    if command == "get":
        return service.get_research(args.run_id)
    if command == "provide-input":
        return service.provide_research_input(
            args.run_id,
            _json_value(args.response, label="response"),
            idempotency_key=args.idempotency_key,
        )
    if command == "resume":
        return service.resume_research(args.run_id, idempotency_key=args.idempotency_key)
    if command == "continue":
        roster = (
            _json_value(args.roster, label="roster") if getattr(args, "roster", None) else None
        )
        roster_sha = getattr(args, "roster_sha256", None)
        if roster is not None and roster_sha:
            raise ServiceError(
                "INVALID_ROSTER_ARGS",
                "pass either --roster or --roster-sha256, not both",
            )
        return service.continue_research(
            args.run_id,
            _apply_continue_ceiling_flag(args, _request_from_args(args)),
            idempotency_key=args.idempotency_key,
            roster=roster,
            roster_sha256=roster_sha,
        )
    if command == "cancel":
        return service.cancel_research(args.run_id, idempotency_key=args.idempotency_key)
    if command == "list":
        return service.list_runs(limit=args.limit, state=args.state)
    if command == "search":
        return service.search_evidence(args.query, run_id=args.run_id, limit=args.limit)
    if command == "artifacts":
        return service.list_artifacts(args.run_id)
    if command == "read-artifact":
        return service.read_artifact(
            args.run_id,
            args.artifact_id,
            offset=args.offset,
            length=args.length,
        )
    if command == "verify":
        return service.verify_run(args.run_id)
    if command == "_supervise":
        service.supervise(args.run_id)
        return None
    if command == "_index-external":
        return service.index_external_archive(
            args.path,
            _json_value(args.sensitivity_manifest, label="sensitivity manifest"),
            idempotency_key=args.idempotency_key,
        )
    if command == "_verify-external":
        return service.verify_external_archive(args.run_id)
    raise AssertionError(f"unhandled command: {command}")


def _configured_capacity_runner(
    *, root: Path | None = None
) -> (
    Callable[[int, Mapping[str, Any]], Mapping[str, Any]] | None
):
    """Load the live adapter without performing provider work.

    Construction binds only the trusted archive root. Provider work happens
    only when the returned callable is invoked by ``benchmark-capacity``.
    """

    try:
        from .capacity_live import create_capacity_runner  # type: ignore[import-not-found]
    except ImportError:
        return None
    runner = create_capacity_runner(root=root)
    return runner if callable(runner) else None


def main(
    argv: Sequence[str] | None = None,
    *,
    service: ResearchService | None = None,
    capacity_runner: Callable[[int, Mapping[str, Any]], Mapping[str, Any]] | None = None,
    capacity_catalog: Catalog | None = None,
    live_preflight_checker: Callable[
        [Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]
    ] | None = None,
    live_stage_executor: Callable[[Any], Mapping[str, Any]] | None = None,
) -> int:
    """Execute the CLI.  JSON is the only normal stdout format."""

    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "mcp":
        from .mcp_server import create_server

        create_server(service=service, advanced=bool(args.advanced)).run(transport="stdio")
        return 0

    try:
        if args.command == "loop":
            from .self_loop import LoopError, run_loop

            payload = _json_value(args.issues_json, label="frozen issues")
            issues = payload.get("issues")
            if not isinstance(issues, list):
                raise ServiceError("INVALID_JSON", "issues-json must contain an issues array")
            try:
                result = run_loop(
                    ledger_path=args.ledger,
                    issues=issues,
                    max_turns=args.max_turns,
                    stagnation_k=args.stagnation_k,
                    work_dir=args.work_dir,
                    runner=args.runner,
                    eval_manifest=args.eval_manifest,
                )
            except LoopError as exc:
                raise ServiceError(exc.code, str(exc)) from exc
            print(json.dumps(result, sort_keys=True), file=sys.stdout, flush=True)
            return 0
        if args.command == "eval":
            from scripts.eval_frozen_manifest import evaluate

            runs_dir = args.runs_dir
            if runs_dir is None:
                runs_dir = Path(os.environ.get("LOCALAPPDATA", "")) / "ResearchSwarm" / "runs"
            report = evaluate(
                args.manifest,
                runs_dir=runs_dir,
                out_root=args.out,
            )
            print(json.dumps(report, indent=2, sort_keys=True), file=sys.stdout, flush=True)
            return int(report["exit_code"])
        if args.command in {"harvest-x", "harvest-youtube"}:
            from .harvest_cli import run_harvest

            root = args.root.expanduser().resolve() if args.root is not None else default_archive_root()
            try:
                result = run_harvest(args, root)
            except ValueError as exc:
                raise ServiceError("INVALID_REQUEST", str(exc)) from exc
            print(json.dumps(result, sort_keys=True), file=sys.stdout, flush=True)
            return 0
        if args.command == "map-corpus":
            from .corpus_map import map_corpus

            mapped = map_corpus(args.path, ceiling_bytes=args.ceiling_bytes)
            print(json.dumps(mapped, sort_keys=True), file=sys.stdout, flush=True)
            return 0
        if args.command == "estimate":
            from .intake import validate_research_request
            from .usage_budget import (
                USAGE_BUDGET_EXCEEDED,
                USAGE_ESTIMATE_ROSTER_REQUIRED,
                collect_sealed_usage_samples,
                estimate_usage,
                reject_width_without_explicit_ceiling,
                roster_member_count,
            )

            root = args.root.expanduser().resolve() if args.root is not None else default_archive_root()
            preset = getattr(args, "preset", None)
            request_payload: dict[str, Any]
            roster_payload: dict[str, Any] | None
            if preset:
                from .team_presets import TeamPresetError, parse_owner_input_flags

                if args.request:
                    request_payload = _json_value(args.request, label="request")
                elif getattr(args, "question", None):
                    request_payload = {"question": args.question}
                else:
                    raise ServiceError(
                        "INVALID_REQUEST",
                        "estimate --preset needs --question or --request",
                    )
                owner_inputs = None
                if getattr(args, "owner_input", None):
                    try:
                        owner_inputs = parse_owner_input_flags(list(args.owner_input))
                    except TeamPresetError as exc:
                        raise ServiceError(exc.code, exc.message) from exc
                active = service or ResearchService.from_environment(
                    root=root, client_id="cli"
                )
                expanded = active.expand_preset(
                    preset,
                    request=request_payload,
                    owner_inputs=owner_inputs,
                    per_case=bool(getattr(args, "per_case", False)),
                )
                request_payload = expanded["request"]
                roster_payload = expanded["roster"]
            else:
                if not args.request:
                    raise ServiceError("INVALID_REQUEST", "estimate requires --request or --preset")
                request_payload = _json_value(args.request, label="request")
                if not args.roster:
                    raise ServiceError(
                        USAGE_ESTIMATE_ROSTER_REQUIRED,
                        "estimate requires --roster; width is not defaulted to 16",
                    )
                roster_payload = _json_value(args.roster, label="roster")
            if roster_payload is None:
                raise ServiceError(
                    USAGE_ESTIMATE_ROSTER_REQUIRED,
                    "estimate requires --roster; width is not defaulted to 16",
                )
            parsed = validate_research_request(request_payload)
            request_dict = parsed.to_dict()
            catalog = Catalog(root)
            estimate = estimate_usage(
                request=request_dict,
                roster=roster_payload,
                samples=collect_sealed_usage_samples(
                    catalog,
                    os.environ.get("RESEARCH_SWARM_OWNER_ID", "owner"),
                    "cli",
                ),
            )
            try:
                reject_width_without_explicit_ceiling(
                    roster_member_count(roster_payload), parsed.usage_budget or {}
                )
            except Exception as exc:
                raise ServiceError(
                    str(getattr(exc, "code", USAGE_BUDGET_EXCEEDED)), str(exc)
                ) from exc
            print(json.dumps(estimate, sort_keys=True), file=sys.stdout, flush=True)
            if estimate["exceeds_ceiling"] and not estimate["acknowledge_over_estimate"]:
                return 2
            return 0
        if args.command == "doctor":
            from .grok_isolation import diagnose_operator_isolation

            result = diagnose_operator_isolation()
            print(json.dumps(result, sort_keys=True), file=sys.stdout, flush=True)
            return 0 if result.get("status") == "PASS" else 2
        if args.command == "interface-verification":
            result = _dispatch_interface_verification(args)
            print(json.dumps(result, sort_keys=True), file=sys.stdout, flush=True)
            return 0
        if args.command == "profiles":
            result = _dispatch_profiles(args)
            if args.profile_command == "normalize":
                print("\n".join(result["table"]), file=sys.stdout, flush=True)
                return 0
            print(json.dumps(result, sort_keys=True), file=sys.stdout, flush=True)
            return 0
        if args.command == "live-campaign":
            result = _dispatch_live_campaign(
                args,
                preflight_checker=live_preflight_checker,
                stage_executor=live_stage_executor,
            )
            print(json.dumps(result, sort_keys=True), file=sys.stdout, flush=True)
            return 0
        if args.command == "campaign":
            result = _dispatch_campaign(args, service=service)
            print(json.dumps(result, sort_keys=True), file=sys.stdout, flush=True)
            return 0
        if args.command == "benchmark-capacity":
            # Login = authorization for the local operator; no second confirmation gate.
            runner = capacity_runner or _configured_capacity_runner(root=args.root)
            if runner is None:
                raise ServiceError(
                    "LIVE_RUNNER_NOT_CONFIGURED",
                    "no integrated Grok capacity runner is installed; concurrency remains 1",
                )
            pack = _json_value(
                "@" + str(args.benchmark_pack), label="sealed capacity benchmark pack"
            )
            catalog = capacity_catalog
            if catalog is None and service is not None:
                candidate = getattr(service, "catalog", None)
                if isinstance(candidate, Catalog):
                    catalog = candidate
            catalog = catalog or Catalog(args.root)
            result = catalog.benchmark_capacity(pack, runner)
            print(json.dumps(result, sort_keys=True), file=sys.stdout, flush=True)
            return 0
        active_service = service or ResearchService.from_environment(root=args.root, client_id="cli")
        result = _dispatch(args, active_service)
    except ServiceError as exc:
        print(json.dumps({"error": exc.to_dict()}, sort_keys=True), file=sys.stdout, flush=True)
        return 2
    except Exception as exc:  # fail closed at the public boundary
        print(
            json.dumps(
                {"error": {"code": "INTERNAL_ERROR", "message": str(exc)}},
                sort_keys=True,
            ),
            file=sys.stdout,
            flush=True,
        )
        return 1
    if result is not None:
        print(json.dumps(result, sort_keys=True), file=sys.stdout, flush=True)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
