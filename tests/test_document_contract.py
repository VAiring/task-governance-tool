from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from unittest import mock

from tools import document_contract as contract


ROOT = Path(__file__).resolve().parents[1]

EXPECTED_CANONICAL_DOCS = (
    "AGENTS.md",
    "README.md",
    "docs/authority.md",
    "docs/specification.md",
    "docs/design.md",
    "docs/viewer-specification.md",
    "docs/viewer-design.md",
    "docs/runner-plan-authoring-specification.md",
    "docs/runner-plan-authoring-design.md",
    "docs/task-operation-specification.md",
    "docs/task-operation-design.md",
    "docs/runner-execution-specification.md",
    "docs/runner-execution-design.md",
    "docs/evidence-specification.md",
    "docs/evidence-design.md",
    "docs/review-completion-specification.md",
    "docs/review-completion-design.md",
    "docs/setup-state-specification.md",
    "docs/setup-state-design.md",
    "docs/database-specification.md",
    "docs/database-design.md",
    "plan.md",
    "docs/state-layout-separation-plan.md",
    "docs/verification-declaration-plan.md",
    "docs/session-usage-plan.md",
    "docs/usage-continuation-plan.md",
    "docs/review-finalization-plan.md",
    "docs/usage-response-attribution-design.md",
    "docs/review-continuation-plan.md",
    "docs/review-answer-collection-design.md",
    "docs/operation-admission-plan.md",
    "docs/logger-design.md",
    "docs/async-backup-plan.md",
    "docs/backup-validation-reuse-plan.md",
    "docs/integrity-validation-plan.md",
    "docs/integrity-validation-inventory.md",
    "docs/automatic-completion-redesign-plan.md",
    "docs/history/README.md",
)
EXPECTED_METRIC_DOCS = EXPECTED_CANONICAL_DOCS + (
    "docs/release-install.md",
    "docs/artifact-authoring.md",
)
FIXTURE_LINK_TARGETS = (
    "LICENSE",
    "requirements-dev.txt",
    "ruff.toml",
    "docs/investigations/delegated-verification-redesign-2026-12-05/design.md",
    "docs/proposals/review-wait-notification.md",
    "docs/proposals/integrity-check-placement-proposal-v2.1.md",
    "docs/releases/v0.10.0.md",
    "docs/releases/v0.11.0.md",
    "docs/releases/v0.12.0.md",
    "docs/releases/v0.13.0.md",
    "task-governance-tool/LICENSE",
    "task-governance-tool/SKILL.md",
    "task-governance-tool/references/cli_contracts.md",
    "task-governance-tool/references/runner_application.md",
    "task-governance-tool/references/task_workflow.md",
    "task-governance-tool/references/usage_hooks.md",
    "task-governance-tool/references/review_wait.md",
    "task-governance-tool/scripts/task_governance_tool/tasks.py",
    "task-governance-tool/scripts/task_governance_tool/verification_runner_service.py",
    "tests/evidence_reader_oracle.py",
    "tests/test_delegated_verification_integration.py",
    "tests/test_m242_runner_service.py",
    "tests/test_python314_exception_reporting.py",
    "tests/test_task_validation.py",
    "tools/test_lanes.py",
)
class DocumentContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if tuple(contract.CANONICAL_DOCS) != EXPECTED_CANONICAL_DOCS:
            raise AssertionError("canonical documentation inventory drifted")
        if tuple(contract.METRIC_DOCS) != EXPECTED_METRIC_DOCS:
            raise AssertionError("documentation metric inventory drifted")
        files = set(EXPECTED_METRIC_DOCS) | set(FIXTURE_LINK_TARGETS) | {
            ".ignore",
            ".gitignore",
        }
        files.update(
            path.relative_to(ROOT).as_posix()
            for path in (ROOT / "docs" / "history").rglob("*.md")
        )
        cls.fixture_files = tuple(sorted(files))

    @contextmanager
    def fixture(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in self.fixture_files:
                source = ROOT.joinpath(*relative.split("/"))
                target = root.joinpath(*relative.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            yield root

    @staticmethod
    def replace(root: Path, relative: str, old: str, new: str) -> None:
        path = root.joinpath(*relative.split("/"))
        text = path.read_text(encoding="utf-8")
        if text.count(old) != 1:
            raise AssertionError(f"expected one replacement in {relative}: {old!r}")
        path.write_bytes(text.replace(old, new).encode("utf-8"))

    @staticmethod
    def append(root: Path, relative: str, text: str) -> None:
        path = root.joinpath(*relative.split("/"))
        original = path.read_text(encoding="utf-8")
        path.write_bytes((original + text).encode("utf-8"))

    @staticmethod
    def registry(root: Path) -> dict[str, object]:
        text = (root / contract.AUTHORITY).read_text(encoding="utf-8")
        start = text.index("```json\n") + len("```json\n")
        end = text.index("\n```", start)
        return json.loads(text[start:end])

    @staticmethod
    def write_registry(root: Path, registry: dict[str, object]) -> None:
        path = root / contract.AUTHORITY
        text = path.read_text(encoding="utf-8")
        start = text.index("```json\n") + len("```json\n")
        end = text.index("\n```", start)
        payload = json.dumps(registry, ensure_ascii=False, indent=2)
        path.write_bytes((text[:start] + payload + text[end:]).encode("utf-8"))

    @staticmethod
    def add_history_capture(
        root: Path,
        relative: str,
        body: str,
        *,
        index_count: int,
    ) -> None:
        capture = root / "docs" / "history" / relative
        capture.parent.mkdir(parents=True, exist_ok=True)
        capture.write_bytes(body.encode("utf-8"))
        if index_count:
            links = "\n".join(
                f"- [Fixture capture]({relative})" for _ in range(index_count)
            )
            DocumentContractTests.append(
                root,
                contract.HISTORY_INDEX,
                f"\n## Fixture Capture\n\n{links}\n",
            )

    @staticmethod
    def codes(result: contract.Result) -> set[str]:
        return {issue.code for issue in result.issues}

    def test_current_repository_is_deterministic_read_only_and_cli_compatible(self):
        before = {
            relative: hashlib.sha256(
                ROOT.joinpath(*relative.split("/")).read_bytes()
            ).hexdigest()
            for relative in self.fixture_files
        }
        first = contract.check_document_contract(ROOT)
        second = contract.check_document_contract(ROOT)
        self.assertTrue(first.ok, first.issues)
        self.assertEqual(first, second)
        after = {
            relative: hashlib.sha256(
                ROOT.joinpath(*relative.split("/")).read_bytes()
            ).hexdigest()
            for relative in self.fixture_files
        }
        self.assertEqual(before, after)

        text_run = subprocess.run(
            [sys.executable, "tools/document_contract.py", "--repo", str(ROOT)],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(text_run.returncode, 0, text_run.stdout + text_run.stderr)
        self.assertIn("document contract: PASS", text_run.stdout)
        json_run = subprocess.run(
            [
                sys.executable,
                "tools/document_contract.py",
                "--repo",
                str(ROOT),
                "--json",
            ],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(json_run.returncode, 0, json_run.stdout + json_run.stderr)
        payload = json.loads(json_run.stdout)
        self.assertEqual(set(payload), {"issues", "metrics", "ok"})
        self.assertTrue(payload["ok"])
        self.assertEqual(
            {item["path"] for item in payload["metrics"]},
            set(EXPECTED_METRIC_DOCS),
        )
        self.assertTrue(
            all(set(item) == {"bytes", "lines", "path"} for item in payload["metrics"])
        )

    def test_package_operation_links_validate_real_sections_without_changing_authority(self):
        for name, fragment in (("task_workflow", "set-the-review-target"),
                               ("usage_hooks", "installation-and-trust"),
                               ("review_wait", "normal-wait")):
            with self.subTest(reference=name), self.fixture() as root:
                result = contract.check_document_contract(root)
                self.assertTrue(result.ok, result.issues)
                self.assertEqual({metric.path for metric in result.metrics}, set(EXPECTED_METRIC_DOCS))
                self.replace(root, "README.md",
                             f"task-governance-tool/references/{name}.md#{fragment}",
                             f"task-governance-tool/references/{name}.md#missing-operation")
                self.assertIn("link_anchor", self.codes(contract.check_document_contract(root)))
        with self.fixture() as root:
            self.replace(root, "task-governance-tool/references/cli_contracts.md",
                         "### Runner Plan Actions", "### Renamed Plan Operations")
            result = contract.check_document_contract(root)
            self.assertTrue(result.ok, result.issues)
            self.replace(root, "task-governance-tool/references/cli_contracts.md",
                         '<a id="runner-plan-actions"></a>',
                         '<a id="removed-plan-actions"></a>')
            self.assertIn("link_anchor", self.codes(contract.check_document_contract(root)))

    def test_cli_internal_exception_is_sanitized(self):
        secret = "private-internal-exception-sentinel"
        output = io.StringIO()
        with mock.patch.object(
            contract,
            "check_document_contract",
            side_effect=RuntimeError(secret),
        ), redirect_stdout(output):
            return_code = contract.main(["--repo", str(ROOT), "--json"])

        serialized = output.getvalue()
        payload = json.loads(serialized)
        self.assertEqual(return_code, 1)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["issues"][0]["code"], "checker_internal_error")
        self.assertNotIn(secret, serialized)
        self.assertNotIn("Traceback", serialized)

    def test_registry_v31_is_closed(self):
        expected = {
            "schema": "taskgov-document-authority-v31",
            "mandatory_start": [
                "AGENTS.md",
                "docs/authority.md",
                "live_task_contract",
            ],
            "current": [
                "docs/specification.md", "docs/design.md", "plan.md",
                "docs/viewer-specification.md", "docs/viewer-design.md",
                "docs/runner-plan-authoring-specification.md",
                "docs/runner-plan-authoring-design.md",
                "docs/task-operation-specification.md",
                "docs/task-operation-design.md",
                "docs/runner-execution-specification.md",
                "docs/runner-execution-design.md",
                "docs/evidence-specification.md",
                "docs/evidence-design.md",
                "docs/review-completion-specification.md",
                "docs/review-completion-design.md",
                "docs/setup-state-specification.md",
                "docs/setup-state-design.md",
                "docs/database-specification.md",
                "docs/database-design.md",
            ],
            "mixed_execution": [],
            "conditional": [
                "docs/state-layout-separation-plan.md",
                "docs/verification-declaration-plan.md",
                "docs/session-usage-plan.md",
                "docs/usage-continuation-plan.md",
                "docs/review-finalization-plan.md",
                "docs/usage-response-attribution-design.md",
                "docs/review-continuation-plan.md",
                "docs/review-answer-collection-design.md",
                "docs/operation-admission-plan.md",
                "docs/logger-design.md",
                "docs/async-backup-plan.md",
                "docs/backup-validation-reuse-plan.md",
                "docs/integrity-validation-plan.md",
                "docs/automatic-completion-redesign-plan.md",
            ],
            "history_index": "docs/history/README.md",
        }
        with self.fixture() as root:
            registry = self.registry(root)
            self.assertEqual(registry, expected)
            self.write_registry(root, dict(reversed(tuple(registry.items()))))
            self.assertTrue(contract.check_document_contract(root).ok)

        mutations = (
            ("old_schema", lambda value: value.__setitem__("schema", "taskgov-document-authority-v7")),
            (
                "execution_route",
                lambda value: value["mixed_execution"].append(
                    {"path": "docs/extra-owner.md"}
                ),
            ),
            (
                "conditional_route",
                lambda value: value["conditional"].append("docs/conditional.md"),
            ),
            ("missing_owner", lambda value: value["current"].pop()),
            ("unknown_key", lambda value: value.__setitem__("unknown", [])),
        )
        for name, mutate in mutations:
            with self.subTest(registry_mutation=name), self.fixture() as root:
                registry = self.registry(root)
                mutate(registry)
                self.write_registry(root, registry)
                self.assertIn(
                    "authority_registry",
                    self.codes(contract.check_document_contract(root)),
                )

    def test_response_usage_design_remains_conditional_and_routed(self):
        for source in (contract.AUTHORITY, contract.DESIGN):
            with self.subTest(source=source), self.fixture() as root:
                self.replace(root, source, "](usage-response-attribution-design.md)", "](database-design.md)")
                self.assertIn("authority_route", self.codes(contract.check_document_contract(root)))
        with self.fixture() as root:
            registry = self.registry(root)
            registry["conditional"].remove("docs/usage-response-attribution-design.md")
            registry["current"].append("docs/usage-response-attribution-design.md")
            self.write_registry(root, registry)
            self.assertIn("authority_registry", self.codes(contract.check_document_contract(root)))

    def test_review_answer_collection_design_remains_conditional_and_routed(self):
        with self.fixture() as root:
            self.replace(
                root,
                contract.AUTHORITY,
                "](review-answer-collection-design.md)",
                "](review-completion-design.md)",
            )
            self.assertIn(
                "authority_route", self.codes(contract.check_document_contract(root))
            )

        with self.fixture() as root:
            registry = self.registry(root)
            registry["conditional"].remove("docs/review-answer-collection-design.md")
            registry["current"].append("docs/review-answer-collection-design.md")
            self.write_registry(root, registry)
            self.assertIn(
                "authority_registry", self.codes(contract.check_document_contract(root))
            )

        with self.fixture() as root:
            root.joinpath("docs/review-answer-collection-design.md").unlink()
            self.assertIn(
                "document_unavailable", self.codes(contract.check_document_contract(root))
            )

    def test_automatic_completion_redesign_stays_conditional_and_routed(self):
        name = "automatic-completion-redesign-plan.md"
        with self.fixture() as root:
            registry = self.registry(root)
            registry["conditional"].remove(f"docs/{name}")
            registry["current"].append(f"docs/{name}")
            self.write_registry(root, registry)
            self.assertIn("authority_registry", self.codes(contract.check_document_contract(root)))
        with self.fixture() as root:
            self.replace(root, contract.AUTHORITY, f"]({name})", "](review-finalization-plan.md)")
            self.assertIn("authority_route", self.codes(contract.check_document_contract(root)))

    def test_integrity_transition_keeps_conditional_owner_and_coverage(self):
        with self.fixture() as root:
            registry = self.registry(root)
            registry["conditional"].remove("docs/integrity-validation-plan.md")
            registry["current"].append("docs/integrity-validation-plan.md")
            self.write_registry(root, registry)
            self.assertIn("authority_registry", self.codes(contract.check_document_contract(root)))
        for name in ("integrity-validation-plan.md", "integrity-validation-inventory.md"):
            with self.subTest(name=name), self.fixture() as root:
                self.replace(root, contract.AUTHORITY, f"]({name})", "](database-design.md)")
                self.assertIn("authority_route", self.codes(contract.check_document_contract(root)))
        with self.fixture() as root:
            root.joinpath("docs/integrity-validation-inventory.md").unlink()
            self.assertIn("document_unavailable", self.codes(contract.check_document_contract(root)))

    def test_viewer_detail_routes_are_required(self):
        for source, destination in (
            (contract.AUTHORITY, "viewer-specification.md"),
            (contract.AUTHORITY, "viewer-design.md"),
            ("docs/specification.md", "viewer-specification.md"),
            (contract.DESIGN, "viewer-design.md"),
        ):
            with self.subTest(source=source, destination=destination), self.fixture() as root:
                self.replace(root, source, f"]({destination})", "](design.md)")
                self.assertIn(
                    "authority_route", self.codes(contract.check_document_contract(root))
                )

    def test_runner_plan_authoring_detail_routes_are_required(self):
        for source, destination in (
            (contract.AUTHORITY, "runner-plan-authoring-specification.md"),
            (contract.AUTHORITY, "runner-plan-authoring-design.md"),
            ("docs/specification.md", "runner-plan-authoring-specification.md"),
            (contract.DESIGN, "runner-plan-authoring-design.md"),
        ):
            with self.subTest(source=source, destination=destination), self.fixture() as root:
                self.replace(root, source, f"]({destination})", "](design.md)")
                self.assertIn(
                    "authority_route", self.codes(contract.check_document_contract(root))
                )

    def test_task_operation_detail_routes_are_required(self):
        for source, destination in (
            (contract.AUTHORITY, "task-operation-specification.md"),
            (contract.AUTHORITY, "task-operation-design.md"),
            ("docs/specification.md", "task-operation-specification.md#task-state-scope-review-and-completion"),
            (contract.DESIGN, "task-operation-design.md#task-state-and-selection"),
        ):
            with self.subTest(source=source, destination=destination), self.fixture() as root:
                self.replace(root, source, f"]({destination})", "](design.md)")
                self.assertIn(
                    "authority_route", self.codes(contract.check_document_contract(root))
                )

    def test_runner_execution_detail_routes_are_required(self):
        for source, destination in (
            (contract.AUTHORITY, "runner-execution-specification.md"),
            (contract.AUTHORITY, "runner-execution-design.md"),
            ("docs/specification.md", "runner-execution-specification.md#trusted-local-verification-runner"),
            (contract.DESIGN, "runner-execution-design.md#trusted-local-runner-architecture"),
            (contract.DESIGN, "runner-execution-design.md#runner-parent-service-and-audit-graph"),
        ):
            with self.subTest(source=source, destination=destination), self.fixture() as root:
                if source == contract.DESIGN:
                    old_link = f"[Runner execution design]({destination})"
                    new_link = "[Runner execution design](design.md)"
                else:
                    old_link = f"]({destination})"
                    new_link = "](design.md)"
                self.replace(root, source, old_link, new_link)
                self.assertIn(
                    "authority_route", self.codes(contract.check_document_contract(root))
                )

    def test_evidence_detail_routes_are_required(self):
        for source, destination in (
            (contract.AUTHORITY, "evidence-specification.md"),
            (contract.AUTHORITY, "evidence-design.md"),
            ("docs/specification.md", "evidence-specification.md#versioned-review-provenance-and-bundle-boundary"),
            ("docs/specification.md", "evidence-specification.md#authority-snapshot-whole-field-criteria-and-references"),
            ("docs/specification.md", "evidence-specification.md#schema-v19-bundle-foundation-schema-v20v21-native-writer-and-evidence-json"),
            ("docs/specification.md", "evidence-specification.md#assurance-evidence-references-and-finding-snapshots"),
            ("docs/specification.md", "evidence-specification.md#canonical-evidence-bundle-and-index-formats"),
            ("docs/specification.md", "evidence-specification.md#evidence-interpretation-and-retired-analyzer-boundary"),
            (contract.DESIGN, "evidence-design.md#provenance-evidence-ledger-and-bundle-structure"),
            (contract.DESIGN, "evidence-design.md#test-only-independent-evidence-reader"),
        ):
            with self.subTest(source=source, destination=destination), self.fixture() as root:
                self.replace(root, source, f"]({destination})", "](design.md)")
                self.assertIn(
                    "authority_route", self.codes(contract.check_document_contract(root))
                )

    def test_review_completion_detail_routes_are_required(self):
        for source, destination in (
            (contract.AUTHORITY, "review-completion-specification.md"),
            (contract.AUTHORITY, "review-completion-design.md"),
            ("docs/specification.md", "review-completion-specification.md#review-target-receipt-and-finding-ledger"),
            ("docs/specification.md", "review-completion-specification.md#git-snapshot-and-target-binding"),
            ("docs/specification.md", "review-completion-specification.md#review-packet"),
            ("docs/specification.md", "review-completion-specification.md#completion-evidence-and-commands"),
            ("docs/specification.md", "review-completion-specification.md#completion-cycle-history"),
            ("docs/specification.md", "review-completion-specification.md#receipt-meaning-and-record"),
            ("docs/specification.md", "review-completion-specification.md#verification-receipt-eligibility-and-manual-completion"),
            ("docs/specification.md", "review-completion-specification.md#public-and-read-projection"),
            (contract.DESIGN, "review-completion-design.md#typed-completion-evidence"),
            (contract.DESIGN, "review-completion-design.md#review-target-and-git-snapshot"),
            (contract.DESIGN, "review-completion-design.md#receipts-findings-and-gate"),
            (contract.DESIGN, "review-completion-design.md#review-packet"),
            (contract.DESIGN, "review-completion-design.md#completion-cycle-history"),
            (contract.DESIGN, "review-completion-design.md#current-schema-v22-manual-receipt-arm-and-bundle-integration"),
        ):
            with self.subTest(source=source, destination=destination), self.fixture() as root:
                if source == "docs/specification.md":
                    old_link = f"[Review and completion specification]({destination})"
                    new_link = "[Review and completion specification](design.md)"
                else:
                    old_link = f"]({destination})"
                    new_link = "](design.md)"
                self.replace(root, source, old_link, new_link)
                self.assertIn(
                    "authority_route", self.codes(contract.check_document_contract(root))
                )

    def test_setup_state_detail_routes_are_required(self):
        for source, destination in (
            (contract.AUTHORITY, "setup-state-specification.md"),
            (contract.AUTHORITY, "setup-state-design.md"),
            ("docs/specification.md", "setup-state-specification.md#doctor-contract"),
            ("docs/specification.md", "setup-state-specification.md#effective-git-ignore-preflight"),
            ("docs/specification.md", "setup-state-specification.md#recovery-candidate-validity-contract"),
            ("docs/specification.md", "setup-state-specification.md#stable-project-identity-and-relocation"),
            ("docs/specification.md", "setup-state-specification.md#setup-recovery-evidence-backup-and-viewer-maintenance"),
            (contract.DESIGN, "setup-state-design.md#fixed-state-resolver"),
            (contract.DESIGN, "setup-state-design.md#stable-project-identity-binding-and-relocation"),
            (contract.DESIGN, "setup-state-design.md#setup-doctor-backup-and-maintenance"),
        ):
            with self.subTest(source=source, destination=destination), self.fixture() as root:
                self.replace(root, source, f"]({destination})", "](design.md)")
                self.assertIn(
                    "authority_route", self.codes(contract.check_document_contract(root))
                )

    def test_active_route_sections_links_and_anchors_fail_closed(self):
        self.assertEqual(
            contract.ROUTE_SECTIONS,
            (
                (
                    contract.AUTHORITY,
                    "## Conditional Automatic Completion Redesign Plan",
                    ("automatic-completion-redesign-plan.md",),
                ),
                (
                    contract.AUTHORITY,
                    "## Conditional Integrity Validation Transition",
                    ("integrity-validation-plan.md", "integrity-validation-inventory.md"),
                ),
                (
                    contract.AUTHORITY,
                    "## Conditional Backup Validation Reuse Plan",
                    ("backup-validation-reuse-plan.md",),
                ),
                (
                    contract.AUTHORITY,
                    "## Conditional Asynchronous Backup Plan",
                    ("async-backup-plan.md",),
                ),
                (
                    contract.AUTHORITY,
                    "## Conditional Logger Design",
                    ("logger-design.md",),
                ),
                (
                    contract.AUTHORITY,
                    "## Conditional Operation Admission Correction",
                    ("operation-admission-plan.md",),
                ),
                (
                    contract.AUTHORITY,
                    "## Conditional Review Answer Collection Design",
                    ("review-answer-collection-design.md",),
                ),
                (
                    contract.AUTHORITY,
                    "## Conditional Review Continuation Plan",
                    ("review-continuation-plan.md",),
                ),
                (
                    contract.AUTHORITY,
                    "## Conditional Usage Continuation Plan",
                    ("usage-continuation-plan.md",),
                ),
                (
                    contract.AUTHORITY,
                    "## Conditional Response Usage Attribution Design",
                    ("usage-response-attribution-design.md",),
                ),
                (
                    contract.DESIGN,
                    "## Conditional Response Usage Attribution Design",
                    ("usage-response-attribution-design.md",),
                ),
                (
                    contract.AUTHORITY,
                    "## Conditional Review Finalization Plan",
                    ("review-finalization-plan.md",),
                ),
                (
                    contract.AUTHORITY,
                    "## Conditional Session Ownership And Usage Design",
                    ("session-usage-plan.md",),
                ),
                (
                    contract.AUTHORITY,
                    "## Verification Declaration Correction",
                    ("verification-declaration-plan.md",),
                ),
                (
                    "docs/authority.md",
                    "## Conditional State Separation Plan",
                    ("state-layout-separation-plan.md",),
                ),
                (contract.AUTHORITY, "## Mandatory Start Set", ("../AGENTS.md",)),
                (
                    contract.AUTHORITY,
                    "## Selective Current Authority",
                    ("specification.md", "design.md", "../plan.md"),
                ),
                (
                    contract.AUTHORITY,
                    "## Viewer Detail Authority",
                    ("viewer-specification.md", "viewer-design.md"),
                ),
                (
                    "docs/specification.md",
                    "## Static Task Viewer",
                    ("viewer-specification.md",),
                ),
                (contract.DESIGN, "## Static Viewer", ("viewer-design.md",)),
                (
                    contract.AUTHORITY,
                    "## Runner Plan Authoring Detail Authority",
                    ("runner-plan-authoring-specification.md", "runner-plan-authoring-design.md"),
                ),
                (
                    "docs/specification.md",
                    "## Current Runner Plan Authoring And Control Contract",
                    ("runner-plan-authoring-specification.md",),
                ),
                (
                    contract.DESIGN,
                    "## Current Runner Plan Authoring And Control Design",
                    ("runner-plan-authoring-design.md",),
                ),
                (
                    contract.AUTHORITY,
                    "## Task Operation Detail Authority",
                    ("task-operation-specification.md", "task-operation-design.md"),
                ),
                (
                    "docs/specification.md",
                    "### Task Selection And Read Commands",
                    ("task-operation-specification.md#task-selection-and-read-commands",),
                ),
                (
                    "docs/specification.md",
                    "## Task State, Scope, Review, And Completion",
                    ("task-operation-specification.md#task-state-scope-review-and-completion",),
                ),
                (
                    "docs/specification.md",
                    "## Reduced Loop Discipline",
                    ("task-operation-specification.md#reduced-loop-discipline",),
                ),
                (
                    "docs/specification.md",
                    "### Typed Checkpoint",
                    ("task-operation-specification.md#typed-checkpoint",),
                ),
                (
                    "docs/specification.md",
                    "## Task Decomposition And Registration",
                    ("task-operation-specification.md#task-decomposition-and-registration",),
                ),
                (
                    "docs/specification.md",
                    "## Stored Task Read And Privacy Contract",
                    ("task-operation-specification.md#stored-task-read-and-privacy-contract",),
                ),
                (
                    "docs/specification.md",
                    "## Stored Contract Pointer Integrity Contract",
                    ("task-operation-specification.md#stored-contract-pointer-integrity-contract",),
                ),
                (
                    contract.DESIGN,
                    "## Task State And Selection",
                    ("task-operation-design.md#task-state-and-selection",),
                ),
                (
                    contract.DESIGN,
                    "## Task Contracts, Checkpoints, Handoffs, And Effort",
                    ("task-operation-design.md#task-contracts-checkpoints-handoffs-and-effort",),
                ),
                (
                    contract.DESIGN,
                    "## Reduced Loop Discipline Design",
                    ("task-operation-design.md#reduced-loop-discipline-design",),
                ),
                (
                    contract.DESIGN,
                    "## Task Decomposition And Registration Design",
                    ("task-operation-design.md#task-decomposition-and-registration-design",),
                ),
                (
                    contract.AUTHORITY,
                    "## Runner Execution Detail Authority",
                    ("runner-execution-specification.md", "runner-execution-design.md"),
                ),
                (
                    "docs/specification.md",
                    "## Trusted-Local Verification Runner",
                    ("runner-execution-specification.md#trusted-local-verification-runner",),
                ),
                (
                    contract.DESIGN,
                    "## Trusted-Local Runner Architecture",
                    ("runner-execution-design.md#trusted-local-runner-architecture",),
                ),
                (
                    contract.DESIGN,
                    "## Runner Parent Service And Audit Graph",
                    ("runner-execution-design.md#runner-parent-service-and-audit-graph",),
                ),
                (
                    contract.AUTHORITY,
                    "## Evidence Detail Authority",
                    ("evidence-specification.md", "evidence-design.md"),
                ),
                (
                    "docs/specification.md",
                    "### Versioned Review Provenance And Bundle Boundary",
                    ("evidence-specification.md#versioned-review-provenance-and-bundle-boundary",),
                ),
                (
                    "docs/specification.md",
                    "### Authority Snapshot, Whole-Field Criteria, And References",
                    ("evidence-specification.md#authority-snapshot-whole-field-criteria-and-references",),
                ),
                (
                    "docs/specification.md",
                    "### Schema-v19 Bundle Foundation, Schema-v20/v21/v22 Native Writer, And Evidence JSON",
                    ("evidence-specification.md#schema-v19-bundle-foundation-schema-v20v21-native-writer-and-evidence-json",),
                ),
                (
                    "docs/specification.md",
                    "### Assurance, Evidence References, And Finding Snapshots",
                    ("evidence-specification.md#assurance-evidence-references-and-finding-snapshots",),
                ),
                (
                    "docs/specification.md",
                    "### Canonical Evidence Bundle And Index Formats",
                    ("evidence-specification.md#canonical-evidence-bundle-and-index-formats",),
                ),
                (
                    "docs/specification.md",
                    "## Evidence Interpretation And Retired Analyzer Boundary",
                    ("evidence-specification.md#evidence-interpretation-and-retired-analyzer-boundary",),
                ),
                (
                    contract.DESIGN,
                    "### Provenance, Evidence Ledger, And Bundle Structure",
                    ("evidence-design.md#provenance-evidence-ledger-and-bundle-structure",),
                ),
                (
                    contract.DESIGN,
                    "## Test-Only Independent Evidence Reader",
                    ("evidence-design.md#test-only-independent-evidence-reader",),
                ),
                (
                    contract.AUTHORITY,
                    "## Review And Completion Detail Authority",
                    ("review-completion-specification.md", "review-completion-design.md"),
                ),
                (
                    "docs/specification.md",
                    "### Review Target, Receipt, And Finding Ledger",
                    ("review-completion-specification.md#review-target-receipt-and-finding-ledger",),
                ),
                (
                    "docs/specification.md",
                    "### Git Snapshot And Target Binding",
                    ("review-completion-specification.md#git-snapshot-and-target-binding",),
                ),
                (
                    "docs/specification.md",
                    "### Review Packet",
                    ("review-completion-specification.md#review-packet",),
                ),
                (
                    "docs/specification.md",
                    "### Completion Evidence And Commands",
                    ("review-completion-specification.md#completion-evidence-and-commands",),
                ),
                (
                    "docs/specification.md",
                    "## Completion Cycle History",
                    ("review-completion-specification.md#completion-cycle-history",),
                ),
                (
                    "docs/specification.md",
                    "### Receipt Meaning And Record",
                    ("review-completion-specification.md#receipt-meaning-and-record",),
                ),
                (
                    "docs/specification.md",
                    "### Verification Receipt Eligibility And Manual Completion",
                    ("review-completion-specification.md#verification-receipt-eligibility-and-manual-completion",),
                ),
                (
                    "docs/specification.md",
                    "### Public And Read Projection",
                    ("review-completion-specification.md#public-and-read-projection",),
                ),
                (
                    contract.DESIGN,
                    "### Typed Completion Evidence",
                    ("review-completion-design.md#typed-completion-evidence",),
                ),
                (
                    contract.DESIGN,
                    "### Review Target And Git Snapshot",
                    ("review-completion-design.md#review-target-and-git-snapshot",),
                ),
                (
                    contract.DESIGN,
                    "### Receipts, Findings, And Gate",
                    ("review-completion-design.md#receipts-findings-and-gate",),
                ),
                (
                    contract.DESIGN,
                    "### Review Packet",
                    ("review-completion-design.md#review-packet",),
                ),
                (
                    contract.DESIGN,
                    "## Completion Cycle History",
                    ("review-completion-design.md#completion-cycle-history",),
                ),
                (
                    contract.DESIGN,
                    "## Current Schema-v22 Manual Receipt Arm And Bundle Integration",
                    ("review-completion-design.md#current-schema-v22-manual-receipt-arm-and-bundle-integration",),
                ),
                (
                    contract.AUTHORITY,
                    "## Setup And State Operation Detail Authority",
                    ("setup-state-specification.md", "setup-state-design.md",),
                ),
                (
                    "docs/specification.md",
                    "### Doctor Contract",
                    ("setup-state-specification.md#doctor-contract",),
                ),
                (
                    "docs/specification.md",
                    "### Effective Git-Ignore Preflight",
                    ("setup-state-specification.md#effective-git-ignore-preflight",),
                ),
                (
                    "docs/specification.md",
                    "## Recovery Candidate Validity Contract",
                    ("setup-state-specification.md#recovery-candidate-validity-contract",),
                ),
                (
                    "docs/specification.md",
                    "## Stable Project Identity And Relocation",
                    ("setup-state-specification.md#stable-project-identity-and-relocation",),
                ),
                (
                    "docs/specification.md",
                    "## Setup, Recovery, Evidence, Backup, And Viewer Maintenance",
                    ("setup-state-specification.md#setup-recovery-evidence-backup-and-viewer-maintenance",),
                ),
                (
                    contract.DESIGN,
                    "### Fixed State Resolver",
                    ("setup-state-design.md#fixed-state-resolver",),
                ),
                (
                    contract.DESIGN,
                    "## Stable Project Identity, Binding, And Relocation",
                    ("setup-state-design.md#stable-project-identity-binding-and-relocation",),
                ),
                (
                    contract.DESIGN,
                    "## Setup, Doctor, Backup, And Maintenance",
                    ("setup-state-design.md#setup-doctor-backup-and-maintenance",),
                ),
                (
                    contract.AUTHORITY,
                    "## Database Persistence And Migration Detail Authority",
                    ("database-specification.md", "database-design.md"),
                ),
                (
                    "docs/specification.md",
                    "### Migration And Activation Boundary",
                    ("database-specification.md#migration-and-activation-boundary",),
                ),
                (
                    "docs/specification.md",
                    "### Initialization And Supported Schemas",
                    ("database-specification.md#initialization-and-supported-schemas",),
                ),
                (
                    "docs/specification.md",
                    "### Schema-v20 Foundation And Admission",
                    ("database-specification.md#schema-v20-foundation-and-admission",),
                ),
                (
                    "docs/specification.md",
                    "### Current Schema-v40 Persistence Contract",
                    ("database-specification.md#current-schema-v22-persistence-contract",),
                ),
                (
                    contract.DESIGN,
                    "### Migration Sequence",
                    ("database-design.md#migration-sequence",),
                ),
                (
                    contract.DESIGN,
                    "### Schema-v20 Physical Foundation",
                    ("database-design.md#schema-v20-physical-foundation",),
                ),
                (
                    contract.DESIGN,
                    "## Current Schema-v40 Ownership, Reviewer Binding, And Task Notes Design",
                    ("database-design.md#session-ownership-migration", "database-design.md#conditional-reviewer-binding-migration", "database-design.md#combined-session-slot-migration", "database-design.md#task-event-note-body-migration", "database-design.md#current-schema-v22-reservation-cleanup-design"),
                ),
                (
                    contract.DESIGN,
                    "## Schema-v21 Runner Gate-Basis Design",
                    ("database-design.md#schema-v21-runner-gate-basis-design",),
                ),
                (
                    contract.AUTHORITY,
                    "## Delegated Repository Operating Guides",
                    ("artifact-authoring.md",),
                ),
                (
                    contract.AUTHORITY,
                    "## Non-Authoritative History",
                    ("history/README.md",),
                ),
            ),
        )
        with self.fixture() as root:
            self.replace(
                root,
                contract.AUTHORITY,
                "- [AGENTS.md](../AGENTS.md)",
                "- mandatory AGENTS route omitted",
            )
            self.assertIn(
                "authority_route", self.codes(contract.check_document_contract(root))
            )

        inert_routes = (
            ("escaped_link", r"- \[AGENTS.md](../AGENTS.md)"),
            ("indented_code", "    - [AGENTS.md](../AGENTS.md)"),
            ("blockquote", "> - [AGENTS.md](../AGENTS.md)"),
            (
                "html_type_1",
                "<pre>\n- [AGENTS.md](../AGENTS.md)\n</pre>",
            ),
            ("html_comment", "<!-- - [AGENTS.md](../AGENTS.md) -->"),
            (
                "html_processing_instruction",
                "<?route\n- [AGENTS.md](../AGENTS.md)\n?>",
            ),
            (
                "html_declaration",
                "<!DOCTYPE\n- [AGENTS.md](../AGENTS.md)\n>",
            ),
            (
                "html_cdata",
                "<![CDATA[\n- [AGENTS.md](../AGENTS.md)\n]]>",
            ),
            ("html_type_6", "<div>\n- [AGENTS.md](../AGENTS.md)\n\n"),
            (
                "html_type_7",
                '<span title="x>y">\n- [AGENTS.md](../AGENTS.md)\n\n',
            ),
            (
                "list_fence",
                "- ~~~markdown\n  - [AGENTS.md](../AGENTS.md)\n  ~~~",
            ),
            (
                "top_fence_quote_content",
                "~~~markdown\n> ~~~\n- [AGENTS.md](../AGENTS.md)\n~~~",
            ),
        )
        for name, replacement in inert_routes:
            # These twelve cases test Markdown visibility, not other owners.
            # The full missing-route, reference-route and container-error cases
            # below retain the route consumer's fail-closed behavior.
            with self.subTest(inert_route=name):
                issues = []
                scan = contract._scan(
                    contract.AUTHORITY,
                    "## Mandatory Start Set\n\n" + replacement + "\n",
                    issues,
                )
                self.assertFalse([link for link in scan.links if link.route_eligible])
                self.assertFalse(issues, issues)

        # A visible but ineligible link still cannot satisfy a required route.
        with self.fixture() as root:
            self.replace(root, contract.AUTHORITY, "- [AGENTS.md](../AGENTS.md)",
                         "> - [AGENTS.md](../AGENTS.md)")
            self.assertIn("authority_route", self.codes(contract.check_document_contract(root)))

        with self.fixture() as root:
            self.replace(
                root,
                contract.AUTHORITY,
                "- [AGENTS.md](../AGENTS.md)",
                "> ~~~markdown\n~~~\n> ~~~\n"
                "- [AGENTS.md](../AGENTS.md)\n~~~",
            )
            codes = self.codes(contract.check_document_contract(root))
            self.assertIn("authority_route", codes)
            self.assertIn("markdown_structure", codes)

        with self.fixture() as root:
            self.replace(
                root,
                contract.AUTHORITY,
                "- [AGENTS.md](../AGENTS.md)",
                "- [AGENTS.md][agents]\n\n[agents]: ../AGENTS.md",
            )
            self.assertIn(
                "authority_route", self.codes(contract.check_document_contract(root))
            )

        with self.fixture() as root:
            self.append(
                root,
                "README.md",
                "\n[Missing anchor](docs/authority.md#missing-anchor)\n",
            )
            self.assertIn(
                "link_anchor", self.codes(contract.check_document_contract(root))
            )

        with self.fixture() as root:
            self.append(root, "README.md", "\n[Unsafe](C:/absolute.md)\n")
            self.assertIn(
                "link_target", self.codes(contract.check_document_contract(root))
            )

        with self.fixture() as root:
            self.append(
                root,
                contract.AUTHORITY,
                '\n<a id="document-authority-index"></a>\n',
            )
            self.assertIn(
                "anchor_duplicate", self.codes(contract.check_document_contract(root))
            )

        with self.fixture() as root:
            root.joinpath(*contract.DESIGN.split("/")).unlink()
            self.assertIn(
                "document_unavailable",
                self.codes(contract.check_document_contract(root)),
            )

    def test_delegated_authoring_guide_route_and_links_are_checked(self):
        with self.fixture() as root:
            self.replace(
                root,
                contract.AUTHORITY,
                "[Artifact authoring](artifact-authoring.md)",
                "Artifact authoring",
            )
            self.assertIn(
                "authority_route", self.codes(contract.check_document_contract(root))
            )

        with self.fixture() as root:
            root.joinpath("docs/artifact-authoring.md").unlink()
            self.assertIn(
                "document_unavailable",
                self.codes(contract.check_document_contract(root)),
            )

        with self.fixture() as root:
            self.append(
                root,
                "docs/artifact-authoring.md",
                "\n[Missing owner section](authority.md#missing-owner)\n",
            )
            self.assertIn(
                "link_anchor", self.codes(contract.check_document_contract(root))
            )

    def test_local_link_resolution_is_exact_and_regular_file_only(self):
        self.assertEqual(
            contract._resolve(
                ROOT,
                "README.md",
                "docs/authority.md#document-authority-index",
            ),
            ("docs/authority.md", "document-authority-index"),
        )
        for target in (
            "license",
            "../outside.md",
            "docs\\authority.md",
            "C:/absolute.md",
            "LICENSE?query=1",
        ):
            with self.subTest(target=target):
                self.assertIsNone(contract._resolve(ROOT, "README.md", target))

        with mock.patch.object(contract, "_is_link_like", return_value=True):
            self.assertIsNone(contract._safe_file(ROOT, "README.md"))

        missing_links = (
            "\n[Missing](docs/does-not-exist.md)\n",
            "\n[Missing][target]\n\n[target]: docs/does-not-exist.md\n",
        )
        for link in missing_links:
            with self.subTest(link=link.strip()), self.fixture() as root:
                self.append(root, "README.md", link)
                self.assertIn(
                    "link_target", self.codes(contract.check_document_contract(root))
                )

    def test_start_reread_and_active_trigger_routes_are_structural(self):
        for relative, heading in (
            ("AGENTS.md", "## Source Of Truth"),
            ("AGENTS.md", "## Reread Rule"),
            (contract.AUTHORITY, "## Trigger Routing"),
        ):
            with self.subTest(section=heading), self.fixture() as root:
                self.replace(root, relative, heading, heading + " Removed")
                self.assertIn(
                    "authority_route",
                    self.codes(contract.check_document_contract(root)),
                )

        with self.fixture() as root:
            path = root / contract.AUTHORITY
            lines = path.read_text(encoding="utf-8").splitlines()
            start = lines.index("## Trigger Routing")
            table_rows = [
                index
                for index in range(start + 1, len(lines))
                if lines[index].startswith("|")
            ]
            self.assertGreaterEqual(len(table_rows), 3)
            del lines[table_rows[-1]]
            path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
            self.assertIn(
                "authority_route", self.codes(contract.check_document_contract(root))
            )

        with self.fixture() as root:
            path = root / contract.AUTHORITY
            lines = path.read_text(encoding="utf-8").splitlines()
            start = lines.index("## Trigger Routing")
            table_rows = [
                index
                for index in range(start + 1, len(lines))
                if lines[index].startswith("|")
            ]
            lines[table_rows[2]], lines[table_rows[3]] = (
                lines[table_rows[3]],
                lines[table_rows[2]],
            )
            path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
            self.assertIn(
                "authority_route", self.codes(contract.check_document_contract(root))
            )

        with self.fixture() as root:
            path = root / contract.AUTHORITY
            lines = path.read_text(encoding="utf-8").splitlines()
            start = lines.index("## Trigger Routing")
            table_rows = [
                index
                for index in range(start + 1, len(lines))
                if lines[index].startswith("|")
            ]
            route = contract._cells(lines[table_rows[2]])[1]
            lines[table_rows[2]] = f"| Arbitrary nonempty trigger prose | {route} |"
            path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
            self.assertTrue(contract.check_document_contract(root).ok)

    def test_agent_feature_detail_routes_retain_current_owners(self):
        required = {
            ("docs/specification.md", "package-runtime-and-generated-state"),
            ("docs/setup-state-specification.md", "same-process-maintenance"),
            ("docs/setup-state-specification.md", "project-state-separation"),
            ("docs/setup-state-specification.md", "optional-feature-selection"),
            ("docs/setup-state-specification.md", "identity-binding-resolver-and-source-selection"),
            ("docs/setup-state-specification.md", "optional-lifecycle-usage-collection"),
            ("docs/setup-state-specification.md", "effective-git-ignore-preflight"),
            ("docs/setup-state-design.md", "fixed-state-resolver"),
            ("docs/review-completion-specification.md", "receipt-meaning-and-record"),
            ("docs/runner-plan-authoring-specification.md", "closed-draft-and-actions"),
            ("docs/viewer-specification.md", "optional-visibility-aware-reload"),
        }
        issues = []
        scan = contract._scan("AGENTS.md", (ROOT / "AGENTS.md").read_text(encoding="utf-8"), issues)
        observed = {
            contract._resolve(ROOT, "AGENTS.md", link.target)
            for link in scan.links if link.route_eligible
        }
        self.assertFalse(issues)
        self.assertLessEqual(required, observed)
        for relative, fragment in required:
            with self.subTest(owner=relative, fragment=fragment):
                target = contract._scan(relative, (ROOT / relative).read_text(encoding="utf-8"), issues)
                self.assertIn(fragment, set(target.anchors) | contract._heading_slugs(target))
        self.assertFalse(issues)

    def test_active_owner_roles_and_live_state_exclusion_are_structural(self):
        for relative in EXPECTED_METRIC_DOCS:
            with self.subTest(owner=relative):
                title = (ROOT / relative).read_text(encoding="utf-8").splitlines()[0]
                issues = []
                scan = contract._scan(relative, title + "\n", issues)
                contract._roles({relative: scan}, None, issues)
                self.assertFalse(issues, issues)
                scan = contract._scan(relative, "# Wrong Document Role\n", issues)
                contract._roles({relative: scan}, None, issues)
                self.assertEqual([(item.code, item.subject) for item in issues],
                                 [("document_role", relative)])

        live_fragments = (
            "\nstatus: in_progress\n",
            "\nreview_target_generation: 7\n",
            "\ntg_verification_receipt_0123456789abcdef\n",
            "\n| status | done |\n",
        )
        for fragment in live_fragments:
            with self.subTest(fragment=fragment.strip()):
                issues = []
                title = (ROOT / "plan.md").read_text(encoding="utf-8").splitlines()[0]
                scan = contract._scan("plan.md", title + "\n" + fragment, issues)
                contract._roles({"plan.md": scan}, None, issues)
                self.assertEqual([(item.code, item.subject) for item in issues],
                                 [("volatile_state", "plan.md")])

        # One complete run retains dispatch to every metric owner, not just a
        # sample path; registry overlap/conditional routes stay in their full tests.
        with self.fixture() as root:
            for relative in EXPECTED_METRIC_DOCS:
                path = root / relative
                lines = path.read_text(encoding="utf-8").splitlines()
                lines[0] = "# Wrong Document Role"
                path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
            self.append(root, "plan.md", live_fragments[0])
            result = contract.check_document_contract(root)
            self.assertEqual({item.subject for item in result.issues if item.code == "document_role"},
                             set(EXPECTED_METRIC_DOCS))
            self.assertIn("volatile_state", self.codes(result))

        with self.fixture() as root:
            self.append(root, "plan.md", "\nThe current task is TG-M99.1.\n")
            self.assertTrue(contract.check_document_contract(root).ok)

        with self.fixture() as root:
            self.append(
                root,
                "README.md",
                "\n```text\nTG-M99.1 status: in_progress\n```\n",
            )
            self.assertTrue(contract.check_document_contract(root).ok)

    def test_history_first_declaration_and_exactly_once_index_are_structural(self):
        valid_capture = (
            "# Fixture Capture\n\n"
            "> [!CAUTION]\n"
            "> NON-AUTHORITATIVE HISTORY. Fixture lineage only.\n\n"
            "Captured body.\n"
        )
        with self.fixture() as root:
            self.add_history_capture(
                root,
                "v0.13.0/marker-fixture.md",
                valid_capture,
                index_count=1,
            )
            self.assertTrue(contract.check_document_contract(root).ok)

        structural_forms = (
            (
                "publication-form.md",
                "# NON-AUTHORITATIVE HISTORY — Fixture Capture\n\n"
                "> [!CAUTION]\n> Fixture lineage only.\n",
            ),
            (
                "study-form.md",
                "# Fixture Study\n\n"
                "> **NON-AUTHORITATIVE STUDY HISTORY**\n"
                "> Fixture lineage only.\n",
            ),
            (
                "fence-reentry-form.md",
                "# Fixture Capture\n\n"
                "> [!CAUTION]\n> ~~~text\n> inert\n> ~~~\n"
                "> **NON-AUTHORITATIVE HISTORY**\n",
            ),
            (
                "html-reentry-form.md",
                "# Fixture Capture\n\n"
                "> [!CAUTION]\n> <div>\n> inert\n>\n"
                "> **NON-AUTHORITATIVE HISTORY**\n",
            ),
        )
        for name, body in structural_forms:
            with self.subTest(structural_form=name):
                self.assertTrue(contract._first_structural_history_marker(body))

        invalid_bodies = (
            ("ordinary", "# Capture\n\nOrdinary prose.\n"),
            ("inline-code", "# Capture\n\n`NON-AUTHORITATIVE HISTORY`\n"),
            (
                "negated",
                "# Capture\n\n> This is not non-authoritative history.\n",
            ),
            (
                "lowercase",
                "# Capture\n\n> non-authoritative history. Lowercase is not the marker.\n",
            ),
            (
                "quoted-fence",
                "# Capture\n\n> ```text\n> NON-AUTHORITATIVE HISTORY\n> ```\n",
            ),
            (
                "quoted-comment",
                "# Capture\n\n> [!CAUTION]\n"
                "> <!-- NON-AUTHORITATIVE HISTORY -->\n",
            ),
            (
                "quoted-indented-code",
                "# Capture\n\n> [!CAUTION]\n"
                ">     NON-AUTHORITATIVE HISTORY\n",
            ),
            (
                "quoted-html-type-1",
                "# Capture\n\n> [!CAUTION]\n> <pre>\n"
                "> NON-AUTHORITATIVE HISTORY\n> </pre>\n",
            ),
            (
                "quoted-html-type-6",
                "# Capture\n\n> [!CAUTION]\n> <div>\n"
                "> NON-AUTHORITATIVE HISTORY\n>\n",
            ),
            (
                "quoted-html-type-7",
                "# Capture\n\n> [!CAUTION]\n> <span title=\"x>y\">\n"
                "> NON-AUTHORITATIVE HISTORY\n>\n",
            ),
            (
                "quoted-list-fence",
                "# Capture\n\n> [!CAUTION]\n> - ~~~text\n"
                ">   NON-AUTHORITATIVE HISTORY\n>   ~~~\n",
            ),
            (
                "quoted-list-fence-reentry",
                "# Capture\n\n> [!CAUTION]\n> - ~~~text\n> ~~~\n"
                ">   ~~~\n> NON-AUTHORITATIVE HISTORY\n> ~~~\n",
            ),
        )
        for name, body in invalid_bodies:
            with self.subTest(history_body=name):
                self.assertFalse(contract._first_structural_history_marker(body))

        # Marker grammar is local above; enumeration, attribution, and exact
        # index multiplicity remain real-file whole-checker tests here.
        with self.fixture() as root:
            self.add_history_capture(root, "v0.13.0/invalid-ordinary.md",
                                     invalid_bodies[0][1], index_count=1)
            self.assertIn("history_banner", self.codes(contract.check_document_contract(root)))

        for index_count in (0, 2):
            with self.subTest(index_count=index_count), self.fixture() as root:
                self.add_history_capture(
                    root,
                    "v0.13.0/index-count.md",
                    valid_capture,
                    index_count=index_count,
                )
                self.assertIn(
                    "history_index", self.codes(contract.check_document_contract(root))
                )

        with self.fixture() as root:
            path = root / contract.HISTORY_INDEX
            lines = path.read_text(encoding="utf-8").splitlines()
            quote = next(index for index, line in enumerate(lines) if line.startswith(">"))
            lines.insert(quote, "Ordinary prose before the warning.")
            path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
            self.assertIn(
                "history_banner", self.codes(contract.check_document_contract(root))
            )

        with self.fixture() as root:
            unexpected = root / "docs" / "history" / "v0.13.0" / "capture.txt"
            unexpected.parent.mkdir(parents=True, exist_ok=True)
            unexpected.write_bytes(b"not an indexed Markdown capture\n")
            self.assertIn(
                "history_file", self.codes(contract.check_document_contract(root))
            )

    def test_history_search_exclusion_is_effective(self):
        with self.fixture() as root:
            self.append(root, ".ignore", "# Unrelated local rule\n/extra/\n")
            self.assertTrue(contract.check_document_contract(root).ok)

        mutations = (
            ("/docs/history/\n", "/docs/other/\n"),
            ("/docs/history/\n", " /docs/history/\n"),
            ("/docs/history/\n", "/docs\\history/\n"),
        )
        for old, new in mutations:
            with self.subTest(ignore_rule=new.strip()), self.fixture() as root:
                self.replace(root, ".ignore", old, new)
                self.assertIn(
                    "search_policy", self.codes(contract.check_document_contract(root))
                )

        with self.fixture() as root:
            self.append(root, ".ignore", "!/docs/history/\n")
            self.assertIn(
                "search_policy", self.codes(contract.check_document_contract(root))
            )

        for suffix, should_pass in (
            ("!/**\n", False),
            ("!/**\n/docs/history/\n", True),
            ("!/docs/history/\n/docs/history/\n", True),
        ):
            with self.subTest(ordered_rules=suffix), self.fixture() as root:
                self.append(root, ".ignore", suffix)
                result = contract.check_document_contract(root)
                if should_pass:
                    self.assertTrue(result.ok, result.issues)
                else:
                    self.assertIn("search_policy", self.codes(result))

    def test_small_scans_keep_path_content_and_mutable_results_independent(self):
        text = '# Local\n\n<a id="same"></a>\n<a id="same"></a>\n'
        first_issues, second_issues = [], []
        first = contract._scan("README.md", text, first_issues)
        second = contract._scan("plan.md", text, second_issues)
        self.assertEqual([(item.code, item.subject) for item in first_issues],
                         [("anchor_duplicate", "README.md")])
        self.assertEqual([(item.code, item.subject) for item in second_issues],
                         [("anchor_duplicate", "plan.md")])
        first.anchors.clear()
        first.lines.clear()
        self.assertIn("same", second.anchors)
        self.assertTrue(second.lines)
        issues = []
        changed = contract._scan("README.md", "# Changed\n", issues)
        self.assertFalse(issues)
        self.assertFalse(changed.anchors)
        self.assertEqual(changed.headings, [(1, "# Changed", 0)])

    def test_reader_failure_and_path_admission_remain_file_backed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "README.md"
            path.write_bytes(b"# Readable\n")
            for relative in ("../README.md", "./README.md", "README.md/child", "missing.md"):
                with self.subTest(unsafe_or_missing=relative):
                    issues = []
                    self.assertIsNone(contract._read(root, relative, issues))
                    self.assertEqual([item.code for item in issues], ["document_unavailable"])
            # Portable injected I/O failure after real regular-file admission.
            with mock.patch.object(Path, "read_bytes", side_effect=PermissionError("unreadable")):
                issues = []
                self.assertIsNone(contract._read(root, "README.md", issues))
                self.assertEqual([item.code for item in issues], ["document_encoding"])
            self.assertEqual(path.read_bytes(), b"# Readable\n")

        with self.fixture() as root:
            expected_path = root.resolve() / "README.md"
            read_bytes = Path.read_bytes
            injected = []
            def fail_one(path):
                if path == expected_path:
                    injected.append(path)
                    raise PermissionError("unreadable")
                return read_bytes(path)
            with mock.patch.object(Path, "read_bytes", fail_one):
                result = contract.check_document_contract(root)
            self.assertEqual(injected, [expected_path])
            self.assertEqual([(item.code, item.subject) for item in result.issues],
                             [("document_encoding", "README.md")])

    def test_required_documents_reject_invalid_encoding_and_framing(self):
        mutations = (
            ("invalid_utf8", lambda raw: b"\xff" + raw),
            ("utf8_bom", lambda raw: b"\xef\xbb\xbf" + raw),
            ("missing_final_lf", lambda raw: raw.rstrip(b"\n")),
        )
        # Every original owner/byte mutation is retained at the real reader.
        # Independent whole-checker cases below prove wiring for all owners.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in EXPECTED_METRIC_DOCS:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                for name, mutate in mutations:
                    with self.subTest(document=relative, encoding_case=name):
                        path.write_bytes(mutate(b"# Local input\n"))
                        issues = []
                        contract._read(root, relative, issues)
                        self.assertEqual([(item.code, item.subject) for item in issues],
                                         [("document_encoding", relative)])
                # No stale success or failure survives a content change.
                for raw in (b"# First\r\n", b"# Changed\n"):
                    path.write_bytes(raw)
                    issues = []
                    self.assertEqual(contract._read(root, relative, issues),
                                     (raw, raw.decode("utf-8").replace("\r\n", "\n")))
                    self.assertFalse(issues)

        for name, mutate in mutations:
            with self.subTest(integration=name), self.fixture() as root:
                for relative in EXPECTED_METRIC_DOCS:
                    path = root / relative
                    path.write_bytes(mutate(path.read_bytes()))
                result = contract.check_document_contract(root)
                self.assertEqual({item.subject for item in result.issues if item.code == "document_encoding"},
                                 set(EXPECTED_METRIC_DOCS))

        with self.fixture() as root:
            self.append(
                root,
                "README.md",
                "\n> ~~~text\nframing escaped its quote container\n",
            )
            self.assertIn(
                "markdown_structure",
                self.codes(contract.check_document_contract(root)),
            )

        with self.fixture() as root:
            path = root / "README.md"
            lines = path.read_text(encoding="utf-8").splitlines()
            lines[0] = "Task Governance Tool"
            lines.append("> # Task Governance Tool")
            path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
            self.assertIn(
                "document_role", self.codes(contract.check_document_contract(root))
            )


if __name__ == "__main__":
    unittest.main()
