"""Capture one of three existing CLI operations, then prepare caller-owned handoff.

No arbitrary command runner, direct state access, reviewer launcher or ledger.
Source mutations and transport failures have separate outcomes; neither is retried.
Only a complete Packet is persisted, never the captured response or diagnostics.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

from task_governance_tool import review_handoff_transport as files
from task_governance_tool import session_identity
from task_governance_tool.reviews import ReviewEvidenceError
from task_governance_tool.sqlite_connection import StorageError
from task_governance_tool.task_values import TaskValidationError, reject_private_or_raw_content, validate_task_id
from task_governance_tool.verification_results import (
    VERIFICATION_RESULT_INPUT_LIMIT, decode_verification_result,
)
from task_governance_tool.verification_receipts import VerificationReceiptError

if TYPE_CHECKING:
    from task_governance_tool.delegated_verification_repository import Progress

RESPONSE_LIMIT = 262144
INVENTORY_ENTRY_LIMIT = 20
INVENTORY_BYTE_LIMIT = 4096
COMMANDS = {"target": "review.target.set", "receipt": "verification.receipt.add",
            "recover": "review.prepare"}


def _commit_message(value):
    from .review_finalization_basis import valid_commit_message
    if not valid_commit_message(value):
        files.fail("handoff_invalid_input")
    return value


class _CommitMessageAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            files.fail("handoff_invalid_arguments")
        setattr(namespace, self.dest, _commit_message(values))


def add_parser(commands, name="prepare"):
    parser = commands.add_parser(name, help=("Prepare authorized fixed-target registration, local commit and completion"
        if name == "prepare-finalization" else "Run one explicit Packet-producing CLI operation and prepare handoff"))
    parser.add_argument("--repo", required=True)
    parser.add_argument("--directory", required=name != "prepare-finalization",
                        help="Unused ignored project-relative directory for a new handoff")
    parser.add_argument("--reviewers", type=int, choices=range(1, 9), default=2)
    if name == "prepare-finalization":
        parser.add_argument("--commit-message", action=_CommitMessageAction,
                            help="Single-line subject for a new integrated preparation; retained for recovery")
        parser.add_argument("--reviewer-model", help="Model for the required independent reviews")
        parser.add_argument("--reviewer-effort", choices=("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"))
    actions = parser.add_subparsers(dest="source_operation", required=True)
    if name == "prepare-finalization":
        delegate = actions.add_parser("delegate", help="Retired integrated entry; no effects")
        delegate.add_argument("task_id")
        delegate.add_argument("--launch-reviewers", action="store_true",
                              help="Authorize one dedicated reviewer per issued collected request after verification passes")
        delegate.add_argument("--auto-finalize", action="store_true",
                              help="Delegate the authorized integrated finish and same-parent report after collecting all reviews")
        delegate.add_argument("--reviewer-model", help="Requested model for these worker-launched reviews")
        delegate.add_argument("--reviewer-effort", choices=("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"))
        resume = actions.add_parser("resume", help="Reconcile one previously prepared integrated completion")
        resume.add_argument("task_id")
        resume.add_argument("--target-generation", type=int, required=True)
        resume.add_argument("--continuation-id", help="Exact saved round for a continued review")
    target = actions.add_parser("target")
    target.add_argument("task_id")
    target.add_argument("--kind", required=True, choices=("git_snapshot", "git_commit", "diff_fingerprint", "external_revision"))
    target.add_argument("--revision")
    if name == "prepare-finalization":
        target.add_argument("--rereview-of-generation", type=int,
                            help="Start a fresh independent review of this settled generation's unchanged snapshot")
    receipt = actions.add_parser("receipt")
    receipt.add_argument("task_id")
    receipt.add_argument("--from-stdin", action="store_true")
    for name in ("result", "duration-ms", "scope-coverage", "expected-target-generation"):
        receipt.add_argument("--" + name)
    recover = actions.add_parser("recover")
    recover.add_argument("task_id")
    binding = recover.add_mutually_exclusive_group(required=True)
    binding.add_argument("--expected-binding")
    binding.add_argument("--verification-receipt-id")


def _command(repo, args):
    action = args.source_operation
    task_id = args.task_id
    arguments = {"target": ["review", "target", "set"],
                 "receipt": ["verification", "receipt", "add"],
                 "recover": ["review", "prepare"]}[action] + [task_id]
    names = {"target": ("kind", "revision"), "recover": ("expected_binding", "verification_receipt_id"),
             "receipt": ("result", "duration_ms", "scope_coverage", "expected_target_generation")}[action]
    for name in names:
        value = getattr(args, name, None)
        if value is not None:
            arguments.append("--" + name.replace("_", "-") + "=" + value)
    raw = None
    if action == "receipt" and args.from_stdin:
        if any(getattr(args, name) is not None for name in names):
            files.fail("handoff_invalid_arguments")
        raw = sys.stdin.buffer.read(VERIFICATION_RESULT_INPUT_LIMIT + 1)
        decode_verification_result(raw, task_id=task_id)
        arguments.append("--from-stdin")
    entry = Path(__file__).parent.parent / "taskgov.py"
    if getattr(args, "records_only", False) is True:
        return [sys.executable, "-I", "-S", "-B", str(entry), "--records-only", *arguments, "--repo", str(repo), "--json"], raw
    return [sys.executable, "-B", str(entry), *arguments, "--repo", str(repo), "--json"], raw


def _directory(repo, supplied, *, require_observed_git=False):
    destination = files.relative_path(repo, supplied)
    missing = []
    current = destination
    while True:
        try:
            details = current.lstat()
        except FileNotFoundError:
            missing.append(current)
            current = current.parent
        else:
            files.require_physical(details, directory=True)
            break
    if not missing:
        files.fail("handoff_destination_exists")
    observed = files.observe_parents(current / "unused.json")
    for path in missing:
        files.require_ignored(repo, path.relative_to(repo).as_posix() + "/", require_observed_git=require_observed_git)
    # Check actual future file names too: an ignore negation may differ from its directory.
    return destination, list(reversed(missing)), observed


def _capture(command, raw, started):
    process = subprocess.Popen(command, stdin=subprocess.PIPE if raw is not None else subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False)
    started()
    try:
        if raw is not None:
            process.stdin.write(raw)
            process.stdin.close()
        captured = bytearray()
        oversized = False
        private_capture = len(command) > 2 and Path(command[2]).name == "_review_target_capture.py"
        limit = RESPONSE_LIMIT + (65 if private_capture else 0)
        while True:
            chunk = process.stdout.read(65536)
            if not chunk:
                break
            if len(captured) + len(chunk) > limit:
                oversized = True
            elif not oversized:
                captured.extend(chunk)
        # Drain without retaining excess output; never kill/replay a possibly committed writer.
        return process.wait(), None if oversized else bytes(captured)
    finally:
        process.stdout.close()
        if process.stdin is not None and not process.stdin.closed:
            process.stdin.close()


def _json(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=files.unique_object,
                      parse_constant=lambda value: files.fail("handoff_response_invalid"))


def _messages(value):
    if type(value) is not list:
        files.fail("handoff_response_invalid")
    for row in value:
        if type(row) is not dict or set(row) != {"code", "message"}:
            files.fail("handoff_response_invalid")
        for key in row:
            if type(row[key]) is not str:
                files.fail("handoff_response_invalid")
            reject_private_or_raw_content(key, row[key])
    return value


def _envelope(raw, code, command):
    if not isinstance(raw, bytes):
        files.fail("handoff_response_invalid")
    value = _json(raw)
    if (type(value) is not dict or set(value) != {"ok", "command", "project_id", "data", "warnings", "errors"}
            or type(value["ok"]) is not bool or type(value["data"]) is not dict
            or value["command"] not in ({command} if value["ok"] else {command, "parse"})
            or (value["ok"] and code != 0) or (not value["ok"] and code not in (1, 2))):
        files.fail("handoff_response_invalid")
    _messages(value["warnings"])
    _messages(value["errors"])
    if bool(value["errors"]) == value["ok"]:
        files.fail("handoff_response_invalid")
    return value


def _packet(value, task_id):
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    files.decode_packet(raw, expected_task_id=task_id)
    return raw


def _source(data, args):
    action = args.source_operation
    if action == "recover":
        return {}, {"status": "ready", "packet": data, "errors": []}
    preparation = data["review_preparation"]
    if action == "target":
        task = data["task"]
        source = {"task_id": task["task_id"], "review_target": {
            name: task["review_target_" + name] for name in ("kind", "value", "base_revision", "generation")},
            "verification_route": data["verification_route"], "blocking_code": data["blocking_code"],
            "preparation_binding": preparation["binding"]}
    else:
        receipt = data["receipt"]
        source = {"task_id": receipt["task_id"], "contract_revision": receipt["contract_revision"],
                  "review_target": dict(receipt["source_revision"]), "verification_receipt_id": receipt["verification_receipt_id"],
                  "result": receipt["result"], "scope_coverage": receipt["scope_coverage"]}
        # The existing Receipt projection uses null for an absent non-snapshot
        # base; Packet/Task projections use the empty string for that same fact.
        if source["review_target"]["kind"] != "git_snapshot" and source["review_target"]["base_revision"] is None:
            source["review_target"]["base_revision"] = ""
    if source["task_id"] != args.task_id:
        files.fail("review_target_mismatch")
    files.validate_packet_target(source["review_target"])
    if action == "target":
        route = source["verification_route"]
        if (route not in ("not_required", "runner_pass", "receipt_required", "blocked")
                or (source["blocking_code"] not in {"verification_receipt_blocking", "verification_requirement_unspecified"}
                    if route == "blocked" else source["blocking_code"] is not None)
                or (route in ("not_required", "runner_pass")) != (preparation["status"] in ("ready", "failed"))):
            files.fail("handoff_response_invalid")
    elif ((source["result"] == "pass" and source["scope_coverage"] == "full")
          != (preparation["status"] in ("ready", "failed"))):
        files.fail("handoff_response_invalid")
    return source, preparation


def add_material_parser(commands):
    parser = commands.add_parser("material", help="Read immutable Git review material; no arbitrary Git arguments")
    parser.add_argument("--repo", required=True)
    actions = parser.add_subparsers(dest="material_operation", required=True)
    actions.add_parser("blob").add_argument("object_id")
    actions.add_parser("batch", help="Full blob IDs on stdin, one per line; bounded JSON delivery")
    diff = actions.add_parser("diff")
    diff.add_argument("before")
    diff.add_argument("after")
    for name in ("dependency", "directory"):
        action = actions.add_parser(name)
        action.add_argument("revision")
        action.add_argument("--path", required=True, help="Project-relative path; directory accepts empty root")
    collect = actions.add_parser("collect", help="Bound target bodies/diffs plus selected dependency paths as UTF-8 JSON stdin")
    collect.add_argument("--packet", required=True)
    collect.add_argument("--packet-sha256", required=True)
    collect.add_argument("--selection-sha256")
    for name in ("changes", "inventory"):
        action = actions.add_parser(name, help="Explicit whole-entry list at the fixed Packet target")
        action.add_argument("--packet", required=True)
        action.add_argument("--packet-sha256", required=True)
    for action in actions.choices.values():
        action.add_argument("--start", type=int, default=0, help="Returned next_start: UTF-8 byte offset for text, entry offset for lists/collection")
        if action.prog.split()[-1] not in ("collect", "changes", "inventory"):
            action.add_argument("--content-sha256", help="Returned content digest when continuing a range")


def read_material(repo, args):
    """Serialize a bounded complete response only after immutable reads succeed."""
    if args.material_operation == "collect":
        from task_governance_tool.review_material_collection import collect_material
        result = collect_material(repo, args.packet, args.packet_sha256, sys.stdin.buffer,
                                  start=args.start, selection_sha256=args.selection_sha256,
                                  records_only=args.records_only)
    else:
        from task_governance_tool.review_material_reads import read
        from task_governance_tool.artifact_manifest import ArtifactManifestError
        from task_governance_tool.git_snapshot import GitSnapshotError
        try:
            result = read(repo, args)
        except (ArtifactManifestError, GitSnapshotError) as exc:
            files.fail(exc.code)
    return (1 if result["status"] == "incomplete" else 0) if files.emit_json(result, utf8=True) else 1


def _material_command(repo, operation, *arguments, records_only=False):
    entry = Path(__file__).parent.parent / "review_handoff.py"
    return _shell([sys.executable, "-I", "-S", "-B", str(entry), *(["--records-only"] if records_only else []), "material", "--repo=" + str(repo),
                   operation, *arguments])


def _dependency_inventory(repo, revision, changes, *, start=0):
    """Bounded location hints, not inferred relevance or observed blob content."""
    from task_governance_tool.artifact_manifest import decode_artifact_path
    from task_governance_tool.git_snapshot import stream_tree_entries

    changed = {entry[key] for entry in changes for key in ("old_path", "new_path")
               if entry[key] is not None}
    entries = []
    total = 0
    size = 2
    truncated = False

    def collect(entry):
        nonlocal total, size, truncated
        path = decode_artifact_path(entry.path)
        if path in changed:
            return
        total += 1
        if total <= start:
            return
        row = {"path": path, "mode": entry.mode.decode("ascii"),
               "object_id": entry.object_id.decode("ascii")}
        addition = len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + bool(entries)
        if truncated or len(entries) == INVENTORY_ENTRY_LIMIT or size + addition > INVENTORY_BYTE_LIMIT:
            truncated = True
            return
        entries.append(row)
        size += addition

    stream_tree_entries(repo, revision, object_id_length=len(revision), consume_entry=collect)
    return {"entries": entries, "total": total,
            "returned": len(entries), "truncated": truncated}


def _observe_material(repo, target):
    """Shared exact-target observation; no mutable path is used as source content."""
    from task_governance_tool.artifact_manifest import (
        ArtifactManifestError,
        observe_git_commit_manifest, observe_staged_git_manifest,
    )
    from task_governance_tool.completion import CompletionEvidenceError
    from task_governance_tool.git_snapshot import GitSnapshotError
    if target["kind"] not in ("git_snapshot", "git_commit"):
        files.fail("review_material_requires_supplied")
    try:
        observed = (observe_staged_git_manifest(repo) if target["kind"] == "git_snapshot"
                    else observe_git_commit_manifest(repo, target["value"]))
        if (observed.target_value != target["value"]
                or observed.target_base_revision != target["base_revision"]):
            files.fail("review_target_mismatch")
        return observed
    except (ArtifactManifestError, GitSnapshotError, CompletionEvidenceError) as exc:
        files.fail(exc.code)


def _review_material(repo, target, *, material_details=False, records_only=False):
    """Expose selectors and location hints, never source bodies in the first read."""
    from task_governance_tool.artifact_manifest import (
        ArtifactManifestError, ARTIFACT_MANIFEST_BYTE_LIMIT, build_artifact_entries,
    )
    from task_governance_tool.git_snapshot import GitSnapshotError
    if target["kind"] not in ("git_snapshot", "git_commit"):
        return {"status": "requires_supplied_material", "changes": None,
                "instructions": [
                    "The saved target cannot retrieve diff/external content. Obtain the complete supplied material and evidence binding it to review_target.value from the caller before PASS; do not substitute Git HEAD or worktree files."]}
    observed = _observe_material(repo, target)
    changes = [asdict(entry) for entry in build_artifact_entries(observed.before_leaves, observed.after_leaves)]
    dependency_revision = target["base_revision"] if target["kind"] == "git_snapshot" else target["value"]
    # The existing manifest limit remains a complete-result boundary, not a
    # shortened list that a reviewer might mistake for the whole target.
    if len(json.dumps(changes, ensure_ascii=False).encode("utf-8")) > ARTIFACT_MANIFEST_BYTE_LIMIT:
        files.fail("artifact_manifest_too_large")
    # The placeholder is inside a shell literal; state the host's exact
    # substitution rule rather than asking the reviewer to repair quoting.
    path_quoting = ("When substituting <project-relative-path>, first double each PowerShell single-quote delimiter in the path: U+0027 ('), U+2018 (‘), U+2019 (’), U+201A (‚), U+201B (‛). Use two copies of that same character, never replace a smart quote with ASCII. Keep all other characters unchanged and keep the surrounding command quotes."
                    if os.name == "nt" else
                    "When substituting <project-relative-path>, first replace each single quote (') in the path with the five-character sequence '\"'\"'; keep all other characters unchanged and keep the surrounding command quotes.")
    return {"status": "git_objects_verified", "changes": changes,
            "comparison_base": observed.comparison_base,
            "dependency_revision": dependency_revision,
            "blob_command": _material_command(repo, "blob", "<object_id>", records_only=records_only),
            "blob_batch_command": _material_command(repo, "batch", records_only=records_only),
            "diff_command": _material_command(repo, "diff", "<before_object_id>", "<after_object_id>", records_only=records_only),
            "dependency_command": _material_command(repo, "dependency", dependency_revision, "--path=<project-relative-path>", records_only=records_only),
            "directory_command": _material_command(repo, "directory", dependency_revision, "--path=<project-relative-directory>", records_only=records_only),
            "instructions": ["For individual dependency/directory templates: " + path_quoting]}


def read_for_reviewer(repo, packet_path, *, material_details=False, records_only=False,
                      section="all", start=0, content_sha256=None, packet_sha256=None):
    """Validate saved data, bind exact material, then compare live public context."""
    from task_governance_tool.review_packet import independent_reviewer_view
    path = files.checked_path(repo, packet_path)
    raw = files.read_bounded(path, files.PACKET_LIMIT)
    from hashlib import sha256
    from task_governance_tool.review_delivery import GUIDANCE as DELIVERY_GUIDANCE
    if packet_sha256 is not None and sha256(raw).hexdigest() != packet_sha256:
        files.fail("review_packet_stale")
    material_details = material_details or section in ("material", "workspace")
    packet = files.decode_packet(raw)
    material = _review_material(repo, packet["review_target"], material_details=material_details, records_only=records_only)
    if material["status"] == "git_objects_verified":
        from hashlib import sha256
        command = _material_command(
            repo, "collect", "--packet=" + packet_path, "--packet-sha256=" + sha256(raw).hexdigest(), records_only=records_only)
        placeholder = "<selected dependency paths as JSON array>"
        material["collect_command"] = (
            "$OutputEncoding = [Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)\n@'\n"
            + placeholder + "\n'@ | " + command if os.name == "nt" else
            command + " <<'TASKGOV_MATERIAL_PATHS'\n" + placeholder + "\nTASKGOV_MATERIAL_PATHS")
        reuse_guidance = "Reuse a body already received completely only when its immutable object identity or exact revision/path matches this target's mapping. An ambient filename, summary, prior review or incomplete/unknown delivery is not proof. Omit already-held matching dependencies from collection; use the same text for authority reading and review. Inspect every changed entry and complete diff, then needed before/after context, dependencies and governing sections. Complete before/after file bodies are not a blanket prerequisite; expand to full files when needed. Project reread obligations still apply."
        if not material_details:
            # Keep exact target data and normal collection together.
            # The optional read retains the same full validation; it is not a
            # prerequisite or a second format lookup before an ordinary save.
            for key in ("blob_command", "blob_batch_command", "diff_command",
                        "dependency_command", "directory_command"):
                del material[key]
            entry = Path(__file__).parent.parent / "review_handoff.py"
            material["recovery_command"] = _shell([
                sys.executable, *(["-I", "-S"] if records_only else []), "-B", str(entry), *(["--records-only"] if records_only else []), "read", "--repo=" + str(repo),
                "--packet=" + packet_path, "--material-details"])
        material["changes_command"] = _material_command(repo, "changes", "--packet=" + packet_path,
            "--packet-sha256=" + sha256(raw).hexdigest(), records_only=records_only)
        material["inventory_command"] = _material_command(repo, "inventory", "--packet=" + packet_path,
            "--packet-sha256=" + sha256(raw).hexdigest(), records_only=records_only)
        quoting = material["instructions"][-1] if material_details else None
        material["instructions"] = [
            "collect_command accepts the JSON array of needed dependency paths ([] for none) and supplies changed mappings, bounded bodies and diffs. Confirm the complete change list and every complete diff, including add/delete/rename and mode changes. Whole-file add/delete diffs require their referenced body. Read applicable governing text and follow affected code and dependencies before judgment. Missing unrelated full bodies alone do not block review; missing required context or diffs must be recovered or reported before PASS. Known paths need no inventory. Use fixed IDs/revisions, never ambient HEAD/index/worktree content. Deleted/renamed old paths are absent; unchanged snapshot dependencies use the base commit. Mode 120000 is link text, 160000 needs supplied material.",
            reuse_guidance,
            "changes_command pages every changed entry if the first read or collection is split. Only explicit inventory_command lists unchanged files: at most 20 entries and 4096 compact UTF-8 JSON-array bytes, with remaining/next. Individual recovery instructions never imply inventory retrieval. Use listed commands for missing ranges; batch supplies bounded bodies with per-ID status, directory supplies exact fixed-revision text ranges. Recovery does not repeat successful siblings.",
            DELIVERY_GUIDANCE,
        ]
        if quoting:
            material["instructions"].append(quoting)
    current = validate_live_packet(repo, path, raw, packet, records_only=records_only)
    from task_governance_tool.review_verification import GUIDANCE
    if "verification_evidence" not in current["data"]:
        files.fail("handoff_response_invalid")
    if material["status"] == "git_objects_verified" and not records_only:
        from task_governance_tool.review_workspace import workspace_guidance
        material["verification_workspace"] = workspace_guidance(repo, packet_path, raw, details=material_details)
    view = {**independent_reviewer_view(packet), "review_material": material,
            "verification_evidence": current["data"]["verification_evidence"],
            "verification_guidance": GUIDANCE,
            "context_check": "matched_at_read", "warnings": current["warnings"]}
    from .review_answer_preparation import reviewer_view
    view = reviewer_view(repo, packet_path, raw, packet, view)
    from task_governance_tool.review_read_delivery import bound
    return bound(view, repo, packet_path, raw, section=section, start=start, expected=content_sha256, records_only=records_only)


def validate_live_packet(repo, path, raw, packet, *, records_only=False):
    """Compare one complete saved Packet with the existing public read."""
    # One existing read-only public operation, inside the replacement read;
    # no extra reviewer check/show, new target, Receipt or direct DB access.
    entry = Path(__file__).parent.parent / "taskgov.py"
    command = [sys.executable, "-B", str(entry), "review", "prepare",
               packet["task"]["task_id"], "--repo", str(repo), "--json"]
    if records_only:
        command = [sys.executable, "-I", "-S", "-B", str(entry), "--records-only", *command[3:]]
    code, response = _capture(command, None, lambda: None)
    try:
        current = _envelope(response, code, "review.prepare")
    except (files.HandoffError, ReviewEvidenceError, TaskValidationError,
            ValueError, TypeError, KeyError, RecursionError):
        files.fail("handoff_response_invalid")
    if not current["ok"]:
        files.fail(current["errors"][0]["code"])
    try:
        # Separate public-response structure from identity comparison. Some
        # complete-Packet validators use domain/input errors for malformed
        # nested members; never let these escape the direct workspace caller.
        _packet(current["data"], None)
    except (files.HandoffError, ReviewEvidenceError, TaskValidationError,
            ValueError, TypeError, KeyError, RecursionError):
        files.fail("handoff_response_invalid")
    if current["data"]["task"]["task_id"] != packet["task"]["task_id"]:
        files.fail("review_target_mismatch")
    for key in ("task", "contract", "review_target", "changed_paths_available", "changed_paths",
                "changed_paths_total", "changed_paths_truncated"):
        compared = current["data"][key]
        if key == "contract" and "authority_ref" not in packet[key]:
            # Compare the old saved shape without inventing a reference or
            # changing its bytes/display. Every pre-existing field still matches.
            compared = {name: value for name, value in compared.items() if name != "authority_ref"}
        if compared != packet[key]:
            files.fail("review_packet_stale")
    if current["data"].get("review_session_context") != packet.get("review_session_context"):
        files.fail("review_packet_stale")
    if files.read_bounded(path, files.PACKET_LIMIT) != raw:
        files.fail("handoff_file_changed")
    return current


def _shell(arguments):
    if os.name == "nt":
        escapes = {ord(quote): quote * 2 for quote in "'‘’‚‛"}
        return "& " + " ".join("'" + value.translate(escapes) + "'" for value in arguments)
    return shlex.join(arguments)


def _requests(repo, args, packet_path, *, collected=False, export_packet_digest=None, issued_request_digest=None):
    entry = str(Path(__file__).parent.parent / "review_handoff.py")
    base = [sys.executable, "-B", entry]
    if getattr(args, "records_only", False) is True:
        base = [sys.executable, "-I", "-S", "-B", entry, "--records-only"]
    common = ["--repo=" + str(repo), "--packet=" + packet_path]
    read = _shell([*base, "read", *common])
    guidance = ""
    if export_packet_digest is not None:
        saved_packet = repo / packet_path
        guidance = (
            "\n\nIf the fixed reader or live Git is inaccessible, use these read-only locations directly:"
            f"\nSaved Packet: {saved_packet}\nExpected Packet SHA-256: {export_packet_digest}"
            f"\nOwner-supplied snapshot index (if provided): {saved_packet.parent.parent / 'material.json'}"
            "\nVerify the Packet bytes against this digest. Match the index to its Task, generation and target. "
            "Authenticate the base commit and tree, recompute the stage-0 fingerprint, and verify the complete "
            "changed-path set, diffs and Git blobs, including required governing sections and dependencies. "
            "Report which live checks were inaccessible. A stale or mismatched target, missing required proof "
            "or unreadable material prevents PASS."
        )
    reviewers = []
    paths = [args.directory + f"/review-{index}.json" for index in range(1, args.reviewers + 1)]
    if collected:
        from .review_answer_preparation import answer_request
        request = answer_request(read, args.task_id, material_guidance=guidance)
        if issued_request_digest and guidance:
            # A worker can observe an earlier issuance after an upgrade, even if
            # the Packet file is now unavailable. Only reproduce a bound request.
            if "sha256:" + sha256(request.encode("utf-8")).hexdigest() != issued_request_digest:
                request = answer_request(read, args.task_id)
    for path in paths:
        if collected:
            reviewers.append({"result_path": path, "request": request})
            continue
        save = _shell([*base, "save", *common, "--output=" + path])
        if os.name == "nt":
            invocation = "$OutputEncoding = [Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)\n@'\n<completed original JSON>\n'@ | " + save
        else:
            invocation = save + " <<'TASKGOV_REVIEW_RESULT'\n<completed original JSON>\nTASKGOV_REVIEW_RESULT"
        reviewers.append({"result_path": path, "request": (
            "You are assigned an independent review of the complete exact target under current project authority. "
            "Allow enough output capacity in both execution and outer return for up to 100000 response bytes; token limits are not byte limits. One response per call without batching or echoing. "
            "Run the fixed read below and follow its result_instructions with the supplied material and verification guidance. "
            "Inspect every changed entry and its complete diff, then the affected context, dependencies and governing sections needed for judgment. Complete before/after file bodies are not a blanket prerequisite; follow project mandatory reading rules and expand to full files when needed. Follow explicit section/page/range commands for required content. Recover only missing required fixed-target content; if identity or required recovery cannot be established, report the insufficiency to the caller before judgment."
            + guidance + "\n\nRead command:\n" + read + "\n\nSave command:\n" + invocation
        )})
    from task_governance_tool.setup_feature_config import read_choices
    try:
        choices = read_choices(Path(__file__).absolute().parents[2])[1]
        wait_status = "enabled" if choices.get("review_wait") is True else "disabled"
    except Exception:
        wait_status = "unavailable"
    result = {"status": "ready", "packet_path": packet_path, "review_requests": reviewers,
            "review_wait": {"status": wait_status, "task_id": args.task_id,
                            "wait_tool": "review_wait_wait",
                            "guide": "references/review_wait.md#normal-wait"},
            "submit_command": _shell([*base, "submit", *common, "--", *paths])}
    if collected:
        result.update(answer_protocol="review-answer-v1", answer_collection={
            "tool": "review_answer_collect", "task_id": args.task_id,
            "instructions": "Immediately after dispatch, pass the actual returned /root/... reviewer handles in prepared slot order to review_wait_wait with the original task_id, before any extra child message or ending the dispatching turn. Do not ask reviewers for UUIDs or transcribe them for normal waiting. Wait readiness does not prove answer collection succeeded; retain any answer_collection.unavailable failure, including binding_mismatch/initial_binding_interacted for observed extra contact before initial binding. initial_dispatch_unobserved reports absent initial bindings and no requested dispatch in the complete current parent turn; it permits no resend, rebinding or inferred historical cause. Exact saved bindings remain reusable. When waiting is OFF, unavailable or parent-managed, this separate review_answer_collect tool accepts actual canonical reviewer UUIDs only, not /root/... handles; use only already available actual UUIDs, without contacting children for identity. It binds and attempts collection once without a worker or timer. On later parent-managed continuation, use it only for missing bound answers, then run the retained submit/finalize command. Unavailable or unknown results never authorize replay or invented hook events."})
    return result


def _publication_paths(repo, directory, reviewers, *, require_observed_git=False):
    destination, missing, observed = _directory(repo, directory, require_observed_git=require_observed_git)
    packet_path = directory + "/packet.json"
    result_paths = [directory + f"/review-{index}.json" for index in range(1, reviewers + 1)]
    for path in (packet_path, *result_paths):
        files.require_ignored(repo, path, require_observed_git=require_observed_git)
    return destination, missing, observed, packet_path, result_paths


def _finalization_handoff(repo, task_id, handoff, intent):
    entry = str(Path(__file__).parent.parent / "review_handoff.py")
    handoff["finalization"] = intent
    handoff["finalization_command"] = _shell([
        sys.executable, "-B", entry, "finalize", "--repo=" + str(repo), "--task-id=" + task_id,
        "--target-generation=" + str(intent["target_generation"]), "--check"])
    del handoff["submit_command"]


@contextmanager
def _packet_file_admission(database, packet, packet_proof, runner_attempt_id, *, check_verification=False,
                           runner_selection=None):
    """Keep the validated core read open through the caller's bounded filesystem effect."""
    if database is None:
        yield
        return
    from .review_finalization_subject import read_subject_capture
    from .review_handoff_scope import error_code
    from .review_packet import _read_basis
    from .sqlite_connection import canonical_restore_guard
    from .storage import connect_initialized_readonly

    task_id = packet["task"]["task_id"]
    with ExitStack() as scope:
        try:
            scope.enter_context(canonical_restore_guard(database))
            con = scope.enter_context(closing(connect_initialized_readonly(
                database, operation_local=True, review_task_id=task_id)))
            if packet_proof is not None:
                read_subject_capture(con, database, task_id, packet_proof=packet_proof,
                                     runner_attempt_id=runner_attempt_id)
            else:
                current = _read_basis(database, task_id, connection=con, revalidation=True,
                                      include_verification=check_verification, runner_selection=runner_selection)
                if (current.task != packet["task"] or current.review_target != packet["review_target"]
                        or current.review_session_context != packet.get("review_session_context")
                        or any(current.contract.get(key) != value for key, value in packet["contract"].items())):
                    files.fail("review_packet_stale")
                evidence = packet.get("verification_evidence")
                if check_verification and evidence is not None and any(current.verification_evidence.get(key) != value
                        for key, value in evidence.items() if key != "observed_at"):
                    files.fail("review_packet_stale")
        except Exception as exc:
            if runner_attempt_id is not None:
                raise  # The delegated worker owns transient-read recovery.
            files.fail(error_code(exc))
        yield


