"""Owner-scoped shared catalog for profiles, panels, presets and roster resolution.

Read tools never create directories. Create/adapt always write a new immutable
version. Default roster path: author a lens with the template, then
``resolve_roster`` with explicit members and per-run focus. Sealed finance
panel15 remains visible from the workspace catalog without mutating the live
registry.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping

from .archive import canonical_json, sha256_bytes
from .agency_agents_catalog import (
    agency_candidate_snapshots,
    default_agency_catalog_root,
)
from .legacy_finance_catalog import (
    FINANCE_PANEL15_PROFILE_IDS,
    PANEL_ID,
    default_catalog_root,
    profile_authoring_template,
)

NOT_LIVING_LIBRARY_PROFILE_IDS = frozenset(FINANCE_PANEL15_PROFILE_IDS) | {
    "x_signal_primary_source_tracer",
}
from .models import (
    HISTORICAL_QUALIFICATION_STATES,
    RouteValidationError,
    drop_historical_qualification_state,
    specialist_profile_content_sha256,
    validate_specialist_profile_snapshot,
)
from .profiles import ProfileRegistry, ProfileRegistryError
from .roster import (
    build_roster,
    infer_roster_topology,
    seal_roster_member,
    validate_roster,
)
from .team_presets import (
    TeamPresetError,
    apply_owner_inputs,
    load_shipped_presets,
    load_shipped_profiles,
    merge_starter_queries,
    preset_content_sha256,
    preset_use_when,
    resolve_starter_placeholders,
    validate_team_preset,
)

ROSTER_REQUIRED_GUIDANCE = (
    "ROSTER_REQUIRED: start_research needs an exact resolved roster.v2 before any "
    "provider call. Default path: get_profile_template → create_profile → "
    "resolve_roster with explicit members and per-run focus. Imported catalogs "
    "are seed material. Then start_research(request, roster, idempotency_key). "
    "research-request.v1 stays byte-compatible; pass roster separately. Who the "
    "owner is belongs in request.owner_context, each line tagged owner_stated, "
    "inferred_by_client, or derived_from_session — never written into question "
    "as if the owner had said it."
)

_VERSION_BUMP_RE = re.compile(
    r"^(?P<pre>.*?)(?P<num>\d+)(?P<suf>[^0-9]*)$"
)


class ClientCatalogError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def sealed_catalog_root() -> Path | None:
    configured = os.environ.get("RESEARCH_SWARM_SEALED_CATALOG_ROOT", "").strip()
    if configured:
        path = Path(configured).expanduser().resolve()
        return path if path.is_dir() else None
    candidate = default_catalog_root()
    return candidate if (candidate / "sources").is_dir() else None


def panel_content_sha256(value: Mapping[str, Any]) -> str:
    unsigned = dict(value)
    unsigned.pop("content_sha256", None)
    return sha256_bytes(canonical_json(unsigned))


def validate_panel_template(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ClientCatalogError("INVALID_PANEL", "panel template must be an object")
    required = {
        "schema_version",
        "panel_id",
        "version",
        "content_sha256",
        "topology",
        "members",
        "non_substitutability_reason",
        "historical_evidence",
        "shared_prompt_sha256",
        "source_yaml_sha256",
    }
    missing = required - set(value)
    if missing:
        raise ClientCatalogError(
            "INVALID_PANEL", f"panel template missing {sorted(missing)}"
        )
    if value["schema_version"] != "panel-template.v1":
        raise ClientCatalogError("INVALID_PANEL", "schema_version must be panel-template.v1")
    if value["topology"] != "PANEL":
        raise ClientCatalogError("INVALID_PANEL", "panel topology must be PANEL")
    if "qualification_state" in value:
        if value["qualification_state"] not in HISTORICAL_QUALIFICATION_STATES:
            raise ClientCatalogError("INVALID_PANEL", "qualification_state is invalid")
    members = value["members"]
    if not isinstance(members, list) or len(members) < 2:
        raise ClientCatalogError("INVALID_PANEL", "panel members must have at least two entries")
    digest = panel_content_sha256(value)
    if value["content_sha256"] != digest:
        raise ClientCatalogError("INVALID_PANEL", "panel content_sha256 mismatch")
    return json.loads(canonical_json(value).decode("utf-8"))


def _panel_stem_identity(path: Path) -> tuple[str | None, str | None]:
    stem = path.stem
    if "__" in stem:
        panel_id, version = stem.rsplit("__", 1)
        return panel_id, version
    return stem, None


def _load_panel_file(
    path: Path,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        return None, None, str(exc)
    if not isinstance(raw, dict):
        return None, None, "panel template must be an object"
    try:
        return validate_panel_template(raw), raw, None
    except ClientCatalogError as exc:
        return None, raw, exc.message


def _bump_version(version: str) -> str:
    match = _VERSION_BUMP_RE.match(version.strip())
    if not match:
        return f"{version}.1"
    number = int(match.group("num")) + 1
    return f"{match.group('pre')}{number}{match.group('suf')}"


class ClientCatalog:
    """Shared profile/panel catalog used by MCP and CLI adapters."""

    def __init__(
        self,
        root: str | Path,
        *,
        sealed_root: str | Path | None = None,
    ) -> None:
        self.root = Path(root).expanduser().resolve()
        self.profile_registry = ProfileRegistry(
            self.root / "profile-registry", ensure_dirs=False
        )
        self.panels_dir = self.root / "panel-registry" / "panels"
        self.presets_dir = self.root / "preset-registry" / "presets"
        if sealed_root is not None:
            self.sealed_root = Path(sealed_root).expanduser().resolve()
        else:
            self.sealed_root = sealed_catalog_root()
        self.agency_catalog_root = default_agency_catalog_root()

    def _ensure_panel_dirs(self) -> None:
        self.panels_dir.mkdir(parents=True, exist_ok=True)

    def _ensure_preset_dirs(self) -> None:
        self.presets_dir.mkdir(parents=True, exist_ok=True)

    def _sealed_agency_profiles(self) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        root = self.agency_catalog_root
        if not (root / "sources" / "LICENSE").is_file():
            return [], []
        try:
            return agency_candidate_snapshots(root), []
        except Exception as exc:
            return [], [{"id": str(root), "reason": str(exc)}]

    def list_profiles(
        self,
        *,
        capability: str | None = None,
        domain: str | None = None,
    ) -> dict[str, Any]:
        live = [
            item.snapshot
            for item in self.profile_registry.list_readable(
                capability=capability,
                domain=domain,
            )
            if item.snapshot.get("profile_id") not in NOT_LIVING_LIBRARY_PROFILE_IDS
        ]
        dropped = list(self.profile_registry.dropped_entries())
        sealed_rows: list[dict[str, Any]] = []
        extra_profiles, catalog_drops = self._sealed_agency_profiles()
        dropped.extend(catalog_drops)
        for snapshot in extra_profiles:
            if capability is not None and snapshot["capability"] != capability:
                continue
            if domain is not None and domain.casefold() not in snapshot["domain"].casefold():
                continue
            sealed_rows.append(snapshot)
        # Live registry wins on identical identity.
        by_key = {
            (row["profile_id"], row["version"]): row for row in sealed_rows + live
        }
        profiles = sorted(
            by_key.values(),
            key=lambda row: (row["profile_id"], row["version"]),
        )
        return {
            "profiles": profiles,
            "count": len(profiles),
            "guidance": (
                "Default path: get_profile_template, create_profile, then "
                "resolve_roster with explicit members and per-run focus. "
                "Imported catalogs are seed material, not the short path."
            ),
            "dropped": dropped,
        }

    def get_profile(self, profile_id: str, version: str | None = None) -> dict[str, Any]:
        if profile_id in NOT_LIVING_LIBRARY_PROFILE_IDS:
            raise ClientCatalogError(
                "PROFILE_NOT_FOUND",
                f"profile not found: {profile_id} (invented local lane, not living library)",
            )
        try:
            selected = self.profile_registry.get(profile_id, version)
            return {"profile": selected.snapshot, "source": "registry"}
        except ProfileRegistryError as exc:
            if getattr(exc, "code", None) == "PROFILE_INVALID":
                raise ClientCatalogError("PROFILE_INVALID", str(exc)) from exc
        extras, catalog_drops = self._sealed_agency_profiles()
        matches = [
            item
            for item in extras
            if item["profile_id"] == profile_id
            and (version is None or item["version"] == version)
        ]
        if matches:
            matches.sort(key=lambda item: item["version"], reverse=True)
            return {"profile": matches[0], "source": "agency_agents_catalog"}
        snapshot_path = (
            self.agency_catalog_root / "profiles" / profile_id / "snapshot.json"
        )
        if catalog_drops and snapshot_path.is_file():
            raise ClientCatalogError(
                "PROFILE_INVALID",
                f"profile exists but does not validate: {profile_id}: "
                f"{catalog_drops[0]['reason']}",
            )
        raise ClientCatalogError("PROFILE_NOT_FOUND", f"profile not found: {profile_id}")

    def get_profile_template(self) -> dict[str, Any]:
        return profile_authoring_template()

    def create_profile(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        try:
            prepared = drop_historical_qualification_state(dict(snapshot))
            normalized = validate_specialist_profile_snapshot(prepared)
        except RouteValidationError as exc:
            raise ClientCatalogError("INVALID_PROFILE", str(exc)) from exc
        try:
            selected = self.profile_registry.register(normalized)
        except ProfileRegistryError as exc:
            raise ClientCatalogError("PROFILE_STORE_ERROR", str(exc)) from exc
        return {
            "profile": selected.snapshot,
            "created": True,
            "guidance": "Immutable profile stored. Resolve a roster before start_research.",
        }

    def adapt_profile(
        self,
        profile_id: str,
        *,
        version: str | None = None,
        adaptations: Mapping[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(adaptations, Mapping) or not adaptations:
            raise ClientCatalogError("INVALID_ADAPTATION", "adaptations must be a non-empty object")
        current = self.get_profile(profile_id, version)["profile"]
        forbidden = {
            "profile_id",
            "content_sha256",
            "qualification_state",
            "qualification",
            "schema_version",
        }
        illegal = forbidden.intersection(adaptations)
        if illegal:
            raise ClientCatalogError(
                "INVALID_ADAPTATION",
                f"adaptations cannot set {sorted(illegal)}",
            )
        adapted = drop_historical_qualification_state(deepcopy(current))
        for key, value in adaptations.items():
            adapted[key] = deepcopy(value)
        adapted["version"] = _bump_version(str(current["version"]))
        adapted["qualification"] = {
            "workload_ids": [],
            "run_ids": [],
            "metrics": {"adapted_from": current["content_sha256"]},
            "known_failures": list(current.get("qualification", {}).get("known_failures", [])),
            "decision_reason": (
                f"Adapted from {current['profile_id']}@{current['version']}."
            ),
            "qualification_binding": None,
            "head_to_head_refs": [],
        }
        adapted.pop("qualification_state", None)
        adapted["content_sha256"] = ""
        adapted["content_sha256"] = specialist_profile_content_sha256(adapted)
        return self.create_profile(adapted)

    def list_panels(self) -> dict[str, Any]:
        panels: list[dict[str, Any]] = []
        dropped: list[dict[str, str]] = []
        if self.panels_dir.is_dir():
            for path in sorted(self.panels_dir.glob("*.json")):
                panel, raw, error = _load_panel_file(path)
                if error is not None:
                    identity = path.name
                    if isinstance(raw, dict) and raw.get("panel_id"):
                        identity = str(raw["panel_id"])
                    else:
                        stem_id, _ = _panel_stem_identity(path)
                        if stem_id:
                            identity = stem_id
                    dropped.append({"id": identity, "reason": error})
                    continue
                if panel is not None:
                    panels.append(panel)
        by_key = {(row["panel_id"], row["version"]): row for row in panels}
        rows = sorted(by_key.values(), key=lambda row: (row["panel_id"], row["version"]))
        return {
            "panels": rows,
            "count": len(rows),
            "guidance": (
                "Use get_panel, optionally adapt_panel, then resolve_roster before start_research."
            ),
            "dropped": dropped,
        }

    def get_panel(self, panel_id: str, version: str | None = None) -> dict[str, Any]:
        matches: list[tuple[str, dict[str, Any]]] = []
        invalids: list[str] = []
        if self.panels_dir.is_dir():
            for path in sorted(self.panels_dir.glob("*.json")):
                panel, raw, error = _load_panel_file(path)
                if error is not None:
                    candidate_id = None
                    candidate_version = None
                    if isinstance(raw, dict):
                        if isinstance(raw.get("panel_id"), str):
                            candidate_id = raw["panel_id"]
                        if isinstance(raw.get("version"), str):
                            candidate_version = raw["version"]
                    if candidate_id is None:
                        candidate_id, candidate_version = _panel_stem_identity(path)
                    if candidate_id != panel_id:
                        continue
                    if (
                        version is not None
                        and candidate_version is not None
                        and candidate_version != version
                    ):
                        continue
                    invalids.append(error)
                    continue
                if panel is None or panel["panel_id"] != panel_id:
                    continue
                if version is not None and panel["version"] != version:
                    continue
                matches.append(("registry", panel))
        if matches:
            matches.sort(key=lambda item: item[1]["version"], reverse=True)
            source, panel = matches[0]
            return {"panel": panel, "source": source}
        if invalids:
            raise ClientCatalogError(
                "PANEL_INVALID",
                f"panel exists but does not validate: {panel_id}: {invalids[0]}",
            )
        raise ClientCatalogError("PANEL_NOT_FOUND", f"panel not found: {panel_id}")

    def create_panel(self, panel: Mapping[str, Any]) -> dict[str, Any]:
        payload = dict(panel)
        if "qualification_state" in payload:
            payload.pop("qualification_state")
            payload["content_sha256"] = panel_content_sha256(payload)
        normalized = validate_panel_template(payload)
        self._ensure_panel_dirs()
        path = self.panels_dir / (
            f"{normalized['panel_id']}__{normalized['version']}.json".replace("/", "_")
        )
        content = canonical_json(normalized) + b"\n"
        if path.exists():
            current = validate_panel_template(json.loads(path.read_text(encoding="utf-8")))
            if current != normalized:
                raise ClientCatalogError(
                    "PANEL_COLLISION",
                    f"immutable panel collision for {normalized['panel_id']}@{normalized['version']}",
                )
        else:
            path.write_bytes(content)
        return {
            "panel": normalized,
            "created": True,
            "guidance": "Immutable panel stored. resolve_roster before start_research.",
        }

    def adapt_panel(
        self,
        panel_id: str,
        *,
        version: str | None = None,
        adaptations: Mapping[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(adaptations, Mapping) or not adaptations:
            raise ClientCatalogError("INVALID_ADAPTATION", "adaptations must be a non-empty object")
        current = self.get_panel(panel_id, version)["panel"]
        forbidden = {
            "panel_id",
            "content_sha256",
            "qualification_state",
            "schema_version",
            "topology",
        }
        illegal = forbidden.intersection(adaptations)
        if illegal:
            raise ClientCatalogError(
                "INVALID_ADAPTATION",
                f"adaptations cannot set {sorted(illegal)}",
            )
        adapted = deepcopy(current)
        for key, value in adaptations.items():
            adapted[key] = deepcopy(value)
        adapted["version"] = _bump_version(str(current["version"]))
        adapted.pop("qualification_state", None)
        adapted["content_sha256"] = ""
        adapted["content_sha256"] = panel_content_sha256(adapted)
        return self.create_panel(adapted)

    def verify_roster_profile_pins(self, members: list[Mapping[str, Any]]) -> None:
        """Compare each member pin to the catalog."""

        for member in members:
            member_id = str(member.get("member_id") or "")
            profile_id = member.get("profile_id")
            version = member.get("profile_version")
            pinned = member.get("profile_content_sha256")
            if not isinstance(profile_id, str) or not isinstance(version, str):
                continue
            if not isinstance(pinned, str):
                continue
            label = member_id or profile_id
            try:
                actual = str(self.get_profile(profile_id, version)["profile"]["content_sha256"])
            except ClientCatalogError as exc:
                if exc.code == "PROFILE_INVALID":
                    raise
                raise ClientCatalogError(
                    "ROSTER_PROFILE_LOOKUP_FAILED",
                    f"{label} ({profile_id}@{version}): catalog lookup failed "
                    f"(sent profile_content_sha256={pinned}): {exc.message}",
                ) from exc
            if actual != pinned:
                raise ClientCatalogError(
                    "ROSTER_PROFILE_HASH_MISMATCH",
                    f"{label} ({profile_id}@{version}): sent "
                    f"profile_content_sha256={pinned}, catalog has {actual}",
                )

    def _lookup_profile(
        self, profile_id: str, version: str | None = None
    ) -> tuple[dict[str, Any], str]:
        fetched = self.get_profile(profile_id, version)
        return fetched["profile"], str(fetched.get("source") or "")

    def _usage_at_selection(
        self,
        profile: Mapping[str, Any],
        usage_lookup: Callable[[str, str], Mapping[str, Any]] | None,
    ) -> dict[str, Any] | None:
        if usage_lookup is None:
            return None
        return dict(
            usage_lookup(str(profile["profile_id"]), str(profile["version"]))
        )

    @staticmethod
    def _member_usage_rows(roster: Mapping[str, Any]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for item in roster.get("members") or []:
            if not isinstance(item, Mapping):
                continue
            summary = item.get("usage_at_selection")
            if not isinstance(summary, Mapping):
                continue
            row = {
                "member_id": item.get("member_id"),
                "usage_ledger_summary": dict(summary),
                "sharpened": bool(item.get("sharpened")),
            }
            notice = summary.get("notice")
            if isinstance(notice, str) and notice:
                row["notice"] = notice
            rows.append(row)
        return rows

    def resolve_roster(
        self,
        *,
        selecting_client: Mapping[str, Any],
        selection_reason: str,
        panel_id: str | None = None,
        panel_version: str | None = None,
        member_ids: list[str] | None = None,
        members: list[Mapping[str, Any]] | None = None,
        member_focus: list[Mapping[str, Any]] | None = None,
        topology: str | None = None,
        panel_non_substitutability_reason: str | None = None,
        usage_lookup: Callable[[str, str], Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if panel_id == PANEL_ID:
            raise ClientCatalogError(
                "PANEL_NOT_FOUND",
                "finance-library-panel15-legacy-v1 is sealed B1 evidence, not the living library",
            )

        if members is None:
            if panel_id is None:
                raise ClientCatalogError(
                    "ROSTER_INPUT_REQUIRED",
                    "resolve_roster needs panel_id+member_ids or explicit members",
                )
            panel = self.get_panel(panel_id, panel_version)["panel"]
            wanted = list(member_ids) if member_ids is not None else [
                item["member_id"] for item in panel["members"]
            ]
            overrides: dict[str, Mapping[str, Any]] = {}
            for item in member_focus or []:
                if not isinstance(item, Mapping):
                    continue
                member_key = str(item.get("member_id") or "")
                if member_key:
                    overrides[member_key] = item
            resolved_members = []
            for member_id in wanted:
                panel_member = next(
                    (item for item in panel["members"] if item["member_id"] == member_id),
                    None,
                )
                if panel_member is None:
                    raise ClientCatalogError(
                        "PANEL_MEMBER_NOT_FOUND",
                        f"unknown panel member_id: {member_id}",
                    )
                profile, source = self._lookup_profile(
                    panel_member["profile_id"], panel_member["profile_version"]
                )
                if profile["content_sha256"] != panel_member["profile_content_sha256"]:
                    raise ClientCatalogError(
                        "PROFILE_HASH_DRIFT",
                        f"profile hash drift for {member_id}",
                    )
                override = overrides.get(member_id, {})
                focus = override.get("focus")
                if not isinstance(focus, str) or not focus.strip():
                    raise ClientCatalogError(
                        "ROSTER_FOCUS_REQUIRED",
                        f"{member_id}: field focus is required for panel_id resolution",
                    )
                mission = override.get("mission")
                if not isinstance(mission, str) or not mission.strip():
                    mission = profile["mission"]
                queries = override.get("starter_queries")
                if queries is None:
                    queries = list(panel_member["starter_queries"])
                resolved_members.append(
                    seal_roster_member(
                        member_id=member_id,
                        profile=profile,
                        focus=focus,
                        mission=mission,
                        starter_queries=list(queries),
                        catalog_source=source,
                        panel_member=panel_member,
                        usage_at_selection=self._usage_at_selection(
                            profile, usage_lookup
                        ),
                    )
                )
            topo = infer_roster_topology(resolved_members, topology)
            non_sub = None
            if topo == "PANEL":
                non_sub = (
                    panel_non_substitutability_reason
                    or panel["non_substitutability_reason"]
                )
            roster = build_roster(
                roster_id=f"{panel_id}:{sha256_bytes(''.join(wanted).encode())[:12]}",
                topology=topo,
                selecting_client=selecting_client,
                members=resolved_members,
                selection_reason=selection_reason,
                panel_ref={
                    "panel_id": panel["panel_id"],
                    "version": panel["version"],
                    "content_sha256": panel["content_sha256"],
                }
                if topo == "PANEL"
                else None,
                panel_non_substitutability_reason=non_sub,
            )
            return {
                "roster": roster,
                "source": "panel",
                "member_usage": self._member_usage_rows(roster),
            }

        explicit_input = [dict(item) for item in members]
        self.verify_roster_profile_pins(explicit_input)
        sealed_members = []
        for item in explicit_input:
            profile, source = self._lookup_profile(
                str(item.get("profile_id") or ""),
                str(item.get("profile_version") or "") or None,
            )
            sealed_members.append(
                seal_roster_member(
                    member_id=str(item.get("member_id") or profile["profile_id"]),
                    profile=profile,
                    focus=str(item.get("focus") or ""),
                    mission=str(item.get("mission") or profile["mission"]),
                    starter_queries=list(item.get("starter_queries") or []),
                    catalog_source=source,
                    usage_at_selection=self._usage_at_selection(
                        profile, usage_lookup
                    ),
                )
            )
        topo = infer_roster_topology(sealed_members, topology)
        roster = build_roster(
            roster_id=f"explicit:{sha256_bytes(canonical_json(sealed_members))[:12]}",
            topology=topo,
            selecting_client=selecting_client,
            members=sealed_members,
            selection_reason=selection_reason,
            panel_non_substitutability_reason=panel_non_substitutability_reason,
        )
        sealed = validate_roster(roster)
        return {
            "roster": sealed,
            "source": "explicit",
            "member_usage": self._member_usage_rows(sealed),
        }

    def _wrap_preset_error(self, exc: TeamPresetError) -> ClientCatalogError:
        return ClientCatalogError(exc.code, exc.message)

    def _load_preset_file(
        self, path: Path
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            return None, None, str(exc)
        if not isinstance(raw, dict):
            return None, None, "team preset must be an object"
        try:
            return validate_team_preset(raw), raw, None
        except TeamPresetError as exc:
            return None, raw, exc.message

    @staticmethod
    def _preset_stem_identity(path: Path) -> tuple[str | None, str | None]:
        stem = path.stem
        if "__" in stem:
            preset_id, version = stem.rsplit("__", 1)
            return preset_id, version
        return stem, None

    def list_presets(self) -> dict[str, Any]:
        presets: list[dict[str, Any]] = []
        dropped: list[dict[str, str]] = []
        if self.presets_dir.is_dir():
            for path in sorted(self.presets_dir.glob("*.json")):
                preset, raw, error = self._load_preset_file(path)
                if error is not None:
                    identity = path.name
                    if isinstance(raw, dict) and raw.get("preset_id"):
                        identity = str(raw["preset_id"])
                    else:
                        stem_id, _ = self._preset_stem_identity(path)
                        if stem_id:
                            identity = stem_id
                    dropped.append({"id": identity, "reason": error})
                    continue
                if preset is not None:
                    presets.append(preset)
        shipped, shipped_dropped = load_shipped_presets()
        dropped.extend(shipped_dropped)
        by_key = {(row["preset_id"], row["version"]): row for row in shipped}
        by_key.update({(row["preset_id"], row["version"]): row for row in presets})
        rows = sorted(by_key.values(), key=lambda row: (row["preset_id"], row["version"]))
        published: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["use_when"] = preset_use_when(row)
            published.append(item)
        return {
            "presets": published,
            "count": len(published),
            "guidance": (
                "Use start_research(preset=...) or research-swarm start --preset; "
                "the preset expands to roster.v2 and a full request at intake."
            ),
            "dropped": dropped,
        }

    def get_preset(self, preset_id: str, version: str | None = None) -> dict[str, Any]:
        matches: list[tuple[str, dict[str, Any]]] = []
        invalids: list[str] = []
        if self.presets_dir.is_dir():
            for path in sorted(self.presets_dir.glob("*.json")):
                preset, raw, error = self._load_preset_file(path)
                if error is not None:
                    candidate_id = None
                    candidate_version = None
                    if isinstance(raw, dict):
                        if isinstance(raw.get("preset_id"), str):
                            candidate_id = raw["preset_id"]
                        if isinstance(raw.get("version"), str):
                            candidate_version = raw["version"]
                    if candidate_id is None:
                        candidate_id, candidate_version = self._preset_stem_identity(path)
                    if candidate_id != preset_id:
                        continue
                    if (
                        version is not None
                        and candidate_version is not None
                        and candidate_version != version
                    ):
                        continue
                    invalids.append(error)
                    continue
                if preset is None or preset["preset_id"] != preset_id:
                    continue
                if version is not None and preset["version"] != version:
                    continue
                matches.append(("registry", preset))
        if not matches:
            for preset in load_shipped_presets()[0]:
                if preset["preset_id"] != preset_id:
                    continue
                if version is not None and preset["version"] != version:
                    continue
                matches.append(("shipped", preset))
        if matches:
            matches.sort(key=lambda item: item[1]["version"], reverse=True)
            source, preset = matches[0]
            return {"preset": preset, "source": source}
        if invalids:
            raise ClientCatalogError(
                "PRESET_INVALID",
                f"preset exists but does not validate: {preset_id}: {invalids[0]}",
            )
        raise ClientCatalogError("PRESET_NOT_FOUND", f"preset not found: {preset_id}")

    def create_preset(self, preset: Mapping[str, Any]) -> dict[str, Any]:
        try:
            normalized = validate_team_preset(dict(preset))
        except TeamPresetError as exc:
            raise self._wrap_preset_error(exc) from exc
        self._ensure_preset_dirs()
        path = self.presets_dir / (
            f"{normalized['preset_id']}__{normalized['version']}.json".replace("/", "_")
        )
        content = canonical_json(normalized) + b"\n"
        if path.exists():
            try:
                current = validate_team_preset(json.loads(path.read_text(encoding="utf-8")))
            except TeamPresetError as exc:
                raise self._wrap_preset_error(exc) from exc
            if current != normalized:
                raise ClientCatalogError(
                    "PRESET_COLLISION",
                    f"immutable preset collision for {normalized['preset_id']}@{normalized['version']}",
                )
        else:
            path.write_bytes(content)
        return {
            "preset": normalized,
            "created": True,
            "guidance": "Immutable preset stored. start_research(preset=...) expands it at intake.",
        }

    def adapt_preset(
        self,
        preset_id: str,
        *,
        version: str | None = None,
        adaptations: Mapping[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(adaptations, Mapping) or not adaptations:
            raise ClientCatalogError("INVALID_ADAPTATION", "adaptations must be a non-empty object")
        current = self.get_preset(preset_id, version)["preset"]
        forbidden = {
            "preset_id",
            "content_sha256",
            "schema_version",
            "topology",
        }
        illegal = forbidden.intersection(adaptations)
        if illegal:
            raise ClientCatalogError(
                "INVALID_ADAPTATION",
                f"adaptations cannot set {sorted(illegal)}",
            )
        adapted = deepcopy(current)
        for key, value in adaptations.items():
            adapted[key] = deepcopy(value)
        adapted["version"] = _bump_version(str(current["version"]))
        adapted["content_sha256"] = ""
        adapted["content_sha256"] = preset_content_sha256(adapted)
        return self.create_preset(adapted)

    def ensure_preset_profiles(self, preset_id: str) -> None:
        """Register shipped preset profiles into the live registry on first use."""

        for snapshot in load_shipped_profiles(preset_id):
            try:
                self.create_profile(snapshot)
            except ClientCatalogError as exc:
                if exc.code not in {"PROFILE_STORE_ERROR", "INVALID_PROFILE"}:
                    raise
                message = exc.message.lower()
                if "collision" in message:
                    continue
                raise

    def expand_preset(
        self,
        preset_id: str,
        *,
        question: str,
        version: str | None = None,
        request: Mapping[str, Any] | None = None,
        owner_inputs: Mapping[str, str] | None = None,
        per_case: bool = False,
        selecting_client: Mapping[str, Any] | None = None,
        selection_reason: str | None = None,
    ) -> dict[str, Any]:
        fetched = self.get_preset(preset_id, version)
        preset = fetched["preset"]
        self.ensure_preset_profiles(str(preset["preset_id"]))
        incoming = dict(request or {})
        skeleton = dict(preset["request_skeleton"])
        constraints, owner_context, missing = apply_owner_inputs(
            skeleton_constraints=list(skeleton.get("constraints") or []),
            owner_input_specs=list(preset["owner_inputs"]),
            owner_inputs=owner_inputs,
            existing_owner_context=list(incoming.get("owner_context") or [])
            if isinstance(incoming.get("owner_context"), list)
            else [],
            per_case=per_case,
        )
        extra_constraints = incoming.get("constraints")
        if isinstance(extra_constraints, list):
            constraints.extend(str(item) for item in extra_constraints if isinstance(item, str))
        merged: dict[str, Any] = dict(skeleton)
        merged["question"] = question if question.strip() else str(incoming.get("question") or "")
        if not str(merged.get("question") or "").strip():
            raise ClientCatalogError("INVALID_REQUEST", "preset expansion needs a question")
        if incoming.get("deliverable"):
            merged["deliverable"] = incoming["deliverable"]
        # Preset defaults cannot authorize a larger ceiling than the caller's.
        if incoming.get("usage_budget") is not None:
            merged["usage_budget"] = incoming["usage_budget"]
        merged["constraints"] = constraints
        merged["owner_context"] = owner_context
        merged["mode"] = skeleton.get("mode") or "PANEL"
        if incoming.get("visibility"):
            merged["visibility"] = incoming["visibility"]
        if incoming.get("seed_urls"):
            merged["seed_urls"] = incoming["seed_urls"]
        if incoming.get("local_sources"):
            merged["local_sources"] = incoming["local_sources"]
        if incoming.get("social_scope"):
            merged["social_scope"] = incoming["social_scope"]
        if incoming.get("time_window"):
            merged["time_window"] = incoming["time_window"]
        if incoming.get("retrieval"):
            merged["retrieval"] = incoming["retrieval"]
        if "search_plan" in incoming:
            merged["search_plan"] = incoming["search_plan"]
        merged["preset"] = {
            "preset_id": preset["preset_id"],
            "version": preset["version"],
            "content_sha256": preset["content_sha256"],
        }
        merged["schema_version"] = "research-request.v1.2"
        client = dict(
            selecting_client
            or {"client_kind": "CLI", "client_name": "research-swarm"}
        )
        members = [
            {
                "member_id": item["member_id"],
                "profile_id": item["profile_id"],
                "profile_version": item["profile_version"],
                "profile_content_sha256": item["profile_content_sha256"],
                "mission": item["mission"],
                "focus": item["focus"],
                "starter_queries": merge_starter_queries(
                    resolve_starter_placeholders(
                        list(item["starter_queries"]),
                        question=str(merged.get("question") or ""),
                        owner_inputs=owner_inputs,
                    ),
                    str(merged.get("question") or ""),
                    market_seeds=str(preset.get("preset_id") or "") == "everyday-decision",
                ),
            }
            for item in preset["members"]
        ]
        resolved = self.resolve_roster(
            selecting_client=client,
            selection_reason=selection_reason
            or (
                f"Expanded from team preset {preset['preset_id']}@{preset['version']}"
            ),
            members=members,
            topology=str(preset["topology"]),
            panel_non_substitutability_reason=str(preset["non_substitutability_reason"]),
        )
        return {
            "request": merged,
            "roster": resolved["roster"],
            "preset": preset,
            "source": fetched["source"],
            "missing_owner_inputs": missing,
            "per_case": per_case,
        }
