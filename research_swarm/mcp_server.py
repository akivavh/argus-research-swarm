"""MCP 2.0 stdio adapter for the universal research runtime.

The adapter is intentionally stateless.  Durable state belongs to the catalog and
run archive, while a detached supervisor owns provider execution.  This matters
because an MCP stdio process has the lifecycle of one client connection.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from typing import Any, Literal, NotRequired, TypedDict

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from . import __version__
from .models import Capability
from .service import ResearchService

ClientKind = Literal["CODEX", "CLAUDE", "CURSOR", "CLI", "OTHER"]
RosterTopology = Literal["SINGLE", "BATCH", "BATCHES", "PANEL"]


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


def create_server(
    service: ResearchService | None = None,
    *,
    service_factory: Callable[[], ResearchService] | None = None,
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
        title="Adaptive Research Swarm",
        description="Durable, source-first adaptive research with a shared evidence archive.",
        instructions=(
            "Default catalog flow: get_profile_template → create_profile → "
            "resolve_roster with explicit members and per-run focus → "
            "start_research with the exact roster.v2 (passed separately from "
            "research-request.v1). For an everyday decision, start_research("
            "request, idempotency_key, preset='everyday-decision') expands the "
            "team preset at intake. Imported catalogs are seed material, not the "
            "short path. Grok is research-only and cannot invent the "
            "roster. Use start_research for a new run, then poll get_research no "
            "faster than poll_after_ms. While a run is active, treat its ledger as "
            "the canonical research record; when it is terminal, consume "
            "research_record (final/research-record.v1.json), not report.md. "
            "continue_research ingests that record as prior_research_record. "
            "report.md is a projection of the same record. Label any host analysis "
            "separately. "
            "Social content is a discovery signal, not final authority. Mutating "
            "tools require a fresh, stable idempotency_key for the intended operation. "
            "When the run is about the owner personally, put every line describing "
            "them in research-request.v1 owner_context, each tagged owner_stated, "
            "inferred_by_client, or derived_from_session with source_ref. Never write "
            "a profile into question: anything you inferred and did not tag is "
            "indistinguishable from something the owner said, and it will steer the "
            "whole run. If you do not know who the owner is, say so in question. A "
            "client-selected SINGLE, BATCHES, or PANEL run still finishes; unknowns "
            "become notes on the report, not a questionnaire that blocks the titles. "
            "BATCH is the legacy wire name for BATCHES."
        ),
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
        """List shipped and registry team presets without mutating state."""

        return current_service().list_presets()

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def get_preset(preset_id: str, version: str | None = None) -> dict[str, Any]:
        """Fetch one team preset by id (and optional version)."""

        return current_service().get_preset(preset_id, version)

    @server.tool(annotations=READ_ONLY, structured_output=True)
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
        """Resolve a CLIENT_SELECTED roster.v2 from a panel or explicit members.

        selecting_client.client_kind must be one of CODEX, CLAUDE, CURSOR, CLI,
        OTHER. An MCP host that is not those named clients uses OTHER.

        Default path: get_profile_template → create_profile → explicit members
        with a per-run focus. The panel_id path requires member_focus for every
        member (mission and starter_queries optional; panel/profile defaults
        apply). Missing focus fails with ROSTER_FOCUS_REQUIRED naming the
        member and field.

        Explicit members require exactly these keys: member_id, profile_id,
        profile_version, profile_content_sha256, mission, focus,
        starter_queries. profile_content_sha256 is the profile's
        content_sha256 from get_profile; resolve_roster looks it up and
        rejects a pin that does not match (ROSTER_PROFILE_HASH_MISMATCH) or
        a profile that is not in the catalog (ROSTER_PROFILE_LOOKUP_FAILED).
        The server derives lens_origin and sharpened; do not send them.

        Each member of the sealed roster carries usage_at_selection
        (participations and claims_kept_by_synthesis at resolve time). The
        response also has member_usage with usage_ledger_summary and
        sharpened. A lens with participations 0 is still selectable; the
        notice says it has no sealed runs. No acknowledgement is required.

        topology, when set, must be one of SINGLE, BATCH, BATCHES, PANEL.
        """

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

    @server.tool(annotations=MUTATING, structured_output=True)
    def start_research(
        request: dict[str, Any],
        idempotency_key: str,
        roster: dict[str, Any] | None = None,
        preset: str | None = None,
        owner_inputs: dict[str, str] | None = None,
        per_case: bool = False,
    ) -> dict[str, Any]:
        """Start a durable run with an exact roster, or expand a team preset first.

        request may carry research-request.v1 or v1.1 fields including
        usage_budget and campaign. Omitted usage_budget applies the 50M default.
        preset expands to roster.v2 and a full request at intake; pass owner
        answers in owner_inputs. per_case turns missing required owner inputs
        into per-case constraints instead of blocking.

        Self-managed AUTO (allow_controller_owned_topology) is not a parameter
        of this tool; it exists only on ResearchService.start_research.

        Any description of who the owner is belongs in request.owner_context, one
        entry per line, each carrying provenance: owner_stated for their own
        words, inferred_by_client for your inference, derived_from_session plus
        source_ref for something you read elsewhere. Inference is allowed and
        useful; presenting it as the owner's own words is not, because the run
        cannot tell the two apart and neither can the reader of the report.

        Workers deliberately cannot read the owner's disk. Put every local audit
        file path in request.local_sources; the host freezes and embeds its text
        while withholding filesystem paths from workers.
        """

        return current_service().start_research(
            request,
            idempotency_key=idempotency_key,
            roster=roster,
            preset=preset,
            owner_inputs=owner_inputs,
            per_case=per_case,
        )

    @server.tool(annotations=READ_ONLY, structured_output=True)
    def get_research(run_id: str) -> dict[str, Any]:
        """Get current run state, progress, gaps, and the canonical research_record when terminal."""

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
    def artifact_resource(run_id: str, artifact_id: str) -> bytes:
        artifact = current_service().read_artifact(run_id, artifact_id, length=1048576)
        if artifact.get("eof") is False:
            raise ValueError(
                "artifact exceeds the resource transport limit; use read_artifact with offset/length"
            )
        if "data_base64" in artifact:
            return base64.b64decode(artifact["data_base64"], validate=True)
        return str(artifact.get("text", "")).encode("utf-8")

    return server


def main() -> None:
    """Run an MCP-clean stdio server (protocol data only on stdout)."""

    create_server().run(transport="stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
