from tests.current_database_fixture_support import initialize_current_test_database
import json
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from tests.m14_test_support import (
    file_snapshot,
    make_current_physical_install as make_physical_install,
    initialize_taskgov_internal,
    remove_v10_maintenance_for_test,
    run_taskgov_internal,
)
from tests.registration_output_support import registration_task


ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = ROOT / "task-governance-tool"
SCRIPTS_ROOT = SKILL_ROOT / "scripts"
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

from task_governance_tool.storage import (  # noqa: E402
    StorageError,
    apply_task_contract_migration,
    connect,
    connect_initialized,
    resolve_database_target,
)
from task_governance_tool.tasks import edit_task  # noqa: E402
from task_governance_tool.session_identity import capture_caller_identity  # noqa: E402
from task_governance_tool.contract_content import normalize_contract_input  # noqa: E402


def run_taskgov(*args):
    return run_taskgov_internal(*args)


def json_command(*args):
    result = run_taskgov(*args, "--json")
    return result, json.loads(result.stdout)


def init_db(db, repo):
    return initialize_taskgov_internal(repo=repo, db=db)


def add_task(db, repo, title, *extra):
    result, payload = json_command(
        "task",
        "add",
        "--repo",
        str(repo),
        "--db",
        str(db),
        "--title",
        title,
        *extra,
    )
    return result, payload


def edit_contract(db, repo, task_id, scope, acceptance, *extra):
    return json_command(
        "task",
        "edit",
        "--repo",
        str(repo),
        "--db",
        str(db),
        task_id,
        "--contract-scope",
        scope,
        "--contract-acceptance",
        acceptance,
        *extra,
    )


def durable_contract_state(db, task_id):
    with closing(sqlite3.connect(db)) as connection:
        connection.row_factory = sqlite3.Row
        task = dict(
            connection.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
        )
        revisions = [
            dict(row)
            for row in connection.execute(
                """
                SELECT *
                  FROM task_contract_revisions
                 WHERE task_id = ?
                 ORDER BY revision
                """,
                (task_id,),
            ).fetchall()
        ]
        events = [
            dict(row)
            for row in connection.execute(
                """
                SELECT *
                  FROM task_events
                 WHERE task_id = ?
                 ORDER BY created_at, rowid
                """,
                (task_id,),
            ).fetchall()
        ]
    return task, revisions, events