def _packet_publication_runner(database, task_id):
    from .storage import connect_initialized_readonly
    from .tasks import read_internal_task
    from .verification_runner_selection import select_current_verification_runner_basis

    with closing(connect_initialized_readonly(database, operation_local=True, review_task_id=task_id)) as connection:
        task = read_internal_task(connection, database.project.project_id, task_id)
    if task is not None and task["status"] != "done" and task.get("review_target_runner_basis_version") == 2:
        return select_current_verification_runner_basis(database, task=task, require_observed_git=True)
    return None


def _publish_packet(repo, args, packet, packet_bytes, publication_paths, caller, *, worker_attempt_id=None,
                    packet_proof=None, worker_target=None, runner_attempt_id=None, **intent_checks):
    """Publish the reviewed physical handoff, original-file locations and effect intent."""
    destination, missing, observed, packet_path, result_paths = publication_paths
    database = worker_target
    if getattr(args, "operation", "prepare") == "prepare-finalization":
        if packet_proof is None:
            files.fail("handoff_response_invalid")
        if worker_target is None:
            _, database = _bind_subject(repo, args, caller, publication_paths, packet["review_target"],
                                        packet_proof=packet_proof)
    from .review_effect_scope import task_effect
    from .review_handoff_scope import error_code, resolve

    if database is None and packet.get("review_session_context", {}).get("execution_id") is not None:
        database = resolve(repo, writing=True).target

    @contextmanager
    def effect(**checks):
        fence = task_effect(database, args.task_id) if database is not None else nullcontext()
        with fence as held, _packet_file_admission(database, packet, packet_proof, runner_attempt_id, **checks):
            files.check_parents(owned)
            yield held

    # Repeat fresh ignore checks outside Task and SQLite admission. Retain only
    # the physical identities that the bounded local writes can check again.
    owned = list(observed)
    require_observed_git = runner_attempt_id is not None
    names = (packet_path, *result_paths)
    ignore_inputs = None

    def next_write(write):
        nonlocal ignore_inputs

        def attempt():
            nonlocal ignore_inputs
            if ignore_inputs is None:
                ignore_inputs = files.ignore_inputs(repo, names)
            return write()

        try:
            return attempt()
        except files.HandoffCheckoutStorageChanged:
            # The permission check failed before this write. Re-observe
            # outside admission, including already created directories.
            ignore_inputs = None
            for path, _, _ in owned[len(observed):]:
                files.require_ignored(repo, path.relative_to(repo).as_posix() + "/", require_observed_git=require_observed_git)
            return attempt()

    def create_directory(path):
        parents = files.observe_parents(path)
        files.require_ignored(repo, path.relative_to(repo).as_posix() + "/", require_observed_git=require_observed_git)
        ignored = files.confirm_ignore_observation(ignore_inputs)
        with effect() as held:
            files.require_current_ignore(ignored)
            files.check_parents(parents)
            if files.path_lexically_exists(path):
                files.fail("handoff_destination_exists")
            if held is not None:
                held.mark(packet["review_target"]["generation"])
            # Windows treats 0700 as a protected DACL, blocking parent grants.
            if os.name == "nt":
                path.mkdir()
            else:
                path.mkdir(mode=0o700)
            details = path.lstat()
            files.require_physical(details, directory=True)
            files.check_parents(parents)
            owned.append((path, details.st_dev, details.st_ino))

    def write_packet():
        parents = files.observe_parents(destination / "packet.json")
        target = files.checked_path(repo, packet_path, require_observed_git=require_observed_git)
        outputs = tuple(files.checked_path(repo, name, require_observed_git=require_observed_git) for name in result_paths)
        runner_selection = (_packet_publication_runner(database, args.task_id)
                            if database is not None and packet_proof is None else None)
        ignored = files.confirm_ignore_observation(ignore_inputs)
        with effect(check_verification=True, runner_selection=runner_selection) as held:
            files.require_current_ignore(ignored)
            files.check_parents(parents)
            if any(files.path_lexically_exists(path) for path in (target, *outputs)):
                files.fail("handoff_destination_exists")
            if held is not None:
                held.mark(packet["review_target"]["generation"])
            files.write_exclusive(target, packet_bytes)
        return target, outputs, parents

    try:
        for path in missing:
            next_write(lambda: create_directory(path))
        target, outputs, parents = next_write(write_packet)
    except StorageError as exc:
        if runner_attempt_id is not None:
            raise
        files.fail(error_code(exc))
    saved = files.read_bounded(target, files.PACKET_LIMIT)
    if saved != packet_bytes or _packet(_json(saved), args.task_id) != packet_bytes:
        files.fail("handoff_file_changed")
    for output in outputs:
        if os.path.lexists(output):
            files.fail("handoff_destination_exists")
    files.check_parents(parents)
    from .review_answer_preparation import selected as answer_selected
    collected = answer_selected(repo, packet)
    if worker_attempt_id is not None and not collected:
        files.fail("handoff_state_unavailable")
    from .review_packet import snapshot_export_packet_digest
    handoff = _requests(repo, args, packet_path, collected=collected,
        export_packet_digest=snapshot_export_packet_digest(packet, sha256(saved).hexdigest()))
    if collected:
        handoff["answer_protocol"] = "review-answer-v1"
    if getattr(args, "operation", "prepare") == "prepare-finalization":
        from task_governance_tool.review_finalization import prepare_intent
        try:
            intent = prepare_intent(repo, packet_path, result_paths, caller,
                                    commit_message=args.commit_message, packet_proof=packet_proof, **intent_checks)
        except Exception as exc:
            from task_governance_tool.review_handoff_scope import error_code as _code
            files.fail(_code(exc))
        # The finalizer owns registration for this intent. Do not present
        # an independent parent-side submission as another normal next step.
        _finalization_handoff(repo, args.task_id, handoff, intent)
    from task_governance_tool.review_preparation import publish_ready
    try:
        collection_requests = tuple(row["request"] for row in handoff["review_requests"]) if collected else ()
        if getattr(args, "operation", "prepare") == "prepare-finalization":
            locator = publish_ready(repo, packet_path, result_paths, caller, route="integrated",
                                    collection_requests=collection_requests, worker_attempt_id=worker_attempt_id,
                                    packet_proof=packet_proof, runner_attempt_id=runner_attempt_id)
        else:
            locator = publish_ready(repo, packet_path, result_paths, caller, route="manual",
                                    collection_requests=collection_requests)
    except Exception as exc:
        from task_governance_tool.review_handoff_scope import error_code as _code
        files.fail(_code(exc))
    if locator is not None:
        handoff["preparation"] = locator
    return handoff


