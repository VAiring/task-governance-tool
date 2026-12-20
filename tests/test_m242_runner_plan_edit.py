import ast
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = ROOT / "task-governance-tool" / "scripts"
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

from task_governance_tool import verification_runner_plan_edit as edit_module  # noqa: E402
from task_governance_tool.session_identity import capture_caller_identity
from task_governance_tool.review_effect_scope import task_effect_is_held
from task_governance_tool.state_resolver import canonical_state_paths
from task_governance_tool.reviews import (  # noqa: E402
    read_review_target_authority_basis,
)
from task_governance_tool.storage import (  # noqa: E402
    DatabaseTarget,
    ProjectIdentity,
    connect_initialized,
    contract_criterion_digest,
    initialize_uuid_database,
    project_identity,
    verification_expectation_digest,
)
from task_governance_tool.tasks import (  # noqa: E402
    TaskRepositoryError,
    add_task,
)
from task_governance_tool.verification_runner_plan import (  # noqa: E402
    PLAN_VERSION,
    VerificationRunnerPlan,
    VerificationRunnerPlanBasis,
    VerificationRunnerPlanEntry,
    VerificationRunnerPlanError,
    decode_verification_runner_plan,
    encode_verification_runner_plan,
)
from task_governance_tool.verification_runner_plan_authoring import (  # noqa: E402
    decode_runner_plan_draft,
)
from task_governance_tool.verification_runner_plan_publisher import (  # noqa: E402
    CONFIRM_RUNNER_PLAN_SOURCE,
    RUNNER_PLAN_CHANGED_MESSAGE,
    RUNNER_PLAN_UPDATE_FAILED_MESSAGE,
)


CURRENT_VERIFICATION = (
    "python -m unittest -q tests.test_m242_runner_plan_edit"
)
FUTURE_VERIFICATION = CURRENT_VERIFICATION + " --future"
UUID_HEX = "00112233445546778899aabbccddeeff"


def canonical_json_bytes(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def draft_blob(*, argv=None):
    return canonical_json_bytes(
        {
            "version": 1,
            "steps": [
                {
                    "step_id": "focused",
                    "mode": "script",
                    "entrypoint": "tests/test_m242_runner_plan_edit.py",
                    "argv": ["--literal", "value"] if argv is None else argv,
                    "cwd": ".",
                    "timeout_seconds": 30,
                    "cpu_seconds": 30,
                    "memory_mib": 128,
                    "process_limit": 2,
                    "output_byte_limit": 1_048_576,
                }
            ],
        }
    )


def run_git(repo, *arguments):
    result = subprocess.run(
        ["git", "-C", str(repo), *arguments],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        shell=False,
        timeout=10,
    )
    if result.returncode != 0:
        raise AssertionError("local Git fixture command failed")


@dataclass(frozen=True)
class RunnerPlanEditFixture:
    repo: Path
    package: Path
    target: DatabaseTarget
    task_id: str

    @property
    def plan_path(self):
        return self.package / "config" / "verification-runner.json"

    def database_dump(self):
        with closing(sqlite3.connect(self.target.db_path)) as connection:
            return tuple(connection.iterdump())

    def task_row(self):
        with closing(sqlite3.connect(self.target.db_path)) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (self.task_id,),
            ).fetchone()
            if row is None:
                raise AssertionError("fixture Task is missing")
            return dict(row)

    def event_count(self):
        with closing(sqlite3.connect(self.target.db_path)) as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM task_events WHERE task_id = ?",
                (self.task_id,),
            ).fetchone()[0]

    def basis(self):
        with closing(connect_initialized(self.target)) as connection:
            authority = read_review_target_authority_basis(
                connection,
                self.target.project,
                self.task_id,
            )
        if authority.verification_criterion_digest is None:
            raise AssertionError("fixture verification criterion is missing")
        return VerificationRunnerPlanBasis(
            task_id=self.task_id,
            contract_revision=int(
                authority.task["current_contract_revision"]
            ),
            verification_expectation_digest=(
                authority.verification_expectation_digest
            ),
            verification_criterion_digest=(
                authority.verification_criterion_digest
            ),
        )

    def write_exact_plan(self, *, trusted_local=True, basis=None):
        basis = self.basis() if basis is None else basis
        steps = decode_runner_plan_draft(draft_blob()).steps
        plan = VerificationRunnerPlan(
            version=PLAN_VERSION,
            plan_id="focused-plan",
            trusted_local=trusted_local,
            entries=(
                VerificationRunnerPlanEntry(
                    task_id=basis.task_id,
                    contract_revision=basis.contract_revision,
                    verification_expectation_digest=(
                        basis.verification_expectation_digest
                    ),
                    verification_criterion_digest=(
                        basis.verification_criterion_digest
                    ),
                    coverage="full",
                    steps=steps,
                ),
            ),
        )
        self.plan_path.parent.mkdir(parents=True, exist_ok=True)
        raw = encode_verification_runner_plan(plan)
        self.plan_path.write_bytes(raw)
        return raw


