"""Upgrade an OSI v0.1.1 file to the Apache Ossie format tycoon writes now (gh-535).

v0.1.1 nested the model in a ``semantic_model:`` list and carried vendor data
as ``custom_extensions`` whose ``data`` was a JSON string. Ossie puts the one
model at the document root and calls them ``nonportable_extensions``, with
``data`` as an object. Everything else a v0.1.1 model holds, hand-written
metrics and relationships included, is valid Ossie as it stands. The
top-level ``dialects`` and ``vendors`` lists of v0.1.1 only declared
enumerations and have no Ossie counterpart, so they are dropped.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from tycoon.scaffolding.osi_generator import OSI_VERSION, SENTINEL_LINE, _has_sentinel

LEGACY_OSI_VERSION = "0.1.1"
UPGRADE_COMMAND = "tycoon semantics scaffold"


class OsiUpgradeError(ValueError):
    """The file can't be upgraded without losing or guessing at content."""


@dataclass(frozen=True)
class UpgradeResult:
    path: Path
    comments_dropped: int


def is_legacy_osi(body: object) -> bool:
    """Whether a parsed OSI document is in the v0.1.1 shape."""
    return isinstance(body, dict) and ("semantic_model" in body or body.get("version") == LEGACY_OSI_VERSION)


def legacy_message(path: Path) -> str:
    """What ``doctor`` says about a v0.1.1 file instead of listing schema errors."""
    return (
        f"{path} is in the OSI {LEGACY_OSI_VERSION} format, which Ossie {OSI_VERSION} tools reject. "
        f"Run `{UPGRADE_COMMAND}` to upgrade it in place; hand-written metrics and relationships are kept."
    )


def upgrade_osi_document(body: dict[str, Any]) -> dict[str, Any]:
    """The Ossie form of a v0.1.1 document. Raises ``OsiUpgradeError`` when it can't be done safely."""
    models = body.get("semantic_model")
    if not isinstance(models, list) or len(models) != 1 or not isinstance(models[0], dict):
        count = len(models) if isinstance(models, list) else 0
        raise OsiUpgradeError(
            f"the file holds {count} semantic models and an Ossie document holds exactly one. "
            "Split it into one file per model, then run the upgrade on each."
        )
    model = {key: value for key, value in models[0].items() if key != "version"}
    return _convert_extensions({"version": OSI_VERSION, **model}, "<root>")


def _convert_extensions(node: Any, where: str) -> Any:
    if isinstance(node, list):
        return [_convert_extensions(item, f"{where}/{i}") for i, item in enumerate(node)]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key == "custom_extensions":
            out["nonportable_extensions"] = [
                _nonportable(ext, f"{where}/custom_extensions/{i}") for i, ext in enumerate(value or [])
            ]
        else:
            out[key] = _convert_extensions(value, f"{where}/{key}")
    return out


def _nonportable(ext: Any, where: str) -> dict[str, Any]:
    if not isinstance(ext, dict) or "vendor_name" not in ext:
        raise OsiUpgradeError(f"{where} has no vendor_name, so it can't become a nonportable extension.")
    data = ext.get("data")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError as exc:
            raise OsiUpgradeError(f"{where}/data is not valid JSON ({exc.msg}).") from exc
    if not isinstance(data, dict):
        raise OsiUpgradeError(f"{where}/data must be a JSON object to become a nonportable extension.")
    return {"vendor_name": ext["vendor_name"], "data": data}


def upgrade_osi_file(path: Path) -> UpgradeResult | None:
    """Rewrite a v0.1.1 file at ``path`` in the Ossie format, or return ``None`` when it isn't v0.1.1.

    Nothing is written when ``OsiUpgradeError`` is raised. YAML comments
    can't survive the rewrite, apart from tycoon's own sentinel line, so
    the result counts the ones dropped.
    """
    text = path.read_text()
    body = yaml.safe_load(text)
    if not is_legacy_osi(body):
        return None
    upgraded = upgrade_osi_document(body)
    keep_sentinel = _has_sentinel(path)
    comments = [line for line in text.splitlines() if line.lstrip().startswith("#")]
    dropped = len(comments) - (1 if keep_sentinel else 0)
    header = SENTINEL_LINE + "\n" if keep_sentinel else ""
    path.write_text(header + yaml.dump(upgraded, default_flow_style=False, sort_keys=False))
    return UpgradeResult(path=path, comments_dropped=dropped)
