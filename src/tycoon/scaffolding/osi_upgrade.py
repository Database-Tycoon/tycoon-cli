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
import os
import re
import shlex
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from tycoon.scaffolding.osi_generator import OSI_VERSION, has_sentinel

LEGACY_OSI_VERSION = "0.1.1"
REGENERATE_COMMAND = "tycoon semantics scaffold"
UPGRADE_COMMAND = "tycoon semantics upgrade --force"
DOCTOR_COMMAND = "tycoon semantics doctor"

# Keys whose value is opaque to the upgrade: AI context allows any properties,
# and an existing nonportable extension's data belongs to its vendor, so a
# ``custom_extensions`` key inside either is user data, not an OSI extension.
_OPAQUE_KEYS = {"ai_context", "nonportable_extensions"}

# The top-level keys the v0.1.1 schema allows. Anything else next to
# ``semantic_model`` would be dropped by the rewrite, so the upgrade refuses it.
_LEGACY_ROOT_KEYS = {"version", "dialects", "vendors", "semantic_model"}

# A `#` starts a comment only at the start of a line or after whitespace.
_COMMENT_START = re.compile(r"(?<!\S)#")


class OsiUpgradeError(ValueError):
    """The file can't be upgraded without losing or guessing at content."""


@dataclass(frozen=True)
class UpgradePlan:
    """What upgrading a v0.1.1 file would write, and what the rewrite loses."""

    path: Path
    document: dict[str, Any]
    comments_dropped: int

    @property
    def backup_path(self) -> Path:
        return backup_path(self.path)


def backup_path(path: Path) -> Path:
    """Where the upgrade copies the original file before rewriting it."""
    return path.with_name(path.name + ".bak")


def _with_target(command: str, flag: str, target: Path | None) -> str:
    return f"{command} {flag} {shlex.quote(str(target))}" if target is not None else command


def upgrade_command(target: Path | None = None) -> str:
    """The upgrade command for ``target``; ``None`` means the project's default OSI file."""
    return _with_target(UPGRADE_COMMAND, "--path", target)


def regenerate_command(target: Path | None = None) -> str:
    """The scaffold command for ``target``; ``None`` means the project's default OSI file."""
    return _with_target(REGENERATE_COMMAND, "--out", target)


def doctor_command(target: Path | None = None) -> str:
    """The doctor command for ``target``; ``None`` means the project's default OSI file."""
    return _with_target(DOCTOR_COMMAND, "--path", target)


def is_legacy_osi(body: object) -> bool:
    """Whether a parsed OSI document is in the v0.1.1 shape."""
    return isinstance(body, dict) and ("semantic_model" in body or body.get("version") == LEGACY_OSI_VERSION)


