"""Versioned scientific selections and their operation-graph references."""

from __future__ import annotations

import math
from collections.abc import Mapping
from copy import deepcopy
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from ..errors import ProjectFormatError

if TYPE_CHECKING:
    from .project import Project


def valid_selector(kind: str, selector: Any) -> bool:
    """Check a native member selector without loading its source."""
    if not isinstance(selector, dict):
        return False
    if kind.endswith("Dict"):
        return set(selector) == {"key"} and type(selector["key"]) in (str, int)
    keys = {"index"} if kind.endswith("List") else {"row", "col"}
    return set(selector) == keys and all(
        type(value) is int and value >= 0 for value in selector.values()
    )


def selection_revisions(project: Project, source: str, drafts: Mapping[str, Any]):
    """Prepare a complete catalog update; reuse unchanged latest revisions."""
    records = list(project.selections)
    chosen = {}
    if set(drafts) != {"time", "band", "channels"}:
        raise ProjectFormatError("Select a time interval, frequency band and channels")
    for kind, draft in drafts.items():
        if not isinstance(draft, dict) or set(draft) != {"name", "value"}:
            raise ProjectFormatError(f"Invalid {kind} selection")
        previous = next(
            (
                r
                for r in reversed(records)
                if r["source"] == source
                and r["kind"] == kind
                and r["name"] == draft["name"]
            ),
            None,
        )
        if previous and previous["value"] == draft["value"]:
            chosen[kind] = previous
            continue
        record = {
            "id": previous["id"] if previous else str(uuid4()),
            "revision": previous["revision"] + 1 if previous else 1,
            "kind": kind,
            "source": source,
            **deepcopy(draft),
        }
        records.append(record)
        chosen[kind] = record
    validate_selections(project, records)
    return tuple(records), chosen


def validate_selections(project: Project, records) -> None:
    """Validate definitions, revision continuity and frozen graph bindings."""
    sources = {obj.object_id: obj for obj in project.objects}
    by_key = {}
    identities: dict[str, tuple[str, str, str]] = {}
    names: dict[tuple[str, str, str], str] = {}
    for record in records:
        if not isinstance(record, dict) or set(record) != {
            "id",
            "revision",
            "kind",
            "source",
            "name",
            "value",
        }:
            raise ProjectFormatError("Invalid selection record")
        sid, revision = record["id"], record["revision"]
        source, kind, name = record["source"], record["kind"], record["name"]
        if not all(isinstance(x, str) and x.strip() for x in (sid, source, kind, name)):
            raise ProjectFormatError("Invalid selection identity or name")
        ident = (source, kind, name)
        if (
            identities.setdefault(sid, ident) != ident
            or names.setdefault(ident, sid) != sid
        ):
            raise ProjectFormatError("Inconsistent selection identity")
        if (
            type(revision) is not int
            or revision < 1
            or (sid, revision) in by_key
            or (revision > 1 and (sid, revision - 1) not in by_key)
        ):
            raise ProjectFormatError("Invalid selection revision sequence")
        obj = sources.get(source)
        if obj is None or obj.kind not in (
            "TimeSeriesDict",
            "TimeSeriesList",
            "TimeSeriesMatrix",
        ):
            raise ProjectFormatError("Selection requires a multichannel time series")
        value = record["value"]
        if not isinstance(value, list) or len(value) < 2:
            raise ProjectFormatError(f"Invalid {kind} selection")
        if kind in ("time", "band"):
            if (
                len(value) != 2
                or not all(type(x) in (int, float) and math.isfinite(x) for x in value)
                or value[0] > value[1]
                or (kind == "time" and value[0] == value[1])
            ):
                raise ProjectFormatError(f"Invalid {kind} boundaries")
        elif kind == "channels":
            if any(
                not valid_selector(obj.kind, s) or s in value[:i]
                for i, s in enumerate(value)
            ):
                raise ProjectFormatError("Choose distinct main and comparison channels")
            if obj.members and any(
                s not in [m.selector for m in obj.members] for s in value
            ):
                raise ProjectFormatError("Unknown selection member")
        else:
            raise ProjectFormatError(f"Unknown selection kind {kind}")
        by_key[sid, revision] = record

    for op in project.graph.operations:
        if op.operation_id not in ("selection.time", "selection.band"):
            continue
        kind = op.operation_id.split(".")[1]
        for key in (kind, "channels") if kind == "time" else (kind,):
            frozen = op.params.get(key)
            if (
                not isinstance(frozen, dict)
                or not isinstance(frozen.get("id"), str)
                or (
                    type(frozen.get("revision")) is not int
                    or by_key.get((frozen["id"], frozen["revision"])) != frozen
                    or frozen.get("kind") != key
                )
            ):
                raise ProjectFormatError(
                    f"{op.op_id}: unknown or altered {key} revision"
                )
        if kind == "time":
            group = op.params["channels"]
            extraction = project.graph.producer_of(op.inputs.get("self", ""))
            if (
                group["source"] != op.params[kind]["source"]
                or not extraction
                or extraction.operation_id != "data.extract"
                or extraction.inputs.get("self") != group["source"]
                or extraction.params.get("selector") not in group["value"]
            ):
                raise ProjectFormatError(
                    f"{op.op_id}: selection member/source mismatch"
                )
        else:
            parents = project.graph.ancestors(op.inputs.values())
            origins = {
                p.params["time"]["source"]
                for p in parents
                if p.operation_id == "selection.time"
            }
            if origins != {op.params[kind]["source"]}:
                raise ProjectFormatError(f"{op.op_id}: band selection source mismatch")
