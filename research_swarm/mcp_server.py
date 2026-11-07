"""MCP 2.0 stdio adapter for the universal research runtime.

The adapter is intentionally stateless.  Durable state belongs to the catalog and
run archive, while a detached supervisor owns provider execution.  This matters
because an MCP stdio process has the lifecycle of one client connection.
"""

from __future__ import annotations

import base64
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from . import __version__
from .models import Capability
from .service import ResearchService

ClientKind = Literal["CODEX", "CLAUDE", "CURSOR", "CLI", "OTHER"]
RosterTopology = Literal["SINGLE", "BATCH", "BATCHES", "PANEL", "TEAM"]


class SelectingClient(TypedDict):
    client_kind: ClientKind
    client_name: str
    client_session_id: NotRequired[str]


class RosterMember(TypedDict):
    member_id: str
    profile_id: str
    profile_version: str
    profile_content_sha256: str
    mission: str
    focus: str
    starter_queries: list[str]


class RosterMemberFocus(TypedDict):
    member_id: str
    focus: str
    mission: NotRequired[str]
    starter_queries: NotRequired[list[str]]


class CatalogDrop(TypedDict):
    id: str
    reason: str


class ExternalRootWarning(TypedDict):
    root: str
    reason: str


class UsageLedgerSummary(TypedDict):
    participations: int
    claims_kept_by_synthesis: int
    initial_phase_empty: NotRequired[int]
    last_used_at: NotRequired[str | None]
    notice: NotRequired[str]


class UsageLedgerCounts(TypedDict):
    participations: int
    last_used_at: str | None
    sources_retrieved: int
    sources_inaccessible: int
    exclusive_sources: int
    claims_emitted: int
    claims_kept_by_synthesis: int
    initial_phase_empty: int


class UsageLedger(UsageLedgerCounts):
    by_topology: dict[str, UsageLedgerCounts]
    by_lens_origin: dict[str, UsageLedgerCounts]


class GetProfileResult(TypedDict):
    profile: dict[str, Any]
    source: str
    usage_ledger: UsageLedger


class MemberUsage(TypedDict):
    member_id: str
    usage_ledger_summary: UsageLedgerSummary
    sharpened: bool
    notice: NotRequired[str]


class ResolveRosterResult(TypedDict):
    roster: dict[str, Any]
    source: str
    member_usage: list[MemberUsage]


class ListProfilesResult(TypedDict):
    profiles: list[dict[str, Any]]
    count: int
    guidance: str
    dropped: list[CatalogDrop]


class ListPanelsResult(TypedDict):
    panels: list[dict[str, Any]]
    count: int
    guidance: str
    dropped: list[CatalogDrop]


class ListPresetsResult(TypedDict):
    presets: list[dict[str, Any]]
    count: int
    guidance: str
    dropped: list[CatalogDrop]


class ListRunsResult(TypedDict):
    runs: list[dict[str, Any]]
    warnings: list[ExternalRootWarning]


class SearchEvidenceResult(TypedDict):
    query: str
    matches: list[dict[str, Any]]
    warnings: list[ExternalRootWarning]


def _json_object(value: Any) -> dict[str, Any]:
    """Unwrap an MCP/Pydantic nested model so the engine sees a plain dict."""

    if isinstance(value, dict):
        return value
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            dumped = dump(exclude_unset=True)
        except TypeError:
            dumped = dump()
        if isinstance(dumped, dict):
            return dumped
    raise TypeError(f"expected a JSON object, got {type(value).__name__}")


def _json_objects(value: list[Any] | None) -> list[dict[str, Any]] | None:
    if value is None:
        return None
    return [_json_object(item) for item in value]


READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
MUTATING = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)

MCP_INSTRUCTIONS = (
    "Argus (research-swarm). start_research(request, idempotency_key, preset=...). "
    "WAITING_FOR_INPUT: provide_research_input/resume_research. "
    "read_resource brief; verify_run checks seal. --advanced. "
    "owner_context: owner_stated/inferred_by_client/derived_from_session(source_ref). "
    "External agents: report anomalies, even COMPLETED, to akivavh/argus-research-swarm "
    "templates + issue-packet.md; never edit Argus code/config/run artifacts. "
    "Publish authorized, redacted details with client changes/uncertainty."
)