class TaskContractCliTests(unittest.TestCase):
    def test_public_edit_syntax_diagnostics_are_distinct_private_and_write_free(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = make_physical_install(Path(tmp))
            before = file_snapshot(install.project_root)
            cases = (
                (("tg_task_example", "--contract-authority-typo", "token=PRIVATE"), "unrecognized arguments"),
                (("tg_task_example", "--contract-scope"), "missing value for --contract-scope"),
                (("tg_task_example", "--contract-acceptance", "--json"), "missing value for --contract-acceptance"),
                (("--json",), "requires task_id"),
                (("tg_task_example", "--contract", "PRIVATE"), "option is ambiguous"),
                (("tg_task_example", "--json=PRIVATE"), "arguments are invalid"),
            )
            for args, message in cases:
                with self.subTest(args=args):
                    result = install.run("task", "edit", *args, "--json")
                    self.assertEqual(result.returncode, 1, result.stdout)
                    payload = json.loads(result.stdout)
                    self.assertEqual(payload["command"], "parse")
                    self.assertEqual(payload["errors"][0]["code"], "invalid_argument")
                    self.assertIn(message, payload["errors"][0]["message"])
                    self.assertNotIn("PRIVATE", result.stdout + result.stderr)
                    self.assertNotIn("--contract-authority-typo", result.stdout)
                    self.assertEqual(result.stderr, "")
                    self.assertEqual(file_snapshot(install.project_root), before)
            text = install.run("task", "edit", "tg_task_example", "--title")
            self.assertEqual(text.returncode, 1)
            self.assertEqual(text.stdout, "")
            self.assertIn("missing value for --title", text.stderr)
            other = install.run("task", "show", "tg_task_example", "--unknown", "PRIVATE", "--json")
            self.assertEqual(json.loads(other.stdout)["errors"], [
                {"code": "invalid_argument", "message": "arguments are invalid"},
            ])

    def test_public_tier_success_contract_failure_and_documented_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = make_physical_install(Path(tmp))

            def successful(*args):
                result = install.run(*args, "--json")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                payload = json.loads(result.stdout)
                self.assertTrue(payload["ok"], payload)
                return payload

            successful("setup")
            added = successful(
                "task", "add", "--title", "Edit recovery fixture", "--status", "in_progress",
                "--review-tier", "1", "--contract-scope", "Initial scope",
                "--contract-acceptance", "Initial acceptance", "--verification", "Check revised boundary",
            )
            task_id = registration_task(added)["task_id"]
            successful("review", "target", "set", task_id, "--kind", "diff_fingerprint",
                       "--revision", "sha256:" + "a" * 64)
            successful("verification", "receipt", "add", task_id, "--result", "pass",
                       "--duration-ms", "1", "--scope-coverage", "full", "--expected-target-generation", "1")
            successful("review", "receipt", "add", task_id, "--reviewer", "Recovery fixture reviewer",
                       "--kind", "independent", "--verdict", "pass", "--summary", "Boundary checked",
                       "--reviewer-class", "human", "--model-state", "not_applicable",
                       "--skill-state", "not_applicable", "--context-relation", "external_context")
            tier = successful("task", "edit", task_id, "--review-tier", "2",
                              "--review-tier-change-reason", "Explicit addition requires two reviews")
            self.assertEqual(tier["data"]["task"]["review_tier"], 2)
            before = durable_contract_state(install.db_path, task_id)
            scope = ("--contract-scope", "Revised explicit scope",
                     "--contract-acceptance", "Revised explicit acceptance")
            authority = f"user_instruction:{task_id}:2"
            failures = (
                (("--contract-scope", "Revised explicit scope"), "invalid_argument", "--contract-acceptance"),
                ((*scope, "--contract-change-reason", "Explicit addition"), "contract_authority_required", "--contract-authority-ref"),
                ((*scope, "--contract-authority-ref", authority), "invalid_argument", "--contract-change-reason"),
                ((*scope, "--contract-authority-ref", authority, "--contract-change-reason", "Explicit addition", "--review-tier", "2"), "contract_write_conflict", "cannot be combined"),
                ((*scope, "--contract-authority-ref", "user_instruction:other:2", "--contract-change-reason", "Explicit addition"), "contract_authority_required", "user-instruction authority"),
                ((*scope, "--contract-authority-ref", authority, "--contract-change-reason", "token=PRIVATE"), "privacy_rejected", ""),
            )
            for options, code, diagnostic in failures:
                with self.subTest(code=code, diagnostic=diagnostic):
                    failed = install.run("task", "edit", task_id, *options, "--json")
                    self.assertEqual(failed.returncode, 1, failed.stdout)
                    error = json.loads(failed.stdout)["errors"][0]
                    self.assertEqual(error["code"], code)
                    self.assertIn(diagnostic, error["message"])
                    self.assertNotIn("PRIVATE", failed.stdout + failed.stderr)
                    self.assertEqual(durable_contract_state(install.db_path, task_id), before)
            # Conditional recovery of an unknown result uses public state, not
            # replay of the already-successful Tier operation.
            shown = successful("task", "show", task_id)["data"]
            self.assertEqual(shown["task"]["review_tier"], 2)
            self.assertEqual(shown["contract"]["revision"], 1)
            self.assertEqual(shown["task"]["review_target_generation"], 2)
            self.assertEqual(shown["task"]["review_target_kind"], "")
            self.assertFalse(shown["verification_evidence"]["gate"]["satisfied"])
            self.assertEqual(shown["review_evidence"]["gate"]["qualifying_independent_passes"], 0)
            replay = successful("task", "edit", task_id, "--contract-scope", "Initial scope",
                                "--contract-acceptance", "Initial acceptance")
            self.assertFalse(replay["data"]["contract_write"]["recorded"])
            self.assertEqual(durable_contract_state(install.db_path, task_id), before)
            # Execute the installed Skill's complete example with the actual
            # known identity and next revision; its source is already authorized.
            guide = (install.skill_root / "references/task_workflow.md").read_text(encoding="utf-8")
            example = next(line for line in guide.splitlines()
                           if line.startswith("python ") and '--contract-scope "Revised explicit scope"' in line)
            args = [arg.replace("<target-project>", str(install.project_root))
                    .replace("<task-id>", task_id)
                    .replace("<revision>", str(shown["contract"]["revision"] + 1))
                    for arg in shlex.split(example)[2:]]
            resumed = install.run(*args)
            self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
            self.assertTrue(json.loads(resumed.stdout)["data"]["contract_write"]["recorded"])
            after = successful("task", "show", task_id)["data"]
            self.assertEqual(after["task"]["review_tier"], 2)
            self.assertEqual(after["contract"]["revision"], 2)
            self.assertEqual(after["task"]["review_target_generation"], 3)
            self.assertEqual(after["task"]["review_target_kind"], "")
            self.assertFalse(after["verification_evidence"]["gate"]["satisfied"])
            self.assertEqual(after["review_evidence"]["gate"]["qualifying_independent_passes"], 0)
            after_state = durable_contract_state(install.db_path, task_id)
            replay = successful("task", "edit", task_id, *scope)
            self.assertFalse(replay["data"]["contract_write"]["recorded"])
            self.assertEqual(durable_contract_state(install.db_path, task_id), after_state)
            readonly = install.run("task", "edit", task_id, *scope, "--read-only", "--json")
            self.assertNotEqual(readonly.returncode, 0)
            self.assertEqual(durable_contract_state(install.db_path, task_id), after_state)

    def test_content_normalizes_supplied_values_without_database_input(self):
        content = normalize_contract_input(
            {
                "contract_scope": "  Scope\r\nwith detail  ",
                "contract_acceptance": "  Acceptance\rline  ",
            },
            task_id="tg_task_content",
            revision=1,
            initial=True,
        )
        self.assertEqual(content, {
            "scope": "Scope\nwith detail",
            "acceptance": "Acceptance\nline",
            "constraints_text": "",
            "authority_ref": "",
            "change_reason": "",
        })

    def test_revision_zero_preserves_ordinary_shapes_and_show_adds_fixed_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "taskgov.sqlite"
            repo = root / "repo"
            initialize_current_test_database(db, repo)

            result, added = add_task(db, repo, "Ordinary task")

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(set(added["data"]), {"task", "event", "context_preparation", "task_folders"})
            task = added["data"]["task"]
            self.assertNotIn("current_contract_revision", task)
            shown_result, shown = json_command(
                "task",
                "show",
                "--repo",
                str(repo),
                "--db",
                str(db),
                task["task_id"],
            )
            self.assertEqual(shown_result.returncode, 0, shown_result.stderr)
            self.assertEqual(
                shown["data"]["contract"],
                {
                    "revision": 0,
                    "scope": "",
                    "acceptance": "",
                    "constraints": "",
                    "authority_ref": "",
                    "change_reason": "",
                    "created_at": None,
                },
            )
            for command in (
                ("task", "list"),
                ("task", "next"),
            ):
                command_result, payload = json_command(
                    *command,
                    "--repo",
                    str(repo),
                    "--db",
                    str(db),
                )
                self.assertEqual(command_result.returncode, 0, command_result.stderr)
                self.assertTrue(payload["data"]["tasks"])
                self.assertNotIn("contract", payload["data"]["tasks"][0])
                self.assertNotIn(
                    "current_contract_revision",
                    payload["data"]["tasks"][0],
                )

    def test_add_contract_activation_matrix_and_conditional_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "taskgov.sqlite"
            repo = root / "repo"
            initialize_current_test_database(db, repo)
            allowed = ("ready", "in_progress", "blocked")
            for status in allowed:
                extra = [
                    "--status",
                    status,
                    "--contract-scope",
                    f"Implement {status} boundary",
                    "--contract-acceptance",
                    "Focused checks pass",
                    "--contract-authority-ref",
                    "roadmap:TG-M12.2",
                ]
                if status == "blocked":
                    extra.extend(["--blocked-reason", "Waiting for local input"])
                result, payload = add_task(
                    db,
                    repo,
                    f"Contract {status}",
                    *extra,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    payload["data"]["contract_write"],
                    {"recorded": True, "revision": 1},
                )
                from tests.registration_output_support import registration_body
                self.assertEqual(registration_body(payload["data"], payload["data"], "event")["event_type"], "task_added")
                task_id = payload["data"]["task"]["task_id"]
                _, shown = json_command(
                    "task",
                    "show",
                    "--repo",
                    str(repo),
                    "--db",
                    str(db),
                    task_id,
                )
                self.assertEqual(shown["data"]["contract"]["revision"], 1)

            for status in ("paused", "done", "cancelled", "review_pending"):
                result, payload = add_task(
                    db,
                    repo,
                    f"Forbidden {status}",
                    "--status",
                    status,
                    "--contract-scope",
                    "Forbidden scope",
                    "--contract-acceptance",
                    "Must not be stored",
                )
                self.assertEqual(result.returncode, 1)
                self.assertEqual(
                    payload["errors"][0]["code"],
                    "invalid_status_transition" if status == "review_pending" else "contract_activation_forbidden",
                )

    def test_contract_group_validation_and_privacy_precede_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "taskgov.sqlite"
            repo = root / "repo"
            initialize_current_test_database(db, repo)
            cases = (
                (
                    ["--contract-scope", "Only one field"],
                    "invalid_argument",
                ),
                (
                    [
                        "--contract-scope",
                        "Initial scope",
                        "--contract-acceptance",
                        "Initial acceptance",
                        "--contract-change-reason",
                        "Not an initial change",
                    ],
                    "invalid_argument",
                ),
                (
                    [
                        "--contract-scope",
                        "Initial scope",
                        "--contract-acceptance",
                        "Initial acceptance",
                        "--contract-change-reason",
                        "",
                    ],
                    "invalid_argument",
                ),
                (
                    [
                        "--contract-scope",
                        "Initial scope",
                        "--contract-acceptance",
                        "Initial acceptance",
                        "--contract-change-reason",
                        "   ",
                    ],
                    "invalid_argument",
                ),
                (
                    [
                        "--contract-scope",
                        "Authorization: Bearer secret",
                        "--contract-acceptance",
                        "Initial acceptance",
                    ],
                    "privacy_rejected",
                ),
            )
            for index, (extra, expected_code) in enumerate(cases):
                result, payload = add_task(
                    db,
                    repo,
                    f"Rejected contract {index}",
                    *extra,
                )
                self.assertEqual(result.returncode, 1)
                self.assertEqual(payload["errors"][0]["code"], expected_code)
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],
                    0,
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM task_contract_revisions"
                    ).fetchone()[0],
                    0,
                )

    def test_new_contract_rejects_legacy_counter_and_accepts_neutral_sequence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "taskgov.sqlite"
            repo = root / "repo"
            initialize_current_test_database(db, repo)
            legacy_constraints = (
                "Required user approval:\n"
                "- The initial approval names `dispatch_authorization=1`; "
                "every later fresh dispatch approval increments it by exactly one.\n"
                "Approval:\n"
                '{"dispatch_authorization":1,"schema":"m19.7-approval-v1"}'
            )

            rejected, rejected_payload = add_task(
                db,
                repo,
                "M19.7 contract",
                "--contract-scope",
                "Publish the accepted candidate only.",
                "--contract-acceptance",
                "The exact candidate CI run passes.",
                "--contract-constraints",
                legacy_constraints,
            )
            self.assertEqual(rejected.returncode, 1)
            self.assertEqual(
                rejected_payload["errors"][0]["code"],
                "privacy_rejected",
            )
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM tasks"
                    ).fetchone()[0],
                    0,
                )

            neutral_constraints = (
                "Current user approval remains separate from stored evidence.\n"
                "The release operation uses operation_sequence=1 only for "
                "correlation and idempotency."
            )
            result, payload = add_task(
                db,
                repo,
                "Future release contract",
                "--contract-scope",
                "Prepare one bounded future release operation.",
                "--contract-acceptance",
                "The approved operation is correlated deterministically.",
                "--contract-constraints",
                neutral_constraints,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            task_id = payload["data"]["task"]["task_id"]
            _, revisions, _ = durable_contract_state(db, task_id)
            self.assertEqual(
                revisions[0]["constraints_text"],
                neutral_constraints,
            )
            shown_result, shown = json_command(
                "task",
                "show",
                "--repo",
                str(repo),
                "--db",
                str(db),
                task_id,
            )
            self.assertEqual(shown_result.returncode, 0, shown_result.stderr)
            self.assertEqual(
                shown["data"]["contract"]["constraints"],
                neutral_constraints,
            )

    def test_revision_zero_edit_requires_exact_start_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "taskgov.sqlite"
            repo = root / "repo"
            initialize_current_test_database(db, repo)
            for status in ("ready", "blocked"):
                extra = ["--status", status]
                if status == "blocked":
                    extra.extend(["--blocked-reason", "Waiting"])
                _, added = add_task(db, repo, f"Activate {status}", *extra)
                task_id = added["data"]["task"]["task_id"]
                result, payload = edit_contract(
                    db,
                    repo,
                    task_id,
                    "Bounded implementation",
                    "Acceptance passes",
                    "--status",
                    "in_progress",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(payload["data"]["task"]["status"], "in_progress")
                self.assertEqual(
                    payload["data"]["event"]["event_type"],
                    "contract_recorded",
                )
                self.assertEqual(
                    payload["data"]["contract_write"],
                    {"recorded": True, "revision": 1},
                )

                released, _ = json_command("task", "edit", task_id, "--repo", str(repo), "--db", str(db),
                                           "--status", "ready")
                self.assertEqual(released.returncode, 0, released.stdout)

            _, added = add_task(db, repo, "Companion rejection")
            task_id = added["data"]["task"]["task_id"]
            result, payload = edit_contract(
                db,
                repo,
                task_id,
                "Scope",
                "Acceptance",
                "--status",
                "in_progress",
                "--add-note",
                "Do not combine",
            )
            self.assertEqual(result.returncode, 1)
            self.assertEqual(
                payload["errors"][0]["code"],
                "contract_activation_forbidden",
            )
            task, revisions, _ = durable_contract_state(db, task_id)
            self.assertEqual(task["status"], "ready")
            self.assertEqual(task["current_contract_revision"], 0)
            self.assertEqual(revisions, [])

    def test_revision_zero_activation_reuses_sequential_predecessor_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "taskgov.sqlite"
            repo = root / "repo"
            initialize_current_test_database(db, repo)
            add_task(
                db,
                repo,
                "Earlier",
                "--kind",
                "sequential",
                "--lane",
                "CONTRACT",
                "--order",
                "10",
            )
            _, later = add_task(
                db,
                repo,
                "Later",
                "--kind",
                "sequential",
                "--lane",
                "CONTRACT",
                "--order",
                "20",
            )
            task_id = later["data"]["task"]["task_id"]

            result, payload = edit_contract(
                db,
                repo,
                task_id,
                "Later scope",
                "Later acceptance",
                "--status",
                "in_progress",
            )

            self.assertEqual(result.returncode, 1)
            self.assertEqual(
                payload["errors"][0]["code"],
                "sequential_predecessor_incomplete",
            )
            task, revisions, events = durable_contract_state(db, task_id)
            self.assertEqual(task["status"], "ready")
            self.assertEqual(task["current_contract_revision"], 0)
            self.assertEqual(revisions, [])
            self.assertEqual([event["event_type"] for event in events], ["task_added"])

    def test_later_revision_is_immutable_and_canonical_replay_is_write_free(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "taskgov.sqlite"
            repo = root / "repo"
            initialize_current_test_database(db, repo)
            _, added = add_task(
                db,
                repo,
                "Revision task",
                "--status",
                "in_progress",
                "--contract-scope",
                "Initial scope",
                "--contract-acceptance",
                "Initial acceptance",
                "--contract-constraints",
                "No network",
                "--contract-authority-ref",
                "roadmap:TG-M12.2",
            )
            task_id = added["data"]["task"]["task_id"]
            before = durable_contract_state(db, task_id)

            replay_result, replay = edit_contract(
                db,
                repo,
                task_id,
                "  Initial scope\r\n",
                "Initial acceptance",
            )

            self.assertEqual(replay_result.returncode, 0, replay_result.stderr)
            self.assertEqual(
                replay["data"]["contract_write"],
                {"recorded": False, "revision": 1},
            )
            self.assertIsNone(replay["data"]["event"])
            self.assertEqual(replay["data"]["changed_fields"], [])
            self.assertEqual(durable_contract_state(db, task_id), before)

            missing_authority, authority_payload = edit_contract(
                db,
                repo,
                task_id,
                "Narrowed scope",
                "Initial acceptance",
            )
            self.assertEqual(missing_authority.returncode, 1)
            self.assertEqual(
                authority_payload["errors"][0]["code"],
                "contract_authority_required",
            )
            stale_authority, stale_authority_payload = edit_contract(
                db,
                repo,
                task_id,
                "Semantically changed scope",
                "Initial acceptance",
                "--contract-authority-ref",
                f"user_instruction:{task_id}:99",
                "--contract-change-reason",
                "Must not accept unrelated revision authority",
            )
            self.assertEqual(stale_authority.returncode, 1)
            self.assertEqual(
                stale_authority_payload["errors"][0]["code"],
                "contract_authority_required",
            )
            missing_reason, reason_payload = edit_contract(
                db,
                repo,
                task_id,
                "Narrowed scope",
                "Initial acceptance",
                "--contract-authority-ref",
                f"user_instruction:{task_id}:2",
            )
            self.assertEqual(missing_reason.returncode, 1)
            self.assertEqual(reason_payload["errors"][0]["code"], "invalid_argument")

            revised_result, revised = edit_contract(
                db,
                repo,
                task_id,
                "Narrowed scope",
                "Initial acceptance",
                "--contract-authority-ref",
                f"user_instruction:{task_id}:2",
                "--contract-change-reason",
                "User narrowed the implementation boundary",
            )
            self.assertEqual(revised_result.returncode, 0, revised_result.stderr)
            self.assertEqual(
                revised["data"]["contract_write"],
                {"recorded": True, "revision": 2},
            )
            self.assertEqual(
                revised["data"]["event"]["event_type"],
                "contract_revised",
            )
            _, revisions, _ = durable_contract_state(db, task_id)
            self.assertEqual([row["revision"] for row in revisions], [1, 2])
            self.assertEqual(revisions[0]["constraints_text"], "No network")
            self.assertEqual(revisions[1]["constraints_text"], "No network")

            retried_result, retried = edit_contract(
                db,
                repo,
                task_id,
                "Narrowed scope",
                "Initial acceptance",
                "--contract-authority-ref",
                f"user_instruction:{task_id}:2",
                "--contract-change-reason",
                "User narrowed the implementation boundary",
            )
            self.assertEqual(retried_result.returncode, 0, retried_result.stderr)
            self.assertEqual(
                retried["data"]["contract_write"],
                {"recorded": False, "revision": 2},
            )

    def test_post_review_revision_atomically_invalidates_current_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "taskgov.sqlite"
            repo = root / "repo"
            initialize_current_test_database(db, repo)
            _, added = add_task(
                db,
                repo,
                "Reviewed contract",
                "--status",
                "in_progress",
                "--review-tier",
                "2",
                "--contract-scope",
                "Initial scope",
                "--contract-acceptance",
                "Initial acceptance",
            )
            task_id = added["data"]["task"]["task_id"]
            target = "sha256:" + ("a" * 64)
            target_result, target_payload = json_command(
                "review",
                "target",
                "set",
                "--repo",
                str(repo),
                "--db",
                str(db),
                task_id,
                "--kind",
                "diff_fingerprint",
                "--revision",
                target,
            )
            self.assertEqual(target_result.returncode, 0, target_result.stderr)
            receipt_result, receipt_payload = json_command(
                "review",
                "receipt",
                "add",
                "--repo",
                str(repo),
                "--db",
                str(db),
                task_id,
                "--reviewer",
                "contract-reviewer",
                "--kind",
                "independent",
                "--verdict",
                "pass",
                "--summary",
                "Contract review passed",
                "--reviewer-class",
                "human",
                "--model-state",
                "not_applicable",
                "--skill-state",
                "not_applicable",
                "--context-relation",
                "external_context",
            )
            self.assertEqual(receipt_result.returncode, 0, receipt_result.stderr)
            completion_result, _ = json_command(
                "task",
                "edit",
                "--repo",
                str(repo),
                "--db",
                str(db),
                task_id,
                "--status",
                "review_pending",
                "--completion-evidence-kind",
                "external_revision",
                "--completion-revision",
                "external-contract-revision",
                "--completion-evidence-reason",
                "Durable external material",
                "--external-revision-approved",
            )
            self.assertEqual(completion_result.returncode, 0, completion_result.stderr)

            revised_result, revised = edit_contract(
                db,
                repo,
                task_id,
                "Revised scope",
                "Revised acceptance",
                "--contract-authority-ref",
                f"user_instruction:{task_id}:2",
                "--contract-change-reason",
                "User changed the accepted boundary",
            )

            self.assertEqual(revised_result.returncode, 0, revised_result.stderr)
            self.assertEqual(revised["data"]["task"]["status"], "in_progress")
            task, revisions, _ = durable_contract_state(db, task_id)
            self.assertEqual(task["current_contract_revision"], 2)
            self.assertEqual(task["completion_evidence_kind"], "none")
            self.assertEqual(task["completion_evidence_revision"], "")
            self.assertEqual(task["completion_evidence_reason"], "")
            self.assertEqual(task["external_revision_approved"], 0)
            self.assertEqual(task["completion_commit_required"], 1)
            self.assertEqual(task["completion_commit_hash"], "")
            self.assertEqual(task["review_target_kind"], "")
            self.assertEqual(task["review_target_value"], "")
            self.assertEqual(task["review_target_base_revision"], "")
            self.assertEqual(task["review_target_generation"], 2)
            self.assertNotIn(
                "review_target_base_revision",
                revised["data"]["changed_fields"],
            )
            self.assertEqual(len(revisions), 2)
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM review_receipts WHERE task_id = ?",
                        (task_id,),
                    ).fetchone()[0],
                    1,
                )
                self.assertEqual(
                    connection.execute("PRAGMA quick_check").fetchone()[0],
                    "ok",
                )
                self.assertEqual(
                    connection.execute("PRAGMA foreign_key_check").fetchall(),
                    [],
                )

    def test_done_and_cancelled_contract_writes_keep_lifecycle_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "taskgov.sqlite"
            repo = root / "repo"
            initialize_current_test_database(db, repo)
            task_ids = {}
            for status in ("done", "cancelled"):
                _, added = add_task(
                    db,
                    repo,
                    f"{status} contract",
                    "--contract-scope",
                    "Initial scope",
                    "--contract-acceptance",
                    "Initial acceptance",
                )
                task_id = added["data"]["task"]["task_id"]
                task_ids[status] = task_id
                with closing(sqlite3.connect(db)) as connection:
                    if status == "done":
                        connection.execute(
                            """
                            UPDATE tasks
                               SET status = 'done',
                                   completed_at = updated_at,
                                   completion_commit_required = 0,
                                   completion_commit_hash = '',
                                   completion_evidence_kind = 'commit_not_required',
                                   completion_evidence_revision = '',
                                   completion_evidence_reason = '',
                                   external_revision_approved = 0
                             WHERE task_id = ?
                            """,
                            (task_id,),
                        )
                    else:
                        connection.execute(
                            "UPDATE tasks SET status = ? WHERE task_id = ?",
                            (status, task_id),
                        )
                    connection.commit()

            done_result, done_payload = edit_contract(
                db,
                repo,
                task_ids["done"],
                "Changed scope",
                "Changed acceptance",
                "--contract-authority-ref",
                "roadmap:done",
                "--contract-change-reason",
                "Should require reopen",
            )
            self.assertEqual(done_result.returncode, 1)
            self.assertEqual(
                done_payload["errors"][0]["code"],
                "done_task_requires_reopen",
            )
            cancelled_result, cancelled_payload = edit_contract(
                db,
                repo,
                task_ids["cancelled"],
                "Changed scope",
                "Changed acceptance",
                "--contract-authority-ref",
                "roadmap:cancelled",
                "--contract-change-reason",
                "Should remain cancelled",
            )
            self.assertEqual(cancelled_result.returncode, 1)
            self.assertEqual(
                cancelled_payload["errors"][0]["code"],
                "contract_activation_forbidden",
            )

    def test_handoff_identity_captures_current_contract_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "taskgov.sqlite"
            repo = root / "repo"
            initialize_current_test_database(db, repo)
            _, added = add_task(
                db,
                repo,
                "Handoff source",
                "--status",
                "in_progress",
                "--contract-scope",
                "Initial scope",
                "--contract-acceptance",
                "Initial acceptance",
            )
            task_id = added["data"]["task"]["task_id"]
            first_result, first = json_command(
                "handoff",
                "record",
                "--repo",
                str(repo),
                "--db",
                str(db),
                task_id,
                "--summary",
                "Out-of-scope hardening",
            )
            self.assertEqual(first_result.returncode, 0, first_result.stderr)
            self.assertEqual(
                first["data"]["handoff"]["source_contract_revision"],
                1,
            )
            revised_result, _ = edit_contract(
                db,
                repo,
                task_id,
                "Revised scope",
                "Initial acceptance",
                "--contract-authority-ref",
                f"user_instruction:{task_id}:2",
                "--contract-change-reason",
                "User revised current scope",
            )
            self.assertEqual(revised_result.returncode, 0, revised_result.stderr)
            second_result, second = json_command(
                "handoff",
                "record",
                "--repo",
                str(repo),
                "--db",
                str(db),
                task_id,
                "--summary",
                "Out-of-scope hardening",
            )
            self.assertEqual(second_result.returncode, 0, second_result.stderr)
            self.assertEqual(
                second["data"]["handoff"]["source_contract_revision"],
                2,
            )
            self.assertNotEqual(
                first["data"]["handoff"]["handoff_id"],
                second["data"]["handoff"]["handoff_id"],
            )

    def test_handoff_contract_pointer_failure_keeps_structured_error_envelope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "taskgov.sqlite"
            repo = root / "repo"
            initialize_current_test_database(db, repo)
            _, added = add_task(
                db,
                repo,
                "Corrupt pointer source",
                "--status",
                "in_progress",
                "--contract-scope",
                "Initial scope",
                "--contract-acceptance",
                "Initial acceptance",
            )
            task_id = added["data"]["task"]["task_id"]
            with closing(sqlite3.connect(db)) as connection:
                before_events = connection.execute(
                    "SELECT COUNT(*) FROM task_events"
                ).fetchone()[0]
                connection.execute(
                    """
                    UPDATE tasks
                       SET current_contract_revision = 99
                     WHERE task_id = ?
                    """,
                    (task_id,),
                )
                connection.commit()

            result = run_taskgov(
                "handoff",
                "record",
                "--repo",
                str(repo),
                "--db",
                str(db),
                task_id,
                "--summary",
                "Must not be stored",
                "--json",
            )

            self.assertEqual(result.returncode, 2)
            payload = json.loads(result.stdout)
            self.assertFalse(payload["ok"])
            self.assertEqual(
                payload["errors"],
                [
                    {
                        "code": "project_state_unreadable",
                        "message": "project state could not be read safely",
                    }
                ],
            )
            self.assertEqual(
                payload["data"],
                {
                    "handoff": None,
                    "local_record": {
                        "durable": False,
                        "created": False,
                        "replayed": False,
                        "handoff_id": None,
                    },
                },
            )
            self.assertNotIn("Traceback", result.stdout)
            self.assertNotIn("Traceback", result.stderr)
            with closing(sqlite3.connect(db)) as connection:
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM handoff_records"
                    ).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM task_events"
                    ).fetchone()[0],
                    before_events,
                )

    def test_same_content_concurrent_writers_record_once_then_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "taskgov.sqlite"
            repo = root / "repo"
            initialize_current_test_database(db, repo)
            _, added = add_task(
                db,
                repo,
                "Concurrent contract",
                "--status",
                "in_progress",
                "--contract-scope",
                "Initial scope",
                "--contract-acceptance",
                "Initial acceptance",
            )
            task_id = added["data"]["task"]["task_id"]
            target = resolve_database_target(
                repo=repo,
                db=db,
                script_path=SKILL_ROOT / "scripts" / "taskgov.py",
            )

            def revise():
                with closing(connect_initialized(target)) as connection:
                    with connection:
                        return edit_task(
                            connection,
                            target.project,
                            task_id,
                            contract_scope="Concurrent scope",
                            contract_acceptance="Initial acceptance",
                            contract_authority_ref="roadmap:concurrent",
                            contract_change_reason="One deterministic revision",
                            caller=capture_caller_identity(),
                        ).contract_write

            with ThreadPoolExecutor(max_workers=2) as pool:
                receipts = [future.result() for future in (pool.submit(revise), pool.submit(revise))]

            self.assertEqual(
                sorted(receipt["recorded"] for receipt in receipts),
                [False, True],
            )
            self.assertEqual(
                {receipt["revision"] for receipt in receipts},
                {2},
            )
            _, revisions, _ = durable_contract_state(db, task_id)
            self.assertEqual([row["revision"] for row in revisions], [1, 2])

    def test_different_concurrent_user_instructions_serialize_as_revisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "taskgov.sqlite"
            repo = root / "repo"
            initialize_current_test_database(db, repo)
            _, added = add_task(
                db,
                repo,
                "Concurrent user instructions",
                "--status",
                "in_progress",
                "--contract-scope",
                "Initial scope",
                "--contract-acceptance",
                "Initial acceptance",
            )
            task_id = added["data"]["task"]["task_id"]
            target = resolve_database_target(
                repo=repo,
                db=db,
                script_path=SKILL_ROOT / "scripts" / "taskgov.py",
            )

            def revise(scope):
                with closing(connect_initialized(target)) as connection:
                    with connection:
                        return edit_task(
                            connection,
                            target.project,
                            task_id,
                            contract_scope=scope,
                            contract_acceptance="Initial acceptance",
                            contract_authority_ref=f"user_instruction:{task_id}:2",
                            contract_change_reason="Concurrent explicit instruction",
                            caller=capture_caller_identity(),
                        ).contract_write

            with ThreadPoolExecutor(max_workers=2) as pool:
                receipts = [
                    future.result()
                    for future in (
                        pool.submit(revise, "Concurrent scope A"),
                        pool.submit(revise, "Concurrent scope B"),
                    )
                ]

            self.assertEqual(
                sorted(receipt["revision"] for receipt in receipts),
                [2, 3],
            )
            self.assertTrue(all(receipt["recorded"] for receipt in receipts))
            _, revisions, events = durable_contract_state(db, task_id)
            self.assertEqual([row["revision"] for row in revisions], [1, 2, 3])
            self.assertEqual(
                {row["scope"] for row in revisions[1:]},
                {"Concurrent scope A", "Concurrent scope B"},
            )
            self.assertEqual(
                [row["authority_ref"] for row in revisions[1:]],
                [
                    f"user_instruction:{task_id}:2",
                    f"user_instruction:{task_id}:3",
                ],
            )
            self.assertEqual(
                sum(event["event_type"] == "contract_revised" for event in events),
                2,
            )
            before_retry = durable_contract_state(db, task_id)
            retry_result, retry = edit_contract(
                db,
                repo,
                task_id,
                revisions[-1]["scope"],
                "Initial acceptance",
                "--contract-authority-ref",
                f"user_instruction:{task_id}:2",
                "--contract-change-reason",
                "Concurrent explicit instruction",
            )
            self.assertEqual(retry_result.returncode, 0, retry_result.stderr)
            self.assertEqual(
                retry["data"]["contract_write"],
                {"recorded": False, "revision": 3},
            )
            self.assertEqual(retry["data"]["changed_fields"], [])
            self.assertIsNone(retry["data"]["event"])
            self.assertEqual(durable_contract_state(db, task_id), before_retry)


