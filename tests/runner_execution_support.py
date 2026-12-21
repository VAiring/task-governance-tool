"""Private installed Runner candidate with an owned Task and a staged change."""

from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from tests.current_database_fixture_support import initialize_current_test_database
from tests.m14_test_support import make_current_physical_install
from tests.test_m242_runner_git import commit, git
from tests.test_runner_procedure_edit import validate_candidate_rows
from tests.test_runner_procedure_input import draft, step
from tests.test_runner_procedure_store import TASK, install, writer
from task_governance_tool import runner_procedure_store as store
from task_governance_tool import schema_collection_task_indexes as schema
from task_governance_tool.schema_review_continuation import _owned_fingerprint
from task_governance_tool.session_identity import capture_caller_identity
from task_governance_tool.sqlite_connection import connect_existing
from task_governance_tool.state_resolver import canonical_state_paths
from task_governance_tool.storage import resolve_database_target
from task_governance_tool.tasks import add_task
from task_governance_tool.verification_procedure import ResolvedProcedure
from task_governance_tool.verification_runner_plan import PLAN_RELATIVE_PATH
from task_governance_tool.verification_runner_repository import candidate_provenance_statements
from tools.test_lanes import isolated_cli_caller


def install_candidate_provenance(db):
    for statement in candidate_provenance_statements():
        db.execute(statement)


class RunnerExecutionCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(isolated_cli_caller())
        self.caller = capture_caller_identity()
        # Restoring an empty variable via putenv removes it on Windows.
        # Leave empty values in place and restore only what we actually remove.
        for key, value in os.environ.copy().items():
            if key.startswith("GIT_") and value:
                self.addCleanup(os.environ.__setitem__, key, value)
                del os.environ[key]
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.install = make_current_physical_install(root, git_managed=True)
        self.repo, self.skill = self.install.project_root, self.install.skill_root
        self.config = self.skill / PLAN_RELATIVE_PATH
        self.config.parent.mkdir(exist_ok=True)
        self.grant(True)
        (self.repo / ".gitignore").write_text("/.taskgov/\n/.agents/\n", encoding="utf-8")
        source = self.repo / "focused.py"
        source.write_text("print('base')\n", encoding="utf-8")
        git(self.repo, "add", ".gitignore", source.name)
        self.base = commit(self.repo, "Base")
        source.write_text("print('candidate')\n", encoding="utf-8")
        git(self.repo, "add", source.name)

        self.db = canonical_state_paths(self.skill, repo=self.repo).database
        initialize_current_test_database(repo=self.repo, db=self.db)
        target = resolve_database_target(repo=self.repo, db=self.db, script_path=self.install.entrypoint)
        self.target = replace(target, skill_root=self.skill, canonical_fixed=True)
        with closing(connect_existing(self.db)) as db, db:
            task = add_task(db, target.project, title="Runner candidate", status="in_progress",
                            caller=self.caller, review_tier=2, **TASK).task
            self.task = task["task_id"]
            self.key = target.project.project_id, self.task
            install(db)
            install_candidate_provenance(db)
            fingerprint = _owned_fingerprint(db, schema._owned_names())
        self.enterContext(patch.object(schema, "OWNED_FINGERPRINT", fingerprint))
        self.enterContext(patch.object(schema, "validate_procedure_rows", validate_candidate_rows))

    def grant(self, enabled):
        value = dict(version=3, enabled=enabled, revision=uuid4().hex)
        self.config.write_text(json.dumps(value), encoding="utf-8")

    def change_index_at_capture(self, db, phase):
        if phase == "capture":
            self.assertTrue(db.in_transaction)
            path = self.repo / "focused.py"
            path.write_bytes(path.read_bytes() + b"# later\n")
            git(self.repo, "add", path.name)
        return True

    def state(self):
        with closing(connect_existing(self.db)) as db:
            return store.read(db, *self.key)

    def _change(self, approved, action):
        with closing(connect_existing(self.db)) as db, writer(db):
            return store.update(db, *self.key, expected=store.read(db, *self.key),
                                approved=approved, action=action)

    def approve(self, *, selected=False, value=None):
        if value is None:
            value = ResolvedProcedure(draft(steps=[step(step_id="focused", entrypoint="focused.py", argv=[])]))
        return self._change(value, "replace" if selected else None)

    def detach(self):
        return self._change(None, "detach")