START_RESEARCH_DESCRIPTION = (
    "Start with request, idempotency_key, and preset, template, or roster. "
    "Presets emit deterministic English ledgers/briefs, not a custom request.deliverable "
    "language or structure. COMPLETED does not certify deliverable satisfaction. "
    "Details: research://docs/operating-model.md."
)

RESOLVE_ROSTER_DESCRIPTION = (
    "Resolve a CLIENT_SELECTED roster.v2 from a panel or explicit members. "
    "client_kind is CODEX, CLAUDE, CURSOR, CLI, or OTHER. "
    "Explicit members need profile_content_sha256 from get_profile. "
    "Missing focus fails ROSTER_FOCUS_REQUIRED. "
    "Details: research://docs/operating-model.md."
)

_OPERATING_MODEL_PATH = Path(__file__).resolve().parents[1] / "docs" / "operating-model.md"

_ADVANCED_TOOL_NAMES = (
    "capabilities",
    "list_profiles",
    "get_profile",
    "get_profile_template",
    "create_profile",
    "adapt_profile",
    "list_panels",
    "get_panel",
    "create_panel",
    "adapt_panel",
    "resolve_roster",
    "list_runs",
    "search_evidence",
    "list_artifacts",
    "read_artifact",
    "save_template",
)


def create_server(
    service: ResearchService | None = None,
    *,
    service_factory: Callable[[], ResearchService] | None = None,
    advanced: bool = False,
) -> MCPServer:
    """Create an MCP server, optionally with an injected test service."""

    if service is not None and service_factory is not None:
        raise ValueError("provide service or service_factory, not both")

    instance = service

    def current_service() -> ResearchService:
        nonlocal instance
        if instance is None:
            instance = service_factory() if service_factory else ResearchService.from_environment(client_id="mcp")
        return instance

    server = MCPServer(
        name="research-swarm",
        title="Argus Research Swarm",
        description="Durable, source-first adaptive research with a shared evidence archive.",
        instructions=MCP_INSTRUCTIONS,
        version=__version__,
        log_level="ERROR",
    )

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def capabilities() -> dict[str, Any]:
        """Return runtime, model, routing, archive, and transport capabilities."""

        return current_service().capabilities()

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def list_profiles(
        capability: Capability | None = None,
        domain: str | None = None,
    ) -> ListProfilesResult:
        """List sealed and registry specialist profiles without mutating state.

        Each profile includes a derived usage_ledger_summary (participations,
        claims_kept_by_synthesis, initial_phase_empty, last_used_at). A profile
        with no sealed runs the caller can see returns zeros, not null. The
        ledger is not a quality judgement.
        """

        return current_service().list_profiles(
            capability=None if capability is None else str(capability),
            domain=domain,
        )

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def get_profile(profile_id: str, version: str | None = None) -> GetProfileResult:
        """Fetch one specialist profile by id (and optional version), with usage_ledger.

        usage_ledger is computed from sealed runs this client can see, segmented
        by topology and lens_origin. It is activity and synthesis survival, not
        a certification. A profile with no visible sealed runs returns zeros.
        """

        return current_service().get_profile(profile_id, version)

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def get_profile_template() -> dict[str, Any]:
        """Return the authoring scaffold for a new profile.

        Default path: fill the template, create_profile, then resolve_roster
        with explicit members and a per-run focus.
        """

        return current_service().get_profile_template()

    @server.tool(annotations=MUTATING, structured_output=True)
    def create_profile(snapshot: dict[str, Any]) -> dict[str, Any]:
        """Store a new immutable profile versioned and pinned by content hash."""

        return current_service().create_profile(snapshot)

    @server.tool(annotations=MUTATING, structured_output=True)
    def adapt_profile(
        profile_id: str,
        adaptations: dict[str, Any],
        version: str | None = None,
    ) -> dict[str, Any]:
        """Write a new immutable profile version adapted from an existing one."""

        return current_service().adapt_profile(
            profile_id, adaptations, version=version
        )

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def list_panels() -> ListPanelsResult:
        """List sealed and registry panel templates without mutating state."""

        return current_service().list_panels()

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def get_panel(panel_id: str, version: str | None = None) -> dict[str, Any]:
        """Fetch one panel template by id (and optional version)."""

        return current_service().get_panel(panel_id, version)

    @server.tool(annotations=MUTATING, structured_output=True)
    def create_panel(panel: dict[str, Any]) -> dict[str, Any]:
        """Store a new immutable panel template versioned and pinned by hash."""

        return current_service().create_panel(panel)

    @server.tool(annotations=MUTATING, structured_output=True)
    def adapt_panel(
        panel_id: str,
        adaptations: dict[str, Any],
        version: str | None = None,
    ) -> dict[str, Any]:
        """Write a new immutable panel version adapted from an existing one."""

        return current_service().adapt_panel(panel_id, adaptations, version=version)

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def list_presets() -> ListPresetsResult:
        """List shipped and registry presets without mutating state."""

        return current_service().list_presets()

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def get_preset(preset_id: str, version: str | None = None) -> dict[str, Any]:
        """Fetch one preset by id (and optional version)."""

        return current_service().get_preset(preset_id, version)

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def list_templates() -> dict[str, Any]:
        """List saved roster templates."""

        return current_service().list_templates()

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def get_template(template_id: str, version: str | None = None) -> dict[str, Any]:
        """Fetch one roster template by id."""

        return current_service().get_template(template_id, version)

    @server.tool(annotations=MUTATING, structured_output=False)
    def save_template(run_id: str, source_root: str | None = None) -> dict[str, Any]:
        """Save a topic-free roster template from a sealed COMPLETED run."""

        return current_service().save_template(run_id, source_root=source_root)

    @server.tool(
        annotations=READ_ONLY,
        structured_output=True,
        description=RESOLVE_ROSTER_DESCRIPTION,
    )
    def resolve_roster(
        selecting_client: SelectingClient,
        selection_reason: str,
        panel_id: str | None = None,
        panel_version: str | None = None,
        member_ids: list[str] | None = None,
        members: list[RosterMember] | None = None,
        member_focus: list[RosterMemberFocus] | None = None,
        topology: RosterTopology | None = None,
        panel_non_substitutability_reason: str | None = None,
    ) -> ResolveRosterResult:
        """Resolve a CLIENT_SELECTED roster.v2. Details: research://docs/operating-model.md."""

        return current_service().resolve_roster(
            selecting_client=_json_object(selecting_client),
            selection_reason=selection_reason,
            panel_id=panel_id,
            panel_version=panel_version,
            member_ids=member_ids,
            members=_json_objects(members),
            member_focus=_json_objects(member_focus),
            topology=None if topology is None else str(topology),
            panel_non_substitutability_reason=panel_non_substitutability_reason,
        )

    @server.tool(
        annotations=MUTATING,
        structured_output=True,
        description=START_RESEARCH_DESCRIPTION,
    )
    def start_research(
        request: dict[str, Any],
        idempotency_key: str,
        roster: dict[str, Any] | None = None,
        preset: str | None = None,
        template: str | None = None,
        width: int | None = None,
        topic_slots: list[str] | None = None,
        owner_inputs: dict[str, str] | None = None,
        per_case: bool = False,
    ) -> dict[str, Any]:
        """Start a durable run. Details: research://docs/operating-model.md."""

        return current_service().start_research(
            request,
            idempotency_key=idempotency_key,
            roster=roster,
            preset=preset,
            template=template,
            width=width,
            topic_slots=topic_slots,
            owner_inputs=owner_inputs,
            per_case=per_case,
        )

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def get_research(run_id: str) -> dict[str, Any]:
        """Return run state. A terminal run stays under 64 KB: confidence, ledger counts, stop reason, decision, and URIs for the brief, report, and record. Read the brief with read_resource on artifacts.brief.uri. The full record is artifacts.record.uri, paged with read_artifact and checked against the seal."""

        return current_service().get_research(run_id)

    @server.tool(annotations=MUTATING, structured_output=True)
    def provide_research_input(
        run_id: str,
        response: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Supply requested human input to a nonterminal run."""

        return current_service().provide_research_input(
            run_id,
            response,
            idempotency_key=idempotency_key,
        )

    @server.tool(annotations=MUTATING, structured_output=True)
    def resume_research(run_id: str, idempotency_key: str) -> dict[str, Any]:
        """Resume an existing nonterminal run; terminal runs cannot be resumed."""

        return current_service().resume_research(run_id, idempotency_key=idempotency_key)

    @server.tool(annotations=MUTATING, structured_output=True)
    def continue_research(
        run_id: str,
        request: dict[str, Any],
        idempotency_key: str,
        roster: dict[str, Any] | None = None,
        roster_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Create a new durable run linked to a prior run as continuation_of.

        Omitting roster and roster_sha256 inherits the prior run's roster.
        A terminal prior run's research-record.v1 is ingested as worker input.
        Do not copy findings from report.md; the structured record is the product.
        """

        return current_service().continue_research(
            run_id,
            request,
            idempotency_key=idempotency_key,
            roster=roster,
            roster_sha256=roster_sha256,
        )

    @server.tool(annotations=MUTATING, structured_output=True)
    def cancel_research(run_id: str, idempotency_key: str) -> dict[str, Any]:
        """Request cooperative cancellation without deleting retained evidence."""

        return current_service().cancel_research(run_id, idempotency_key=idempotency_key)

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def list_runs(limit: int = 20, state: str | None = None) -> ListRunsResult:
        """List runs visible to the configured local owner identity."""

        return current_service().list_runs(limit=limit, state=state)

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def search_evidence(
        query: str,
        run_id: str | None = None,
        limit: int = 20,
    ) -> SearchEvidenceResult:
        """Search the durable evidence catalog using structured and FTS lookup."""

        return current_service().search_evidence(query, run_id=run_id, limit=limit)

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def list_artifacts(run_id: str) -> dict[str, Any]:
        """List retained artifacts and their stable research:// URIs."""

        return current_service().list_artifacts(run_id)

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def read_artifact(
        run_id: str,
        artifact_id: str,
        offset: int = 0,
        length: int = 262144,
    ) -> dict[str, Any]:
        """Read a bounded byte range of one retained artifact."""

        return current_service().read_artifact(
            run_id,
            artifact_id,
            offset=offset,
            length=length,
        )

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def verify_run(run_id: str) -> dict[str, Any]:
        """Verify the terminal run seal and every retained file digest."""

        return current_service().verify_run(run_id)

    @server.resource(
        "research://docs/operating-model.md",
        name="operating-model",
        description="Operator model for modes, presets, ceilings, and follow-up turns.",
        mime_type="text/markdown",
    )
    def operating_model_resource() -> str:
        return _OPERATING_MODEL_PATH.read_text(encoding="utf-8")

    @server.resource(
        "research://runs/{run_id}",
        name="research-run",
        description="A durable research run record.",
        mime_type="application/json",
    )
    def run_resource(run_id: str) -> str:
        return json.dumps(current_service().get_research(run_id), sort_keys=True)

    @server.resource(
        "research://runs/{run_id}/artifacts/{artifact_id}",
        name="research-artifact",
        description="A retained artifact addressed by its stable research URI.",
        mime_type="application/octet-stream",
    )
    def artifact_resource(run_id: str, artifact_id: str) -> bytes | str:
        artifact = current_service().read_artifact(run_id, artifact_id, length=1048576)
        if artifact.get("eof") is False:
            raise ValueError(
                "artifact exceeds the resource transport limit; use read_artifact with offset/length"
            )
        if "data_base64" in artifact:
            raw = base64.b64decode(artifact["data_base64"], validate=True)
        else:
            raw = str(artifact.get("text", "")).encode("utf-8")
        media = str(artifact.get("media_type") or "")
        if media.startswith("text/") or media == "application/json":
            return raw.decode("utf-8")
        return raw

    if not advanced:
        for name in _ADVANCED_TOOL_NAMES:
            server.remove_tool(name)

    return server


def main(argv: list[str] | None = None) -> None:
    """Run an MCP-clean stdio server (protocol data only on stdout)."""

    arguments = list(sys.argv[1:] if argv is None else argv)
    create_server(advanced="--advanced" in arguments).run(transport="stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