class TaskContractMigrationTests(unittest.TestCase):
    def test_v7_to_v8_preserves_rows_and_failure_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "taskgov.sqlite"
            repo = root / "repo"
            init_db(db, repo)
            _, added = add_task(db, repo, "Legacy revision-zero task")
            task_id = added["data"]["task"]["task_id"]
            handoff_result, handoff = json_command(
                "handoff",
                "record",
                "--repo",
                str(repo),
                "--db",
                str(db),
                task_id,
                "--summary",
                "Legacy pending handoff",
            )
            self.assertEqual(handoff_result.returncode, 0, handoff_result.stderr)
            handoff_id = handoff["data"]["handoff"]["handoff_id"]
            with closing(connect(db)) as connection:
                remove_v10_maintenance_for_test(connection)
                connection.execute("DELETE FROM schema_migrations WHERE version = 9")
                connection.execute("DROP TABLE task_effort_bases")
                connection.execute("DROP TABLE task_effort_activity")
                connection.execute(
                    "ALTER TABLE project_meta DROP COLUMN effort_activity_generation"
                )
                connection.execute("DELETE FROM schema_migrations WHERE version = 8")
                connection.execute("DROP TABLE task_contract_revisions")
                connection.execute(
                    "ALTER TABLE tasks DROP COLUMN current_contract_revision"
                )
                connection.commit()

                before_tasks = connection.execute(
                    "SELECT COUNT(*) FROM tasks"
                ).fetchone()[0]
                before_events = connection.execute(
                    "SELECT COUNT(*) FROM task_events"
                ).fetchone()[0]
                before_handoff = tuple(
                    connection.execute(
                        """
                        SELECT handoff_id, source_contract_revision, state
                          FROM handoff_records
                         WHERE handoff_id = ?
                        """,
                        (handoff_id,),
                    ).fetchone()
                )

                with self.assertRaises(StorageError):
                    apply_task_contract_migration(
                        connection,
                        fail_stage="after_schema",
                    )
                columns = {
                    row["name"]
                    for row in connection.execute("PRAGMA table_info(tasks)")
                }
                self.assertNotIn("current_contract_revision", columns)
                self.assertFalse(
                    connection.execute(
                        """
                        SELECT 1 FROM sqlite_master
                         WHERE type = 'table'
                           AND name = 'task_contract_revisions'
                        """
                    ).fetchone()
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM schema_migrations WHERE version = 8"
                    ).fetchone()[0],
                    0,
                )

                apply_task_contract_migration(connection)
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],
                    before_tasks,
                )
                self.assertEqual(
                    connection.execute(
                        "SELECT COUNT(*) FROM task_events"
                    ).fetchone()[0],
                    before_events,
                )
                self.assertEqual(
                    tuple(
                        connection.execute(
                            """
                            SELECT handoff_id, source_contract_revision, state
                              FROM handoff_records
                             WHERE handoff_id = ?
                            """,
                            (handoff_id,),
                        ).fetchone()
                    ),
                    before_handoff,
                )
                self.assertEqual(
                    connection.execute(
                        """
                        SELECT current_contract_revision
                          FROM tasks
                         WHERE task_id = ?
                        """,
                        (task_id,),
                    ).fetchone()[0],
                    0,
                )
                self.assertEqual(
                    connection.execute("PRAGMA quick_check").fetchone()[0],
                    "ok",
                )
                self.assertEqual(
                    connection.execute("PRAGMA foreign_key_check").fetchall(),
                    [],
                )