def publish_pass_handoff(repo, offer, *, target, caller, preparation_binding, begin_publication):
    """Publish only the exact Runner-passed offer; never invoke target-set or a reviewer."""
    from . import review_finalization_git as git
    from .review_finalization_capture import capture_packet_proof
    from .review_packet import prepare_review_packet
    from .review_wait_basis import wait_basis

    basis = offer.basis
    if (caller.require() != offer.parent_id or target.project.project_id != basis.project_id
            or target.binding_path_hash != offer.project_path_hash
            or target.binding_generation != offer.project_binding_generation or type(offer.reviewers) is not int
            or not 1 <= offer.reviewers <= 8 or type(preparation_binding) is not str):
        files.fail("review_target_mismatch")
    bound_target = {"kind": "git_snapshot", "value": basis.target_value, "base_revision": basis.target_base_revision,
                    "generation": basis.target_generation}
    expected = offer.handoff_basis()
    current = wait_basis(repo, task_id=basis.task_id)
    if not current["ok"]:
        if current["code"] in {"wait_basis_inactive", "wait_basis_target_required"}:
            files.fail("review_target_mismatch")
        files.fail("handoff_state_unavailable")
    if any(current["basis"].get(k) != v for k, v in expected.items()):
        files.fail("review_target_mismatch")
    if not git.publication_target_matches(repo, offer.branch, snapshot=(basis.target_base_revision, basis.target_value)):
        files.fail("review_target_mismatch")
    with capture_packet_proof() as source:
        packet = prepare_review_packet(target, basis.task_id, expected_binding=preparation_binding, require_observed_git=True)
    raw = _packet(packet, basis.task_id)
    evidence = packet["verification_evidence"]
    if (packet["review_target"] != bound_target or packet["contract"]["revision"] != basis.contract_revision
            or packet.get("review_session_context") != {"version": 1, "project_id": basis.project_id,
                                                        "execution_id": basis.execution_id}):
        files.fail("review_target_mismatch")
    if evidence["source_kind"] != "runner_observation" or evidence["gate"]["satisfied"] is not True:
        files.fail("handoff_state_unavailable")
    paths = _publication_paths(repo, offer.directory, offer.reviewers, require_observed_git=True)
    args = SimpleNamespace(task_id=basis.task_id, directory=offer.directory, reviewers=offer.reviewers,
                           operation="prepare-finalization", commit_message=offer.commit_message)
    if not begin_publication():
        return None
    handoff = _publish_packet(repo, args, packet, raw, paths, caller,
                              expected_basis=expected, expected_branch=offer.branch,
                              worker_target=target, packet_proof=source.proof, runner_attempt_id=offer.attempt_id,
                              worker_attempt_id=offer.attempt_id if offer.worker_review is not None else None)
    preparation = handoff.get("preparation")
    if not preparation or preparation["route"] != "integrated":
        files.fail("handoff_response_invalid")
    return {"preparation_id": preparation["preparation_id"], "packet_digest": sha256(raw).hexdigest()}


