"""Immutable evidence that the native target writer did not request a Runner.

Use the existing opaque 128-hex Manifest reference without changing its schema.
The first digest is a format/domain discriminator, not an integrated binding;
the second binds the entire immutable native Manifest header. Legacy NULL and
migration sentinels cannot establish this positive capture-time observation.
"""

from hashlib import sha256
import json


_DOMAIN = sha256(b"taskgov:manual-target-without-runner:v1").hexdigest()
_HEADER = (
    "artifact_manifest_id", "project_id", "task_id", "state", "object_format",
    "comparison_base", "target_kind", "target_value", "target_base_revision",
    "target_generation", "authority_snapshot_id", "acceptance_criterion_id",
    "verification_criterion_id", "omission_code", "entry_count", "digest", "created_at",
)


def manual_capture_reference(manifest):
    """Called only by the admitted native writer with Runner basis zero."""
    if manifest["state"] != "complete_git" or manifest["target_kind"] != "git_snapshot":
        return None
    header = {key: manifest[key] for key in _HEADER}
    raw = json.dumps(header, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    return _DOMAIN + sha256(raw).hexdigest()


def is_manual_capture(manifest):
    reference = manifest["integrated_subject_reference"]
    return reference is not None and reference == manual_capture_reference(manifest)