@contextmanager
def runner_plan_edit_fixture():
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        repo = (root / "repo").resolve()
        package = (repo / "package").resolve()
        package.mkdir(parents=True)
        run_git(repo, "init", "--quiet")
        (repo / ".gitignore").write_text(
            "/package/config/\n/.taskgov/\n",
            encoding="utf-8",
        )

        observed = project_identity(repo)
        paths = canonical_state_paths(package, repo=repo)
        paths.fixed_root.mkdir(parents=True)
        db_path = paths.database
        unbound = DatabaseTarget(
            project=observed,
            db_path=db_path,
            explicit_db=True,
            skill_root=package,
            canonical_fixed=True,
        )
        initialize_uuid_database(
            unbound,
            project_id_factory=lambda: UUID_HEX,
            clock=lambda: "2026-09-02T00:00:00Z",
        )
        target = replace(
            unbound,
            project=ProjectIdentity(
                project_id=f"tg_project_{UUID_HEX}",
                canonical_repo=observed.canonical_repo,
                canonical_path_hash=observed.canonical_path_hash,
                display_name=observed.display_name,
            ),
            binding_path_hash=observed.canonical_path_hash,
            binding_generation=1,
        )
        with closing(connect_initialized(target)) as connection:
            with connection:
                added = add_task(
                    connection,
                    target.project,
                    database_target=target,
                    title="Runner Plan edit fixture",
                    description="Focused internal coordinator coverage",
                    status="in_progress",
                    review_tier=2,
                    verification=CURRENT_VERIFICATION,
                    contract_scope="Coordinate one Task and Plan action",
                    contract_acceptance="Preserve ordered commit semantics",
                    caller=capture_caller_identity(),
                )
        yield RunnerPlanEditFixture(
            repo=repo,
            package=package,
            target=target,
            task_id=str(added.task["task_id"]),
        )


class TrackingConnection:
    def __init__(self, connection):
        self.connection = connection
        self.closed = False

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def __enter__(self):
        self.connection.__enter__()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return self.connection.__exit__(exc_type, exc_value, traceback)

    def close(self):
        self.closed = True
        self.connection.close()


