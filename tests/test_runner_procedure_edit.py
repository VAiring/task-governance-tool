"""Exercise candidate Task handlers against disposable Git and SQLite state."""

from contextlib import closing
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_review_evidence as review
from tests.review_test_helpers import seed_review_evidence
from tests.test_m242_runner_git import commit, git
from tests.test_runner_procedure_input import compact, draft, inline, legacy_steps, shared_bytes, sized_draft, step
from tests.test_runner_procedure_store import CHECK, install
from tests.verification_receipt_test_support import initialize

from task_governance_tool import cli, runner_procedure_store as store
from task_governance_tool import schema_collection_task_indexes as schema
from task_governance_tool.cli_parser import CommandLineError, build_parser
from task_governance_tool.schema_review_continuation import _owned_fingerprint
from task_governance_tool.sqlite_connection import connect_existing
from task_governance_tool.storage import contract_criterion_digest


OWNER = "00000001-0000-0000-0000-000000000001"
OTHER = "00000002-0000-0000-0000-000000000002"
FIVE = draft(steps=[step(step_id=f"check{i}") for i in range(5)])
APPROVE = "--verification-procedure-from-stdin"
ACTION = "--runner-plan-action"


def registration(*values, status="in_progress"):
    return compact({
        "version": 1, "common": {"verification": CHECK, "review_tier": 2, "status": status},
        "tasks": [{"title": f"Fixture {i}", "contract": {"scope": "Fixture", "acceptance": "Tests pass"},
                   "verification_procedure": value} for i, value in enumerate(values)],
    })


class RunnerProcedureEditTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CODEX_THREAD_ID=OWNER))
        for key in list(os.environ):
            if key.startswith("GIT_"):
                del os.environ[key]
        self.repo, self.db = initialize(Path(self.enterContext(TemporaryDirectory())).resolve())
        self.target = review.database_target(self.db, self.repo)
        self.parser = build_parser(runner_candidate=True)
        with closing(connect_existing(self.db)) as db, db:
            install(db)
            # The isolated catalog and its full-audit decoder are not a live migration.
            fingerprint = _owned_fingerprint(db, schema._owned_names())
        self.assertNotEqual(schema.OWNED_FINGERPRINT, fingerprint)
        self.enterContext(patch.object(schema, "OWNED_FINGERPRINT", fingerprint))
        self.enterContext(patch.object(schema, "validate_procedure_rows", validate_candidate_rows))

    def command(self, *args, raw=b"", ok=True):
        parsed = self.parser.parse_args(["task", *args, "--repo", str(self.repo), "--json"])
        context = cli.make_context(parsed, target_override=self.target)
        stream = BytesIO(raw)
        with patch("sys.stdin", SimpleNamespace(buffer=stream, isatty=lambda: False)):
            if args[0] == "show":
                result = cli.read_task_detail(context, public_display=True, runner_candidate=True)
            elif args[0] == "add":
                result = cli.handle_task_add(context, runner_candidate=True)
            else:
                result = cli.handle_task_edit(context, runner_candidate=True)
        self.assertEqual(result.ok, ok, (args, result.errors))
        if ok:
            self.assertEqual(stream.tell(), len(raw))
        return result

    def add(self, value=None):
        result = self.command("add", "--from-stdin", raw=registration(value or inline(FIVE)))
        self.assertEqual(result.data["context_preparation"]["status"], "ready", result.data["context_preparation"])
        self.task = result.data["tasks"][0]["task"]["task_id"]

    def edit(self, *args, value=None, ok=True):
        return self.command("edit", self.task, *args, raw=compact(value) if value is not None else b"", ok=ok)

    def state(self):
        with closing(connect_existing(self.db)) as db:
            return store.read(db, self.target.project.project_id, self.task)

    def database_state(self):
        with closing(connect_existing(self.db)) as db:
            return tuple(db.iterdump())

    def reference(self):
        return self.command("show", self.task).data["runner_procedure"]["rebind"]

    def shared(self, value, *, size=None, criteria=None):
        path = self.repo / "checks.json"
        if criteria is None:
            criteria = (contract_criterion_digest("verification", CHECK),)
        raw = shared_bytes(value, criteria)
        raw = raw.ljust(size) if size else raw
        path.write_bytes(raw)
        git(self.repo, "add", path.name)
        commit(self.repo, "Pin verification procedure")
        return {"kind": "shared", "path": path.name, "digest": "sha256:" + sha256(raw).hexdigest()}

    def test_approve_select_replace_replay_and_detach(self):
        self.add()
        original = self.state()
        self.assertEqual((original.selection, len(original.procedure.steps)), ("unbound", 5))
        reference = self.reference()
        self.edit(ACTION, "rebind", value=reference)
        selected = self.state()
        self.assertEqual((selected.selection, selected.revision), ("selected", 2))
        self.edit(ACTION, "rebind", value=reference, ok=False)
        same = self.edit(ACTION, "replace", APPROVE, value=inline(FIVE))
        self.assertEqual(same.data["runner_plan_update"]["status"], "unchanged")
        self.assertIsNone(same.data["event"])
        self.assertEqual(self.state(), selected)
        self.edit(APPROVE, value=inline(draft()))
        self.assertEqual(self.state().selection, "invalidated")
        self.edit(APPROVE, value=inline(FIVE))
        self.assertEqual(self.state().selection, "invalidated")
        self.edit(ACTION, "detach")
        detached = self.state()
        self.assertEqual((detached.selection, detached.approval), ("unbound", "approved"))
        self.edit(ACTION, "detach")
        self.assertEqual(self.state(), detached)
        self.edit(ACTION, "replace", value=inline(FIVE))
        self.assertGreater(self.state().revision, selected.revision)

    def use_fixed_database(self):
        from dataclasses import replace
        from task_governance_tool.state_resolver import canonical_state_paths

        # Preserve the isolated candidate catalog while enabling the real Task fence.
        skill = self.repo / "package"
        skill.mkdir()
        paths = canonical_state_paths(skill, repo=self.repo)
        paths.fixed_root.mkdir(parents=True)
        with closing(connect_existing(self.db)) as source, closing(sqlite3.connect(paths.database)) as fixed:
            source.backup(fixed)
        self.db = paths.database
        self.target = replace(review.database_target(self.db, self.repo), skill_root=skill, canonical_fixed=True)
        return paths

    def test_fixed_procedure_change_marks_only_the_retired_generation(self):
        review.init_git_repo(self.repo)
        (self.repo / ".gitignore").write_text("/.taskgov/\n", encoding="utf-8")
        paths = self.use_fixed_database()
        git(self.repo, "add", ".gitignore")
        self.add()
        self.edit(ACTION, "replace", value=inline(FIVE))
        review.internal_git_snapshot_target(self.db, self.repo, self.task)
        previous = review.review_target_state(self.db, self.task)
        self.assertEqual(previous[0], "git_snapshot")
        prefix = paths.review_effect_task_prefix(self.target.project.project_id, self.task)
        marker = prefix.with_suffix(f".{previous[3]}.dirty")
        self.edit(APPROVE, value=inline(FIVE))
        self.assertEqual(review.review_target_state(self.db, self.task), previous)
        self.assertFalse(marker.exists())
        self.edit(APPROVE, value=inline(draft()))
        self.assertEqual(review.review_target_state(self.db, self.task), ("", "", "", previous[3] + 1))
        self.assertEqual(self.state().selection, "invalidated")
        self.assertTrue(marker.is_file())
        self.assertFalse(prefix.with_suffix(f".{previous[3] + 1}.dirty").exists())

    def test_fixed_reopen_marks_completed_generation_and_clears_target(self):
        paths = self.use_fixed_database()
        result = self.command("add", "--title", "Reopen", "--status", "in_progress",
                              "--contract-scope", "Fixture", "--contract-acceptance", "Checks pass",
                              "--review-tier", "0", "--verification-not-required", "Review only")
        self.task = result.data["task"]["task_id"]
        seed_review_evidence(self.db, self.task)
        self.edit("--status", "done", "--verification-complete", "--review-complete", "--commit-not-required")
        previous = review.review_target_state(self.db, self.task)
        self.assertEqual(previous[0], "diff_fingerprint")
        prefix = paths.review_effect_task_prefix(self.target.project.project_id, self.task)
        marker = prefix.with_suffix(f".{previous[3]}.dirty")
        before = marker.read_bytes()
        reopened = self.edit("--status", "in_progress", "--reopen-reason", "New verification")
        self.assertEqual(reopened.data["event"]["event_type"], "task_reopened")
        self.assertEqual(review.review_target_state(self.db, self.task), ("", "", "", previous[3] + 1))
        self.assertNotEqual(marker.read_bytes(), before)
        self.assertFalse(prefix.with_suffix(f".{previous[3] + 1}.dirty").exists())

    def test_procedure_change_alone_retires_the_captured_target(self):
        review.init_git_repo(self.repo)
        (self.repo / "candidate").write_bytes(b"test")
        git(self.repo, "add", "candidate")
        self.add()
        review.internal_git_snapshot_target(self.db, self.repo, self.task)
        previous = review.review_target_state(self.db, self.task)
        self.edit(ACTION, "replace", value=inline(FIVE))
        self.assertEqual(review.review_target_state(self.db, self.task), previous)
        self.edit(APPROVE, value=inline(draft()))
        self.assertEqual(review.review_target_state(self.db, self.task), ("", "", "", previous[3] + 1))
        self.assertEqual(self.state().selection, "invalidated")

    def test_shared_scope_and_writer_rollback(self):
        review.init_git_repo(self.repo)
        value = self.shared(FIVE)
        self.add(value)
        self.edit(ACTION, "replace", value=value)
        old = self.state()
        target = "Different criterion"
        ref = dict(self.reference(), criterion_digest=contract_criterion_digest("verification", target))
        self.edit("--verification", target, ACTION, "rebind", value=ref, ok=False)
        self.assertEqual(self.state(), old)
        self.assertEqual(self.command("show", self.task).data["task"]["verification"], CHECK)
        self.edit("--verification", target)
        self.assertEqual((self.state().approval, self.state().selection), ("inactive", "invalidated"))
        self.edit("--verification", CHECK)
        self.assertEqual(self.state().selection, "invalidated")
        self.edit(ACTION, "rebind", value=self.reference())
        self.assertEqual(self.state().selection, "selected")

    def test_initial_contract_from_ready_is_isolated(self):
        self.check_initial_contract("ready")

    def test_initial_contract_from_blocked_is_isolated(self):
        self.check_initial_contract("blocked", "--blocked-reason", "Awaiting contract")

    def check_initial_contract(self, status, *extra):
        review.init_git_repo(self.repo)
        shared = self.shared(FIVE)
        added = self.command("add", "--title", "Activation", "--status", status, *extra,
                             "--verification", CHECK)
        self.task = added.data["task"]["task_id"]
        initial = ("--status", "in_progress", "--contract-scope", "Initial",
                   "--contract-acceptance", "Tests pass")
        before = self.database_state()
        for args, value in (
            ((ACTION, "replace"), inline(FIVE)),
            ((APPROVE, ACTION, "replace"), shared),
            ((ACTION, "rebind"), {}),
            ((ACTION, "detach"), None),
            (("--add-note", "Separate"), None),
        ):
            with patch("task_governance_tool.verification_procedure.run_git_bytes") as read:
                rejected = self.edit(*initial, *args, value=value, ok=False)
            read.assert_not_called()
            self.assertEqual(rejected.errors[0]["code"], "contract_activation_forbidden")
            self.assertEqual(self.database_state(), before)
        self.edit(*initial, APPROVE, value=inline(FIVE), ok=False)
        self.assertEqual(self.database_state(), before)

        detached = self.edit(ACTION, "detach")
        self.assertEqual(detached.data["runner_plan_update"]["status"], "unchanged")
        self.assertEqual(self.database_state(), before)
        activated = self.edit(*initial)
        self.assertEqual(activated.data["contract_write"], {"recorded": True, "revision": 1})
        self.assertEqual(activated.data["task"]["status"], "in_progress")
        self.assertIsNone(self.state())
        self.edit("--contract-scope", "Revised", "--contract-acceptance", "Tests pass",
                  "--contract-authority-ref", f"user_instruction:{self.task}:2",
                  "--contract-change-reason", "Revised scope", ACTION, "replace", value=shared)
        state = self.state()
        self.assertEqual((state.contract_revision, state.selection, state.approval), (2, "selected", "approved"))

    def test_contract_revision_and_explicit_selection_are_atomic(self):
        self.add()
        self.edit(ACTION, "replace", value=inline(FIVE))
        old = self.state()
        fields = ("--contract-scope", "Revised scope", "--contract-acceptance", "Tests pass",
                  "--contract-authority-ref", f"user_instruction:{self.task}:2",
                  "--contract-change-reason", "Revised scope")
        reference = self.reference()
        self.edit(*fields, ACTION, "rebind", value=reference, ok=False)
        self.assertEqual(self.state(), old)
        self.edit(*fields, ACTION, "rebind", value=dict(reference, contract_revision=2))
        self.assertEqual((self.state().contract_revision, self.state().selection), (2, "selected"))
        self.edit("--contract-scope", "Third scope", "--contract-acceptance", "Tests pass",
                  "--contract-authority-ref", f"user_instruction:{self.task}:3",
                  "--contract-change-reason", "Revised scope")
        self.assertEqual((self.state().selection, self.state().approval), ("invalidated", "inactive"))

    def test_batch_resolves_one_shared_definition_once_and_checks_every_criterion(self):
        from task_governance_tool import verification_procedure as procedure

        review.init_git_repo(self.repo)
        checks = [f"Run check {i}" for i in range(64)]
        criteria = tuple(contract_criterion_digest("verification", text) for text in checks)
        reference = self.shared(FIVE, criteria=criteria)
        batch = {
            "version": 1, "common": {"review_tier": 2, "status": "ready"},
            "tasks": [{"title": text, "contract": {"scope": "Fixture", "acceptance": "Tests pass"},
                       "verification": text, "verification_procedure": reference} for text in checks],
        }
        decode = procedure.decode_procedure_draft

        def restore(*args, **kwargs):
            # Keep independent storage validation outside the input decoder count.
            with patch.object(procedure, "decode_procedure_draft", decode):
                return procedure.restore_procedure(*args, **kwargs)

        def register(ok):
            with (patch.object(procedure, "run_git_bytes", wraps=procedure.run_git_bytes) as reads,
                  patch.object(procedure, "decode_procedure_draft", wraps=decode) as validated,
                  patch.object(store, "restore_procedure", side_effect=restore)):
                result = self.command("add", "--from-stdin", raw=compact(batch), ok=ok)
            self.assertEqual([call.args[1][:2] for call in reads.call_args_list],
                             [["--literal-pathspecs", "ls-tree"], ["cat-file", "blob"]])
            self.assertEqual(validated.call_count, 1)
            return result

        entries = register(True).data["tasks"]
        self.assertEqual(len(entries), 64)
        with closing(connect_existing(self.db)) as db:
            for entry, expected in zip(entries, criteria, strict=True):
                state = store.read(db, self.target.project.project_id, entry["task"]["task_id"])
                self.assertEqual(state.criterion_digest, expected)
                self.assertEqual(state.procedure.criteria, criteria)
                self.assertEqual(state.procedure.draft_bytes(), compact(FIVE))
        before = self.database_state()
        batch["tasks"][-1]["verification"] = "Outside the approved scope"
        denied = register(False)
        self.assertEqual(denied.errors[0]["code"], "verification_procedure_scope_mismatch")
        self.assertEqual(denied.data["tasks"], [])
        self.assertEqual(self.database_state(), before)

    def test_shared_reuse_requires_exact_reference_and_fresh_registration(self):
        review.init_git_repo(self.repo)
        source = self.shared(FIVE)
        for changed, code in (
            (dict(source, extra="unexpected"), "invalid_argument"),
            (dict(source, path="absent.json"), "verification_procedure_unavailable"),
            (dict(source, digest="sha256:" + "0" * 64), "verification_procedure_changed"),
        ):
            with self.subTest(reference=changed):
                result = self.command("add", "--from-stdin", raw=registration(source, changed, status="ready"),
                                      ok=False)
                self.assertEqual(result.errors[0]["code"], code)
                self.assertEqual(result.data["tasks"], [])
        self.command("add", "--from-stdin", raw=registration(source, source, status="ready"))
        self.shared(draft())
        stale = self.command("add", "--from-stdin", raw=registration(source, status="ready"), ok=False)
        self.assertEqual(stale.errors[0]["code"], "verification_procedure_changed")
        with closing(connect_existing(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 2)

    def test_canonical_draft_limits_on_registration_and_edit(self):
        from task_governance_tool import verification_procedure
        from tests.test_runner_procedure_input import CRITERIA

        review.init_git_repo(self.repo)
        self.add()
        required = contract_criterion_digest("verification", CHECK)
        for criteria in ((), (required,), (*CRITERIA[:63], required)):
            for size in (65_535, 65_536, 65_537):
                definition = sized_draft(size)
                canonical = compact(definition)
                self.assertEqual(len(canonical), size)
                value = self.shared(definition, criteria=criteria) if criteria else inline(definition)
                for args, raw in (
                    (("add", "--from-stdin"), registration(value, status="ready")),
                    (("edit", self.task, APPROVE), compact(value)),
                ):
                    with self.subTest(operation=args[0], criteria=len(criteria), size=size):
                        ok = size <= 65_536
                        if not ok:
                            before = self.database_state()
                        with patch.object(verification_procedure, "run_git_bytes",
                                          wraps=verification_procedure.run_git_bytes) as reads:
                            result = self.command(*args, raw=raw, ok=ok)
                        blobs = sum(call.args[1][:2] == ["cat-file", "blob"] for call in reads.call_args_list)
                        self.assertEqual(blobs, 1 if criteria else 0)
                        if not ok:
                            self.assertEqual(result.errors[0]["code"], "invalid_argument")
                            self.assertEqual(self.database_state(), before)
                            continue
                        task = result.data["tasks"][0]["task"] if args[0] == "add" else result.data["task"]
                        with closing(connect_existing(self.db)) as db:
                            state = store.read(db, self.target.project.project_id, task["task_id"])
                        self.assertEqual(state.procedure.draft_bytes(), canonical)
                        self.assertEqual(state.procedure.criteria, criteria)
                        self.assertEqual(state.procedure.shared_digest, value.get("digest"))

    def test_outer_and_draft_limits_on_registration_and_edit(self):
        self.add()
        value = inline(sized_draft(65536))
        for size in (262143, 262144, 262145):
            for raw in (registration(value, status="ready"), registration(value, inline(FIVE), status="ready")):
                self.command("add", "--from-stdin", raw=raw.ljust(size), ok=size <= 262144)
            self.command("edit", self.task, ACTION, "replace", raw=compact(value).ljust(size), ok=size <= 262144)
        selected = self.state()
        self.assertEqual(len(selected.procedure.draft_bytes()), 65536)
        self.edit(APPROVE, value=inline(sized_draft(65537)), ok=False)
        self.assertEqual(self.state(), selected)

    def test_retired_options_and_wrong_owner_cannot_change_selection(self):
        self.add()
        initial = self.state()
        with self.assertRaisesRegex(CommandLineError, "setup --runner off"):
            self.edit(ACTION, "disable")
        self.edit(ACTION, "rebind", ok=False)
        self.edit(ACTION, "detach", APPROVE, ok=False)
        self.edit(ACTION, "replace", "--title", "Other", value=inline(FIVE), ok=False)
        self.edit(ACTION, "replace", "--read-only", value=inline(FIVE), ok=False)
        with patch.dict(os.environ, CODEX_THREAD_ID=OTHER):
            self.edit(ACTION, "replace", value=inline(FIVE), ok=False)
        self.assertEqual(self.state(), initial)

    def test_contract_metadata_is_checked_before_preparation_and_under_the_writer(self):
        from task_governance_tool import tasks

        self.add()
        reference = self.reference()
        original = self.state()
        with closing(connect_existing(self.db)) as db:
            timestamp = db.execute(
                "SELECT created_at FROM task_contract_revisions WHERE task_id=?", (self.task,),
            ).fetchone()[0]

        def set_time(value):
            with closing(connect_existing(self.db)) as db, db:
                db.execute("UPDATE task_contract_revisions SET created_at=? WHERE task_id=?", (value, self.task))

        lock = tasks.lock_and_reread_edit_owner

        def corrupt_before_lock(*args, **kwargs):
            set_time("not-a-timestamp")
            return lock(*args, **kwargs)

        for args, value in (
            ((APPROVE,), inline(draft())),
            ((ACTION, "rebind"), reference),
            ((ACTION, "detach"), None),
            (("--verification", "Changed", ACTION, "replace"), inline(draft())),
            (("--contract-scope", "Revised", "--contract-acceptance", "Checks pass",
              "--contract-authority-ref", f"user_instruction:{self.task}:2",
              "--contract-change-reason", "Revised scope", ACTION, "rebind"),
             dict(reference, contract_revision=2)),
        ):
            for preflight in (True, False):
                with self.subTest(args=args, preflight=preflight):
                    set_time("not-a-timestamp" if preflight else timestamp)
                    with patch.object(tasks, "lock_and_reread_edit_owner", side_effect=corrupt_before_lock) as writer:
                        denied = self.edit(*args, value=value, ok=False)
                    self.assertEqual(denied.errors[0]["code"], "internal_error")
                    self.assertEqual(writer.call_count, 0 if preflight else 1)
                    set_time(timestamp)
                    self.assertEqual(self.state(), original)
                    self.assertEqual(self.command("show", self.task).data["task"]["verification"], CHECK)

    def test_selection_projection_failure_rolls_back_before_outer_commit(self):
        from task_governance_tool import tasks
        from tests.test_runner_procedure_store import writer

        self.add()
        for action in ("rebind", "detach"):
            if action == "detach":
                self.edit(ACTION, "replace", value=inline(FIVE))
            original = self.state()
            fields = {"verification_procedure": self.reference()} if action == "rebind" else {}

            def fail_projection(db, *args, **kwargs):
                changed = store.read(db, original.project_id, self.task)
                self.assertEqual(changed.revision, original.revision + 1)
                raise sqlite3.OperationalError("late projection")

            with closing(connect_existing(self.db)) as db, writer(db):
                with patch.object(tasks.task_ownership, "project_tasks", side_effect=fail_projection):
                    with self.assertRaisesRegex(sqlite3.OperationalError, "late projection"):
                        tasks.edit_task(db, self.target.project, self.task, runner_candidate=True,
                                        selection_action=action, caller=cli.capture_caller_identity(), **fields)
                self.assertTrue(db.in_transaction)
            self.assertEqual(self.state(), original)

    def test_shared_git_resolution_is_forbidden_in_outer_writer_but_inline_is_allowed(self):
        from task_governance_tool import tasks
        from tests.test_runner_procedure_store import TASK, writer

        review.init_git_repo(self.repo)
        shared = self.shared(FIVE)
        self.add()
        options = dict(runner_candidate=True, caller=cli.capture_caller_identity())
        with closing(connect_existing(self.db)) as db, writer(db), patch(
            "task_governance_tool.git_snapshot.run_git_stream",
        ) as git_read:
            with self.assertRaisesRegex(tasks.TaskRepositoryError, "Git preflight"):
                tasks.add_task(db, self.target.project, title="Shared", verification_procedure=shared, **TASK, **options)
            with self.assertRaisesRegex(tasks.TaskRepositoryError, "Git preflight"):
                tasks.edit_task(db, self.target.project, self.task, verification_procedure=shared, **options)
            git_read.assert_not_called()
            tasks.add_task(db, self.target.project, title="Inline", verification_procedure=inline(FIVE), **TASK, **options)
            tasks.edit_task(db, self.target.project, self.task, verification_procedure=inline(draft()), **options)
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 2)
        self.assertEqual(len(self.state().procedure.steps), 1)

    def test_recognized_legacy_steps_reject_private_literals_before_guidance(self):
        review.init_git_repo(self.repo)
        self.add()
        before = self.database_state()
        literal = "api_key=FIXTURE_SECRET"
        for version, legacy in enumerate(legacy_steps(argv=[literal]), start=1):
            definition = draft(version=version, steps=[legacy])
            for value in (inline(definition), self.shared(definition)):
                with self.subTest(version=version, kind=value["kind"]):
                    for result in (
                        self.command("add", "--from-stdin", raw=registration(value, status="ready"), ok=False),
                        self.edit(ACTION, "replace", value=value, ok=False),
                        self.edit(APPROVE, value=value, ok=False),
                    ):
                        self.assertEqual(result.errors[0]["code"], "privacy_rejected")
                        self.assertNotIn(literal, str(result))
                    self.assertEqual(self.database_state(), before)

    def test_retired_draft_guidance_reaches_registration_and_edit_without_disclosing_input(self):
        self.add()
        original = self.state()
        for version in (1, 2):
            legacy = inline(draft(version=version, steps=[step(argv=["private-fixture"], timeout_seconds=60)]))
            for result in (
                self.command("add", "--from-stdin", raw=registration(legacy, status="ready"), ok=False),
                self.edit(ACTION, "replace", value=legacy, ok=False),
                self.edit(APPROVE, value=legacy, ok=False),
            ):
                self.assertEqual(result.errors[0]["code"], "invalid_argument")
                self.assertIn("version 3", result.errors[0]["message"])
                self.assertNotIn("private-fixture", str(result.errors))
        self.assertEqual(self.state(), original)

    def test_cancelled_retains_only_selection_detach(self):
        self.add()
        self.edit(ACTION, "replace", value=inline(FIVE))
        self.edit("--status", "cancelled")
        original = self.state()
        with self.assertRaisesRegex(CommandLineError, "setup --runner off"):
            self.edit(ACTION, "disable")
        self.edit(ACTION, "replace", value=inline(FIVE), ok=False)
        self.edit(ACTION, "rebind", value=self.reference(), ok=False)
        self.edit("--verification", "Changed", ACTION, "detach", ok=False)
        self.edit("--status", "in_progress", "--verification", "Changed", ACTION, "replace",
                  value=inline(draft()), ok=False)
        self.edit("--status", "in_progress", APPROVE, value=inline(draft()), ok=False)
        self.assertEqual(self.state(), original)
        self.assertEqual(self.command("show", self.task).data["task"]["verification"], CHECK)
        result = self.edit(ACTION, "detach")
        self.assertEqual(self.state().selection, "unbound")
        self.assertIsNone(result.data["event"])
        self.assertEqual(result.data["task"]["status"], "cancelled")

    def test_completed_task_requires_reopen_even_for_detach(self):
        result = self.command("add", "--title", "Completion", "--status", "in_progress",
                              "--contract-scope", "Fixture", "--contract-acceptance", "Checks pass",
                              "--review-tier", "0", "--verification", CHECK)
        self.task = result.data["task"]["task_id"]
        self.edit(ACTION, "replace", value=inline(FIVE))
        self.edit("--verification-not-required", "Fixture completed without execution")
        self.assertEqual(self.state().selection, "invalidated")
        seed_review_evidence(self.db, self.task)
        self.edit("--status", "done", "--verification-complete", "--review-complete", "--commit-not-required")
        with self.assertRaisesRegex(CommandLineError, "setup --runner off"):
            self.edit(ACTION, "disable")
        denied = self.edit(ACTION, "detach", ok=False)
        self.assertEqual(denied.errors[0]["code"], "done_task_requires_reopen")
        self.assertEqual(self.state().selection, "invalidated")
        self.edit("--status", "in_progress", "--reopen-reason", "Edit selection")
        self.edit(ACTION, "detach")
        self.assertEqual(self.state().selection, "unbound")

    def test_shared_blob_limit_and_invalid_batch_are_atomic(self):
        review.init_git_repo(self.repo)
        for size in (262143, 262144, 262145):
            value = self.shared(sized_draft(65536), size=size)
            self.command("add", "--from-stdin", raw=registration(inline(FIVE), value, status="ready"),
                         ok=size <= 262144)
        with closing(connect_existing(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 4)
            self.assertEqual(db.execute("SELECT count(*) FROM task_verification_procedures").fetchone()[0], 4)

    def test_multiple_tasks_rollback_if_last_procedure_write_fails(self):
        save = store._save
        def fail_second(db, state):
            if db.execute("SELECT count(*) FROM task_verification_procedures").fetchone()[0]:
                raise sqlite3.OperationalError("fixture")
            return save(db, state)

        with patch.object(store, "_save", side_effect=fail_second) as writes:
            self.command("add", "--from-stdin", raw=registration(inline(FIVE), inline(FIVE), status="ready"), ok=False)
        self.assertEqual(writes.call_count, 2)
        with closing(connect_existing(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM task_verification_procedures").fetchone()[0], 0)

    def test_concurrent_selection_rejects_stale_preflight_and_rolls_back_criterion(self):
        from task_governance_tool import tasks
        self.add()
        original = self.state()
        lock = tasks.lock_and_reread_edit_owner

        def concurrent(*args, **kwargs):
            with closing(connect_existing(self.db)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                store.bind_initial(db, original.project_id, self.task, expected=original)
            return lock(*args, **kwargs)

        with patch.object(tasks, "lock_and_reread_edit_owner", side_effect=concurrent):
            self.edit("--verification", "New criterion", ACTION, "detach", ok=False)
        self.assertEqual(self.state().selection, "selected")
        self.assertEqual(self.command("show", self.task).data["task"]["verification"], CHECK)

    def test_no_execution_or_plan_publication_on_approval_selection_or_criterion_change(self):
        from task_governance_tool import verification_runner_plan_publisher as publisher
        from task_governance_tool import verification_runner_service as runner
        with patch.object(publisher, "_publish_configuration") as publish, patch.object(
            runner, "_persist_launch_intent",
        ) as launch:
            self.add()
            self.edit(ACTION, "replace", value=inline(FIVE))
            self.edit("--verification", "New criterion", ACTION, "replace", value=inline(draft()))
            self.edit(ACTION, "detach")
            publish.assert_not_called()
            launch.assert_not_called()

    def test_concurrent_contract_only_edits_replay_or_serialize_with_and_without_selection(self):
        from task_governance_tool import tasks
        from tests.test_runner_procedure_store import procedure, writer
        from tests.test_task_contracts import durable_contract_state

        lock = tasks.lock_and_reread_edit_owner
        for selected in (False, True):
            for replay in (True, False):
                with self.subTest(selected=selected, replay=replay):
                    added = self.command("add", "--title", "Concurrent revisions", "--status", "ready",
                                         "--contract-scope", "Initial", "--contract-acceptance", "Tests pass",
                                         "--verification", CHECK)
                    self.task = added.data["task"]["task_id"]
                    if selected:
                        with closing(connect_existing(self.db)) as db, writer(db):
                            store.update(db, self.target.project.project_id, self.task,
                                         expected=None, approved=procedure(), action="replace")
                    fields = ("--contract-acceptance", "Tests pass",
                              "--contract-authority-ref", f"user_instruction:{self.task}:2",
                              "--contract-change-reason", "Change scope")
                    committed = []

                    def concurrent(*args, **kwargs):
                        # A second connection commits between the first reader and its writer.
                        with patch.object(tasks, "lock_and_reread_edit_owner", lock):
                            first = self.edit("--contract-scope", "First", *fields)
                        self.assertEqual(first.data["contract_write"], {"recorded": True, "revision": 2})
                        committed.append((durable_contract_state(self.db, self.task), self.state()))
                        return lock(*args, **kwargs)

                    with patch.object(tasks, "lock_and_reread_edit_owner", side_effect=concurrent):
                        result = self.edit("--contract-scope", "First" if replay else "Second", *fields)
                    (before, state), = committed
                    self.assertEqual(self.state(), state)
                    if selected:
                        self.assertEqual((state.selection, state.approval), ("invalidated", "inactive"))
                    else:
                        self.assertIsNone(state)
                    after = durable_contract_state(self.db, self.task)
                    if replay:
                        self.assertEqual(result.data["contract_write"], {"recorded": False, "revision": 2})
                        self.assertIsNone(result.data["event"])
                        self.assertEqual(result.data["changed_fields"], [])
                        self.assertEqual(after, before)
                    else:
                        self.assertEqual(result.data["contract_write"], {"recorded": True, "revision": 3})
                        self.assertEqual([(r["revision"], r["scope"], r["authority_ref"]) for r in after[1][1:]],
                                         [(2, "First", f"user_instruction:{self.task}:2"),
                                          (3, "Second", f"user_instruction:{self.task}:3")])
                        self.assertEqual(sum(e["event_type"] == "contract_revised" for e in after[2]), 2)


def validate_candidate_rows(db):
    for project_id, task_id in db.execute("SELECT project_id, task_id FROM task_verification_procedures"):
        store.read(db, project_id, task_id)