class StoredContractRowValidationTests(unittest.TestCase):
    def valid_row(self):
        return {
            "contract_revision_id": "tg_contract_0123456789abcdef",
            "project_id": "project", "task_id": "task", "revision": 1,
            "scope": "Selected scope", "acceptance": "Selected acceptance",
            "constraints_text": "", "authority_ref": "", "change_reason": "",
            "created_at": "2026-10-31T00:00:00Z",
        }

    def validate(self, row):
        from task_governance_tool.contract_content import _validate_stored_contract
        return _validate_stored_contract(row, project_id="project", task_id="task", revision=1)

    def test_all_stored_fields_reject_wrong_types_and_missing_members(self):
        from task_governance_tool.tasks import TaskRepositoryError
        original = self.valid_row()
        self.assertEqual(self.validate(original)["created_at"], original["created_at"])
        for field in original:
            invalid_values = (None, b"value", 1) if field != "revision" else (None, "1", 1.0, True, 0, -1, 1 << 63)
            for value in invalid_values:
                with self.subTest(field=field, value_type=type(value).__name__):
                    with self.assertRaises(TaskRepositoryError):
                        self.validate({**original, field: value})
            with self.subTest(missing=field), self.assertRaises(TaskRepositoryError):
                self.validate({key: value for key, value in original.items() if key != field})

    def test_metadata_and_identity_match_full_authority_row_admission(self):
        from task_governance_tool.storage import _validated_contract_revision_rows
        from task_governance_tool.tasks import TaskRepositoryError
        original = self.valid_row()
        keys = {("project", "task", 1)}
        self.assertEqual(_validated_contract_revision_rows([original], expected_keys=keys)[("project", "task", 1)], original)
        faults = [(field, "") for field in ("contract_revision_id", "project_id", "task_id")]
        faults += [("project_id", "foreign"), ("task_id", "foreign"), ("revision", 2)]
        faults += [("created_at", value) for value in (
            "", "not-a-timestamp", "2026-02-30T00:00:00Z",
            "2026-10-31T00:00:00+00:00", "2026-10-31T00:00:00Z\n",
        )]
        for field, value in faults:
            with self.subTest(field=field, value=value):
                row = {**original, field: value}
                with self.assertRaises(TaskRepositoryError):
                    self.validate(row)
                with self.assertRaises(StorageError):
                    _validated_contract_revision_rows([row], expected_keys=keys)


if __name__ == "__main__":
    unittest.main()