def is_legacy_osi_file(path: Path) -> bool:
    """Whether the file at ``path`` parses as a v0.1.1 document. A file that doesn't parse isn't one."""
    try:
        return is_legacy_osi(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return False


def is_hand_owned_legacy(path: Path) -> bool:
    """A v0.1.1 file whose sentinel line was removed, which tycoon rewrites only on request."""
    return not has_sentinel(path) and is_legacy_osi_file(path)


def legacy_message(path: Path) -> str:
    """What ``doctor`` says about a v0.1.1 file instead of listing schema errors.

    The commands name ``path`` explicitly, since the caller may have checked a
    file other than the project's default one.
    """
    prefix = f"{path} is in the OSI {LEGACY_OSI_VERSION} format, which Ossie {OSI_VERSION} tools reject."
    if has_sentinel(path):
        return f"{prefix} Run `{regenerate_command(path)}` to regenerate it in the current format."
    return (
        f"{prefix} Run `{upgrade_command(path)}` to rewrite it in place; hand-written metrics and "
        f"relationships are kept and the original is copied to {backup_path(path).name} first."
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
    extra = sorted(str(key) for key in body if key not in _LEGACY_ROOT_KEYS)
    if extra:
        raise OsiUpgradeError(
            f"the file has {', '.join(extra)} at the top level next to semantic_model, which v0.1.1 doesn't allow. "
            "Move them into the semantic model or remove them, then run the upgrade again."
        )
    model = {key: value for key, value in models[0].items() if key != "version"}
    return _convert_extensions({"version": OSI_VERSION, **model}, "<root>")


def _convert_extensions(node: Any, where: str) -> Any:
    if isinstance(node, list):
        return [_convert_extensions(item, f"{where}/{i}") for i, item in enumerate(node)]
    if not isinstance(node, dict):
        return node
    if "custom_extensions" in node and "nonportable_extensions" in node:
        raise OsiUpgradeError(
            f"{where} has both custom_extensions and nonportable_extensions. "
            "Merge them into one nonportable_extensions list, then run the upgrade again."
        )
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _OPAQUE_KEYS:
            out[key] = value
        elif key == "custom_extensions":
            if value is None:
                value = []
            if not isinstance(value, list):
                raise OsiUpgradeError(f"{where}/custom_extensions must be a list of extensions.")
            out["nonportable_extensions"] = [
                _nonportable(ext, f"{where}/custom_extensions/{i}") for i, ext in enumerate(value)
            ]
        else:
            out[key] = _convert_extensions(value, f"{where}/{key}")
    return out


def _nonportable(ext: Any, where: str) -> dict[str, Any]:
    if not isinstance(ext, dict) or "vendor_name" not in ext:
        raise OsiUpgradeError(f"{where} has no vendor_name, so it can't become a nonportable extension.")
    extra = sorted(str(key) for key in ext if key not in ("vendor_name", "data"))
    if extra:
        raise OsiUpgradeError(
            f"{where} has {', '.join(extra)}, which a v0.1.1 extension doesn't allow and the rewrite would drop. "
            "Move them into its data, then run the upgrade again."
        )
    data = ext.get("data")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError as exc:
            raise OsiUpgradeError(f"{where}/data is not valid JSON ({exc.msg}).") from exc
    if not isinstance(data, dict):
        raise OsiUpgradeError(f"{where}/data must be a JSON object to become a nonportable extension.")
    return {"vendor_name": ext["vendor_name"], "data": data}


def count_comment_lines(text: str) -> int:
    """Lines of ``text`` that carry a YAML comment, inline ones included.

    A ``#`` inside a scalar, such as a quoted string or a ``|`` block, is
    content rather than a comment, so the scanner's scalar spans rule it out.
    """
    spans = [(t.start_mark.index, t.end_mark.index) for t in yaml.scan(text) if isinstance(t, yaml.ScalarToken)]
    lines: set[int] = set()
    for match in _COMMENT_START.finditer(text):
        pos = match.start()
        if not any(start <= pos < end for start, end in spans):
            lines.add(text.count("\n", 0, pos))
    return len(lines)


def plan_upgrade(path: Path) -> UpgradePlan | None:
    """Work out the upgrade of the file at ``path`` without writing anything.

    Returns ``None`` when the file isn't v0.1.1. Raises ``yaml.YAMLError``
    when it doesn't parse and ``OsiUpgradeError`` when it can't be
    converted safely.
    """
    text = path.read_text(encoding="utf-8")
    body = yaml.safe_load(text)
    if not is_legacy_osi(body):
        return None
    return UpgradePlan(path=path, document=upgrade_osi_document(body), comments_dropped=count_comment_lines(text))


def upgrade_osi_file(path: Path) -> UpgradePlan | None:
    """Rewrite a v0.1.1 file at ``path`` in the Ossie format, or return ``None`` when it isn't v0.1.1.

    The original is copied to ``<name>.bak`` first, and an existing backup
    is never overwritten. When an error is raised, the original is unchanged
    and no backup is left behind: the new text goes to a temporary file next
    to it, which replaces the original only once it is fully written. YAML
    comments, the sentinel line included, can't survive the rewrite; the
    plan counts them.
    """
    plan = plan_upgrade(path)
    if plan is None:
        return None
    rewritten = yaml.dump(plan.document, default_flow_style=False, sort_keys=False, allow_unicode=True)
    _copy_to_new_file(path, plan.backup_path)
    try:
        _replace_text(path, rewritten)
    except BaseException:
        plan.backup_path.unlink(missing_ok=True)
        raise
    return plan


def _copy_to_new_file(src: Path, dst: Path) -> None:
    """Copy ``src`` to ``dst``, which must not exist yet. A failed copy removes what it wrote.

    Creating ``dst`` exclusively means two upgrades running at once can't
    both write the backup, so the second can't replace the original's copy
    with the first one's upgraded text.
    """
    try:
        # Created with the original's permissions, so a private file is never readable through its backup.
        handle = os.fdopen(os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, src.stat().st_mode & 0o777), "wb")
    except FileExistsError:
        raise OsiUpgradeError(f"{dst} already exists. Move it away, then run the upgrade again.") from None
    try:
        with handle, open(src, "rb") as source:
            shutil.copyfileobj(source, handle)
        shutil.copystat(src, dst)
    except BaseException:
        dst.unlink(missing_ok=True)
        raise


def _replace_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` so that a failure leaves the old file whole."""
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