def _unstarted_initial_intent(intent):
    return (intent.continuation_id is None and not intent.reviewer_observations and intent.reviewer_blocker is None
            and not intent.originals and not intent.receipt_ids and intent.candidate is None
            and intent.registration == intent.commit == intent.completion == "not_started")


def recovered_preparation_id(offer, intent):
    """The worker and the retained reader refer to the same recovery issuance."""
    identity = sha256(f"handoff-recovery-v1:{offer.attempt_id}:{intent.packet_digest}".encode("ascii")).hexdigest()
    return "tg_review_preparation_" + identity[:16]


@dataclass(frozen=True)
class RetainedAutomaticRegistration:
    progress: Progress


@dataclass(frozen=True)
class RecoveredAutomaticReview:
    original: Progress
    preparation_id: str


def _observe_recovery_plan(repo, root, expected_digest):
    from .review_finalization_git import RecoveryTargetRecheck
    from .verification_runner_plan import (PLAN_BLOB_UTF8_BYTE_LIMIT, PLAN_RELATIVE_PATH, VerificationRunnerPlanError,
        VerificationRunnerPlanGitUnavailable, capture_verification_runner_plan)

    plan = root / PLAN_RELATIVE_PATH

    def identity():
        try:
            details = plan.lstat()
        except FileNotFoundError:
            files.fail("review_packet_stale")
        except OSError:
            files.fail("target_unavailable")
        files.require_physical(details)
        return files.file_identity(details, change_time=True)

    before = identity()
    parents = files.observe_parents(plan)

    def confirm_identity():
        files.check_parents(parents)
        if identity() != before:
            raise RecoveryTargetRecheck()

    try:
        source = capture_verification_runner_plan(repo, root)
    except VerificationRunnerPlanGitUnavailable:
        files.fail("target_unavailable")
    except VerificationRunnerPlanError as error:
        confirm_identity()
        files.fail(error.code)
    confirm_identity()
    if source is None or source.raw_digest != expected_digest:
        files.fail("review_packet_stale")

    def confirm():
        confirm_identity()
        if files.read_bounded(plan, PLAN_BLOB_UTF8_BYTE_LIMIT) != source.raw_blob:
            raise RecoveryTargetRecheck()
        confirm_identity()

    return confirm


