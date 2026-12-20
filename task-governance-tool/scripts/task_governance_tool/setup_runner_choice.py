"""Conditional project Runner grant. Only isolated Setup uses this writer before activation."""

from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
import re
from uuid import uuid4

from . import setup_feature_config as config
from .review_answer_hook_setup import setup_answer_hook, setup_verification_entry_hook
from .verification_runner_plan import VerificationRunnerPlanGitUnavailable, capture_verification_runner_plan
from .verification_runner_plan_publisher import (
    _publish_configuration, capture_runner_plan_authoring_source, runner_plan_mutation_lock,
)


@dataclass(frozen=True)
class RunnerChoice:
    enabled: bool | None
    revision: str | None


class RunnerChoiceUnavailable(ValueError):
    """The choice could not be established. This includes unmigrated Plans."""


def _decode(raw: bytes) -> RunnerChoice:
    value = config.decode(raw)
    if (not isinstance(value, dict) or set(value) != {"version", "enabled", "revision"}
            or type(value["version"]) is not int or value["version"] != 3
            or type(value["enabled"]) is not bool
            or not isinstance(value["revision"], str)
            or not re.fullmatch("[0-9a-f]{32}", value["revision"])):
        raise RunnerChoiceUnavailable("Runner choice unavailable")
    return RunnerChoice(value["enabled"], value["revision"])


def read_runner_choice(repo: Path, skill_root: Path) -> RunnerChoice:
    """Read a fresh grant. Only confirmed absence yields an undecided choice."""
    try:
        source = capture_verification_runner_plan(repo, skill_root)
        return RunnerChoice(None, None) if source is None else _decode(source.raw_blob)
    except VerificationRunnerPlanGitUnavailable as exc:
        raise RunnerChoiceUnavailable("Runner choice unavailable") from exc
    except Exception:
        raise RunnerChoiceUnavailable("Runner choice unavailable") from None


def _select(repo, skill, requested, read_only):
    if requested is None:
        return read_runner_choice(repo, skill), "observed"
    if type(requested) is not bool:
        raise ValueError("Invalid Runner choice")
    source = capture_runner_plan_authoring_source(repo, skill)
    current = RunnerChoice(None, None) if source.raw_blob is None else _decode(source.raw_blob)
    if read_only:
        return current, "preview"
    if current.enabled is requested:
        return current, "unchanged"
    revision = uuid4().hex
    candidate = config.encode({"version": 3, "enabled": requested, "revision": revision})
    _publish_configuration(repo, skill, source, candidate, validate_candidate=_decode)
    return RunnerChoice(requested, revision), "applied"


def _report(row, choice):
    row["effective"] = "on" if choice.enabled else "off"
    if choice.enabled is not None:
        row.update(selection=row["effective"], selection_source="saved")


def setup_runner_choice(repo, skill, result, *, read_only):
    """Report grant and each prerequisite separately, preserving partial hook outcomes."""
    row = result["features"]["runner"]
    requested = row["requested"]
    answer = result["answer_collection_setup"] = config.hook_diagnostic("review_answer")
    entry = result["verification_entry_setup"] = config.hook_diagnostic("verification_entry")
    try:
        with nullcontext() if read_only else runner_plan_mutation_lock(repo, skill):
            choice, row["status"] = _select(repo, skill, requested, read_only)
            _report(row, choice)
            if choice.enabled is None and requested is None:
                result["offer"].append("runner")
                result["runner_guidance"] = (
                    "Recommend setup --runner on for verification commands, review dispatch and waiting, "
                    "answer collection, Git commit and Task completion. Explicit consent required. "
                    "Task, Git and host permissions, connection and trust remain separate.")
            prepare = choice.enabled if requested is None else requested
            for hook, diagnostic in ((setup_answer_hook, answer), (setup_verification_entry_hook, entry)):
                try:
                    hook(repo, enabled=prepare, read_only=read_only, diagnostic=diagnostic)
                except Exception:
                    # Hook readers retain the completed write prefix even if a later write fails.
                    row.update(status="unavailable", error="feature_configuration_unavailable")
    except Exception:
        row.update(status="unavailable", error="feature_configuration_unavailable")
        try:
            _report(row, read_runner_choice(repo, skill))
        except RunnerChoiceUnavailable:
            row.update(selection="unknown", selection_source="unknown", effective="unknown")