class RunnerPlanEditTests(unittest.TestCase):
    def test_preflight_projects_only_consumed_public_task(self):
        cases = (
            ({"verification": FUTURE_VERIFICATION}, 1, 0),
            ({"verification_not_required_reason": "No executable work"}, 1, 0),
            ({"priority": "high"}, 0, 0),
            ({"runner_plan_action": "detach"}, 1, 1),
            ({"runner_plan_action": "rebind", "verification": FUTURE_VERIFICATION}, 1, 0),
            ({"contract_scope": "Revise the execution scope", "contract_acceptance": "Keep valid evidence",
              "contract_change_reason": "Exercise a new scope"}, 1, 0),
        )
        for changes, reads, projections in cases:
            with self.subTest(changes=changes), runner_plan_edit_fixture() as fixture:
                changes = dict(changes)
                if changes.get("runner_plan_action") == "rebind":
                    fixture.write_exact_plan()
                if "contract_scope" in changes:
                    changes["contract_authority_ref"] = f"user_instruction:{fixture.task_id}:2"
                with mock.patch.object(edit_module, "read_mutation_basis", wraps=edit_module.read_mutation_basis) as read, \
                        mock.patch.object(edit_module, "row_to_task", wraps=edit_module.row_to_task) as project:
                    result = edit_module.edit_task_with_runner_plan(fixture.target, fixture.task_id,
                        caller=capture_caller_identity(), **changes)
                self.assertEqual(read.call_count, reads)
                self.assertEqual(project.call_count, projections)
                self.assertEqual(result.edit_result.task["task_id"], fixture.task_id)
                if "contract_scope" in changes:
                    with mock.patch.object(edit_module, "read_mutation_basis", wraps=edit_module.read_mutation_basis) as read, \
                            mock.patch.object(edit_module, "row_to_task", wraps=edit_module.row_to_task) as project:
                        replay = edit_module.edit_task_with_runner_plan(fixture.target, fixture.task_id,
                            caller=capture_caller_identity(), **changes)
                    self.assertEqual(replay.task_mutation, "none")
                    self.assertEqual(read.call_count, 1)
                    project.assert_not_called()

    def test_preflight_task_and_owner_changes_are_rejected_in_fresh_writer(self):
        for mode in ("ordinary", "combined", "plan_only"):
            for change, code in (({"priority": "high"}, "invalid_argument"),
                                 ({"status": "ready"}, "task_ownership_changed")):
                with self.subTest(mode=mode, change=change), runner_plan_edit_fixture() as fixture:
                    plan = fixture.write_exact_plan()
                    capture = edit_module._capture_decoded_plan
                    def changed(*args, **kwargs):
                        result = capture(*args, **kwargs)
                        with closing(connect_initialized(fixture.target)) as core, core:
                            edit_module.edit_task(core, fixture.target.project, fixture.task_id,
                                database_target=fixture.target, caller=capture_caller_identity(), **change)
                        return result
                    requested = {} if mode == "plan_only" else {"verification": FUTURE_VERIFICATION}
                    if mode != "ordinary":
                        requested["runner_plan_action"] = "rebind"
                    with mock.patch.object(edit_module, "_capture_decoded_plan", side_effect=changed):
                        self.assert_error_code(code, lambda: edit_module.edit_task_with_runner_plan(
                            fixture.target, fixture.task_id, caller=capture_caller_identity(), **requested))
                    self.assertEqual(fixture.plan_path.read_bytes(), plan)
                    self.assertEqual(fixture.task_row()["verification"], CURRENT_VERIFICATION)

    def assert_error_code(self, code, callback):
        with self.assertRaises(Exception) as raised:
            callback()
        self.assertEqual(getattr(raised.exception, "code", None), code)
        return raised.exception

    def assert_plan_matches_basis(self, fixture, basis):
        plan = decode_verification_runner_plan(fixture.plan_path.read_bytes())
        matches = [
            entry for entry in plan.entries if entry.task_id == fixture.task_id
        ]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].basis(), basis)

    def test_config_only_replace_replay_and_terminal_detach_are_task_write_free(self):
        with runner_plan_edit_fixture() as fixture:
            before = fixture.database_dump()
            first = edit_module.edit_task_with_runner_plan(
                fixture.target,
                fixture.task_id,
                runner_plan_action="replace",
                runner_plan_draft_blob=draft_blob(),
                caller=capture_caller_identity(),
            )

            self.assertEqual(first.task_mutation, "none")
            self.assertEqual(first.edit_result.changed_fields, [])
            self.assertIsNone(first.edit_result.event)
            self.assertEqual(first.runner_plan_update.action, "replace")
            self.assertEqual(first.runner_plan_update.status, "updated")
            self.assertEqual(fixture.database_dump(), before)
            self.assert_plan_matches_basis(fixture, fixture.basis())
            published = fixture.plan_path.read_bytes()

            real_publish = edit_module.publish_verification_runner_plan
            with mock.patch.object(
                edit_module,
                "publish_verification_runner_plan",
                wraps=real_publish,
            ) as publish:
                replay = edit_module.edit_task_with_runner_plan(
                    fixture.target,
                    fixture.task_id,
                    runner_plan_action="replace",
                    runner_plan_draft_blob=draft_blob(),
                    caller=capture_caller_identity(),
                )
            self.assertEqual(replay.task_mutation, "none")
            self.assertEqual(replay.runner_plan_update.status, "unchanged")
            self.assertIs(
                publish.call_args.args[3],
                CONFIRM_RUNNER_PLAN_SOURCE,
            )
            self.assertEqual(fixture.plan_path.read_bytes(), published)
            self.assertEqual(fixture.database_dump(), before)

            cancelled = edit_module.edit_task_with_runner_plan(
                fixture.target,
                fixture.task_id,
                status="cancelled",
                caller=capture_caller_identity(),
            )
            self.assertEqual(cancelled.task_mutation, "committed")
            terminal_database = fixture.database_dump()
            terminal_plan = fixture.plan_path.read_bytes()
            for action, draft in (
                ("replace", draft_blob()),
                ("rebind", None),
            ):
                with self.subTest(terminal_action=action):
                    self.assert_error_code(
                        "invalid_argument",
                        lambda action=action, draft=draft: (
                            edit_module.edit_task_with_runner_plan(
                                fixture.target,
                                fixture.task_id,
                                runner_plan_action=action,
                                runner_plan_draft_blob=draft,
                                caller=capture_caller_identity(),
                            )
                        ),
                    )
                    self.assertEqual(
                        fixture.database_dump(),
                        terminal_database,
                    )
                    self.assertEqual(
                        fixture.plan_path.read_bytes(),
                        terminal_plan,
                    )
            detached = edit_module.edit_task_with_runner_plan(
                fixture.target,
                fixture.task_id,
                runner_plan_action="detach",
                caller=capture_caller_identity(),
            )
            self.assertEqual(detached.task_mutation, "none")
            self.assertEqual(detached.runner_plan_update.status, "updated")
            self.assertEqual(fixture.database_dump(), terminal_database)
            self.assertEqual(
                decode_verification_runner_plan(
                    fixture.plan_path.read_bytes()
                ).entries,
                (),
            )

    def test_cancelled_task_without_plan_keeps_ordinary_verification_edits(self):
        with runner_plan_edit_fixture() as fixture:
            edit_module.edit_task_with_runner_plan(
                fixture.target, fixture.task_id, status="cancelled",
                caller=capture_caller_identity(),
            )
            for declaration in (
                {"verification": FUTURE_VERIFICATION},
                {"verification_not_required_reason": "No executable change remains"},
            ):
                with self.subTest(declaration=declaration):
                    result = edit_module.edit_task_with_runner_plan(
                        fixture.target, fixture.task_id,
                        caller=capture_caller_identity(), **declaration,
                    )
                    self.assertEqual(result.task_mutation, "committed")
                    self.assertIsNone(result.runner_plan_update)
                    self.assertEqual(fixture.task_row()["status"], "cancelled")
                    self.assertFalse(fixture.plan_path.exists())
                    for field, value in declaration.items():
                        self.assertEqual(fixture.task_row()[field], value)

    def test_required_to_waived_requires_plan_disposition_but_reason_only_does_not(self):
        for action in ("detach", "disable"):
            with self.subTest(action=action), runner_plan_edit_fixture() as fixture:
                original = fixture.write_exact_plan()
                before = fixture.database_dump()
                reason = "Declaration fixture without executable changes"
                self.assert_error_code("runner_plan_action_required", lambda:
                    edit_module.edit_task_with_runner_plan(fixture.target, fixture.task_id,
                        verification_not_required_reason=reason, caller=capture_caller_identity()))
                self.assertEqual(fixture.database_dump(), before)
                self.assertEqual(fixture.plan_path.read_bytes(), original)
                result = edit_module.edit_task_with_runner_plan(fixture.target, fixture.task_id,
                    verification_not_required_reason=reason, runner_plan_action=action, caller=capture_caller_identity())
                self.assertEqual(result.task_mutation, "committed")
                self.assertEqual(result.runner_plan_update.status, "updated")
                self.assertEqual(fixture.task_row()["verification"], "")
                self.assertEqual(fixture.task_row()["verification_not_required_reason"], reason)
                plan = decode_verification_runner_plan(fixture.plan_path.read_bytes())
                if action == "detach":
                    self.assertEqual(plan.entries, ())
                else:
                    self.assertFalse(plan.trusted_local)
                plan_before = fixture.plan_path.read_bytes()
                revised = edit_module.edit_task_with_runner_plan(fixture.target, fixture.task_id,
                    verification_not_required_reason="Revised fixture rationale", caller=capture_caller_identity())
                self.assertEqual(revised.task_mutation, "committed")
                self.assertIsNone(revised.runner_plan_update)
                self.assertEqual(fixture.plan_path.read_bytes(), plan_before)

    def test_exact_current_entry_requires_action_but_malformed_plan_does_not_hold_task_edit(self):
        with runner_plan_edit_fixture() as fixture:
            original = fixture.write_exact_plan()
            before = fixture.database_dump()
            error = self.assert_error_code(
                "runner_plan_action_required",
                lambda: edit_module.edit_task_with_runner_plan(
                    fixture.target,
                    fixture.task_id,
                    verification=FUTURE_VERIFICATION,
                    caller=capture_caller_identity(),
                ),
            )
            self.assertEqual(
                str(error),
                edit_module.RUNNER_PLAN_ACTION_REQUIRED_MESSAGE,
            )
            self.assertEqual(fixture.database_dump(), before)
            self.assertEqual(fixture.plan_path.read_bytes(), original)

            malformed = b'{"version":1,"malformed":true}'
            fixture.plan_path.write_bytes(malformed)
            with mock.patch.object(
                edit_module,
                "publish_verification_runner_plan",
            ) as publish:
                result = edit_module.edit_task_with_runner_plan(
                    fixture.target,
                    fixture.task_id,
                    verification=FUTURE_VERIFICATION,
                    caller=capture_caller_identity(),
                )
            self.assertEqual(result.task_mutation, "committed")
            self.assertIsNone(result.runner_plan_update)
            self.assertEqual(
                fixture.task_row()["verification"],
                FUTURE_VERIFICATION,
            )
            self.assertEqual(fixture.plan_path.read_bytes(), malformed)
            publish.assert_not_called()

    def test_combined_boundaries_close_writer_for_updated_and_unchanged(self):
        cases = (
            ("rebind", True, "updated", False),
            ("disable", False, "unchanged", True),
        )
        for action, trusted, expected_status, confirmation_only in cases:
            with self.subTest(action=action), runner_plan_edit_fixture() as fixture:
                original = fixture.write_exact_plan(trusted_local=trusted)
                events_before = fixture.event_count()
                trackers = []
                real_connect = edit_module.connect_initialized
                real_capture = edit_module.capture_runner_plan_authoring_source
                real_publish = edit_module.publish_verification_runner_plan

                def tracked_connect(target, **options):
                    tracked = TrackingConnection(real_connect(target, **options))
                    trackers.append(tracked)
                    return tracked

                def capture(*args, **kwargs):
                    self.assertEqual(len(trackers), 1)
                    self.assertTrue(trackers[0].closed)
                    self.assertFalse(task_effect_is_held())
                    return real_capture(*args, **kwargs)

                def publish(*args, **kwargs):
                    self.assertEqual(len(trackers), 2)
                    self.assertTrue(all(tracked.closed for tracked in trackers))
                    self.assertFalse(task_effect_is_held())
                    self.assertEqual(
                        fixture.task_row()["verification"],
                        FUTURE_VERIFICATION,
                    )
                    self.assertEqual(fixture.event_count(), events_before + 1)
                    if confirmation_only:
                        self.assertIs(args[3], CONFIRM_RUNNER_PLAN_SOURCE)
                    else:
                        self.assertIs(type(args[3]), bytes)
                    return real_publish(*args, **kwargs)

                with (
                    mock.patch.object(
                        edit_module,
                        "connect_initialized",
                        side_effect=tracked_connect,
                    ),
                    mock.patch.object(
                        edit_module,
                        "capture_runner_plan_authoring_source",
                        side_effect=capture,
                    ),
                    mock.patch.object(
                        edit_module,
                        "publish_verification_runner_plan",
                        side_effect=publish,
                    ),
                ):
                    result = edit_module.edit_task_with_runner_plan(
                        fixture.target,
                        fixture.task_id,
                        runner_plan_action=action,
                        verification=FUTURE_VERIFICATION,
                        caller=capture_caller_identity(),
                    )

                self.assertEqual(result.task_mutation, "committed")
                self.assertEqual(
                    result.runner_plan_update.status,
                    expected_status,
                )
                if confirmation_only:
                    self.assertEqual(fixture.plan_path.read_bytes(), original)
                else:
                    self.assert_plan_matches_basis(fixture, fixture.basis())

    def test_plan_actions_revalidate_consumed_task_after_capture(self):
        cases = (
            {},
            {"verification": FUTURE_VERIFICATION},
            {
                "contract_scope": "Revised combined Task scope",
                "contract_acceptance": "Preserve combined admission",
                "contract_change_reason": "Exercise locked Contract admission",
            },
        )
        for changes in cases:
            with self.subTest(changes=changes), runner_plan_edit_fixture() as fixture:
                if "contract_scope" in changes:
                    changes = {**changes, "contract_authority_ref": f"user_instruction:{fixture.task_id}:2"}
                plan_before = fixture.write_exact_plan()
                task_before = fixture.task_row()
                events_before = fixture.event_count()
                real_capture = edit_module._capture_decoded_plan
                snapshots = []

                def capture(*args, **kwargs):
                    captured = real_capture(*args, **kwargs)
                    with closing(sqlite3.connect(fixture.target.db_path)) as connection:
                        connection.execute("PRAGMA ignore_check_constraints=ON")
                        connection.execute(
                            "UPDATE tasks SET priority='invalid' WHERE task_id=?",
                            (fixture.task_id,),
                        )
                        connection.commit()
                    snapshots.append(fixture.database_dump())
                    return captured

                with mock.patch.object(edit_module, "_capture_decoded_plan", side_effect=capture), \
                     mock.patch.object(edit_module, "publish_verification_runner_plan") as publish:
                    self.assert_error_code(
                        "project_state_unreadable",
                        lambda: edit_module.edit_task_with_runner_plan(
                            fixture.target, fixture.task_id,
                            runner_plan_action="rebind", caller=capture_caller_identity(),
                            **changes,
                        ),
                    )
                self.assertEqual(len(snapshots), 1)
                self.assertEqual(fixture.database_dump(), snapshots[0])
                self.assertEqual(fixture.task_row(), {**task_before, "priority": "invalid"})
                self.assertEqual(fixture.event_count(), events_before)
                self.assertEqual(fixture.plan_path.read_bytes(), plan_before)
                publish.assert_not_called()

    def test_plan_actions_reject_invalid_contract_content_at_each_boundary(self):
        # Metadata outside the authority snapshot still belongs to the selected
        # Contract. Exercise all actions, both writers, and both read intervals.
        invalid_values = (
            ("change_reason", b"invalid type"),
            ("change_reason", " noncanonical "),
            ("change_reason", "Authorization: Bearer fixture-secret"),
            ("contract_revision_id", ""),
            ("contract_revision_id", b"invalid type"),
            ("created_at", "not-a-timestamp"),
            ("created_at", b"2026-10-31T00:00:00Z"),
            ("created_at", "2026-02-30T00:00:00Z"),
        )
        changes_by_mode = ({}, {"verification": FUTURE_VERIFICATION})
        for action in ("replace", "rebind", "detach", "disable"):
            for changes in changes_by_mode:
                with self.subTest(action=action, combined=bool(changes)), runner_plan_edit_fixture() as fixture:
                    plan_before = fixture.write_exact_plan()
                    task_before = fixture.task_row()
                    events_before = fixture.event_count()
                    real_capture = edit_module._capture_decoded_plan
                    with closing(sqlite3.connect(fixture.target.db_path)) as connection:
                        connection.row_factory = sqlite3.Row
                        original_contract = dict(connection.execute(
                            "SELECT * FROM task_contract_revisions WHERE task_id=?",
                            (fixture.task_id,),
                        ).fetchone())

                    def set_field(field, value):
                        self.assertIn(field, {"change_reason", "contract_revision_id", "created_at"})
                        with closing(sqlite3.connect(fixture.target.db_path)) as connection:
                            connection.execute(
                                f"UPDATE task_contract_revisions SET {field}=? WHERE task_id=?",
                                (value, fixture.task_id),
                            )
                            connection.commit()

                    for phase in ("preflight", "writer"):
                        for field, invalid in invalid_values:
                            with self.subTest(phase=phase, field=field, invalid_type=type(invalid).__name__):
                                set_field(field, invalid if phase == "preflight" else original_contract[field])
                                snapshots = [fixture.database_dump()]

                                def capture(*args, **kwargs):
                                    captured = real_capture(*args, **kwargs)
                                    set_field(field, invalid)
                                    snapshots[0] = fixture.database_dump()
                                    return captured

                                with mock.patch.object(edit_module, "_capture_decoded_plan", side_effect=capture) as captured, \
                                     mock.patch.object(edit_module, "publish_verification_runner_plan") as publish:
                                    self.assert_error_code(
                                        "internal_error",
                                        lambda: edit_module.edit_task_with_runner_plan(
                                            fixture.target, fixture.task_id,
                                            runner_plan_action=action,
                                            runner_plan_draft_blob=draft_blob() if action == "replace" else None,
                                            caller=capture_caller_identity(), **changes,
                                        ),
                                    )
                                self.assertEqual(captured.call_count, 0 if phase == "preflight" else 1)
                                publish.assert_not_called()
                                self.assertEqual(fixture.database_dump(), snapshots[0])
                                self.assertEqual(fixture.task_row(), task_before)
                                self.assertEqual(fixture.event_count(), events_before)
                                self.assertEqual(fixture.plan_path.read_bytes(), plan_before)
                                set_field(field, original_contract[field])

    def test_plan_actions_ignore_unconsumed_note_history_and_keep_writer_local(self):
        from task_governance_tool import storage, task_ownership, schema_task_event_notes
        for combined in (False, True):
            with self.subTest(combined=combined), runner_plan_edit_fixture() as fixture:
                fixture.write_exact_plan()
                real_capture = edit_module._capture_decoded_plan
                def capture(*args, **kwargs):
                    captured = real_capture(*args, **kwargs)
                    with closing(sqlite3.connect(fixture.target.db_path)) as connection:
                        trigger = connection.execute("SELECT sql FROM sqlite_master "
                            "WHERE name='trg_task_events_note_body_immutable'").fetchone()[0]
                        connection.execute("DROP TRIGGER trg_task_events_note_body_immutable")
                        connection.execute("UPDATE task_events SET note_body='Invalid retained note' "
                            "WHERE task_id=? AND event_type='task_added'", (fixture.task_id,))
                        connection.execute(trigger)
                        connection.commit()
                    return captured
                forbidden = AssertionError("Plan action traversed unrelated semantic history")
                with mock.patch.object(edit_module, "_capture_decoded_plan", side_effect=capture), \
                     mock.patch.object(storage, "validate_current_schema21_admitted_rows", side_effect=forbidden), \
                     mock.patch.object(task_ownership, "validate_storage_rows", side_effect=forbidden), \
                     mock.patch.object(schema_task_event_notes, "validate_note_rows", side_effect=forbidden):
                    result = edit_module.edit_task_with_runner_plan(fixture.target, fixture.task_id,
                        runner_plan_action="rebind", caller=capture_caller_identity(),
                        **({"verification": FUTURE_VERIFICATION} if combined else {}))
                self.assertEqual(result.task_mutation, "committed" if combined else "none")
                self.assertEqual(result.runner_plan_update.status, "updated" if combined else "unchanged")

    def test_config_only_validation_vm_work_does_not_scale_with_unconsumed_notes(self):
        work = []
        for growth in (0, 3000):
            with self.subTest(growth=growth), runner_plan_edit_fixture() as fixture:
                fixture.write_exact_plan(trusted_local=False)
                with closing(sqlite3.connect(fixture.target.db_path)) as connection:
                    connection.executemany("INSERT INTO task_events "
                        "(task_event_id,project_id,task_id,event_type,summary,created_at,note_body) "
                        "VALUES (?,?,?,'note_added','Retained note','2026-10-31T00:00:00Z','Unconsumed history')",
                        [(f"tg_event_{index:016x}", fixture.target.project.project_id, fixture.task_id)
                         for index in range(growth)])
                    connection.commit()
                steps = [0]
                def progress():
                    steps[0] += 1
                    return 0
                def observed(factory):
                    def connect(*args, **kwargs):
                        connection = factory(*args, **kwargs)
                        connection.set_progress_handler(progress, 1)
                        return connection
                    return connect
                with mock.patch.object(edit_module, "connect_initialized",
                        side_effect=observed(edit_module.connect_initialized)), \
                     mock.patch.object(edit_module, "connect_initialized_task_readonly",
                        side_effect=observed(edit_module.connect_initialized_task_readonly)):
                    result = edit_module.edit_task_with_runner_plan(fixture.target, fixture.task_id,
                        runner_plan_action="disable", caller=capture_caller_identity())
                self.assertEqual(result.runner_plan_update.status, "unchanged")
                work.append(steps[0])
        self.assertEqual(work[0], work[1], work)
        print(f"Plan selected validation VM steps small/large={work}")

    def test_basis_edits_without_plan_action_remain_operation_local(self):
        from task_governance_tool import storage

        for changes in (
            {"verification": FUTURE_VERIFICATION},
            {
                "contract_scope": "Revised ordinary Task scope",
                "contract_acceptance": "Preserve ordinary local admission",
                "contract_change_reason": "Exercise ordinary Contract admission",
            },
        ):
            with self.subTest(changes=changes), runner_plan_edit_fixture() as fixture:
                if "contract_scope" in changes:
                    changes = {**changes, "contract_authority_ref": f"user_instruction:{fixture.task_id}:2"}
                with mock.patch.object(
                    storage, "validate_current_schema21_admitted_rows",
                    side_effect=AssertionError("Ordinary basis edits must remain local"),
                ):
                    result = edit_module.edit_task_with_runner_plan(
                        fixture.target, fixture.task_id, caller=capture_caller_identity(),
                        **changes,
                    )
                self.assertEqual(result.task_mutation, "committed")
                self.assertIsNone(result.runner_plan_update)
                self.assertFalse(fixture.plan_path.exists())

    def test_contract_revision_uses_future_basis_and_replay_is_plan_only(self):
        with runner_plan_edit_fixture() as fixture:
            fixture.write_exact_plan()
            revised = edit_module.edit_task_with_runner_plan(
                fixture.target,
                fixture.task_id,
                runner_plan_action="rebind",
                contract_scope="Coordinate revised Task and Plan basis",
                contract_acceptance="Preserve ordered commit semantics",
                contract_authority_ref=(
                    f"user_instruction:{fixture.task_id}:2"
                ),
                contract_change_reason="Exercise future Contract basis",
                caller=capture_caller_identity(),
            )
            self.assertEqual(revised.task_mutation, "committed")
            self.assertEqual(revised.runner_plan_update.status, "updated")
            self.assertEqual(
                revised.edit_result.contract_write,
                {"recorded": True, "revision": 2},
            )
            self.assert_plan_matches_basis(fixture, fixture.basis())

            database = fixture.database_dump()
            plan = fixture.plan_path.read_bytes()
            self.assert_error_code(
                "invalid_option_combination",
                lambda: edit_module.edit_task_with_runner_plan(
                    fixture.target,
                    fixture.task_id,
                    runner_plan_action="rebind",
                    contract_scope="Coordinate revised Task and Plan basis",
                    contract_acceptance="Preserve ordered commit semantics",
                    contract_authority_ref=(
                        f"user_instruction:{fixture.task_id}:2"
                    ),
                    contract_change_reason="Exercise future Contract basis",
                    caller=capture_caller_identity(),
                ),
            )
            self.assertEqual(fixture.database_dump(), database)
            self.assertEqual(fixture.plan_path.read_bytes(), plan)

            replay = edit_module.edit_task_with_runner_plan(
                fixture.target,
                fixture.task_id,
                runner_plan_action="rebind",
                caller=capture_caller_identity(),
            )
            self.assertEqual(replay.task_mutation, "none")
            self.assertEqual(replay.runner_plan_update.status, "unchanged")
            self.assertEqual(fixture.database_dump(), database)

    def test_failure_after_task_edit_rolls_back_and_never_publishes(self):
        with runner_plan_edit_fixture() as fixture:
            original = fixture.write_exact_plan()
            before = fixture.database_dump()
            real_edit = edit_module.edit_task

            def fail_after_edit(*args, **kwargs):
                real_edit(*args, **kwargs)
                raise TaskRepositoryError(
                    "database_busy",
                    "injected commit-path failure",
                )

            with (
                mock.patch.object(
                    edit_module,
                    "edit_task",
                    side_effect=fail_after_edit,
                ),
                mock.patch.object(
                    edit_module,
                    "publish_verification_runner_plan",
                ) as publish,
            ):
                self.assert_error_code(
                    "database_busy",
                    lambda: edit_module.edit_task_with_runner_plan(
                        fixture.target,
                        fixture.task_id,
                        runner_plan_action="rebind",
                        verification=FUTURE_VERIFICATION,
                        caller=capture_caller_identity(),
                    ),
                )
            publish.assert_not_called()
            self.assertEqual(fixture.database_dump(), before)
            self.assertEqual(fixture.plan_path.read_bytes(), original)

    def test_config_only_drift_and_publisher_failure_remain_ordinary_errors(self):
        cases = (
            (
                "rebind",
                "runner_plan_changed",
                RUNNER_PLAN_CHANGED_MESSAGE,
            ),
            (
                "disable",
                "runner_plan_update_failed",
                RUNNER_PLAN_UPDATE_FAILED_MESSAGE,
            ),
        )
        for action, code, message in cases:
            with self.subTest(code=code), runner_plan_edit_fixture() as fixture:
                original = fixture.write_exact_plan()
                before = fixture.database_dump()
                with mock.patch.object(
                    edit_module,
                    "publish_verification_runner_plan",
                    side_effect=VerificationRunnerPlanError(
                        code=code,
                        message=message,
                    ),
                ):
                    error = self.assert_error_code(
                        code,
                        lambda: edit_module.edit_task_with_runner_plan(
                            fixture.target,
                            fixture.task_id,
                            runner_plan_action=action,
                            caller=capture_caller_identity(),
                        ),
                    )
                self.assertEqual(str(error), message)
                self.assertEqual(fixture.database_dump(), before)
                self.assertEqual(fixture.plan_path.read_bytes(), original)

    def test_postcommit_plan_failures_are_sanitized_unconfirmed_and_repairable(self):
        for code in ("runner_plan_changed", "runner_plan_update_failed"):
            with self.subTest(code=code), runner_plan_edit_fixture() as fixture:
                original = fixture.write_exact_plan()
                secret = "token=private-value C:\\private\\plan.json"
                with mock.patch.object(
                    edit_module,
                    "publish_verification_runner_plan",
                    side_effect=VerificationRunnerPlanError(
                        code=code,
                        message=secret,
                    ),
                ):
                    partial = edit_module.edit_task_with_runner_plan(
                        fixture.target,
                        fixture.task_id,
                        runner_plan_action="rebind",
                        verification=FUTURE_VERIFICATION,
                        caller=capture_caller_identity(),
                    )

                self.assertEqual(partial.task_mutation, "committed")
                self.assertEqual(
                    partial.runner_plan_update.status,
                    "unconfirmed",
                )
                self.assertIsNotNone(partial.edit_result.event)
                self.assertNotIn(secret, repr(partial))
                self.assertEqual(
                    fixture.task_row()["verification"],
                    FUTURE_VERIFICATION,
                )
                self.assertEqual(fixture.plan_path.read_bytes(), original)

                committed = fixture.database_dump()
                repaired = edit_module.edit_task_with_runner_plan(
                    fixture.target,
                    fixture.task_id,
                    runner_plan_action="rebind",
                    caller=capture_caller_identity(),
                )
                self.assertEqual(repaired.task_mutation, "none")
                self.assertEqual(
                    repaired.runner_plan_update.status,
                    "updated",
                )
                self.assertEqual(fixture.database_dump(), committed)
                self.assert_plan_matches_basis(fixture, fixture.basis())

    def test_postcommit_source_confirmation_failure_keeps_task_commit_unconfirmed(self):
        with runner_plan_edit_fixture() as fixture:
            current = fixture.basis()
            prospective = replace(
                current,
                verification_expectation_digest=(
                    verification_expectation_digest(FUTURE_VERIFICATION)
                ),
                verification_criterion_digest=contract_criterion_digest(
                    "verification",
                    FUTURE_VERIFICATION,
                ),
            )
            self.assertNotEqual(prospective, current)
            original = fixture.write_exact_plan(basis=prospective)
            events_before = fixture.event_count()

            with mock.patch.object(
                edit_module,
                "publish_verification_runner_plan",
                side_effect=VerificationRunnerPlanError(
                    code="runner_plan_changed",
                    message=RUNNER_PLAN_CHANGED_MESSAGE,
                ),
            ) as publish:
                partial = edit_module.edit_task_with_runner_plan(
                    fixture.target,
                    fixture.task_id,
                    runner_plan_action="rebind",
                    verification=FUTURE_VERIFICATION,
                    caller=capture_caller_identity(),
                )

            publish.assert_called_once()
            self.assertIs(publish.call_args.args[3], CONFIRM_RUNNER_PLAN_SOURCE)
            self.assertEqual(partial.task_mutation, "committed")
            self.assertEqual(partial.runner_plan_update.status, "unconfirmed")
            self.assertIsNotNone(partial.edit_result.event)
            self.assertIn("verification", partial.edit_result.changed_fields)
            self.assertEqual(
                fixture.task_row()["verification"],
                FUTURE_VERIFICATION,
            )
            self.assertEqual(fixture.event_count(), events_before + 1)
            self.assertEqual(fixture.plan_path.read_bytes(), original)

    def test_private_draft_and_incompatible_options_fail_before_mutation_or_launch(self):
        with runner_plan_edit_fixture() as fixture:
            before = fixture.database_dump()
            selector = mock.Mock(side_effect=AssertionError("Runner launched"))
            with (
                mock.patch.object(edit_module, "edit_task") as task_edit,
                mock.patch.object(
                    edit_module,
                    "publish_verification_runner_plan",
                ) as publish,
            ):
                private = self.assert_error_code(
                    "privacy_rejected",
                    lambda: edit_module.edit_task_with_runner_plan(
                        fixture.target,
                        fixture.task_id,
                        runner_plan_action="replace",
                        runner_plan_draft_blob=draft_blob(
                            argv=["token=private-value"]
                        ),
                        caller=capture_caller_identity(),
                    ),
                )
                self.assertNotIn("private-value", str(private))

                self.assert_error_code(
                    "invalid_option_combination",
                    lambda: edit_module.edit_task_with_runner_plan(
                        fixture.target,
                        fixture.task_id,
                        runner_plan_action="detach",
                        runner_selector=selector,
                        status="done",
                        verification_complete=True,
                        review_complete=True,
                        commit_not_required=True,
                        caller=capture_caller_identity(),
                    ),
                )
                task_edit.assert_not_called()
                publish.assert_not_called()
            selector.assert_not_called()
            self.assertEqual(fixture.database_dump(), before)
            self.assertFalse(fixture.plan_path.exists())

    def test_dependency_surface_has_no_runner_launch_or_follow_on_writes(self):
        source = Path(edit_module.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        imported.update(
            node.module or ""
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        )
        forbidden = (
            "subprocess",
            "task_governance_tool._verification_runner_win32",
            "task_governance_tool.verification_runner_lifecycle",
            "task_governance_tool.verification_runner_process",
            "task_governance_tool.verification_runner_runtime",
            "task_governance_tool.verification_runner_service",
            "task_governance_tool.evidence_projection",
            "task_governance_tool.evidence_publication",
            "task_governance_tool.viewer",
            "task_governance_tool.setup",
        )
        self.assertTrue(set(forbidden).isdisjoint(imported))


if __name__ == "__main__":
    unittest.main()