def recover_unissued_handoff(finalizer, generation, expected_resume_basis, guard, require_runtime, require_policy):
    """Recover the original unissued preparation, or identify its retained worker."""
    from . import review_finalization_git as git
    from .delegated_verification import (
        _journal, _preparation_refusal, _recovered_journal, _require_recovered_progress, _settled_attention,
    )
    from .review_answer_collection_repository import CollectionRepository, initial_record
    from .review_answer_preparation import selected as answer_selected
    from .review_finalization import resume_basis_digest
    from .review_finalization_capture import capture_packet_proof
    from .review_packet import prepare_review_packet
    from .review_preparation import publish_ready
    from .review_preparation_repository import PreparationRepository
    from .review_wait_basis_repository import observe_preparation_basis
    from .review_wait_runtime.review_wait_repository import RepositoryError, is_repository_contention, review_read
    from .review_effect_scope import review_restore_guard
    from .state_paths import path_lexically_exists
    from .storage import connect_initialized_readonly
    from .verification_runner_git import VerificationRunnerGitUnavailable
    from .verification_runner_service import inspect_delegated_verification

    if finalizer.journal.read_observation().continuation_id is not None:
        return None
    repo, caller, task_id = finalizer.repo, finalizer.caller, finalizer.task_id
    paths, target = finalizer.resolution.paths, finalizer.resolution.target
    parent = caller.require()
    delegation = _journal(paths, parent, task_id, generation)
    recovery_path = paths.delegated_review_recovery_store(parent, task_id, generation)
    if not path_lexically_exists(delegation.path):
        if path_lexically_exists(recovery_path):
            files.fail("handoff_state_unavailable")
        return None
    preparation_store = PreparationRepository(paths.review_preparation_store(parent, task_id, generation))
    try:
        state = delegation.read_observation()
    except RepositoryError as error:
        if is_repository_contention(error):
            raise
        if (not path_lexically_exists(recovery_path)
                and (not preparation_store.is_unissued()
                     or not _unstarted_initial_intent(finalizer.journal.read()))):
            return None  # The ordinary path proves its own prepared sources.
        raise
    if not state.can_recover_unissued_handoff():
        return RetainedAutomaticRegistration(state) if state.auto_finalizing else None
    offer = state.offer
    with finalizer.journal.serial():
        intent = finalizer.journal.read()
        if intent.continuation_id is not None:
            return None
        automatic = state.can_recover_automatic_review()
        worker_attempt = offer.attempt_id if automatic else None
        recovered = _recovered_journal(paths, offer) if automatic else None
        has_recovered_worker = recovered is not None and path_lexically_exists(recovered.path)
        if not has_recovered_worker and not _unstarted_initial_intent(intent):
            return None  # The ordinary finalizer owns a round with downstream state.
        if (resume_basis_digest(intent) != expected_resume_basis
                or any(intent.basis.get(key) != value for key, value in offer.handoff_basis().items())
                or intent.branch != offer.branch or intent.commit_message != offer.commit_message
                or intent.packet_path != offer.directory + "/packet.json"
                or intent.result_paths != tuple(offer.directory + f"/review-{n}.json"
                                                for n in range(1, offer.reviewers + 1))):
            files.fail("review_continuation_conflict")

        def original_handoff():
            with review_read(connect_initialized_readonly(target, operation_local=True, review_task_id=task_id)) as con:
                finalizer.require_unstarted_handoff(intent, con)
            try:
                current = inspect_delegated_verification(target, offer.basis, caller=caller, attempt_id=offer.attempt_id)
            except VerificationRunnerGitUnavailable:
                files.fail("target_unavailable")
            reason = _preparation_refusal(repo, state, current, check_branch=False)
            if reason is not None:
                files.fail(reason)
            path = files.checked_path(repo, intent.packet_path, require_observed_git=True)
            raw = files.read_bounded(path, files.PACKET_LIMIT)
            packet = files.decode_packet(raw)
            if sha256(raw).hexdigest() != intent.packet_digest or _packet(packet, task_id) != raw:
                files.fail("handoff_file_changed")
            with capture_packet_proof() as source:
                latest = prepare_review_packet(target, task_id, expected_binding=state.binding,
                    require_observed_git=True, _runner_selection=current.runner_selection)
            if (source.proof is None
                    or any(packet[key] != latest[key] for key in ("task", "contract", "review_target", "review_session_context"))
                    or {key: value for key, value in packet["verification_evidence"].items() if key != "observed_at"}
                    != {key: value for key, value in latest["verification_evidence"].items() if key != "observed_at"}):
                files.fail("review_packet_stale")
            if not answer_selected(repo, packet):
                files.fail("handoff_state_unavailable")
            args = SimpleNamespace(task_id=task_id, directory=offer.directory, reviewers=offer.reviewers)
            from .review_packet import snapshot_export_packet_digest
            handoff = _requests(repo, args, intent.packet_path, collected=True,
                export_packet_digest=snapshot_export_packet_digest(packet, intent.packet_digest))
            return raw, source.proof, handoff

        def original_outputs_exist():
            return any(path_lexically_exists(files.checked_path(repo, original, require_observed_git=True))
                       for original in intent.result_paths)

        preparation_id = recovered_preparation_id(offer, intent)
        if has_recovered_worker:
            progress = recovered.read_observation()
            _require_recovered_progress(state, progress, preparation_id)
            if _settled_attention(progress) or (intent.registration != "not_started" and not progress.auto_finalizing):
                # Settled answers after a received notice already belong to the parent.
                return None
            return RecoveredAutomaticReview(state, preparation_id)

        observed_git = None

        def observe_git():
            nonlocal observed_git
            if observed_git is None:
                observed_git = git.RecoveryTargetObservation(repo, offer.branch, base=offer.basis.target_base_revision,
                                                             fingerprint=offer.basis.target_value)
            return observed_git.prepare()

        def observe_material_policy():
            confirm_plan = _observe_recovery_plan(repo, Path(target.skill_root), offer.basis.plan_raw_digest)
            saved_policy = require_policy(retain=True)

            def confirm_policy():
                saved_policy()
                confirm_plan()

            def check_policy(*, retain=False):
                confirm_policy()
                if retain:
                    return confirm_policy

            return check_policy

        @contextmanager
        def confirm_current(retained, proof):
            with review_restore_guard(target), review_read(connect_initialized_readonly(
                    target, operation_local=True, review_task_id=task_id)) as con:
                observed = observe_preparation_basis(con, project_id=target.project.project_id, task_id=task_id,
                    caller=caller, packet_proof=proof, runner_attempt_id=offer.attempt_id)
                if retained.basis != observed.basis:
                    files.fail("review_continuation_conflict")
                finalizer.require_unstarted_handoff(intent, con, observed)
                yield

        def ready_handoff(retained, locator, material=None):
            guard()
            require_runtime()
            collection = CollectionRepository(paths.review_answer_collection_store(parent, task_id, generation, preparation_id))
            with collection.serial_snapshot() as (_, slots):
                if preparation_store.read_current(observation=True) != retained:
                    files.fail("review_continuation_conflict")
                if (slots != tuple(initial_record(basis) for basis in retained.collection_bases)
                        or material is None and original_outputs_exist()):
                    return None
                raw, proof, handoff = original_handoff() if material is None else material
                request_digests = tuple("sha256:" + sha256(row["request"].encode("utf-8")).hexdigest()
                                        for row in handoff["review_requests"])
                if tuple(basis["request_digest"] for basis in retained.collection_bases) != request_digests:
                    files.fail("review_continuation_conflict")
                def confirm_ready():
                    material_policy = observe_material_policy()

                    def ready(outputs_exist, confirm_local):
                        if outputs_exist:
                            return None
                        with confirm_current(retained, proof):
                            if confirm_local():
                                return None
                            if automatic:
                                return RecoveredAutomaticReview(state, preparation_id)
                            _finalization_handoff(repo, task_id, handoff,
                                {"status": "prepared", "task_id": task_id, "target_generation": generation})
                            return {**handoff, "preparation": locator}

                    return files.check_recovery_material(repo, intent.packet_path, intent.result_paths, raw,
                        observe_git(), changed_code="handoff_file_changed", require_policy=material_policy, publish=ready)

                return git.retry_recovery_observation(confirm_ready)

        if not preparation_store.is_unissued():
            retained = preparation_store.read_current(observation=True)
            if retained.preparation_id != preparation_id:
                return None  # An existing preparation follows its usual recovery path.
            if (retained.route != "integrated" or retained.worker_attempt_id != worker_attempt
                    or retained.packet_path != intent.packet_path
                    or retained.packet_digest != intent.packet_digest or retained.result_paths != intent.result_paths
                    or retained.finalization_store != finalizer.journal.path.name):
                files.fail("review_continuation_conflict")
            locator = {"preparation_id": preparation_id, "route": "integrated"}
            return ready_handoff(retained, locator)
        material = original_handoff()
        if original_outputs_exist():
            files.fail("handoff_destination_exists")
        guard()

    @contextmanager
    def admit_recovery():
        with finalizer.journal.serial():
            if finalizer.journal.read() != intent:
                files.fail("review_continuation_conflict")
            yield lambda connection, observed: finalizer.require_unstarted_handoff(intent, connection, observed)

    def observe_publication(publish):
        require_runtime()
        material_policy = observe_material_policy()
        return files.check_recovery_material(repo, intent.packet_path, intent.result_paths, raw, observe_git(),
            changed_code="review_continuation_basis_changed", require_policy=material_policy, publish=publish)

    # First publication acquires preparation before finalization. Once ready,
    # the existing finalization lease also fences preparation replacement.
    raw, proof, handoff = material
    requests = tuple(row["request"] for row in handoff["review_requests"])
    locator = publish_ready(repo, intent.packet_path, intent.result_paths, caller, route="integrated",
                            collection_requests=requests, packet_proof=proof,
                            runner_attempt_id=offer.attempt_id, worker_attempt_id=worker_attempt, recovery_id=preparation_id,
                            recovery_admission=admit_recovery, recovery_packet=raw,
                            recovery_observation=observe_publication, recovery_policy=require_policy)
    if locator is None:
        files.fail("handoff_state_unavailable")
    with finalizer.journal.serial():
        if finalizer.journal.read() != intent:
            return None
        retained = preparation_store.read_current(observation=True)
        if retained.preparation_id != preparation_id:
            files.fail("review_continuation_conflict")
        return ready_handoff(retained, locator, material)


