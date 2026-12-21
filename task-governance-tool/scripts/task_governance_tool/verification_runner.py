"""Pure, privacy-bounded verification Runner identities and storage seals."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


RUNNER_CONTRACT_VERSION = 1
RUNNER_IMPLEMENTATION_VERSION = "taskgov-verification-runner/1"
RUNNER_TRIGGER = "review_target_set_v1"
RUNNER_EXECUTABLE_ID = "taskgov_python"
RUNNER_MAX_OUTPUT_BYTES = 1_048_576
RUNNER_PLAN_VERSIONS = frozenset({1, 2})
RUNNER_POLICY_DIGEST = (
    "sha256:8910c1edfd525be0def6a2c3afb65adab11e5a32e9a60ebbf898c175ffd60fa8"
)
RUNNER_POSIX_POLICY_DIGEST = (
    "sha256:37872a1957f5428b3b18014dbb447722731f91aec86e88c324354a72d7fbffa4"
)
RUNNER_EXECUTION_SECONDS = 1_800
RUNNER_CPU_SECONDS = 1_800
RUNNER_CANDIDATE_POLICY_DIGEST = (
    "sha256:ec919b8d9b72ae40f61a72e9abec230e3ebfcb67cb97741881d71d951532d888"
)
RUNNER_CANDIDATE_POSIX_POLICY_DIGEST = (
    "sha256:2f3921567b8eb36ae1bc3a7e5e53d12b7b901c30725d0472bbe9370927534605"
)
RUNNER_CANDIDATE_POLICY_DIGESTS = frozenset({
    RUNNER_CANDIDATE_POLICY_DIGEST, RUNNER_CANDIDATE_POSIX_POLICY_DIGEST,
})
RUNNER_POSIX_POLICY_DIGESTS = frozenset({RUNNER_POSIX_POLICY_DIGEST, RUNNER_CANDIDATE_POSIX_POLICY_DIGEST})
RUNNER_POLICY_DIGESTS = RUNNER_CANDIDATE_POLICY_DIGESTS | {RUNNER_POLICY_DIGEST, RUNNER_POSIX_POLICY_DIGEST}

RESOLUTION_DIGEST_DOMAIN = b"taskgov-verification-runner-resolution-v1\0"
PROCEDURE_RESOLUTION_DOMAIN = b"taskgov-verification-runner-resolution-v2\0"
ATTEMPT_DIGEST_DOMAIN = b"taskgov-verification-runner-attempt-v1\0"
SANDBOX_EVENT_DIGEST_DOMAIN = b"taskgov-verification-runner-sandbox-event-v1\0"
OBSERVATION_DIGEST_DOMAIN = b"taskgov-verification-runner-observation-v1\0"

_LOWER_HEX = frozenset("0123456789abcdef")
_GATE_SELECTION_MODES = frozenset(
    {"stale", "m21_fallback", "runner_observation", "blocking"}
)

_RESOLUTION_DIGEST_KEYS = frozenset(
    {
        "project_id",
        "task_id",
        "contract_revision",
        "authority_snapshot_id",
        "verification_criterion_id",
        "verification_expectation_digest",
        "verification_criterion_digest",
        "target_kind",
        "target_value",
        "target_base_revision",
        "target_generation",
        "target_capture_version",
        "artifact_manifest_id",
        "target_material_digest",
        "plan_state",
        "plan_blob_object_id",
        "plan_raw_digest",
        "plan_id",
        "plan_version",
        "plan_semantic_digest",
        "selected_entry_digest",
        "coverage",
        "step_count",
        "runner_contract_version",
        "runner_implementation_version",
        "runner_implementation_digest",
        "runner_policy_digest",
        "sandbox_provider",
        "sandbox_policy_digest",
        "runtime_digest",
        "gate_eligibility_version",
        "trigger",
        "route",
        "reason",
    }
)
_ATTEMPT_DIGEST_KEYS = frozenset(
    {
        "gate_eligibility_version",
        "target_material_digest",
        "project_id",
        "resolution_id",
        "runner_implementation_digest",
        "sandbox_instance_digest",
        "target_generation",
        "task_id",
    }
)
_SANDBOX_EVENT_DIGEST_KEYS = frozenset(
    {
        "attempt_id",
        "event_kind",
        "project_id",
        "target_generation",
        "task_id",
        "terminal_observation_id",
    }
)
_OBSERVATION_DIGEST_KEYS = frozenset(
    {
        "attempt_id",
        "completed_step_count",
        "complete_plan",
        "cpu_time_ms",
        "duration_ms",
        "failed_step_ordinal",
        "finished_at",
        "gate_eligibility_version",
        "launch_state",
        "outcome",
        "peak_job_memory_bytes",
        "project_id",
        "reason",
        "resolution_id",
        "runner_implementation_digest",
        "started_at",
        "target_generation",
        "task_id",
        "route",
        "total_process_count",
        "total_step_count",
    }
)
_PLAN_FIELDS = (
    "plan_blob_object_id", "plan_raw_digest", "plan_id", "plan_version", "plan_semantic_digest",
)
PROCEDURE_FIELDS = ("procedure_version", "procedure_digest", "binding_digest", "grant_revision")
_RUNNER_OBSERVATION_SOURCE_KEYS = (
    "observation_id",
    "gate_eligibility_version",
    "route",
    "reason",
    "outcome",
    "launch_state",
    "complete_plan",
    "total_step_count",
    "completed_step_count",
    "failed_step_ordinal",
    "started_at",
    "finished_at",
    "duration_ms",
    "cpu_time_ms",
    "peak_job_memory_bytes",
    "total_process_count",
    *_PLAN_FIELDS,
    "runner_implementation_version",
    "runner_implementation_digest",
    "runner_policy_digest",
    "runtime_digest",
    "sanitized_result_digest",
)
_PLAN_SOURCE = frozenset(_RUNNER_OBSERVATION_SOURCE_KEYS)
_PROCEDURE_SOURCE = _PLAN_SOURCE.difference(_PLAN_FIELDS).union(PROCEDURE_FIELDS)


def runner_source_keys(projection: Mapping[str, Any]) -> frozenset[str]:
    return _PROCEDURE_SOURCE if "procedure_version" in projection else _PLAN_SOURCE


class VerificationRunnerModelError(ValueError):
    code = "verification_runner_inconsistent"

    def __init__(self) -> None:
        super().__init__("verification runner state is inconsistent")


def runner_accounting_valid(
    policy_digest: str,
    *,
    outcome: str,
    launch_state: str,
    cpu_time_ms: object,
    peak_job_memory_bytes: object,
    total_process_count: object,
) -> bool:
    """Check measurement shape; each consumer retains its policy admission."""

    accounting = (cpu_time_ms, peak_job_memory_bytes, total_process_count)
    native = policy_digest in RUNNER_POLICY_DIGESTS
    if any(
        value is not None and (
            type(value) is not int or value < 0 or (native and value > 0x7FFFFFFFFFFFFFFF)
        )
        for value in accounting
    ):
        return False
    if launch_state == "no_launch" and any(
        value is not None for value in accounting
    ):
        return False
    if policy_digest in RUNNER_POSIX_POLICY_DIGESTS:
        return (
            peak_job_memory_bytes is None
            and total_process_count is None
            and (outcome != "pass" or cpu_time_ms is not None)
        )
    # Standalone legacy Evidence accepts any well-formed policy digest. Do not
    # relabel that compatibility branch as verified Windows policy identity.
    return (
        sum(value is None for value in accounting) in {0, 3}
        and (outcome != "pass" or cpu_time_ms is not None)
    )


@dataclass(frozen=True)
class VerificationRunnerGateSelection:
    """Private exact-current service decision; never part of public JSON."""

    project_id: str
    task_id: str
    target_generation: int
    mode: str
    verification_runner_observation_id: str | None
    storage_token: tuple[object, ...]

    def __post_init__(self) -> None:
        terminal = self.mode in {
            "m21_fallback",
            "runner_observation",
            "blocking",
        }
        observation_id = self.verification_runner_observation_id
        if (
            type(self.project_id) is not str
            or not self.project_id
            or type(self.task_id) is not str
            or not self.task_id
            or type(self.target_generation) is not int
            or self.target_generation < 1
            or self.mode not in _GATE_SELECTION_MODES
            or type(self.storage_token) is not tuple
            or len(self.storage_token) != 15
            or any(
                value is not None
                and type(value) not in {bool, int, str}
                for value in self.storage_token
            )
            or (
                terminal
                and (
                    type(observation_id) is not str
                    or not observation_id.startswith(
                        "tg_verification_runner_observation_"
                    )
                    or len(observation_id.rsplit("_", 1)[-1]) != 16
                    or any(
                        character not in _LOWER_HEX
                        for character in observation_id.rsplit("_", 1)[-1]
                    )
                )
            )
            or (not terminal and observation_id is not None)
        ):
            raise VerificationRunnerModelError()

    def semantic_value(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "project_id": self.project_id,
            "storage_token": list(self.storage_token),
            "target_generation": self.target_generation,
            "task_id": self.task_id,
            "verification_runner_observation_id": (
                self.verification_runner_observation_id
            ),
        }


def _validate_json_value(value: Any) -> None:
    if value is None or type(value) in {bool, int}:
        return
    if isinstance(value, str):
        value.encode("utf-8", errors="strict")
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _validate_json_value(item)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError
            _validate_json_value(key)
            _validate_json_value(item)
        return
    raise TypeError


def _canonical_json_bytes(value: Any) -> bytes:
    _validate_json_value(value)
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8", errors="strict")


def _domain_digest(domain: bytes, value: Any) -> str:
    return "sha256:" + hashlib.sha256(domain + _canonical_json_bytes(value)).hexdigest()


def _is_labeled_digest(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 71
        and value.startswith("sha256:")
        and all(character in _LOWER_HEX for character in value[7:])
    )


def procedure_provenance_valid(values: Mapping[str, Any]) -> bool:
    """Check the same immutable procedure identity in a resolution or its Reference."""
    revision = values.get("grant_revision")
    return (
        type(values.get("procedure_version")) is int and values["procedure_version"] == 3
        and _is_labeled_digest(values.get("procedure_digest"))
        and _is_labeled_digest(values.get("binding_digest"))
        and type(revision) is str and len(revision) == 32
        and all(character in _LOWER_HEX for character in revision)
        and type(values.get("runner_policy_digest")) is str
        and values["runner_policy_digest"] in RUNNER_CANDIDATE_POLICY_DIGESTS
        and type(values.get("gate_eligibility_version")) is int
        and values["gate_eligibility_version"] == 1
        and "runtime_digest" in values and values["runtime_digest"] is None
    )


def _check_procedure_resolution(values: Mapping[str, Any]) -> None:
    if (not procedure_provenance_valid(values)
            or any(values[field] is not None for field in (*_PLAN_FIELDS, "selected_entry_digest"))):
        raise VerificationRunnerModelError()


def _exact_mapping(values: Mapping[str, Any], keys: frozenset[str]) -> dict[str, Any]:
    if not isinstance(values, Mapping):
        raise VerificationRunnerModelError()
    try:
        copied = dict(values)
        if frozenset(copied) != keys:
            raise VerificationRunnerModelError()
        _canonical_json_bytes(copied)
    except VerificationRunnerModelError:
        raise
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise VerificationRunnerModelError() from exc
    return copied


def resolution_idempotency_digest(values: Mapping[str, Any]) -> str:
    procedure = isinstance(values, Mapping) and values.get("plan_state") == "procedure"
    keys = _RESOLUTION_DIGEST_KEYS.union(PROCEDURE_FIELDS) if procedure else _RESOLUTION_DIGEST_KEYS
    copied = _exact_mapping(values, keys)
    if (
        copied["sandbox_provider"] is not None
        or copied["sandbox_policy_digest"] is not None
        or (
            copied["runtime_digest"] is not None
            and not _is_labeled_digest(copied["runtime_digest"])
        )
    ):
        raise VerificationRunnerModelError()
    if procedure:
        _check_procedure_resolution(copied)
        return _domain_digest(PROCEDURE_RESOLUTION_DOMAIN, copied)
    return _domain_digest(RESOLUTION_DIGEST_DOMAIN, copied)


def verification_runner_attempt_digest(values: Mapping[str, Any]) -> str:
    copied = _exact_mapping(values, _ATTEMPT_DIGEST_KEYS)
    if copied["sandbox_instance_digest"] is not None:
        raise VerificationRunnerModelError()
    return _domain_digest(ATTEMPT_DIGEST_DOMAIN, copied)


def verification_runner_sandbox_event_digest(values: Mapping[str, Any]) -> str:
    copied = _exact_mapping(values, _SANDBOX_EVENT_DIGEST_KEYS)
    if copied["event_kind"] != "attempt_cleanup_succeeded":
        raise VerificationRunnerModelError()
    return _domain_digest(SANDBOX_EVENT_DIGEST_DOMAIN, copied)


def verification_runner_observation_digest(values: Mapping[str, Any]) -> str:
    return _domain_digest(
        OBSERVATION_DIGEST_DOMAIN,
        _exact_mapping(values, _OBSERVATION_DIGEST_KEYS),
    )


def runner_observation_source_projection(
    *,
    observation: Mapping[str, Any],
    resolution: Mapping[str, Any],
) -> dict[str, Any]:
    """Build the exact privacy-bounded Reference source projection."""

    if not isinstance(observation, Mapping) or not isinstance(resolution, Mapping):
        raise VerificationRunnerModelError()
    try:
        if resolution.get("plan_state") == "procedure":
            _check_procedure_resolution(resolution)
            fields = PROCEDURE_FIELDS
        else:
            fields = _PLAN_FIELDS
        source = {
            "observation_id": observation["verification_runner_observation_id"],
            "gate_eligibility_version": observation["gate_eligibility_version"],
            "route": observation["route"],
            "reason": observation["reason"],
            "outcome": observation["outcome"],
            "launch_state": observation["launch_state"],
            "complete_plan": observation["complete_plan"],
            "total_step_count": observation["total_step_count"],
            "completed_step_count": observation["completed_step_count"],
            "failed_step_ordinal": observation["failed_step_ordinal"],
            "started_at": observation["started_at"],
            "finished_at": observation["finished_at"],
            "duration_ms": observation["duration_ms"],
            "cpu_time_ms": observation["cpu_time_ms"],
            "peak_job_memory_bytes": observation["peak_job_memory_bytes"],
            "total_process_count": observation["total_process_count"],
            **{field: resolution[field] for field in fields},
            "runner_implementation_version": resolution[
                "runner_implementation_version"
            ],
            "runner_implementation_digest": observation[
                "runner_implementation_digest"
            ],
            "runner_policy_digest": resolution["runner_policy_digest"],
            "runtime_digest": resolution["runtime_digest"],
            "sanitized_result_digest": observation["sanitized_result_digest"],
        }
        if (
            source.keys() != runner_source_keys(source)
            or (
                source["runtime_digest"] is not None
                and not _is_labeled_digest(source["runtime_digest"])
            )
        ):
            raise VerificationRunnerModelError()
        _canonical_json_bytes(source)
    except VerificationRunnerModelError:
        raise
    except (KeyError, TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise VerificationRunnerModelError() from exc
    return source


def generate_runner_id(kind: str, caller_token: object = None) -> str:
    prefixes = {
        "resolution": "tg_verification_runner_resolution",
        "attempt": "tg_verification_runner_attempt",
        "sandbox_event": "tg_verification_runner_sandbox_event",
        "observation": "tg_verification_runner_observation",
    }
    if (
        type(kind) is not str
        or kind not in prefixes
        or type(caller_token) is not str
        or len(caller_token) != 16
        or any(character not in _LOWER_HEX for character in caller_token)
    ):
        raise VerificationRunnerModelError()
    return f"{prefixes[kind]}_{caller_token}"
