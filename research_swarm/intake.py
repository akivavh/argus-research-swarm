"""Strict public intake validation.

The runtime accepts only owner intent and optional discovery scope.  Execution
plans, evidence, routes, and conclusions must be discovered after the run is
created; accepting any of them here would invalidate an adaptive evaluation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit
import ipaddress
import os

from .contracts.policy import (
    OWNER_CONTEXT_PROVENANCE,
    PREFILLED_FIELDS,
    PolicyViolation,
    reject_untyped_owner_provenance,
)
from .local_sources import (
    declared_local_source_paths,
    reject_undeclared_local_source_mentions,
)
from .models import (
    IntakeError,
    ResearchMode,
    ResearchRequest,
    Visibility,
    unsupported_fields_message,
)
from .campaign_policy import normalize_campaign
from .context_budget import normalize_context_budget
from .usage_budget import (
    ACCEPTED_REQUEST_SCHEMAS,
    REQUEST_SCHEMA_V1,
    REQUEST_SCHEMA_V1_1,
    normalize_usage_budget,
)
from .tool_policy import (
    DEFAULT_RETRIEVAL,
    RETRIEVAL_NONE,
    normalize_retrieval,
    normalize_tool_policy,
)


ALLOWED_FIELDS = frozenset(
    {
        "schema_version",
        "question",
        "deliverable",
        "constraints",
        "social_scope",
        "time_window",
        "seed_urls",
        "retrieval",
        "local_sources",
        "lots",
        "owner_context",
        "tool_policy",
        "search_plan",
        "context_budget",
        "branch_budget",
        "verification",
        "usage_budget",
        "campaign",
        "prior_projection_tokens",
        "mode",
        "visibility",
        "preset",
        "template",
        "native_workflow",
    }
)

# Backward-compatible public name; the actual vocabulary is owned by the
# controller policy so all entrypoints enforce the same fail-closed set.
FORBIDDEN_PREFILL_FIELDS = PREFILLED_FIELDS


def _normalized_key(value: object) -> str:
    return str(value).strip().lower().replace("-", "_").replace(" ", "_")


def _find_prefill(value: Any, path: str = "$") -> list[str]:
    found: list[str] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            normalized = _normalized_key(key)
            child_path = f"{path}.{key}"
            if normalized in FORBIDDEN_PREFILL_FIELDS:
                found.append(child_path)
            found.extend(_find_prefill(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.extend(_find_prefill(child, f"{path}[{index}]"))
    return found


def _text(value: Any, field: str, *, maximum: int = 50_000) -> str:
    if not isinstance(value, str) or not value.strip():
        raise IntakeError(f"{field} must be a non-empty string")
    result = value.strip()
    if len(result) > maximum:
        raise IntakeError(f"{field} exceeds {maximum} characters")
    return result


def _string_tuple(value: Any, field: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        values: Sequence[Any] = [value]
    elif isinstance(value, list):
        values = value
    else:
        raise IntakeError(f"{field} must be a string or an array of strings")
    output: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(values):
        text = _text(item, f"{field}[{index}]", maximum=2_000)
        if text not in seen:
            seen.add(text)
            output.append(text)
    return tuple(output)


def _parse_temporal(value: str, field: str) -> datetime | date:
    try:
        if "T" not in value:
            return date.fromisoformat(value)
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise IntakeError(f"{field} date-time must include a timezone")
        return parsed
    except (ValueError, TypeError) as exc:
        raise IntakeError(f"{field} must be an ISO-8601 date or date-time") from exc


def _time_window(value: Any) -> Mapping[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise IntakeError("time_window must be an object with start/end")
    unknown = set(value) - {"start", "end"}
    if unknown:
        raise IntakeError(
            unsupported_fields_message("time_window", unknown, {"start", "end"})
        )
    if not value or ("start" not in value and "end" not in value):
        raise IntakeError("time_window must contain start, end, or both")
    normalized: dict[str, str] = {}
    parsed: dict[str, datetime | date] = {}
    for name in ("start", "end"):
        if name in value:
            normalized[name] = _text(value[name], f"time_window.{name}", maximum=64)
            parsed[name] = _parse_temporal(normalized[name], f"time_window.{name}")
    if "start" in parsed and "end" in parsed:
        try:
            if parsed["start"] > parsed["end"]:
                raise IntakeError("time_window.start must not be after time_window.end")
        except TypeError as exc:
            raise IntakeError("time_window start and end must use the same temporal precision") from exc
    return normalized


def _owner_context(value: Any) -> tuple[Mapping[str, str], ...]:
    """Normalize who-the-research-is-for, with who said each line.

    Inference is allowed; passing inference off as the owner's own words is
    not. The tag is mandatory so the run record can always answer "who claimed
    this?" without anyone having to remember.
    """

    if value is None:
        return ()
    if not isinstance(value, list):
        raise IntakeError("owner_context must be an array of objects")
    output: list[Mapping[str, str]] = []
    for index, item in enumerate(value):
        label = f"owner_context[{index}]"
        if not isinstance(item, Mapping):
            raise IntakeError(f"{label} must be an object")
        unknown = set(item) - {"statement", "provenance", "source_ref"}
        if unknown:
            raise IntakeError(
                unsupported_fields_message(
                    label, unknown, {"statement", "provenance", "source_ref"}
                )
            )
        statement = _text(item.get("statement"), f"{label}.statement", maximum=2_000)
        provenance = str(item.get("provenance", "")).strip()
        if provenance not in OWNER_CONTEXT_PROVENANCE:
            raise IntakeError(
                f"{label}.provenance must be one of "
                f"{sorted(OWNER_CONTEXT_PROVENANCE)}; an untagged owner profile "
                "cannot be told apart from an invented one"
            )
        row: dict[str, str] = {"statement": statement, "provenance": provenance}
        if provenance == "derived_from_session":
            row["source_ref"] = _text(
                item.get("source_ref"), f"{label}.source_ref", maximum=500
            )
        elif item.get("source_ref") is not None:
            row["source_ref"] = _text(
                item.get("source_ref"), f"{label}.source_ref", maximum=500
            )
        output.append(row)
    return tuple(output)


def _seed_urls(value: Any) -> tuple[str, ...]:
    values = _string_tuple(value, "seed_urls")
    output: list[str] = []
    for url in values:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise IntakeError(f"seed_urls contains a non-public HTTP(S) locator: {url!r}")
        if parsed.username is not None or parsed.password is not None:
            raise IntakeError("seed_urls must not contain embedded credentials")
        host = parsed.hostname.casefold()
        if host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost"):
            raise IntakeError("seed_urls must not target the local machine")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None and not address.is_global:
            raise IntakeError("seed_urls must not contain private or special-use IP addresses")
        output.append(url)
    return tuple(output)


ISOLATION_ROOT_ENV = "RESEARCH_SWARM_GROK_ISOLATION_ROOT"
AUTH_PATH_ENV = "RESEARCH_SWARM_GROK_AUTH_PATH"


def require_isolation_config() -> None:
    """Publish isolation defaults, or refuse before a run exists.

    Explicit ``RESEARCH_SWARM_GROK_*`` values win. When unset, auth defaults
    to ``~/.grok/auth.json`` and the isolation root defaults to a
    per-interpreter, per-checkout directory under the Argus data root.
    Accepted defaults are written into the process environment so the supervisor and the
    provider see them. Credential bytes are never read. A missing default
    credential leaves the environment unchanged.
    """

    from .grok_isolation import (
        credential_is_regular_file,
        default_auth_path,
        default_isolation_root,
    )

    auth_raw = os.environ.get(AUTH_PATH_ENV, "").strip()
    root_raw = os.environ.get(ISOLATION_ROOT_ENV, "").strip()
    publish_auth: str | None = None
    if not auth_raw:
        expected = default_auth_path()
        if not credential_is_regular_file(expected):
            raise IntakeError(
                f"{AUTH_PATH_ENV} is unset and the default credential is not "
                f"a regular file at {expected}. {AUTH_PATH_ENV} is a reference "
                "to the Grok credential file whose bytes are never read.",
                code="MISSING_ISOLATION_CONFIG",
            )
        publish_auth = str(expected)
    if publish_auth is not None:
        os.environ[AUTH_PATH_ENV] = publish_auth
    if not root_raw:
        os.environ[ISOLATION_ROOT_ENV] = str(default_isolation_root())


def normalize_branch_budget(value: Any) -> dict[str, int | None] | None:
    """Validate a sealed proposal budget, or None if the request omitted it.

    An explicit `0` is a cap of zero. "No cap on this axis" has to be spelled
    out as `null`; it is never inferred from a zero. Missing keys default to 0,
    so a partial budget is fail-closed. All zeros is current CLIENT_SELECTED
    behaviour: worker branch_proposals are recorded and ignored.
    """

    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise IntakeError("branch_budget must be an object")
    allowed = {"max_per_lens", "max_total", "max_waves"}
    unknown = set(value) - allowed
    if unknown:
        raise IntakeError(unsupported_fields_message("branch_budget", unknown, allowed))
    normalized: dict[str, int | None] = {}
    for key in ("max_per_lens", "max_total", "max_waves"):
        raw = value.get(key, 0)
        if raw is None:
            normalized[key] = None
            continue
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            raise IntakeError(
                f"branch_budget.{key} must be a non-negative integer, "
                "or null for no cap on that axis"
            )
        normalized[key] = raw
    return normalized


def effective_branch_budget(value: Any) -> dict[str, int | None]:
    """Budget the controller and receipt use; omitted means 0/0/0.

    A value of `None` on an axis is the sealed "no cap" declaration; a `0` is
    a cap of zero. The two are never collapsed into one another.
    """

    try:
        parsed = normalize_branch_budget(value)
    except IntakeError:
        parsed = None
    if parsed is None:
        return {"max_per_lens": 0, "max_total": 0, "max_waves": 0}
    return parsed


RETRIEVAL_INTENT_SCHEMA = "retrieval-intent.v1"
UNDECLARED_RETRIEVAL_WARNING = (
    "Attachments were declared with no seed_urls and no retrieval intent. "
    "This run keeps the search surface; declare retrieval 'none' if the "
    "attached material is the whole corpus."
)


def retrieval_intake_notice(value: Any) -> dict[str, Any]:
    """Declared retrieval intent plus the warning for the ambiguous shape.

    Attachments with no seeds used to be read as "offline" outside BATCHES,
    which removed discovery from a research question. The inference is gone;
    this block says what the run will do and flags the request that would have
    meant something else before (issue #124).
    """

    declared = isinstance(value, Mapping) and value.get("retrieval") is not None
    if isinstance(value, Mapping):
        effective = normalize_retrieval(value.get("retrieval"))
        mode = str(value.get("mode", "AUTO")).upper()
        has_local = bool(value.get("local_sources"))
        has_seeds = bool(
            [url for url in (value.get("seed_urls") or ()) if str(url).strip()]
        )
    else:
        effective = DEFAULT_RETRIEVAL
        mode = "AUTO"
        has_local = False
        has_seeds = False
    # BATCHES still infers offline per lot, and that inference is documented.
    warned = (
        not declared
        and has_local
        and not has_seeds
        and mode not in {"BATCH", "BATCHES"}
    )
    block: dict[str, Any] = {
        "schema_version": RETRIEVAL_INTENT_SCHEMA,
        "declared": declared,
        "effective": effective,
        "warned": warned,
    }
    if warned:
        block["warning"] = UNDECLARED_RETRIEVAL_WARNING
    return block


def normalize_prior_projection_tokens(value: Any) -> int | None:
    """Validate the continuation projection budget, or None if omitted."""

    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise IntakeError("prior_projection_tokens must be a positive integer")
    return value


def normalize_preset_identity(value: Any) -> dict[str, str] | None:
    """Accept an omitted preset, or a pinned {preset_id, version, content_sha256}."""

    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise IntakeError("preset must be an object")
    required = ("preset_id", "version", "content_sha256")
    missing = [name for name in required if name not in value]
    if missing:
        raise IntakeError(f"preset missing {missing}")
    unknown = set(value) - set(required)
    if unknown:
        raise IntakeError(
            unsupported_fields_message("preset", unknown, required)
        )
    identity: dict[str, str] = {}
    for name in required:
        text = value.get(name)
        if not isinstance(text, str) or not text.strip():
            raise IntakeError(f"preset.{name} must be a non-empty string")
        identity[name] = text.strip()
    digest = identity["content_sha256"]
    if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
        raise IntakeError("preset.content_sha256 must be a lowercase sha256 hex digest")
    return identity


def normalize_template_identity(value: Any) -> dict[str, str] | None:
    """Accept an omitted template, or a pinned {template_id, version, content_sha256}."""

    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise IntakeError("template must be an object")
    required = ("template_id", "version", "content_sha256")
    missing = [name for name in required if name not in value]
    if missing:
        raise IntakeError(f"template missing {missing}")
    unknown = set(value) - set(required)
    if unknown:
        raise IntakeError(unsupported_fields_message("template", unknown, required))
    identity: dict[str, str] = {}
    for name in required:
        text = value.get(name)
        if not isinstance(text, str) or not text.strip():
            raise IntakeError(f"template.{name} must be a non-empty string")
        identity[name] = text.strip()
    digest = identity["content_sha256"]
    if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
        raise IntakeError("template.content_sha256 must be a lowercase sha256 hex digest")
    return identity


def validate_research_request(value: Mapping[str, Any] | ResearchRequest) -> ResearchRequest:
    """Validate and normalize an owner-authored request.

    Unknown fields fail closed.  Forbidden execution/evidence fields are
    reported explicitly before the generic unknown-field error.
    """

    if isinstance(value, ResearchRequest):
        value = value.to_dict()
    if not isinstance(value, Mapping):
        raise IntakeError("research request must be a JSON object")

    prefilled = _find_prefill(value)
    if prefilled:
        raise IntakeError(
            "adaptive intake rejects prefilled execution or evidence fields: "
            + ", ".join(prefilled)
        )
    unknown = set(value) - ALLOWED_FIELDS
    if unknown:
        raise IntakeError(
            unsupported_fields_message("research request", unknown, ALLOWED_FIELDS)
        )
    try:
        reject_untyped_owner_provenance(value)
    except PolicyViolation as exc:
        raise IntakeError(str(exc), code=exc.code) from exc

    schema_version = value.get("schema_version", REQUEST_SCHEMA_V1)
    if schema_version not in ACCEPTED_REQUEST_SCHEMAS:
        raise IntakeError(
            "schema_version must be research-request.v1, research-request.v1.1, "
            "or research-request.v1.2/v1.3/v1.4"
        )

    try:
        mode = ResearchMode(str(value.get("mode", ResearchMode.AUTO.value)).upper())
    except ValueError as exc:
        raise IntakeError("mode must be AUTO, SINGLE, BATCH, BATCHES, or PANEL") from exc
    try:
        visibility = Visibility(str(value.get("visibility", Visibility.SHARED.value)).lower())
    except ValueError as exc:
        raise IntakeError("visibility must be shared or private") from exc

    local_sources = declared_local_source_paths(value.get("local_sources"))
    reject_undeclared_local_source_mentions(value, local_sources)
    seed_urls = _seed_urls(value.get("seed_urls"))
    retrieval = normalize_retrieval(value.get("retrieval"))
    if retrieval == RETRIEVAL_NONE and seed_urls:
        raise IntakeError(
            "retrieval 'none' contradicts seed_urls: a declared offline run has "
            "no tool with which to fetch them"
        )
    from .lots import normalize_lots

    lots = normalize_lots(
        value.get("lots"),
        declared_local_sources=local_sources,
        declared_seed_urls=seed_urls,
        mode=mode,
    )
    require_isolation_config()
    preset = normalize_preset_identity(value.get("preset"))
    template = normalize_template_identity(value.get("template"))
    if preset is not None and template is not None:
        raise IntakeError("pass template or preset, not both")

    from .adversarial_verification import normalize_verification
    from .search_plan import normalize_search_plan

    branch_budget = normalize_branch_budget(value.get("branch_budget"))
    verification = normalize_verification(value.get("verification"))
    campaign = normalize_campaign(value.get("campaign"))
    if campaign and branch_budget:
        unbounded = [key for key, raw in branch_budget.items() if raw is None]
        if unbounded:
            raise IntakeError(
                "campaign-bound requests cannot set branch_budget axes to null "
                f"(unbounded): {unbounded}"
            )

    native_workflow = None
    if "native_workflow" in value:
        from .native_workflow_options import normalize_native_workflow

        native_workflow = normalize_native_workflow(value["native_workflow"], value)

    return ResearchRequest(
        question=_text(value.get("question"), "question"),
        deliverable=_text(value.get("deliverable"), "deliverable", maximum=10_000),
        constraints=_string_tuple(value.get("constraints"), "constraints"),
        social_scope=_string_tuple(value.get("social_scope"), "social_scope"),
        time_window=_time_window(value.get("time_window")),
        seed_urls=seed_urls,
        local_sources=local_sources,
        lots=lots,
        owner_context=_owner_context(value.get("owner_context")),
        retrieval=retrieval,
        tool_policy=normalize_tool_policy(value.get("tool_policy")),
        search_plan=(normalize_search_plan(value["search_plan"]) if "search_plan" in value
                     else normalize_search_plan()),
        context_budget=normalize_context_budget(value.get("context_budget")),
        branch_budget=branch_budget,
        verification=verification,
        usage_budget=normalize_usage_budget(value.get("usage_budget")),
        campaign=campaign,
        prior_projection_tokens=normalize_prior_projection_tokens(
            value.get("prior_projection_tokens")
        ),
        mode=mode,
        visibility=visibility,
        schema_version=("research-request.v1.4" if native_workflow is not None
                        else "research-request.v1.3"),
        preset=preset,
        template=template,
        native_workflow=native_workflow,
    )