def _bind_subject(repo, args, caller, publication_paths, expected=None, *, packet_proof=None):
    from .review_finalization_subject import current_subject, reserve_target_subject
    from .review_handoff_scope import error_code
    packet_path, result_paths = publication_paths[3:]
    try:
        if args.source_operation == "target" and expected is None:
            if args.kind != "git_snapshot" or args.revision is not None:
                files.fail("handoff_invalid_input")
            target, args.capture_digest = reserve_target_subject(repo, args.task_id, caller, args.commit_message,
                                                                 packet_path=packet_path, result_paths=result_paths)
            return target, None
        args.commit_message, target, reference, receipt_digest, database = current_subject(
            repo, args.task_id, caller, supplied=args.commit_message, expected_target=expected,
            packet_path=packet_path, result_paths=result_paths, packet_proof=packet_proof)
        digest = reference if args.source_operation == "target" else receipt_digest
        if getattr(args, "capture_digest", digest) != digest:
            files.fail("review_target_mismatch")
        args.capture_digest = digest
        return target, database
    except Exception as exc:
        files.fail(error_code(exc))


def prepare(repo, args):
    if getattr(args, "operation", "prepare") == "prepare-finalization":
        if args.source_operation not in {"target", "resume"}:
            files.fail("legacy_finalization_entry_retired")
        if args.source_operation == "target" and args.directory is None:
            files.fail("handoff_invalid_arguments")
        from .verification_entry import reserve
        from .git_snapshot import GitSnapshotError
        from .review_finalization_git import FinalizationGitError
        from .review_handoff_scope import ReviewHandoffScopeError, error_code
        from .sqlite_connection import StorageError
        from .state_paths import StatePathError
        from .tasks import TaskRepositoryError
        from .verification_runner_service import VerificationRunnerServiceError
        try:
            return reserve(repo, args, session_identity.capture_caller_identity())
        except (VerificationRunnerServiceError, TaskRepositoryError, StorageError, StatePathError,
                GitSnapshotError, FinalizationGitError, ReviewHandoffScopeError) as exc:
            files.fail(error_code(exc, fallback="handoff_state_unavailable"))
    return _prepare_packet_handoff(repo, args)


def _prepare_packet_handoff(repo, args):
    result = {"ok": False, "command": COMMANDS[args.source_operation], "operation_status": "not_started",
              "source_exit_code": None, "source": None, "warnings": [], "errors": [],
              "handoff": {"status": "unavailable"}}
    try:
        args.task_id = validate_task_id(args.task_id)
        command, raw = _command(repo, args)
        publication_paths = _publication_paths(repo, args.directory, args.reviewers)
        integrated = getattr(args, "operation", "prepare") == "prepare-finalization"
        caller = session_identity.capture_caller_identity()
        bound_target = None
        if integrated and args.source_operation == "target":
            bound_target, _ = _bind_subject(repo, args, caller, publication_paths)
        elif integrated and args.source_operation == "receipt":
            from .verification_receipts import normalize_verification_receipt_input
            if raw is None:
                values = normalize_verification_receipt_input(
                    result=args.result, duration_ms=args.duration_ms, scope_coverage=args.scope_coverage,
                    expected_target_generation=args.expected_target_generation)
                generation = values.expected_target_generation
            else:
                generation = decode_verification_result(raw, task_id=args.task_id)["expected_target_generation"]
            bound_target, _ = _bind_subject(repo, args, caller, publication_paths, {"generation": generation})
        if integrated:
            entry = Path(__file__).parent.parent / "_review_target_capture.py"
            command = [sys.executable, "-B", str(entry), getattr(args, "capture_digest", "-"), *command[3:]]
        code, response = _capture(command, raw, lambda: result.update(operation_status="unknown"))
        packet_proof = None
        if integrated and isinstance(response, bytes):
            body, separator, proof = response.rpartition(b"\x1e")
            if separator and re.fullmatch(b"[0-9a-f]{64}", proof):
                packet_proof, response = proof.decode("ascii"), body
            if len(response) > RESPONSE_LIMIT:
                files.fail("handoff_response_invalid")
        result["source_exit_code"] = code
        envelope = _envelope(response, code, result["command"])
        result.update(operation_status="succeeded" if envelope["ok"] else "failed",
                      warnings=envelope["warnings"], errors=envelope["errors"])
        if not envelope["ok"]:
            # Target-set errors do not report whether T1 or restart cleanup
            # committed. A parser rejection precedes dispatch; other target
            # failures cannot establish no-write from their code or exit value.
            if (args.source_operation == "target" and envelope["command"] != "parse"
                    and not (getattr(args, "records_only", False) is True
                             and [error["code"] for error in envelope["errors"]] == ["runner_execution_requires_authorization"])):
                result["operation_status"] = "unknown"
                result["warnings"] = [*result["warnings"], {
                    "code": "handoff_outcome_unknown",
                    "message": "Source command failed; saved state is unconfirmed. Inspect public state before retry.",
                }]
            return result
        source, preparation = _source(envelope["data"], args)
        result["source"] = source
        if bound_target is not None and source["review_target"] != bound_target:
            files.fail("review_target_mismatch")
        status = preparation["status"]
        if status not in ("ready", "failed", "blocked", "not_applicable"):
            files.fail("handoff_response_invalid")
        errors = _messages(preparation["errors"])
        if status != "ready":
            if preparation["packet"] is not None:
                files.fail("handoff_response_invalid")
            result.update(ok=status == "not_applicable", errors=errors, handoff={"status": status})
            return result
        if errors:
            files.fail("handoff_response_invalid")
        packet = preparation["packet"]
        packet_bytes = _packet(packet, args.task_id)
        if source and (source["review_target"] != packet["review_target"]
                       or source.get("contract_revision", packet["contract"]["revision"]) != packet["contract"]["revision"]):
            files.fail("review_target_mismatch")
        handoff = _publish_packet(repo, args, packet, packet_bytes, publication_paths, caller, packet_proof=packet_proof)
        result.update(ok=True, handoff=handoff)
        return result
    except (files.HandoffError, ReviewEvidenceError, TaskValidationError, VerificationReceiptError) as exc:
        code = exc.code
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, subprocess.SubprocessError):
        code = "handoff_io_or_input_failed"
    except KeyboardInterrupt:
        code = "handoff_outcome_unknown"
    result.update(ok=False, handoff={"status": "failed"}, errors=[{
        "code": code, "message": "Handoff preparation failed; preserve state and residue, inspect the source outcome before retry."
    }])
    return result
