import os
import json
import ast
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.document_contract import _heading_slugs, _is_external_target, _resolve, _scan

from tools.release_contract import (
    CHECKER_INVOCATION,
    OFFICIAL_APACHE_2_LICENSE_SHA256,
    check_release_contract,
)
from tools.test_lanes import (
    CI_CHECK_INVOCATION,
    CI_LANE_INVOCATION,
    CI_MATRIX_INVOCATION,
)


ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = ROOT / "task-governance-tool"
SCRIPTS_ROOT = SKILL_ROOT / "scripts"
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

from task_governance_tool.project_binding_repository import (
    validate_identity_project_id,
)
from task_governance_tool.storage import (  # noqa: E402
    SCHEMA_VERSION,
    VIEWER_MIN_SOURCE_SCHEMA_VERSION,
)
from task_governance_tool.viewer import (  # noqa: E402
    SNAPSHOT_VERSION,
    VIEWER_HISTORY_SCHEMA_VERSION,
)
try:  # noqa: E402
    from m14_test_support import (
        canonical_managed_sqlite_files,
        canonical_test_path,
        file_snapshot,
        make_current_physical_install as make_physical_install,
        tree_snapshot,
    )
except ModuleNotFoundError:  # noqa: E402
    from tests.m14_test_support import (
        canonical_managed_sqlite_files,
        canonical_test_path,
        file_snapshot,
        make_current_physical_install as make_physical_install,
        tree_snapshot,
    )


def copy_skill_to(destination: Path, *, source: Path = SKILL_ROOT) -> Path:
    copied = destination / "task-governance-tool"
    shutil.copytree(
        source,
        copied,
        ignore=shutil.ignore_patterns(
            "config",
            "state",
            "__pycache__",
            "*.pyc",
            ".pytest_cache",
            "*.sqlite",
            "*.sqlite3",
            "*.db",
            "*-wal",
            "*-shm",
            "*-journal",
            "task-viewer.html",
            "*.log",
            "*.tmp",
        ),
    )
    return copied


def git_check_ignore(path: str) -> str:
    result = subprocess.run(
        ["git", "check-ignore", "-v", path],
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr or f"{path} was not ignored")
    if not result.stdout.startswith(".gitignore:"):
        raise AssertionError(f"{path} was ignored outside the repository .gitignore: {result.stdout}")
    return result.stdout


def git_is_ignored(path: str) -> bool:
    result = subprocess.run(
        ["git", "check-ignore", "-q", path],
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    return result.returncode == 0


class SkillSelfContainmentTests(unittest.TestCase):
    def linked_inventory(self, relative: str, text: str, contracts: str) -> str:
        """Repository summaries may delegate command detail to the shipped guide."""
        target = ("task-governance-tool/references/cli_contracts.md", "invocation-and-public-inventory")
        issues = []
        scan = _scan(relative, text, issues)
        self.assertFalse(issues)
        self.assertIn(target, {
            _resolve(ROOT, relative, link.target)
            for link in scan.links if link.route_eligible
        })
        from read_reference import section
        return section(contracts, target[1])

    def test_fixture_snapshots_detect_new_state_and_old_marker_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            install = make_physical_install(Path(temporary))
            core_before = file_snapshot(install.project_root, exclude_state=True)
            empty = install.state_snapshot()
            install.db_path.parent.mkdir(parents=True)
            install.db_path.write_bytes(b"synthetic database")
            active = install.state_snapshot()
            self.assertNotEqual(active["project_state"], empty["project_state"])
            self.assertEqual(active["package_state"], empty["package_state"])
            marker = install.skill_root / "state" / "current" / "taskgov.sqlite"
            marker.parent.mkdir(parents=True)
            marker.write_bytes(b"synthetic retirement marker")
            fenced = install.state_snapshot()
            self.assertNotEqual(fenced["package_state"], active["package_state"])
            self.assertEqual(fenced["project_state"], active["project_state"])
            self.assertEqual(
                file_snapshot(install.project_root, exclude_state=True), core_before
            )

    def test_fixture_backup_inventory_excludes_retained_migration_database(self):
        with tempfile.TemporaryDirectory() as temporary:
            install = make_physical_install(Path(temporary))
            backup = install.fixed_root / "backups" / "synthetic.sqlite"
            backup.parent.mkdir(parents=True)
            backup.write_bytes(b"managed fixture backup")
            install.db_path.write_bytes(b"synthetic current database")
            retained = (
                install.project_root / ".taskgov" / ".state-separation"
                / "source" / "taskgov.sqlite"
            )
            retained.parent.mkdir(parents=True)
            retained.write_bytes(b"retained migration source")
            self.assertEqual(
                canonical_managed_sqlite_files(install, exclude=(install.db_path,)),
                [backup],
            )

    def test_task_decomposition_case_fixture_has_stable_requirement_coverage(self):
        def unique_object(pairs):
            keys = [key for key, _value in pairs]
            self.assertEqual(len(keys), len(set(keys)), "Duplicate JSON key")
            return dict(pairs)

        fixture = json.loads(
            (ROOT / "tests" / "task_decomposition_cases.json").read_text(
                encoding="utf-8"
            ),
            object_pairs_hook=unique_object,
        )
        self.assertEqual(set(fixture), {"common_instruction", "cases"})
        self.assertTrue(fixture["common_instruction"].strip())
        cases = fixture["cases"]
        self.assertIsInstance(cases, list)
        self.assertTrue(cases)
        case_ids = [case["id"] for case in cases]
        self.assertEqual(len(case_ids), len(set(case_ids)))
        requirement_ids = set()
        for case in cases:
            with self.subTest(case_id=case["id"]):
                self.assertTrue(case["id"].strip())
                requirements = case["requirements"]
                self.assertIsInstance(requirements, dict)
                self.assertTrue(requirements)
                for requirement_id, requirement in requirements.items():
                    self.assertRegex(
                        requirement_id, rf"^{re.escape(case['id'])}-R[0-9]+$"
                    )
                    self.assertNotIn(requirement_id, requirement_ids)
                    requirement_ids.add(requirement_id)
                    self.assertTrue(requirement.strip())
                for field in ("permission", "ordering", "review"):
                    self.assertTrue(case[field].strip(), field)
        current = next(case for case in cases if case["id"] == "C08")
        self.assertIn("C08-R0", current["requirements"])
        self.assertIn("C08-R0", current["existing_task"]["scope"])
        self.assertIn("C08-R0", current["existing_task"]["acceptance"])
        # IDs keep neutral workloads addressable without embedding desired answers.
        self.assertTrue({f"C{number:02}" for number in range(9, 16)} <= set(case_ids))
        for case in cases:
            self.assertTrue(case["request"].strip())
            if "existing_task" in case:
                existing = case["existing_task"]
                self.assertRegex(existing["id"], r"^tg_task_[a-f0-9]{16}$")
                self.assertIn(existing["status"], {"in_progress", "review_pending"})
                self.assertIn(existing["review_tier"], {0, 1, 2})

    def test_apache_2_license_boundary_is_official_and_manifest_covered(self):
        expected_digest = OFFICIAL_APACHE_2_LICENSE_SHA256
        root_bytes = (ROOT / "LICENSE").read_bytes()
        package_bytes = (SKILL_ROOT / "LICENSE").read_bytes()
        manifest = json.loads(
            (SKILL_ROOT / "release-manifest.json").read_text(encoding="utf-8")
        )
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        release_note = (ROOT / "docs" / "release-install.md").read_text(
            encoding="utf-8"
        )
        skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        tracked = subprocess.run(
            ["git", "ls-files"],
            cwd=ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        ).stdout.splitlines()

        self.assertEqual(root_bytes, package_bytes)
        self.assertEqual(hashlib.sha256(root_bytes).hexdigest(), expected_digest)
        self.assertNotIn(b"\r", root_bytes)
        self.assertFalse(root_bytes.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(
            manifest["core_files"]["LICENSE"],
            f"sha256:{expected_digest}",
        )
        self.assertIn("LICENSE", tracked)
        self.assertIn("task-governance-tool/LICENSE", tracked)
        self.assertNotIn("NOTICE", tracked)
        self.assertNotIn("task-governance-tool/NOTICE", tracked)
        self.assertFalse((ROOT / "NOTICE").exists())
        self.assertFalse((SKILL_ROOT / "NOTICE").exists())
        self.assertFalse(any(path.startswith("references/") for path in tracked))
        for text in (readme, release_note, skill_md):
            self.assertIn("Apache License, Version 2.0", text)
            self.assertIn("Apache-2.0", text)
            self.assertIn("Omoronine", text)
        for text in (readme, release_note):
            self.assertIn(
                "Copyright holder: Omoronine.",
                " ".join(text.split()),
            )

    def test_m19_release_identity_trust_and_rollback_are_synchronized(self):
        release_body_bytes = (
            ROOT / "docs" / "releases" / "v0.10.0.md"
        ).read_bytes()
        release_body = release_body_bytes.decode("utf-8")
        release_guide = (ROOT / "docs" / "release-install.md").read_text(
            encoding="utf-8"
        )
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        workflow_guide = (
            SKILL_ROOT / "references" / "task_workflow.md"
        ).read_text(encoding="utf-8")
        contracts = (
            SKILL_ROOT / "references" / "cli_contracts.md"
        ).read_text(encoding="utf-8")
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8"
        )

        self.assertFalse(release_body_bytes.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", release_body_bytes)
        self.assertTrue(release_body_bytes.endswith(b"\n"))
        self.assertEqual(
            hashlib.sha256(release_body_bytes).hexdigest(),
            "aaa118a3fbbb261ec6a24f7a80f50f161e606a86857f99e17f957f34ba044a03",
        )
        self.assertEqual(
            release_body.splitlines()[0],
            "# task-governance-tool v0.10.0",
        )
        identity_tokens = (
            "v0.10.0",
            "origin",
            "VAiring/task-governance-tool",
            "task-governance-tool-0.10.0.zip",
            "task-governance-tool-0.10.0.zip.sha256",
            "task-governance-tool v0.10.0",
            ".github/workflows/ci.yml",
            "3.12 and 3.14",
            "git-archive-v1",
            "git archive --format=zip --output=<staging-file> <RC_SHA> "
            "-- task-governance-tool",
        )
        for text in (release_guide, release_body):
            for token in identity_tokens:
                self.assertIn(token, text)
        self.assertIn("docs/releases/v0.10.0.md", release_guide)
        self.assertIn("docs/releases/v0.10.0.md", readme)
        self.assertTrue(ci.startswith("name: CI\n"))
        self.assertRegex(ci, r"(?m)^  test:\n")

        trust_documents = (
            (readme, "current_readme"),
            (release_guide, False),
            (release_body, False),
            (workflow_guide, True),
        )
        for text, current_workflow in trust_documents:
            normalized = " ".join(text.lower().split())
            # The current normal loop owns the same gates in concise wording;
            # published release prose is retained, not copied back into it.
            gate_phrases = (
                "exact current target/generation",
                "taskgov evaluates qualifying pass and `changes_requested` receipts only for that current basis",
                "`changes_requested` blocks completion",
                "unresolved high/medium findings from any recorded generation also block",
            ) if current_workflow is True else (
                "deterministically evaluates",
                "qualifying pass receipts, changes-requested receipts and effective unable judgments",
                "for the current review target and generation",
                "unresolved high or medium finding from any recorded generation",
            ) if current_workflow == "current_readme" else (
                "deterministically evaluates",
                "qualifying pass receipts",
                "changes-requested receipts only for the current review "
                "target and generation",
                "unresolved high or medium finding",
                "any recorded generation",
            )
            for phrase in (*gate_phrases,
                "distinct stored strings",
                "people",
                "llms",
                "machines",
                "independent processes",
                "independence",
                "authenticated provenance",
            ):
                self.assertIn(phrase, normalized)
            self.assertIn("matched pre-migration package", normalized)
            self.assertIn("git checkout alone", normalized)

    def test_v013_candidate_is_local_and_separate_from_published_v010(self):
        candidate_bytes = (
            ROOT / "docs" / "releases" / "v0.13.0.md"
        ).read_bytes()
        v012_lineage = (
            ROOT / "docs" / "releases" / "v0.12.0.md"
        ).read_text(encoding="utf-8")
        v011_lineage = (
            ROOT / "docs" / "releases" / "v0.11.0.md"
        ).read_text(encoding="utf-8")
        candidate = candidate_bytes.decode("utf-8")
        release_guide = (ROOT / "docs" / "release-install.md").read_text(
            encoding="utf-8"
        )
        readme = (ROOT / "README.md").read_text(encoding="utf-8")

        self.assertFalse(candidate_bytes.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", candidate_bytes)
        self.assertTrue(candidate_bytes.endswith(b"\n"))
        self.assertEqual(
            candidate.splitlines()[0],
            "# task-governance-tool v0.13.0",
        )
        for text in (candidate, release_guide, readme):
            normalized = " ".join(text.lower().split())
            self.assertIn("unpublished local candidate", normalized)
            self.assertIn("v0.10.0", normalized)
        for published_identity in (
            "a9b80ce177a6dead10d51a070b76ff01f7af0294",
            "362617903",
            "task-governance-tool-0.10.0.zip",
            "task-governance-tool-0.10.0.zip.sha256",
        ):
            self.assertNotIn(published_identity, candidate)
            self.assertIn(published_identity, release_guide)
        for candidate_identity_row in (
            "| Candidate commit / `main` | not fixed; unpublished local candidate |",
            "| Tag | none; unpublished local candidate |",
            "| GitHub Release | none; unpublished local candidate |",
            "| Archive | not produced |",
            "| Checksum | not produced |",
        ):
            self.assertIn(candidate_identity_row, release_guide)
        self.assertEqual(
            v012_lineage.splitlines()[0],
            "# task-governance-tool v0.12.0",
        )
        self.assertEqual(
            v011_lineage.splitlines()[0],
            "# task-governance-tool v0.11.0",
        )
        self.assertIn(
            "v0.11.0 and v0.12.0 candidate notes remain immutable lineage",
            release_guide,
        )
        self.assertIn("docs/releases/v0.13.0.md", release_guide)
        self.assertIn("docs/releases/v0.13.0.md", readme)
        self.assertIn("docs/releases/v0.12.0.md", readme)
        self.assertIn("docs/releases/v0.11.0.md", readme)

    def test_package_guidance_links_resolve_without_repository_documents(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = copy_skill_to(Path(tmp))
            relatives = ("SKILL.md", "references/task_workflow.md",
                         "references/cli_contracts.md", "references/reconciliation.md",
                         "references/usage_hooks.md", "references/review_wait.md",
                         "references/runner_application.md")
            issues = []
            scans = {
                relative: _scan(relative, (package / relative).read_text(encoding="utf-8"), issues)
                for relative in relatives
            }
            self.assertEqual(issues, [])
            for relative, scan in scans.items():
                for link in scan.links:
                    if _is_external_target(link.target):
                        continue  # External references are not package file dependencies.
                    with self.subTest(source=relative, target=link.target):
                        resolved = _resolve(package, relative, link.target)
                        self.assertIsNotNone(resolved)
                        target, fragment = resolved
                        if fragment:
                            self.assertIn(target, scans)
                            anchors = set(scans[target].anchors) | _heading_slugs(scans[target])
                            self.assertIn(fragment, anchors)

    def test_core_task_and_review_guidance_is_synchronized(self):
        skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        workflow = (SKILL_ROOT / "references" / "task_workflow.md").read_text(
            encoding="utf-8"
        )
        contracts = (SKILL_ROOT / "references" / "cli_contracts.md").read_text(
            encoding="utf-8"
        )
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        release_note = (ROOT / "docs" / "release-install.md").read_text(
            encoding="utf-8"
        )
        openai_yaml = (SKILL_ROOT / "agents" / "openai.yaml").read_text(
            encoding="utf-8"
        )

        readme_inventory = self.linked_inventory("README.md", readme, contracts)
        for text in (skill_md + workflow + contracts, readme_inventory):
            self.assertIn("task context", text)
            self.assertIn("task current", text)
        for text in (skill_md + workflow + contracts, readme):
            self.assertIn("Tier 2", text)
        for text in (workflow + contracts, readme_inventory):
            self.assertIn("review target set", text)
            self.assertIn("review receipt add", text)
        self.assertIn("task add --status done", skill_md)
        self.assertIn(
            "only command that initializes or migrates",
            " ".join(workflow.lower().split()),
        )
        self.assertIn("schema v18", release_note.lower())
        self.assertIn("0.13.0", release_note)
        self.assertIn("verification and review gates", skill_md.lower())
        self.assertIn("current governed task", openai_yaml.lower())

    def test_m25_taskization_and_review_tier_guidance_is_synchronized(self):
        skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        workflow_path = SKILL_ROOT / "references" / "task_workflow.md"
        workflow = workflow_path.read_text(encoding="utf-8")
        manifest = json.loads(
            (SKILL_ROOT / "release-manifest.json").read_text(encoding="utf-8")
        )

        self.assertIn("explicit request to register or taskize", skill_md)
        self.assertIn("explicit scope addition", skill_md)
        self.assertIn(
            "references/task_workflow.md#taskize-or-add-scope",
            skill_md,
        )

        start = workflow.index("## Taskize Or Add Scope")
        end = workflow.index("\n## Safety Boundary", start)
        taskization = workflow[start:end]
        headings = (
            "### One-Pass Select-Split-Merge",
            "### Registration, Contract, And Ordering",
            "### Review Tier Selection",
            "## Explicit Mid-Task Scope Addition",
            "## Partial-Add Recovery",
        )
        self.assertEqual(
            [taskization.count(heading) for heading in headings],
            [1] * 5,
        )
        self.assertEqual(
            [taskization.index(heading) for heading in headings],
            sorted(taskization.index(heading) for heading in headings),
        )
        self.assertLess(
            taskization.index("**Select**"),
            taskization.index("**Split**"),
        )
        self.assertLess(
            taskization.index("**Split**"),
            taskization.index("**Merge**"),
        )

        tier_rows = [
            line
            for line in taskization.splitlines()
            if line.startswith("|") and line.endswith("|")
        ]
        self.assertEqual(len(tier_rows), 5)
        self.assertTrue(tier_rows[2].endswith("| Tier 2 |"))
        self.assertTrue(tier_rows[3].endswith("| Tier 0 |"))
        self.assertTrue(tier_rows[4].endswith("| Tier 1 |"))
        for disposition in (
            "`keep-current`",
            "revise or Merge into current",
            "successor",
            "Handoff",
        ):
            self.assertIn(disposition, taskization)
        for boundary in (
            "revision-zero Task",
            "one grouped question",
            "add only groups proven missing",
            "do not reconstruct or rerun it",
            "own gate rather than relying on later integration review",
        ):
            self.assertIn(boundary, taskization)
        self.assertNotIn('--title "Implement bounded change"', workflow)
        self.assertIn("--review-tier 1", taskization)
        self.assertIn("normal no-finding Tier 2 task", workflow)

        for relative in ("SKILL.md", "references/task_workflow.md"):
            digest = hashlib.sha256((SKILL_ROOT / relative).read_bytes()).hexdigest()
            self.assertEqual(manifest["core_files"][relative], f"sha256:{digest}")
        self.assertEqual(
            manifest["core_files"]["agents/openai.yaml"],
            "sha256:088f6070969a6ff72d09a7d1bfc059c1ab7c0e490c54931d8dae354cad925402",
        )

    def test_installed_task_show_has_fixed_normal_and_audit_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = make_physical_install(Path(tmp))

            def run(*args):
                result = install.run(*args, "--json")
                self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
                self.assertEqual(result.stderr, "")
                payload = json.loads(result.stdout)
                self.assertTrue(payload["ok"], payload)
                return payload["data"]

            run("setup")
            added = run("task", "add", "--title", "Installed detail fixture")
            task = added["task"]
            path = added["task_folders"]["tasks"][0]["path"]
            self.assertEqual(path, f"task-work/{task['task_id']}")
            self.assertEqual(added["context_preparation"]["context"]["selected"]["task_folder_path"], path)
            before = tree_snapshot(install.project_root)
            normal = run("task", "show", task["task_id"], "--read-only")
            audit = run("task", "show", task["task_id"], "--audit", "--read-only")
            self.assertEqual(tree_snapshot(install.project_root), before)
            self.assertEqual(normal["task"], audit["task"])
            self.assertEqual(normal["task_folder_path"], path)
            self.assertEqual(audit["task_folder_path"], path)
            self.assertEqual(normal["contract"], audit["contract"])
            self.assertEqual(normal["latest_checkpoint"], audit["latest_checkpoint"])
            self.assertEqual(normal["verification_evidence"]["gate"], audit["verification_evidence"]["gate"])
            self.assertEqual(set(normal["verification_evidence"]), {
                "current_verification_subject", "gate", "counts", "current_receipt",
            })
            self.assertIsNone(normal["verification_evidence"]["current_receipt"])
            self.assertEqual(set(audit["verification_evidence"]), {
                "expectation", "contract_revision", "source_revision",
                "current_verification_subject", "gate", "counts", "recent_receipts",
            })

    def test_m17_release_and_relocation_guidance_is_synchronized(self):
        skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        workflow = (SKILL_ROOT / "references" / "task_workflow.md").read_text(
            encoding="utf-8"
        )
        contracts = (SKILL_ROOT / "references" / "cli_contracts.md").read_text(
            encoding="utf-8"
        )
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        release_note = (ROOT / "docs" / "release-install.md").read_text(
            encoding="utf-8"
        )
        manifest = json.loads(
            (SKILL_ROOT / "release-manifest.json").read_text(encoding="utf-8")
        )

        for text in (contracts, readme, release_note):
            normalized = " ".join(text.lower().split())
            for phrase in (
                "relocation_preview",
                "--confirm-relocation",
                "explicit",
                "approval",
                "exact",
                "token",
                "never",
                "auto-confirm",
                "fresh preview",
                "fresh user approval",
            ):
                self.assertIn(phrase, normalized)
        self.assertIn(
            f"source schemas {VIEWER_MIN_SOURCE_SCHEMA_VERSION} through {SCHEMA_VERSION}",
            readme.lower(),
        )
        self.assertIn(
            f"source schemas v{VIEWER_MIN_SOURCE_SCHEMA_VERSION}-v{SCHEMA_VERSION}",
            release_note.lower(),
        )
        self.assertEqual(manifest["package_version"], "0.13.0")
        documented_uuid = re.search(
            r'"project_id": "(tg_project_[0-9a-f]{32})"',
            contracts,
        )
        self.assertIsNotNone(documented_uuid)
        self.assertEqual(
            validate_identity_project_id(
                documented_uuid.group(1),
                "uuid_v1",
            ),
            documented_uuid.group(1),
        )
        setup_section = contracts.split("## `setup`", 1)[1].split(
            "## `doctor`",
            1,
        )[0]
        for key in (
            "required",
            "source_layout",
            "identity_scheme",
            "binding_generation",
            "confirmation_token",
            "expires_at",
        ):
            self.assertIn(f'"{key}"', setup_section)
        for code in (
            "project_relocation_required",
            "relocation_token_invalid",
            "relocation_token_expired",
            "relocation_token_stale",
            "relocation_token_used",
            "relocation_not_required",
        ):
            self.assertIn(code, contracts)
        for message in (
            "project state is bound to a different project location; "
            "run setup --read-only",
            "relocation confirmation is invalid",
            "relocation confirmation has expired; run setup --read-only again",
            "project relocation state changed; run setup --read-only again",
            "relocation confirmation has already been used",
            "project relocation is not required",
            "--confirm-relocation cannot be used with --read-only",
        ):
            self.assertIn(message, contracts)

    def test_cli_contract_schema_examples_follow_runtime_owners(self):
        contracts = (SKILL_ROOT / "references" / "cli_contracts.md").read_text(
            encoding="utf-8"
        )
        setup_section, doctor_and_later = contracts.split("## `setup`", 1)[1].split("## `doctor`", 1)
        doctor_section = doctor_and_later.split("## Task Commands", 1)[0]

        setup_example_match = re.search(
            r"```json\s*(.*?)\s*```",
            setup_section,
            re.DOTALL,
        )
        self.assertIsNotNone(setup_example_match)
        setup_example = json.loads(setup_example_match.group(1))
        self.assertEqual(setup_example["schema_to"], SCHEMA_VERSION)
        self.assertEqual(setup_example["task_folders"], {
            "status": "ready", "root": "task-work", "root_status": "created", "error": None, "tasks": [],
        })
        self.assertIn(f"`schema_to={SCHEMA_VERSION}`", setup_section)

        from types import SimpleNamespace
        from task_governance_tool.usage_collection import setup_usage
        # Ask Setup's current selector without admitting a project or opening state.
        usage_schema = setup_usage(
            SimpleNamespace(scope=None), SimpleNamespace(ok=False), read_only=True,
        )["schema_to"]
        self.assertEqual(setup_example["usage"]["schema_to"], usage_schema)
        usage_contract = setup_section.split("`usage` reports separate", 1)[1].split(
            "`usage_hooks` separately reports", 1)[0]
        self.assertIn(f"`schema_to` is {usage_schema}", usage_contract)
        self.assertIn(f"exact schema 1 through {usage_schema - 1} to {usage_schema}", usage_contract)
        setup_owner = (ROOT / "docs/setup-state-specification.md").read_text(encoding="utf-8")
        self.assertIn(f"Existing schema {usage_schema} is required", setup_owner)

        doctor_example_match = re.search(
            r"A ready result has this structure:\s*```json\s*(.*?)\s*```",
            doctor_section,
            re.DOTALL,
        )
        self.assertIsNotNone(doctor_example_match)
        doctor_example = json.loads(doctor_example_match.group(1))
        project_state = doctor_example["components"]["project_state"]
        self.assertEqual(project_state["schema_version"], SCHEMA_VERSION)
        self.assertEqual(
            project_state["required_schema_version"],
            SCHEMA_VERSION,
        )

    def test_m16_reconciliation_guidance_is_conditional_and_bounded(self):
        skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        workflow = (SKILL_ROOT / "references" / "task_workflow.md").read_text(
            encoding="utf-8"
        )
        reconciliation_path = SKILL_ROOT / "references" / "reconciliation.md"
        reconciliation = reconciliation_path.read_text(encoding="utf-8")
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        specification = (ROOT / "docs" / "task-operation-specification.md").read_text(
            encoding="utf-8"
        )
        design = (ROOT / "docs" / "task-operation-design.md").read_text(encoding="utf-8")
        manifest = json.loads(
            (SKILL_ROOT / "release-manifest.json").read_text(encoding="utf-8")
        )

        direct_link = (
            "[references/reconciliation.md](references/reconciliation.md#reconciliation-and-test-repair)"
        )
        self.assertIn(direct_link, skill_md)
        self.assertIn("[reconciliation.md](reconciliation.md#reconciliation-and-test-repair)", workflow)
        self.assertIn(
            "`task-governance-tool/references/reconciliation.md`",
            agents,
        )
        normalized_agents = " ".join(agents.split())
        self.assertIn(
            "does not by itself stop safe authorized diagnosis, repair, or "
            "unrelated ready lanes",
            normalized_agents,
        )
        self.assertIn(
            "Never weaken a test merely to obtain PASS",
            normalized_agents,
        )
        self.assertIn(
            "no safe authorized approved work remains because affected repair "
            "paths are exhausted, remaining work is blocked or dependent, a "
            "required user decision is missing, or an external state change is "
            "needed",
            normalized_agents,
        )
        normalized_skill = " ".join(skill_md.split())
        for phrase in (
            "does not by itself stop safe authorized diagnosis, repair, or "
            "unrelated ready work",
            "Never weaken a test merely to obtain PASS",
            "Change a wrong test only when current authority establishes the "
            "expected behavior",
            "changing a Task Contract or acceptance requires later explicit "
            "authority",
        ):
            self.assertIn(phrase, normalized_skill)
        self.assertIn("data.suggested_action=reconcile_scope", skill_md)
        self.assertIn("failure recurs after an attempted repair", skill_md)
        self.assertIn("Neither trigger adds a green-path command", skill_md)
        self.assertNotIn(
            "Always follow its\nfixed `suggested_action=continue`",
            workflow,
        )
        self.assertLessEqual(len(reconciliation.splitlines()), 100)
        self.assertNotIn("taskgov.py", reconciliation)
        # Both boundary and review reassessment are conditional existing routes.
        links = _scan("references/reconciliation.md", reconciliation, []).links
        self.assertEqual(
            [_resolve(SKILL_ROOT, "references/reconciliation.md", link.target)
             for link in links],
            [("references/task_workflow.md", "reassess-task-boundaries"),
             ("references/task_workflow.md", "same-basis-review-continuation")],
        )

        for marker in (
            "**Evidence and authority.**",
            "**Material equivalence.**",
            "**Useful diagnostics.**",
            "**Attempt boundary.**",
            "**Test integrity.**",
            "**Scope classification.**",
            "**Review remediation.**",
            "**Continue safely.**",
        ):
            self.assertIn(marker, reconciliation)

        normalized = " ".join(reconciliation.split())
        for phrase in (
            "after two materially equivalent failed repairs",
            "do not execute a third equivalent repair",
            "working directory",
            "Never weaken a test merely to obtain PASS",
            "later explicit authority",
            "within accepted scope and current authority",
            "A failing test alone establishes neither condition",
            "after safe authorized work",
            "hand off the out-of-scope discovery immediately",
            "Reserve `paused` for an explicit temporary interruption",
            "current-generation `changes_requested` receipt",
            "repair changing material, Contract or conditions",
            "a fresh review target, and a fresh current-generation review result",
            "A result that remains blocking counts as one unsuccessful cycle",
            "qualifying current-basis PASS receipts and no unresolved blockers",
            "after two materially equivalent unsuccessful remediation cycles",
            "Continue unrelated safe ready lanes",
            "one bounded batch",
            "Keep attempt comparison session-local",
            "A fresh session resets the comparison",
        ):
            self.assertIn(phrase, normalized)

        specification_loop_discipline = " ".join(
            specification.split(
                "## Reduced Loop Discipline",
                1,
            )[1]
            .split("\n## ", 1)[0]
            .split()
        )
        design_loop_discipline = " ".join(
            design.split(
                "## Reduced Loop Discipline Design",
                1,
            )[1]
            .split("\n## ", 1)[0]
            .split()
        )
        for authority in (specification_loop_discipline, design_loop_discipline):
            self.assertIn("two materially equivalent", authority)
            self.assertIn("current authority", authority)
            self.assertIn("fresh target", authority)
            self.assertIn("remains blocking counts as one unsuccessful", authority)
            self.assertIn("unrelated", authority)
        self.assertIn(
            "references/reconciliation.md",
            manifest["core_files"],
        )

    def test_m16_package_guidance_is_synchronized(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        release_note = (ROOT / "docs" / "release-install.md").read_text(
            encoding="utf-8"
        )
        manifest = json.loads(
            (SKILL_ROOT / "release-manifest.json").read_text(encoding="utf-8")
        )

        for text in (readme, release_note):
            normalized = " ".join(text.split())
            for phrase in (
                "suggested_action=reconcile_scope",
                "references/reconciliation.md",
                "one non-blocking",
                "two materially equivalent",
                "session-local",
                "unrelated ready work",
            ):
                self.assertIn(phrase, normalized)
        self.assertIn("three one-level Skill references", release_note)
        release_contract = check_release_contract(ROOT)
        self.assertTrue(release_contract.ok, release_contract.issues)
        self.assertIn("task context", release_contract.runtime.public_commands)
        self.assertEqual(len(release_contract.runtime.public_commands), 24)

        self.assertIn("references/reconciliation.md", manifest["core_files"])

    def test_tg_m11_snapshot_reopen_and_release_metadata_are_synchronized(self):
        skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        workflow = (SKILL_ROOT / "references" / "task_workflow.md").read_text(
            encoding="utf-8"
        )
        contracts = (SKILL_ROOT / "references" / "cli_contracts.md").read_text(
            encoding="utf-8"
        )
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        release_note = (ROOT / "docs" / "release-install.md").read_text(
            encoding="utf-8"
        )
        release_contract = check_release_contract(ROOT)
        self.assertTrue(release_contract.ok, release_contract.issues)
        for text in (skill_md, workflow, contracts, readme, release_note):
            self.assertIn("git_snapshot", text)
        for text in (skill_md, workflow, contracts, readme):
            self.assertIn("reopen", text.lower())
        # README routes snapshot capture to the package procedure instead of
        # duplicating its command example. Verify the direct, existing anchor
        # while retaining command/behavior checks in the package's own guides.
        capture_route = ("task-governance-tool/references/task_workflow.md", "set-the-review-target")
        self.assertIn(capture_route, {
            _resolve(ROOT, "README.md", link.target) for link in _scan("README.md", readme, []).links
        })
        from read_reference import section
        self.assertIn("--kind git_snapshot", section(workflow, capture_route[1]))
        for text in (workflow, contracts):
            self.assertIn("--kind git_snapshot", text)
        for text in (workflow, contracts, readme):
            normalized = " ".join(text.lower().split())
            self.assertIn("--reopen-reason", text)
            self.assertIn("unstaged", normalized)
            self.assertIn("untracked", normalized)
            self.assertTrue(
                "single-parent" in normalized
                or "exactly one parent" in normalized
            )
            self.assertIn("fresh", normalized)
        release_normalized = " ".join(release_note.lower().split())
        self.assertIn("--kind git_snapshot", release_note)
        self.assertIn("unstaged", release_normalized)
        self.assertIn("untracked", release_normalized)
        self.assertIn("omits", release_note)
        version = subprocess.run(
            [sys.executable, "scripts/taskgov.py", "--version"],
            cwd=SKILL_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(version.returncode, 0, version.stderr)
        self.assertIn("0.13.0", version.stdout)

    def test_tg_m12_local_handoff_guidance_and_isolated_flow_are_synchronized(self):
        skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        workflow = (SKILL_ROOT / "references" / "task_workflow.md").read_text(
            encoding="utf-8"
        )
        contracts = (SKILL_ROOT / "references" / "cli_contracts.md").read_text(
            encoding="utf-8"
        )
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        release_note = (ROOT / "docs" / "release-install.md").read_text(
            encoding="utf-8"
        )
        release_inventory = self.linked_inventory("docs/release-install.md", release_note, contracts)
        for text in (skill_md, workflow, contracts, readme, release_inventory):
            self.assertIn("handoff record", text)
        for text in (skill_md, workflow, contracts, readme):
            self.assertIn("pending_handoff", text)
        for text in (skill_md, workflow, contracts):
            self.assertIn("Task Contract", text)
            self.assertIn("at most one", text.lower())
            self.assertIn("rejected raw", text.lower())
        for text in (workflow, contracts):
            self.assertIn("handoff_not_persisted", text)
        self.assertIn("schema v18", release_note.lower())
        self.assertIn("0.13.0", release_note)
        for text in (workflow + contracts, readme, release_note):
            self.assertIn("Effort Advisory", text)
        self.assertIn("effort_advisory_enabled", skill_md)
        for text in (skill_md, workflow, contracts, readme, release_note):
            self.assertNotIn("taskgov.py self status", text)
        self.assertIn("task effort", skill_md + workflow)
        self.assertIn("task effort", workflow)
        self.assertIn("task effort", contracts)
        with tempfile.TemporaryDirectory() as tmp:
            install = make_physical_install(Path(tmp))

            def run(*args):
                return install.run(*args, "--json")

            initialized = run("setup")
            self.assertEqual(initialized.returncode, 0, initialized.stderr)
            self.assertEqual(
                json.loads(initialized.stdout)["data"]["schema_to"],
                SCHEMA_VERSION,
            )
            added = run(
                "task",
                "add",
                "--title",
                "Isolated source task",
            )
            self.assertEqual(added.returncode, 0, added.stderr)
            task_id = json.loads(added.stdout)["data"]["task"]["task_id"]
            recorded = run(
                "handoff",
                "record",
                task_id,
                "--summary",
                "Isolated discovery",
            )
            self.assertEqual(recorded.returncode, 0, recorded.stderr)
            record_payload = json.loads(recorded.stdout)
            handoff_id = record_payload["data"]["handoff"]["handoff_id"]
            self.assertTrue(record_payload["data"]["local_record"]["durable"])
            listed = run(
                "handoff",
                "list",
            )
            self.assertEqual(json.loads(listed.stdout)["data"]["total_matching"], 1)
            shown = run(
                "handoff",
                "show",
                handoff_id,
            )
            self.assertEqual(shown.returncode, 0, shown.stderr)
            withdrawn = run(
                "handoff",
                "withdraw",
                handoff_id,
                "--reason",
                "Explicit isolated test direction",
            )
            self.assertEqual(withdrawn.returncode, 0, withdrawn.stderr)
            self.assertEqual(
                json.loads(withdrawn.stdout)["data"]["handoff"]["state"],
                "handoff_withdrawn_by_user",
            )
            contract_added = run(
                "task",
                "add",
                "--title",
                "Isolated Contract task",
                "--contract-scope",
                "Isolated bounded scope",
                "--contract-acceptance",
                "Isolated acceptance passes",
            )
            self.assertEqual(contract_added.returncode, 0, contract_added.stderr)
            contract_payload = json.loads(contract_added.stdout)
            self.assertEqual(
                contract_payload["data"]["contract_write"],
                {"recorded": True, "revision": 1},
            )
            contract_shown = run(
                "task",
                "show",
                contract_payload["data"]["task"]["task_id"],
            )
            self.assertEqual(contract_shown.returncode, 0, contract_shown.stderr)
            self.assertEqual(
                json.loads(contract_shown.stdout)["data"]["contract"]["revision"],
                1,
            )

            help_result = install.run("handoff", "--help")
            self.assertEqual(help_result.returncode, 0, help_result.stderr)
            self.assertNotIn("sync", help_result.stdout)

    def test_tg_m9_paused_visibility_guidance_is_synchronized(self):
        skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        workflow = (SKILL_ROOT / "references" / "task_workflow.md").read_text(
            encoding="utf-8"
        )
        contracts = (SKILL_ROOT / "references" / "cli_contracts.md").read_text(
            encoding="utf-8"
        )
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for text in (skill_md + workflow, contracts):
            self.assertIn("task current", text)
            self.assertIn("--status paused", text)
            self.assertIn("paused_tasks_present", text)
            self.assertIn("bounded", text.lower())
        self.assertIn("task current", self.linked_inventory("README.md", readme, contracts))
        self.assertIn("paused", readme.lower())
        self.assertIn("advisory", skill_md.lower())
        self.assertIn("advisory", workflow.lower())
        self.assertIn("advisory", contracts.lower())

    def test_skill_guidance_mentions_completion_commit_gate(self):
        skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        workflow = (SKILL_ROOT / "references" / "task_workflow.md").read_text(encoding="utf-8")
        contracts = (SKILL_ROOT / "references" / "cli_contracts.md").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("deterministic review and evidence gates", skill_md)
        # Operation detail is kept in the linked loop rather than duplicated
        # in the entry; retrieval tests also resolve that actual section.
        self.assertIn("references/task_workflow.md#bounded-operating-loop", skill_md)
        self.assertIn("task current", workflow)
        self.assertIn("two distinct", skill_md)
        for text in (workflow, contracts):
            self.assertIn("--verification-complete", text)
            self.assertIn("--review-complete", text)
            self.assertIn("--completion-evidence-kind", text)
            self.assertIn("--completion-revision", text)
            self.assertIn("--commit-not-required", text)
        # README routes the conditional manual operation to its executable
        # package procedure instead of duplicating that command's flags.
        manual_links = [link for link in _scan("README.md", readme, []).links
                        if link.target.endswith("#manual-completion")]
        self.assertEqual(len(manual_links), 1)
        manual_path, fragment = _resolve(ROOT, "README.md", manual_links[0].target)
        from read_reference import section
        manual = section((ROOT / manual_path).read_text(encoding="utf-8"), fragment)
        for option in ("--verification-complete", "--review-complete",
                       "--completion-evidence-kind git_commit", "--completion-revision"):
            self.assertIn(option, manual)
        for text in (skill_md, workflow, contracts, readme):
            normalized = " ".join(text.split())
            self.assertRegex(
                normalized,
                r"(?i)(?:does not|never)[^.]{0,80}(?:stage|create commits|commits)",
            )
        self.assertIn("create the completion commit through the", workflow)
        self.assertIn("--completion-evidence-kind external_revision", workflow)
        self.assertIn("--external-revision-approved", workflow)
    def test_skill_guidance_exposes_only_bounded_automatic_viewer_maintenance(self):
        skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        workflow = (SKILL_ROOT / "references" / "task_workflow.md").read_text(
            encoding="utf-8"
        )
        contracts = (SKILL_ROOT / "references" / "cli_contracts.md").read_text(
            encoding="utf-8"
        )
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        release_note = (ROOT / "docs" / "release-install.md").read_text(encoding="utf-8")
        openai_yaml = (SKILL_ROOT / "agents" / "openai.yaml").read_text(encoding="utf-8")
        normalized_skill = " ".join(skill_md.split())
        self.assertIn("canonical offline projection", normalized_skill)
        self.assertIn("bounded same-process", normalized_skill)
        self.assertIn("no LLM command choice, polling or completion condition", normalized_skill)
        self.assertIn("without waiting for worker startup or completion", normalized_skill)
        self.assertIn("Unavailable service defers that request", normalized_skill)
        for text in (skill_md, workflow, contracts, readme):
            self.assertNotIn("taskgov.py web export", text)
            self.assertNotIn("taskgov web export", text)
            self.assertNotIn("explicit `--output`", text)

        for text in (workflow, readme):
            lowered = text.lower()
            self.assertIn("same-process", lowered)
            self.assertTrue(
                "background" in lowered or "schedule" in lowered,
            )

        self.assertIn("bundled Viewer template", release_note)
        self.assertIn("Viewer snapshot v4", release_note)
        self.assertNotIn("explicit `--output`", release_note)
        self.assertNotIn("export", openai_yaml.lower())
        short_line = next(
            line for line in openai_yaml.splitlines() if "short_description:" in line
        )
        short_description = short_line.split(":", 1)[1].strip().strip('"')
        self.assertGreaterEqual(len(short_description), 25)
        self.assertLessEqual(len(short_description), 64)

    def test_guidance_requires_physical_project_scoped_install(self):
        skill_md = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        workflow = (SKILL_ROOT / "references" / "task_workflow.md").read_text(
            encoding="utf-8"
        )
        contracts = (SKILL_ROOT / "references" / "cli_contracts.md").read_text(
            encoding="utf-8"
        )
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        release_note = (ROOT / "docs" / "release-install.md").read_text(encoding="utf-8")
        specification = (ROOT / "docs" / "specification.md").read_text(encoding="utf-8")

        for text in (skill_md, workflow, contracts, readme, release_note, specification):
            self.assertIn(".agents", text)
            self.assertIn("project-scoped", text)
            self.assertIn("physical", text.lower())

        active_guidance = (skill_md, workflow, contracts, readme, release_note)
        for text in active_guidance:
            lowered = text.lower()
            self.assertNotIn("codex_home", lowered)
            self.assertNotIn(".codex\\skills", lowered)
            self.assertNotIn(".codex/skills", lowered)
        for text in (skill_md + workflow, contracts):
            lowered = text.lower()
            self.assertIn("user-wide", lowered)
            self.assertIn("unsupported", lowered)
        for text in (readme, release_note):
            self.assertRegex(text.lower(), r"\b(?:only|no other)\b")

    def test_target_ignore_guidance_is_root_anchored_and_bounded(self):
        expected_state = "/.taskgov/"
        expected_blocks = {
            "README.md": (
                "/.taskgov/\n"
                "/.agents/skills/task-governance-tool/state/\n"
                "/.agents/skills/task-governance-tool/config/verification-runner.json"
            ),
            "docs/release-install.md": (
                "/.taskgov/\n"
                "/.agents/skills/task-governance-tool/state/\n"
                "/.agents/skills/task-governance-tool/config/verification-runner.json"
            ),
        }
        for relative, expected_block in expected_blocks.items():
            with self.subTest(relative=relative):
                text = (ROOT / relative).read_text(encoding="utf-8")
                matching_blocks = [
                    block.strip()
                    for block in re.findall(r"```(?:text|gitignore)\n(.*?)```", text, re.DOTALL)
                    if expected_state in block.splitlines()
                ]
                self.assertEqual(matching_blocks, [expected_block])

        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(expected_state, gitignore)
        self.assertNotIn("*.sqlite", gitignore)
        self.assertNotIn("*.sqlite3", gitignore)
        self.assertNotIn("*.db", gitignore)

    def test_runtime_source_parses_with_python_3_12_grammar(self):
        runtime_files = sorted(
            (SKILL_ROOT / "scripts").rglob("*.py"),
            key=lambda path: path.as_posix(),
        )
        self.assertTrue(runtime_files)
        for path in runtime_files:
            with self.subTest(path=path.relative_to(SKILL_ROOT).as_posix()):
                ast.parse(
                    path.read_text(encoding="utf-8"),
                    filename=str(path),
                    feature_version=(3, 12),
                )

    def test_m14_2_target_root_invocation_uses_physical_install_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = make_physical_install(Path(tmp))
            missing = install.run("doctor", "--read-only", "--json")
            self.assertEqual(missing.returncode, 0, missing.stderr)
            self.assertEqual(
                json.loads(missing.stdout)["data"]["components"]["package"]["status"],
                "clean",
            )
            self.assertEqual(
                json.loads(missing.stdout)["data"]["components"]["project_state"]["code"],
                "setup_required",
            )
            self.assertFalse((install.skill_root / "state").exists())
            self.assertFalse((install.project_root / ".taskgov").exists())

            initialized = install.run("setup", "--json")
            self.assertEqual(initialized.returncode, 0, initialized.stderr)
            payload = json.loads(initialized.stdout)
            self.assertNotIn("db_path", payload)
            self.assertTrue(install.db_path.is_file())
            self.assertTrue(
                canonical_test_path(install.db_path).is_relative_to(
                    canonical_test_path(install.project_root / ".taskgov")
                )
            )
            self.assertEqual(payload["data"]["schema_to"], SCHEMA_VERSION)

            from_skill_root = install.run(
                "doctor",
                "--repo",
                str(install.project_root),
                "--json",
                cwd=install.skill_root,
            )
            self.assertEqual(from_skill_root.returncode, 0, from_skill_root.stderr)
            from_skill_payload = json.loads(from_skill_root.stdout)
            self.assertEqual(from_skill_payload["project_id"], payload["project_id"])
            self.assertNotIn("db_path", from_skill_payload)
            self.assertEqual(
                from_skill_payload["data"]["components"]["project_state"]["code"],
                "ready",
            )

    def test_installed_context_supplies_complete_start_and_resume_information(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = make_physical_install(Path(tmp))

            def run(*args):
                result = install.run(*args, "--json")
                self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
                self.assertEqual(result.stderr, "")
                payload = json.loads(result.stdout)
                self.assertTrue(payload["ok"], payload)
                return payload

            run("setup")
            added = run(
                "task", "add", "--title", "Bounded context fixture",
                "--review-tier", "2",
                "--verification", "Verify the isolated fixture.",
                "--contract-scope", "Read the complete isolated Task.",
                "--contract-acceptance", "Selection preserves all Task detail.",
                "--contract-constraints", "Do not start the Task during a read.",
                "--contract-authority-ref", "conversation:isolated-context-fixture",
            )
            task_id = added["data"]["task"]["task_id"]
            checkpoint = None

            for status, enabled in (
                ("ready", False),
                ("in_progress", True),
                ("review_pending", False),
            ):
                with self.subTest(status=status, effort_advisory_enabled=enabled):
                    if status != "ready":
                        run("task", "edit", task_id, "--status", status)
                        if status == "in_progress":
                            checkpoint = run(
                                "task", "checkpoint", task_id,
                                "--summary", "The bounded fixture is prepared.",
                                "--next-action", "Review the fixture.",
                            )["data"]["checkpoint"]
                            run(
                                "task", "add", "--title", "Other ready work",
                                "--priority", "urgent",
                            )
                        config = install.skill_root / "config" / "effort-advisory.json"
                        config.parent.mkdir(exist_ok=True)
                        config.write_text(
                            json.dumps({
                                "schema_version": 1,
                                "profile": "informational-v1",
                                "enabled": enabled,
                                "thresholds": {},
                            }),
                            encoding="utf-8",
                        )

                    before_context = tree_snapshot(install.project_root)
                    expected = run("task", "show", task_id)
                    context = run("task", "context")
                    self.assertEqual(tree_snapshot(install.project_root), before_context)
                    self.assertEqual(context["command"], "task.context")
                    self.assertEqual(
                        set(context["data"]),
                        {"selection", "current", "next", "selected"},
                    )
                    selected = context["data"]["selected"]
                    self.assertEqual(selected, expected["data"])
                    self.assertEqual(selected["task"]["task_id"], task_id)
                    self.assertEqual(selected["task"]["status"], status)
                    self.assertEqual(selected["contract"]["revision"], 1)
                    self.assertEqual(
                        selected["contract"]["constraints"],
                        "Do not start the Task during a read.",
                    )
                    self.assertEqual(selected["latest_checkpoint"], checkpoint)
                    self.assertIs(selected["effort_advisory_enabled"], enabled)
                    if status == "ready":
                        self.assertEqual(context["data"]["selection"], "next")
                        self.assertEqual(context["data"]["current"]["tasks"], [])
                        self.assertEqual(
                            context["data"]["next"]["tasks"][0]["task_id"], task_id
                        )
                    else:
                        self.assertEqual(context["data"]["selection"], "current")
                        self.assertIsNone(context["data"]["next"])
                        self.assertEqual(
                            context["data"]["current"]["tasks"][0]["task_id"], task_id
                        )

                    routed_commands = [context["command"]]
                    if selected["effort_advisory_enabled"]:
                        effort = run("task", "effort", task_id, "--read-only")
                        routed_commands.append(effort["command"])
                    self.assertEqual(
                        routed_commands,
                        ["task.context", "task.effort"] if enabled else ["task.context"],
                    )

    def test_copied_skill_folder_help_runs_without_repo_python_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            copied = copy_skill_to(Path(tmp))
            env = os.environ.copy()
            env.pop("PYTHONPATH", None)

            result = subprocess.run(
                [sys.executable, "-I", "-S", "scripts/taskgov.py", "--help"],
                cwd=copied,
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Local project task-state helper for Codex.", result.stdout)
            self.assertIn("--repo", result.stdout)
            self.assertIn("--read-only", result.stdout)
            self.assertFalse((copied / "state").exists())

    def test_static_skill_copy_excludes_generated_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            source = copy_skill_to(workspace / "source")
            generated = source / "state" / "projects" / "example-123456789abc"
            generated.mkdir(parents=True, exist_ok=True)
            generated_db = generated / "taskgov.sqlite"
            generated_db.write_text("", encoding="utf-8")
            generated_viewer = generated / "viewer" / "task-viewer.html"
            generated_viewer.parent.mkdir()
            generated_viewer.write_text("generated", encoding="utf-8")
            generated_config = source / "config"
            generated_config.mkdir()
            for name in (
                "verification-runner.json",
                "viewer.json",
                "effort-advisory.json",
            ):
                (generated_config / name).write_text(
                    "local config",
                    encoding="utf-8",
                )
            for name in (
                "scratch.sqlite",
                "scratch.sqlite3",
                "scratch.db",
                "scratch.sqlite-wal",
                "scratch.db-journal",
                "task-viewer.html",
                "scratch.log",
                "scratch.tmp",
            ):
                (source / name).write_text("generated", encoding="utf-8")
            copied = copy_skill_to(workspace / "release", source=source)

            self.assertFalse((copied / "state").exists())
            self.assertFalse((copied / "config").exists())
            for name in (
                "scratch.sqlite",
                "scratch.sqlite3",
                "scratch.db",
                "scratch.sqlite-wal",
                "scratch.db-journal",
                "task-viewer.html",
                "scratch.log",
                "scratch.tmp",
            ):
                self.assertFalse((copied / name).exists())
            self.assertTrue((copied / "assets" / "task-viewer.template.html").is_file())
            self.assertTrue(
                (copied / "scripts" / "task_governance_tool" / "viewer.py").is_file()
            )
            self.assertTrue(
                (
                    copied
                    / "scripts"
                    / "task_governance_tool"
                    / "viewer_config.py"
                ).is_file()
            )
            for module in (
                "relocation.py",
                "state_paths.py",
                "state_resolver.py",
                "state_transition.py",
                "verification_receipts.py",
            ):
                self.assertTrue(
                    (
                        copied
                        / "scripts"
                        / "task_governance_tool"
                        / module
                    ).is_file(),
                    module,
                )
            self.assertTrue(
                (
                    copied
                    / "scripts"
                    / "task_governance_tool"
                    / "git_snapshot.py"
                ).is_file()
            )
            self.assertTrue(
                (
                    copied
                    / "scripts"
                    / "task_governance_tool"
                    / "self_status.py"
                ).is_file()
            )
            self.assertTrue((copied / "release-manifest.json").is_file())
            self.assertEqual(
                (copied / "LICENSE").read_bytes(),
                (ROOT / "LICENSE").read_bytes(),
            )
            self.assertTrue(
                (
                    copied
                    / "scripts"
                    / "task_governance_tool"
                    / "handoffs.py"
                ).is_file()
            )
            self.assertTrue(
                (
                    copied
                    / "scripts"
                    / "task_governance_tool"
                    / "contracts.py"
                ).is_file()
            )
            self.assertTrue(
                (
                    copied
                    / "scripts"
                    / "task_governance_tool"
                    / "effort.py"
                ).is_file()
            )

    def test_ci_uses_the_shared_release_checker_and_keeps_runtime_smokes(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        contract = check_release_contract(ROOT)

        self.assertTrue(contract.ok, contract.issues)
        self.assertEqual(workflow.count(CHECKER_INVOCATION), 1)
        self.assertIn("$doctorJson | ConvertFrom-Json", workflow)
        self.assertIn("$doctor.data.components.package.status -ne 'clean'", workflow)
        self.assertIn("@('self', 'status')", workflow)
        self.assertIn("invalid_command", workflow)
        self.assertIn(
            "Windows tests (${{ matrix.lane }}, "
            "Python ${{ matrix.python-version }})",
            workflow,
        )
        self.assertEqual(workflow.count(CI_CHECK_INVOCATION), 1)
        self.assertEqual(workflow.count(CI_MATRIX_INVOCATION), 1)
        self.assertEqual(workflow.count(CI_LANE_INVOCATION), 1)
        self.assertIn("Full release-candidate gate", workflow)
        self.assertEqual(contract.ci_python_versions, ("3.12", "3.14"))
        for removed_duplicate in (
            "$requiredFiles",
            "$publicTokens",
            "Get-FileHash",
            "Guard generated artifacts",
        ):
            self.assertNotIn(removed_duplicate, workflow)
        self.assertIn("runs-on: windows-latest", workflow)
        self.assertIn("os: [ubuntu-24.04, macos-15]", workflow)
        self.assertIn("Platform checks", workflow)
        self.assertIn(
            "    name: Full release-candidate gate\n"
            "    if: ${{ always() && github.event_name == 'workflow_dispatch' "
            "&& !inputs.platform_only && !inputs.r3_only && !inputs.compare_shards && !inputs.serial_diagnostic }}",
            workflow,
        )

    def test_tracked_skill_package_contains_runtime_but_no_generated_state(self):
        result = subprocess.run(
            ["git", "ls-files", "task-governance-tool"],
            cwd=ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        tracked = set(result.stdout.splitlines())
        self.assertIn("task-governance-tool/assets/task-viewer.template.html", tracked)
        self.assertIn(
            "task-governance-tool/scripts/task_governance_tool/viewer.py",
            tracked,
        )
        self.assertIn(
            "task-governance-tool/scripts/task_governance_tool/viewer_config.py",
            tracked,
        )
        self.assertIn(
            "task-governance-tool/scripts/task_governance_tool/git_snapshot.py",
            tracked,
        )
        self.assertIn(
            "task-governance-tool/scripts/task_governance_tool/handoffs.py",
            tracked,
        )
        self.assertIn(
            "task-governance-tool/scripts/task_governance_tool/contracts.py",
            tracked,
        )
        self.assertIn(
            "task-governance-tool/scripts/task_governance_tool/effort.py",
            tracked,
        )
        self.assertIn(
            "task-governance-tool/scripts/task_governance_tool/self_status.py",
            tracked,
        )
        for module in (
            "evidence_projection.py",
            "evidence_publication.py",
            "relocation.py",
            "state_paths.py",
            "state_resolver.py",
            "state_transition.py",
            "verification_receipts.py",
        ):
            self.assertIn(
                f"task-governance-tool/scripts/task_governance_tool/{module}",
                tracked,
            )
        self.assertIn("task-governance-tool/release-manifest.json", tracked)
        manifest = json.loads(
            (SKILL_ROOT / "release-manifest.json").read_text(encoding="utf-8")
        )
        self.assertIn(
            "scripts/task_governance_tool/viewer_config.py",
            manifest["core_files"],
        )
        self.assertIn("references/reconciliation.md", manifest["core_files"])
        for module in (
            "evidence_projection.py",
            "evidence_publication.py",
            "relocation.py",
            "state_paths.py",
            "state_resolver.py",
            "state_transition.py",
            "verification_receipts.py",
        ):
            self.assertIn(
                f"scripts/task_governance_tool/{module}",
                manifest["core_files"],
            )
        for relative in (
            "config/verification-runner.json",
            "config/viewer.json",
            "config/effort-advisory.json",
            "config/setup-features.json",
        ):
            self.assertNotIn(relative, manifest["core_files"])
        self.assertFalse(any(path.startswith("task-governance-tool/state/") for path in tracked))
        self.assertFalse(any(path.startswith(".taskgov/") for path in tracked))
        self.assertFalse(any(path.startswith("task-governance-tool/config/") for path in tracked))
        self.assertFalse(any(path.endswith("/task-viewer.html") for path in tracked))

    def test_git_ignores_only_project_state_not_repository_database_globs(self):
        ignored_paths = [
            "references/copied-reference.md",
            ".taskgov/current/taskgov.sqlite",
            ".taskgov/current/evidence/index.json",
            ".taskgov/.state-separation/record.json",
            "task-governance-tool/state/projects/example-123456789abc/taskgov.sqlite",
            "task-governance-tool/state/projects/example-123456789abc/taskgov.sqlite-wal",
            "task-governance-tool/state/projects/example-123456789abc/taskgov.sqlite-shm",
            "task-governance-tool/state/projects/example-123456789abc/viewer/task-viewer.html",
            ".agents/skills/task-governance-tool/state/.keep",
            ".agents/skills/task-governance-tool/state/projects/example/viewer/task-viewer.html",
        ]
        visible_database_paths = [
            ".agents/skills/other-skill/state/taskgov.sqlite",
            "scratch.sqlite",
            "scratch.sqlite3",
            "scratch.sqlite-wal",
            "scratch.sqlite-shm",
            "scratch.sqlite-journal",
            "scratch.sqlite3-wal",
            "scratch.sqlite3-shm",
            "scratch.sqlite3-journal",
            "scratch.db",
            "scratch.db-wal",
            "scratch.db-shm",
            "scratch.db-journal",
        ]

        for path in ignored_paths:
            with self.subTest(path=path):
                self.assertIn(path, git_check_ignore(path))
        for path in visible_database_paths:
            with self.subTest(path=path):
                self.assertFalse(git_is_ignored(path))

    def test_repo_scoped_skill_folder_is_not_wholesale_ignored(self):
        self.assertFalse(git_is_ignored(".agents/skills/task-governance-tool/SKILL.md"))


class ReferenceRetrievalTests(unittest.TestCase):
    def test_repair_routes_distinguish_changed_basis_from_existing_reassessment(self):
        source = "references/task_workflow.md"
        repair = self.reader().read_reference(source + "#repair-findings", SKILL_ROOT)
        reconciliation = self.reader().read_reference(
            "references/reconciliation.md#reconciliation-and-test-repair", SKILL_ROOT)
        for origin, body in ((source, repair), ("references/reconciliation.md", reconciliation)):
            normalized = " ".join(body.split())
            self.assertIn("changing material, Contract or conditions", normalized)
            self.assertIn("fresh", normalized)
            self.assertIn("PASS alone", normalized)
            self.assertIn("unresolved blockers", normalized)
            _, continuation = self.linked_output(origin, body, "same-basis-review-continuation")
            for condition in ("admitted shared-file preparation", "Changed material, Contract or",
                              "actual original reviewer", "explicitly linked Finding",
                              "Unknown effect or worker", "do not replay"):
                self.assertIn(condition, continuation)

    def test_usage_recovery_keeps_operational_limits_outside_audit_algorithm(self):
        source = "references/usage_hooks.md"
        recovery = self.reader().read_reference(source + "#coverage-and-recovery", SKILL_ROOT)
        _, details = self.linked_output(source, recovery, "integrity-audit-details")
        for condition in ("prefix_verification_deferred", "evidence_verification_deferred",
                          "not verified", "Disabled/untrusted hooks cannot establish initial intake",
                          "Merely restarting the app does not prove Hook delivery", "Do not redo Task completion",
                          "preserves prior", "no proof of present integrity"):
            self.assertIn(condition, recovery)
        for internal in ("Changed shared components", "bounded resumable slices", "rotating audit"):
            self.assertNotIn(internal, recovery)
            self.assertIn(internal, details)
        self.assertNotIn("## Integrity Audit Details", recovery)
        self.linked_output(source, details, "coverage-and-recovery")

    def test_task_edit_inventory_and_packet_context_match_current_interfaces(self):
        source = "references/cli_contracts.md"
        edit = self.reader().read_reference(source + "#task-edit", SKILL_ROOT)
        help_result = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_ROOT / "taskgov.py"), "task", "edit", "--help"],
            capture_output=True, encoding="utf-8", check=False)
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        for option in ("--verification", "--verification-not-required"):
            self.assertIn(option, edit.split("```text", 1)[1].split("```", 1)[0])
            self.assertIn(option, help_result.stdout)
        _, declaration = self.linked_output(source, edit, "verification-declaration-edits")
        self.assertIn("clears target and old completion evidence and advances generation", declaration)
        schema = self.reader().read_reference(source + "#packet-format-for-integration", SKILL_ROOT)
        for field in ("review_session_context", "project_id", "execution_id", "preparation_id",
                      "continuation_id", "continuation_sequence", "selected_reviewers",
                      "session_id", "action", "prior_receipt_id"):
            self.assertIn("`" + field + "`", schema)
        for condition in ("schema 25", "schema 29", "nullable", "inspection, not bound",
                          "tool-owned", "unchanged", "Older saved Packets may omit",
                          "absence never authorizes"):
            self.assertIn(condition, schema)
        self.linked_output(source, schema, "same-basis-review-continuation")

    def grouped_reads(self, package, targets):
        # Test-only stand-in for a host's multiple-read invocation. It is not
        # shipped, and makes no routing, completeness, or review decision.
        code = '''
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "scripts"))
from read_reference import read_reference
results = []
for target in sys.argv[2:]:
    try:
        body = read_reference(target, Path(sys.argv[1]))
    except (OSError, UnicodeError, ValueError):
        results.append({"source": target, "ok": False, "body": None})
    else:
        results.append({"source": target, "ok": True, "body": body})
print(json.dumps(results, ensure_ascii=False))
'''
        environment = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        result = subprocess.run([sys.executable, "-B", "-c", code, str(package), *targets],
                                capture_output=True, env=environment, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_known_review_reads_group_without_dropping_sources_or_text(self):
        targets = ["references/task_workflow.md#independent-reviewer",
                   "references/cli_contracts.md#review-target"]
        separate = [self.grouped_reads(SKILL_ROOT, [target])[0] for target in targets]
        grouped = self.grouped_reads(SKILL_ROOT, targets)
        self.assertEqual(grouped, separate)
        self.assertTrue(all(item["ok"] for item in grouped))
        for item in grouped:
            self.assertEqual(item["body"], self.reader().read_reference(item["source"], SKILL_ROOT))
        size = sum(len(item["body"].encode("utf-8")) for item in grouped)
        print(f"REVIEW_READ_GROUP outer_calls=2->1; internal_reads=2->2; "
              f"body_bytes={size}->{size}; total_usage=unmeasured")

    def test_group_failure_and_truncation_recover_only_affected_source(self):
        targets = ["references/task_workflow.md#independent-reviewer",
                   "references/cli_contracts.md#review-target"]
        with tempfile.TemporaryDirectory() as tmp:
            package = copy_skill_to(Path(tmp))
            missing = package / "references/cli_contracts.md"
            retained = missing.with_suffix(".retained")
            missing.rename(retained)
            failed = self.grouped_reads(package, targets)
            self.assertTrue(failed[0]["ok"])
            self.assertEqual(failed[1], {"source": targets[1], "ok": False, "body": None})
            retained.rename(missing)
            recovered = self.grouped_reads(package, targets[1:])
            complete = [failed[0], recovered[0]]
            self.assertEqual(complete, self.grouped_reads(package, targets))
            # Simulated host output cut-off, not the reader's own behavior.
            cut = {**recovered[0], "body": recovered[0]["body"][:40], "truncated": True}
            self.assertNotEqual(cut["body"], recovered[0]["body"])
            fresh = self.grouped_reads(package, [cut["source"]])
            self.assertEqual([failed[0], fresh[0]], complete)

    def test_new_required_link_is_read_after_its_source_identifies_it(self):
        # This review explicitly needs completion-history detail. The first
        # source identifies the applicable audit sibling but does not include it.
        first = self.grouped_reads(SKILL_ROOT, ["references/cli_contracts.md#task-show"])
        target, body = self.linked_output("references/cli_contracts.md", first[0]["body"],
                                          "task-audit-detail")
        discovered = target + "#task-audit-detail"
        self.assertNotIn(discovered, [item["source"] for item in first])
        self.assertNotIn("completion_cycle_id", first[0]["body"])
        second = self.grouped_reads(SKILL_ROOT, [discovered])
        self.assertTrue(second[0]["ok"])
        self.assertEqual(second[0]["body"], body)
        self.assertIn("completion_cycle_id", second[0]["body"])

    def test_reviewer_entry_is_a_sibling_not_the_parent_operation_subtree(self):
        body = self.reader().read_reference("references/task_workflow.md#independent-reviewer", SKILL_ROOT)
        parent = self.reader().read_reference("references/task_workflow.md#prepare-and-record-reviews", SKILL_ROOT)
        self.assertIn("## Independent Reviewer", body)
        for heading in ("### Set The Review Target", "### Prepare And Record Reviews", "### Complete Work"):
            self.assertNotIn(heading, body)
        target, routed = self.linked_output("references/task_workflow.md", parent, "independent-reviewer")
        self.assertEqual(routed, body)
        _, alternative = self.linked_output(target, body, "direct-review-transport")
        self.assertIn("### Direct Review Transport", alternative)
        self.assertNotIn("### Prepare And Record Reviews", alternative)

    def reader(self):
        import read_reference
        return read_reference

    def test_privacy_routes_keep_common_input_rules_without_error_catalogues(self):
        source = 'references/task_workflow.md'
        normal = self.reader().read_reference(
            'references/cli_contracts.md#stored-input-privacy', SKILL_ROOT)
        self.assertNotIn('Legacy Stored Counter Compatibility', normal)
        self.assertNotIn('The sole legacy reader', normal)
        for operation, destination in (
            ('task-contract', 'stored-input-privacy'),
            ('contract-revision', 'legacy-stored-counter-compatibility'),
            ('optional-continuation-checkpoint', 'legacy-stored-counter-compatibility'),
        ):
            entry = self.reader().read_reference(source + '#' + operation, SKILL_ROOT)
            target, privacy = self.linked_output(source, entry, destination)
            common = privacy
            if destination == 'legacy-stored-counter-compatibility':
                self.assertIn('### Legacy Stored Counter Compatibility', privacy)
                self.assertIn('already-stored bounded lowercase', privacy)
                self.assertIn('Contract constraints and checkpoint summaries', privacy)
                self.assertIn('no write', privacy)
                self.assertIn('no exception for new input', privacy)
                self.assertNotIn('### Stored Input Privacy', privacy)
                _, common = self.linked_output(target, privacy, 'stored-input-privacy')
            self.assertEqual(common, normal)
            for marker in ('dispatch_authorization', 'operation_sequence',
                           '### Stored Input Privacy'):
                self.assertIn(marker, common)
            for unrelated in ('### Command And Argument Errors', '### Relocation Errors',
                              '### Setup And Diagnostic Errors', '### Task Review And Handoff Errors'):
                self.assertNotIn(unrelated, privacy)
                self.assertNotIn(unrelated, common)

    def test_setup_routes_keep_selected_inputs_and_separate_exceptional_work(self):
        source = 'references/task_workflow.md'
        initial = self.reader().read_reference(source + '#first-use-and-optional-diagnosis', SKILL_ROOT)
        self.assertIn('taskgov.py setup --json', initial)
        self.assertNotIn('--confirm-relocation', initial)
        self.assertNotIn('## Choose Optional Setup Features', initial)
        _, optional = self.linked_output(source, initial, 'choose-optional-setup-features')
        self.assertIn('data.optional_features.offer', optional)
        cli, choices = self.linked_output(source, optional, 'optional-setup-features')
        for option in ('--usage-collection', '--verification-runner', '--effort-advisory',
                       '--viewer-reload', '--review-wait'):
            self.assertIn(option, choices)
        self.assertIn('selection_source', choices)
        self.assertIn('effective=on|off|unknown', choices)
        self.assertNotIn('### Offline Upgrade And Recovery', choices)
        self.assertNotIn('"confirmation_token"', choices)
        _, failure = self.linked_output(cli, choices, 'setup-outcomes-and-recovery')
        self.assertIn('data.completed_writes', failure)
        self.assertIn('setup_incomplete', failure)
        _, upgrade = self.linked_output(source, initial, 'upgrade-and-recovery')
        _, offline = self.linked_output(source, upgrade, 'offline-upgrade-and-recovery')
        self.assertIn('setup_restore_failed', offline)
        self.assertNotIn('### Optional Setup Features', offline)
        skill = (SKILL_ROOT / 'SKILL.md').read_text(encoding='utf-8')
        _, relocation = self.linked_output('SKILL.md', skill, 'relocation-preview-and-approval')
        for field in ('setup --read-only', 'data.relocation.confirmation_token',
                      'data.relocation.expires_at'):
            self.assertIn(field, relocation)
        self.assertNotIn('### Offline Upgrade And Recovery', relocation)
        _, results = self.linked_output(cli, relocation, 'setup-result-fields')
        self.assertIn('"confirmation_token"', results)

    def test_usage_entries_separate_trust_recovery_and_self_host_detail(self):
        skill = (SKILL_ROOT / 'SKILL.md').read_text(encoding='utf-8')
        source, install = self.linked_output('SKILL.md', skill, 'installation-and-trust')
        _, recovery = self.linked_output('SKILL.md', skill, 'coverage-and-recovery')
        self.assertIn('data.usage_hooks', install)
        self.assertIn('review_and_trust_hooks', install)
        self.assertNotIn('task-governance-tool/scripts/usage_hook.py', install)
        self.assertNotIn('SessionStart can register', install)
        _, development = self.linked_output(source, install, 'development-self-host')
        self.assertIn('task-governance-tool/scripts/usage_hook.py --repo', development)
        self.linked_output(source, development, 'installation-and-trust')
        self.linked_output(source, development, 'hook-execution-boundary')
        self.assertIn('prefix_verification_deferred', recovery)
        _, coverage = self.linked_output(source, recovery, 'collection-scope')
        self.assertIn('archived_sessions', coverage)
        self.assertNotIn('## Development Self-Host', recovery)
        for entry in (install, recovery):
            _, selection = self.linked_output(source, entry, 'collection-selection')
            self.assertIn('setup --usage-collection on|off', selection)
            _, evidence = self.linked_output(source, entry, 'host-delivery-evidence')
            self.assertNotIn('## Host Delivery Evidence', entry)
            self.assertIn('## Host Delivery Evidence', evidence)

    def test_usage_introduction_and_on_routes_reach_scope_in_package_only_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = copy_skill_to(Path(tmp))
            skill = (package / 'SKILL.md').read_text(encoding='utf-8')
            source, install = self.linked_output(
                'SKILL.md', skill, 'installation-and-trust', package)
            _, selection = self.linked_output(source, install, 'collection-selection', package)
            for entry in (install, selection):
                _, coverage = self.linked_output(source, entry, 'collection-scope', package)
                for condition in ('Confirmed start/completion origins split the original response sets',
                                  'even for unrelated discussion',
                                  'Explicit release or completion ends coverage',
                                  'validated same-project logs',
                                  'physical path and header validation',
                                  'No unrelated chat headers or bodies'):
                    self.assertIn(condition, coverage)
                for unrelated in ('## Coverage And Recovery', '## Development Self-Host',
                                  'prefix_verification_deferred'):
                    self.assertNotIn(unrelated, coverage)

    def test_structured_results_route_to_submit_with_common_paths_and_recovery(self):
        source = 'references/cli_contracts.md'
        results = self.reader().read_reference(source + '#structured-review-results', SKILL_ROOT)
        _, submit = self.linked_output(source, results, 'submit-review-originals')
        self.assertIn('submit --repo . --packet', submit)
        self.assertNotIn('#### Prepare Review Handoff', submit)
        self.assertNotIn('wait-ended --repo .', submit)
        _, paths = self.linked_output(source, submit, 'handoff-path-and-validation')
        for field in ('32,768', '--user-approved-reviewer', 'Git-ignored', '.json'):
            self.assertIn(field, paths)
        _, save = self.linked_output(source, results, 'save-review-original')
        self.assertIn('--output <review-directory>/review-a.json', save)
        _, recovery = self.linked_output(source, submit, 'recover-review-handoff')
        self.assertIn('registration_status=not_started|unknown', recovery)

    def test_runner_and_generated_setup_notice_resolve_in_package_only_copy(self):
        from task_governance_tool.setup_features import feature_notice
        with tempfile.TemporaryDirectory() as tmp:
            package = copy_skill_to(Path(tmp))
            source = 'references/runner_application.md'
            for fragment in ('decide-whether-the-approved-checks-fit', 'a-target-owned-unittest-entry',
                             'prepare-once-bind-each-task-then-use-the-returned-route',
                             'maintain-the-mapping-and-assess-the-cost'):
                output = self.reader().read_reference(source + '#' + fragment, package)
                for link in _scan(source, output, []).links:
                    resolved = _resolve(package, source, link.target)
                    if resolved:
                        path, anchor = resolved
                        self.assertTrue(self.reader().read_reference(path + '#' + anchor, package))
            notice = feature_notice({'features': {'review_wait': {
                'selection': 'on', 'effective': 'on', 'status': 'applied'}}, 'offer': []})
            targets = re.findall(r'references/[a-z_]+\.md#[a-z-]+', notice)
            self.assertEqual(len(targets), 1)
            setup = self.reader().read_reference(targets[0], package)
            self.assertIn('--timezone', setup)
            self.assertNotIn('## Normal Wait', setup)

    def test_direct_reviewer_gets_common_judgment_without_shared_file_operations(self):
        source = 'references/task_workflow.md'
        skill = (SKILL_ROOT / 'SKILL.md').read_text(encoding='utf-8')
        _, direct = self.linked_output('SKILL.md', skill, 'direct-packet-reviewer')
        shared = self.reader().read_reference(source + '#shared-file-reviewer', SKILL_ROOT)
        for output in (direct, shared):
            for field in ('result_template', 'result_instructions', 'changed_paths_truncated',
                          '## Independent Reviewer'):
                self.assertIn(field, output)
        for shared_only in ('fixed material mappings', 'verification_workspace', 'ok=true,status=saved',
                            'review_handoff.py read --repo'):
            self.assertIn(shared_only, shared)
            self.assertNotIn(shared_only, direct)
        self.assertNotIn('### Direct Packet Reviewer', shared)
        self.assertNotIn('### Shared-File Reviewer', direct)

    def test_selection_compatibility_entry_routes_back_to_existing_loop(self):
        source = 'references/task_workflow.md'
        boundary = self.reader().read_reference(source + '#selection-and-execution-boundary', SKILL_ROOT)
        _, loop = self.linked_output(source, boundary, 'bounded-operating-loop')
        self.assertNotIn('#selection-and-execution-boundary', loop)
        self.assertIn('data.selected.task.status=ready', loop)
        self.assertIn('data.selected.task.task_id', loop)
        self.assertIn('task current --repo <target-project> --status paused', boundary)

    def test_subtree_preserves_examples_conditions_and_ancestor_introductions(self):
        text = ('# Guide\n\nShared rule.\n\n## Other\nUnrelated.\n'
                '## Operation\nConditional entry.\n\n<a id="input"></a>\n\n'
                '### Input\nRequired unless exempt.\n```text\n## Not a heading\n```\n'
                '#### Exception\nKeep this too.\n### Sibling\nDo not load.\n')
        output = self.reader().section(text, "input")
        self.assertIn('Shared rule.', output)
        self.assertIn('Conditional entry.', output)
        self.assertIn('Required unless exempt.', output)
        self.assertIn('## Not a heading', output)
        self.assertIn('Keep this too.', output)
        self.assertNotIn('Unrelated.', output)
        self.assertNotIn('Do not load.', output)

    def test_fence_boundaries_preserve_subtree_and_ancestor_examples(self):
        for character in ('`', '~'):
            for length in (4, 5):
                for indent in ('', '   '):
                    for closing in (character * length,
                                    '   ' + character * (length + 1) + ' \t'):
                        with self.subTest(character=character, length=length,
                                          indent=indent, closing=closing):
                            marker = character * length
                            other = '~' if character == '`' else '`'
                            example = (indent + marker + 'text\n'
                                       + character * 3 + '\n# Short fence content\n'
                                       + other * (length + 1) + '\n# Other fence content\n'
                                       + marker + ' suffix\n# Suffix content\n'
                                       + '    ' + marker + '\n# Indented content\n'
                                       + '<a id="selected"></a>\n## Code heading\n'
                                       + closing + '\n')
                            text = ('# Guide\nAncestor requirement.\n' + example
                                    + 'Ancestor tail.\n## Other\nExcluded other.\n'
                                    + '<a id="selected"></a>\n## Selected\n'
                                    + example + 'Required tail.\n'
                                    + '### Child\nChild condition.\n'
                                    + '## Sibling\nExcluded sibling.\n')
                            output = self.reader().section(text, 'selected')
                            self.assertEqual(output.count(example), 2)
                            for required in ('Ancestor requirement.', 'Ancestor tail.',
                                             'Required tail.', 'Child condition.'):
                                self.assertIn(required, output)
                            self.assertNotIn('Excluded other.', output)
                            self.assertNotIn('Excluded sibling.', output)
                            for code_fragment in ('code-heading', 'short-fence-content',
                                                  'other-fence-content', 'suffix-content',
                                                  'indented-content'):
                                with self.assertRaises(ValueError):
                                    self.reader().section(text, code_fragment)

    def test_long_fenced_reference_normalizes_crlf_without_losing_body(self):
        text = ('# Guide\r\n## Selected\r\n````text\r\n```\r\n'
                '# Code heading\r\n````suffix\r\n<a id="selected"></a>\r\n'
                '## Code anchor\r\n`````\r\nRequired tail.\r\n'
                '## Sibling\r\nExcluded sibling.\r\n')
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory)
            (package / 'references').mkdir()
            (package / 'references/task_workflow.md').write_bytes(text.encode('utf-8'))
            output = self.reader().read_reference('references/task_workflow.md#selected', package)
            self.assertNotIn('\r', output)
            self.assertIn('# Code heading\n````suffix\n', output)
            self.assertIn('Required tail.', output)
            self.assertNotIn('Excluded sibling.', output)

    def test_every_shipped_heading_returns_its_complete_source_subtree(self):
        for name in sorted(self.reader().REFERENCES):
            source = (SKILL_ROOT / 'references' / name).read_text(encoding='utf-8')
            lines = source.splitlines(keepends=True)
            # The link checker masks inline code (including command headings).
            # Keep actual ATX text, but use its structural fence ranges so code
            # comments are not mistaken for headings. Real sections stay covered.
            issues = []
            scan = _scan(name, source, issues)
            self.assertEqual(issues, [])
            fenced = {line for _, start, end in scan.fences for line in range(start, end + 1)}
            headings = [(len(match[1]), match[2], index)
                        for index, line in enumerate(lines)
                        if index not in fenced and (match := re.match(r'^(#{1,6}) (.+)', line))]
            counts = {}
            for index, (level, heading, position) in enumerate(headings):
                base = re.sub(r'[^\w\s-]', '', heading.lstrip('#').strip().lower())
                base = re.sub(r'\s+', '-', base).strip('-')
                ordinal = counts.get(base, 0)
                counts[base] = ordinal + 1
                slug = base if not ordinal else f'{base}-{ordinal}'
                end = next((pos for depth, _, pos in headings[index + 1:]
                            if depth <= level), len(lines))
                with self.subTest(file=name, section=slug):
                    output = self.reader().section(source, slug)
                    self.assertIn(''.join(lines[position:end]).rstrip(), output)

    def test_package_links_can_be_passed_without_line_number_search(self):
        for name in ('SKILL.md', *(f'references/{name}' for name in sorted(self.reader().REFERENCES))):
            source = (SKILL_ROOT / name).read_text(encoding='utf-8')
            scan = _scan(name, source, [])
            for link in scan.links:
                resolved = _resolve(SKILL_ROOT, name, link.target)
                if not resolved:
                    continue
                path, fragment = resolved
                if path.startswith('references/'):
                    with self.subTest(source=name, link=link.target):
                        self.assertTrue(fragment, 'Reader links require an exact section')
                        self.assertTrue(self.reader().read_reference(f'{path}#{fragment}', SKILL_ROOT))

    def test_reconciliation_links_return_the_complete_guide(self):
        guide_path = 'references/reconciliation.md'
        guide = (SKILL_ROOT / guide_path).read_text(encoding='utf-8')
        for name, expected_count in (('SKILL.md', 1), ('references/task_workflow.md', 2)):
            source = (SKILL_ROOT / name).read_text(encoding='utf-8')
            links = [resolved for link in _scan(name, source, []).links
                     if (resolved := _resolve(SKILL_ROOT, name, link.target))
                     and resolved[0] == guide_path]
            self.assertEqual(len(links), expected_count)
            for path, fragment in links:
                with self.subTest(source=name, fragment=fragment):
                    output = self.reader().read_reference(f'{path}#{fragment}', SKILL_ROOT)
                    self.assertEqual(output.split('\n\n', 1)[1], guide)

    def test_invalid_or_unavailable_targets_do_not_fall_back(self):
        for target in ('references/cli_contracts.md', '../SKILL.md#x',
                       'references/cli_contracts.md#missing', 'https://example.test/#x',
                       'references/cli_contracts.md#task-add#extra'):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.reader().read_reference(target, SKILL_ROOT)
        with self.assertRaises(ValueError):
            self.reader().section('# A\n<a id="same"></a>\n## B\n'
                                  '<a id="same"></a>\n## C\n', 'same')

    def linked_output(self, source, text, fragment, package=SKILL_ROOT):
        targets = {_resolve(package, source, link.target)
                   for link in _scan(source, text, []).links
                   if link.target.endswith('#' + fragment)}
        self.assertEqual(len(targets), 1, (source, fragment))
        path, resolved_fragment = targets.pop()
        return path, self.reader().read_reference(f'{path}#{resolved_fragment}', package)

    def test_normal_and_conditional_links_keep_shared_conditions_reachable(self):
        cli_path = 'references/cli_contracts.md'
        cli_text = (SKILL_ROOT / cli_path).read_text(encoding='utf-8')
        skill_text = (SKILL_ROOT / 'SKILL.md').read_text(encoding='utf-8')
        _, show = self.linked_output(cli_path, cli_text, 'task-show')
        _, edit = self.linked_output(cli_path, cli_text, 'task-edit')
        audit_path, audit = self.linked_output('SKILL.md', skill_text, 'task-audit-detail')
        plan_path, plan = self.linked_output('SKILL.md', skill_text, 'runner-plan-actions')
        for source, output in ((cli_path, show), (audit_path, audit)):
            _, conditions = self.linked_output(source, output, 'task-read-conditions')
            for code in ('review_target_required', 'evidence_basis_stale',
                         'verification_receipt_required', 'verification_receipt_blocking',
                         'project_state_unreadable', 'invalid_verification_evidence',
                         'completion_history_inconsistent'):
                self.assertIn(code, conditions)
            self.linked_output(source, output, 'task-audit-detail' if output == show else 'task-show')
        self.assertIn('#### Task Read Conditions', show)
        self.assertNotIn('completion_cycle_id', show)
        self.assertIn('completion_cycle_id', audit)
        self.assertNotIn('"windows_limits"', edit)
        self.assertNotIn('task_applied_runner_plan_unconfirmed', edit)
        self.linked_output(cli_path, edit, 'runner-plan-actions')
        _, shared_edit = self.linked_output(plan_path, plan, 'task-edit')
        self.assertIn('--reopen-reason', shared_edit)
        self.assertIn('--contract-change-reason', shared_edit)
        self.assertIn('task_applied_runner_plan_unconfirmed', plan)
        self.assertIn('runner_plan_update_failed', plan)
        self.assertIn('"windows_limits": {"memory_mib": 256, "process_limit": 4}', plan)
        _, example = self.linked_output(cli_path, cli_text, 'runner-plan-example-and-os-limits')
        self.assertIn('task_applied_runner_plan_unconfirmed', example)
        self.assertIn('--runner-plan-action replace', example)

    def test_workflow_target_link_excludes_unrelated_registration_details(self):
        source = 'references/task_workflow.md'
        workflow = (SKILL_ROOT / source).read_text(encoding='utf-8')
        target_path, target = self.linked_output(source, workflow, 'review-target')
        for value in ('git_snapshot', 'git_commit', 'diff_fingerprint', 'external_revision',
                      '--revision', 'generation', 'runner_pass', 'receipt_required',
                      'review_preparation', 'evidence_basis_stale'):
            self.assertIn(value, target)
        self.assertNotIn('Receipt Input And Provenance', target)
        self.assertNotIn('Finding Creation And Resolution', target)
        self.assertNotIn('Structured Finding Resolutions', target)
        _, recovery = self.linked_output(target_path, target, 'review-prepare')
        self.assertIn('--expected-binding', recovery)
        self.assertIn('preparation_binding', recovery)
        self.assertIn('review_packet_stale', recovery)

    def test_standalone_copy_is_read_only_from_an_unrelated_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = copy_skill_to(root)
            before = tree_snapshot(root)
            for target, expected in (('references/task_workflow.md#bounded-operating-loop', 0),
                                     ('references/runner_application.md#decide-whether-the-approved-checks-fit', 0),
                                     ('references/cli_contracts.md#missing', 2)):
                result = subprocess.run([sys.executable, str(package / 'scripts/read_reference.py'), target],
                                        cwd=root, capture_output=True, check=False)
                self.assertEqual(result.returncode, expected, result.stderr)
                if expected:
                    self.assertEqual(result.stdout, b'')
                    self.assertNotIn(b'missing', result.stderr)
                else:
                    self.assertIn(('Source: ' + target).encode('utf-8'), result.stdout)
                    result.stdout.decode('utf-8', errors='strict')
            self.assertEqual(tree_snapshot(root), before)

    def test_conditional_workflow_sections_are_reachable_outside_normal_subtrees(self):
        source = 'references/task_workflow.md'
        for normal, conditional in (
            ('taskize-or-add-scope', 'explicit-mid-task-scope-addition'),
            ('taskize-or-add-scope', 'partial-add-recovery'),
            ('taskize-or-add-scope', 'split-and-merge-cases'),
            ('taskize-or-add-scope', 'design-first-registration'),
            ('taskize-or-add-scope', 'registration-example'),
            ('review-and-completion', 'repair-findings'),
            ('review-and-completion', 'reopen'),
            ('task-contract', 'concise-contracts-with-current-owners'),
        ):
            with self.subTest(normal=normal, conditional=conditional):
                output = self.reader().read_reference(f'{source}#{normal}', SKILL_ROOT)
                _, detail = self.linked_output(source, output, conditional)
                # Structural subtree isolation, not a wording/meaning parser.
                title = next(line for line in detail.splitlines() if line.startswith('## '))
                self.assertNotIn(title, output.splitlines())
                self.assertIn(title, detail.splitlines())

    def test_single_registration_keeps_common_result_without_batch_schema(self):
        source = "references/cli_contracts.md"
        single = self.reader().read_reference(f"{source}#task-add", SKILL_ROOT)
        _, batch = self.linked_output(source, single, "batch-task-registration")
        self.assertNotIn("### Batch Task Registration", single)
        for field in ("--title", "--contract-scope", "--contract-acceptance",
                      "--verification", "--verification-not-required",
                      "data.task.task_id", "context_preparation", "context.selected.task.task_id",
                      "data.task_folders", "folder_unavailable", "task-work/"):
            self.assertIn(field, single)
        self.assertNotIn("--from-stdin", single)
        self.assertNotIn('"common"', single)
        for field in ("--from-stdin", '"common"', '"tasks"', "data.tasks[].input_index", "task_folders"):
            self.assertIn(field, batch)
        _, common = self.linked_output(source, batch, "task-add")
        self.assertEqual(common, single)
        _, recovery = self.linked_output(source, batch, "partial-add-recovery")
        self.assertIn("## Partial-Add Recovery", recovery)

    def test_initial_and_revised_contracts_have_separate_retrieval_routes(self):
        source = "references/task_workflow.md"
        skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        _, initial = self.linked_output("SKILL.md", skill, "task-contract")
        _, revised = self.linked_output("SKILL.md", skill, "contract-revision")
        self.assertNotIn("## Contract Revision", initial)
        self.assertNotIn("--contract-change-reason", initial)
        for body, privacy_route in ((initial, 'stored-input-privacy'),
                                    (revised, 'legacy-stored-counter-compatibility')):
            for field in ("--contract-scope", "--contract-acceptance", "data.selected.task.task_id"):
                self.assertIn(field, body)
            self.linked_output(source, body, privacy_route)
        self.assertIn("--status in_progress", initial)
        self.assertIn("--contract-change-reason", revised)
        self.assertIn("user_instruction:<task-id>:<revision>", revised)
        _, routed = self.linked_output(source, initial, "contract-revision")
        self.assertEqual(routed, revised)

    def test_legacy_target_rules_are_shared_outside_fresh_target_subtrees(self):
        cli = "references/cli_contracts.md"
        workflow = "references/task_workflow.md"
        legacy_outputs = []
        for source, fragment in ((cli, "review-target"),
                                 (workflow, "set-the-review-target")):
            body = self.reader().read_reference(f"{source}#{fragment}", SKILL_ROOT)
            target_source, legacy = self.linked_output(source, body, "legacy-review-targets")
            self.assertEqual(target_source, cli)
            self.assertNotIn("#### Legacy Review Targets", body)
            self.assertIn("#### Legacy Review Targets", legacy)
            self.linked_output(target_source, legacy, "review-target")
            legacy_outputs.append(legacy)
        self.assertEqual(*legacy_outputs)
        for field in ("capture_version=0", "evidence_basis_stale", "review\nprepare"):
            self.assertIn(field, legacy_outputs[0])

    def test_conditional_continuation_and_notification_details_are_directly_reachable(self):
        for source, normal, detail, title in (
            ("references/cli_contracts.md", "integrated-review-finalization",
             "explicit-integrated-continuation", "#### Explicit Integrated Continuation"),
            ("references/review_wait.md", "normal-wait",
             "retained-wait-notifications", "## Retained Wait Notifications"),
            ("references/cli_contracts.md", "task-add",
             "task-ownership-and-read-failures", "### Task Ownership And Read Failures"),
        ):
            with self.subTest(normal=normal):
                body = self.reader().read_reference(f"{source}#{normal}", SKILL_ROOT)
                _, conditional = self.linked_output(source, body, detail)
                self.assertNotIn(title, body)
                self.assertIn(title, conditional)
        cli = "references/cli_contracts.md"
        continuation = self.reader().read_reference(
            f"{cli}#explicit-integrated-continuation", SKILL_ROOT)
        for field in ("finalization_command", "--task-id", "--target-generation", "--check",
                      "read-only", "cannot register, publish, complete or send"):
            self.assertIn(field, continuation)
        integrated = self.reader().read_reference(f"{cli}#integrated-review-finalization", SKILL_ROOT)
        for fragment in ("continue-after-reviews", "recover-integrated-finalization"):
            self.linked_output(cli, integrated, fragment)

    def test_review_transports_share_gates_but_not_transport_subtrees(self):
        source = "references/task_workflow.md"
        shared = self.reader().read_reference(f"{source}#prepare-and-record-reviews", SKILL_ROOT)
        _, direct = self.linked_output(source, shared, "direct-review-transport")
        for body in (shared, direct):
            self.assertIn("## Review And Completion", body)
            self.assertIn("`changes_requested`", body)
            _, loop = self.linked_output(source, body, "bounded-operating-loop")
            self.assertEqual(loop, self.reader().read_reference(f"{source}#bounded-operating-loop", SKILL_ROOT))
            self.assertNotIn("## Bounded Operating Loop", body)
            self.linked_output(source, body, "repair-findings")
            _, recovery = self.linked_output(source, body, "review-handoff-recovery")
            self.assertNotIn("## Review Handoff Recovery", body)
            self.assertIn("## Review Handoff Recovery", recovery)
        self.assertNotIn("### Direct Review Transport", shared)
        self.assertNotIn("### Prepare And Record Reviews", direct)
        for field in ("handoff.status=ready", "review_requests[].request", "ok=true,status=saved"):
            self.assertIn(field, shared)
        _, continuation = self.linked_output(source, shared, "continue-after-reviews")
        _, manual = self.linked_output(source, continuation, "manual-completion")
        for field in ("submit_command", "data.receipts[].findings", "data.review_gate"):
            self.assertIn(field, manual)
        self.assertNotIn("data.receipts[].findings", continuation)
        self.assertNotIn("data.review_gate", continuation)
        self.linked_output(source, manual, "review-handoff-recovery")
        self.linked_output(source, manual, "repair-findings")
        for field in ("data.review_preparation.packet", "result_template", "result_instructions",
                      "review_target", "contract.revision", "task.task_id"):
            self.assertIn(field, direct)
        self.linked_output(source, direct, "structured-review-results")
        _, direct_completion = self.linked_output(source, direct, "manual-completion")
        self.assertEqual(direct_completion, manual)
        _, recovery = self.linked_output(source, shared, "review-handoff-recovery")
        self.linked_output(source, recovery, "review-provenance")
        self.linked_output(source, recovery, "recover-review-handoff")

    def test_selected_transport_keeps_its_response_fields_and_conditional_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = copy_skill_to(Path(tmp))
            source = "references/task_workflow.md"
            loop = self.reader().read_reference(f"{source}#bounded-operating-loop", package)
            _, direct = self.linked_output(source, loop, "direct-review-transport", package)
            for field in ("source.review_target.generation", "source.verification_route",
                          "source.blocking_code", "handoff.status=ready"):
                self.assertIn(field, loop)
            for field in ("data.task.review_target_generation", "data.verification_route",
                          "data.blocking_code", "data.review_preparation.packet",
                          "data.review_preparation.status=ready"):
                self.assertNotIn(field, loop)
                self.assertIn(field, direct)
            for body in (loop, direct):
                for route in ("not_required", "runner_pass", "receipt_required", "blocked"):
                    self.assertIn(route, body)
                # The repository scanner treats deeply indented list prose as
                # code; check this nested inline link in the actual reader text.
                self.assertIn("(cli_contracts.md#review-prepare)", body)
            self.assertTrue(self.reader().read_reference(
                "references/cli_contracts.md#review-prepare", package))
            _, choice = self.linked_output(source, loop, "choose-the-completion-route", package)
            self.assertIn("`prepare`", choice)
            _, automatic = self.linked_output(source, choice, "delegate-verification-through-completion", package)
            self.assertIn("prepare-finalization", automatic)
            _, manual = self.linked_output(source, choice, "manual-completion", package)
            self.assertIn("submit_command", manual)

    def test_skill_entry_keeps_direct_condition_links_and_known_preapproval_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = copy_skill_to(Path(tmp))
            skill = (package / "SKILL.md").read_text(encoding="utf-8")
            for fragment in ("bounded-operating-loop", "delegate-verification-through-completion",
                             "continue-after-reviews", "normal-wait", "failures-stop-and-diagnosis",
                             "optional-task-preapproval", "configured-preapproval-invocation"):
                self.linked_output("SKILL.md", skill, fragment, package)
            for field in ("Python/package/repo/shell", "-I -S -B", "--records-only", "task_folder_path",
                          "status=completed", "not_recorded"):
                self.assertIn(field, skill)
            source, invocation = self.linked_output(
                "SKILL.md", skill, "configured-preapproval-invocation", package)
            for field in ("host_activation=\"not_checked\"", "preapproval_invocation_unavailable",
                          "task_context_command", "handoff_prefix"):
                self.assertIn(field, invocation)
            self.linked_output(source, invocation, "optional-task-preapproval", package)

    def test_review_resumption_has_one_retrievable_owner_and_conditional_details(self):
        from task_governance_tool.review_wait_runtime.project_server import ProjectReviewWaitSession
        owner = self.reader().read_reference('references/task_workflow.md#continue-after-reviews', SKILL_ROOT)
        for source, section in (
            ('references/task_workflow.md', 'prepare-and-record-reviews'),
            ('references/task_workflow.md', 'complete-work'),
            ('references/task_workflow.md', 'delegate-verification-through-completion'),
            ('references/review_wait.md', 'normal-wait'),
            ('references/cli_contracts.md', 'integrated-review-finalization'),
        ):
            entry = self.reader().read_reference(source + '#' + section, SKILL_ROOT)
            _, linked = self.linked_output(source, entry, 'continue-after-reviews')
            self.assertEqual(linked, owner)
            self.assertNotIn('### Continue After Reviews', entry)
        for fragment, title in (
            ('manual-completion', '## Manual Completion'),
            ('review-handoff-recovery', '## Review Handoff Recovery'),
            ('recover-integrated-finalization', '#### Recover Integrated Finalization'),
        ):
            _, detail = self.linked_output('references/task_workflow.md', owner, fragment)
            self.assertIn(title, detail)
            self.assertNotIn(title, owner)
        description = next(row['description'] for row in ProjectReviewWaitSession.catalogue()
                           if row['name'] == 'review_wait_wait')
        # Tool descriptions must lead to real shipped responsibilities; test
        # retrieval, not copies of natural-language procedure in each surface.
        targets = re.findall(r'references/[a-z_]+\.md#[a-z-]+', description)
        self.assertEqual(set(targets), {'references/review_wait.md#normal-wait'})
        for target in targets:
            self.assertTrue(self.reader().read_reference(target, SKILL_ROOT))

    def test_preparation_entries_route_to_choice_before_examples(self):
        source = 'references/task_workflow.md'
        choice = self.reader().read_reference(source + '#choose-the-completion-route', SKILL_ROOT)
        entry = self.reader().read_reference(source + '#bounded-operating-loop', SKILL_ROOT)
        _, linked = self.linked_output(source, entry, 'choose-the-completion-route')
        self.assertEqual(linked, choice)
        for file, fragment in ((source, 'set-the-review-target'),
                               ('references/cli_contracts.md', 'prepare-review-handoff')):
            entry = self.reader().read_reference(file + '#' + fragment, SKILL_ROOT)
            self.assertIn("review_handoff.py prepare --repo", entry)
            self.assertNotIn("review_handoff.py prepare-finalization ", entry)
        _, manual = self.linked_output(source, choice, 'manual-completion')
        normal = self.reader().read_reference(source + '#review-and-completion', SKILL_ROOT)
        self.assertNotIn('## Manual Completion', normal)
        self.assertIn('--completion-revision', manual)

    def test_normal_delegated_route_retrieves_the_standard_shell_entry_and_hook(self):
        from argparse import ArgumentParser
        from task_governance_tool.review_handoff_preparation import add_parser
        import shlex
        from task_governance_tool.review_wait_runtime.project_server import ProjectReviewWaitSession
        source = "references/task_workflow.md"
        with tempfile.TemporaryDirectory() as tmp:
            package = copy_skill_to(Path(tmp))
            skill = (package / "SKILL.md").read_text(encoding="utf-8")
            _, guide = self.linked_output("SKILL.md", skill, "delegate-verification-through-completion", package)
            command, = re.findall(r"^python \S+/review_handoff\.py (.+)$", guide, re.MULTILINE)
            parser = ArgumentParser()
            add_parser(parser.add_subparsers(dest="operation"), "prepare-finalization")
            args = parser.parse_args(shlex.split(command))
            self.assertEqual(args.commit_message, "<change-summary>")
            self.assertEqual((args.operation, args.source_operation, args.reviewers, args.kind),
                             ("prepare-finalization", "target", 2, "git_snapshot"))
            control, = (row for row in ProjectReviewWaitSession.catalogue()
                        if row["name"] == "review_verification_entry")
            self.assertEqual(set(control["inputSchema"]["required"]), {"event", "session_id", "turn_id", "tool_use_id"})
            for field in ("PostToolUse", "awaiting_host_hook", "parent_may_end=true"):
                self.assertIn(field, guide)
            self.assertNotIn("review_wait_delegate_verification", guide)
            self.linked_output(source, guide, "continue-after-reviews", package)
            self.linked_output(source, guide, "recover-integrated-finalization", package)

    def test_completion_priority_retains_exceptions_and_bound_recovery_in_package_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = copy_skill_to(Path(tmp))
            skill = (package / 'SKILL.md').read_text(encoding='utf-8')
            source, loop = self.linked_output('SKILL.md', skill, 'bounded-operating-loop', package)
            _, choice = self.linked_output(source, loop, 'choose-the-completion-route', package)
            for condition in ('automatic completion by default', 'explicit manual selection',
                              'unavailable permissions', 'eligible Plan', 'resolving retained effects'):
                self.assertIn(condition, choice)
            wait_source, waiting = self.linked_output('SKILL.md', skill, 'normal-wait', package)
            for condition in ('still need waiting', 'explicit', 'all reviewers ended',
                              'ok=true,status=waiting,parent_may_end=true'):
                self.assertIn(condition, waiting)
            _, continuation = self.linked_output(
                wait_source, waiting, 'continue-after-reviews', package)
            self.assertIn('finalization_command', continuation)
            self.assertIn('preserves every successful stage', continuation)
            _, recovery = self.linked_output(
                source, continuation, 'recover-integrated-finalization', package)
            for condition in ('resume <task-id>', 'confirmed registration', 'published candidate',
                              'unknown registration', 'read-only command'):
                self.assertIn(condition, recovery)
            self.linked_output(source, choice, 'manual-completion', package)
            self.linked_output(source, choice, 'direct-review-transport', package)

    def test_both_parent_transports_route_to_complete_wait_protocol(self):
        source = "references/task_workflow.md"
        waiting = self.reader().read_reference("references/review_wait.md#normal-wait", SKILL_ROOT)
        for fragment in ("prepare-and-record-reviews", "direct-review-transport"):
            with self.subTest(transport=fragment):
                parent = self.reader().read_reference(f"{source}#{fragment}", SKILL_ROOT)
                _, routed = self.linked_output(source, parent, "normal-wait")
                self.assertEqual(routed, waiting)
                self.assertNotIn("#wait-across-parent-turns", parent)
                self.assertNotIn("### Wait Across Parent Turns", parent)
        bridge = self.reader().read_reference(f"{source}#wait-across-parent-turns", SKILL_ROOT)
        _, retained = self.linked_output(source, bridge, "normal-wait")
        self.assertEqual(retained, waiting)
        reviewer = self.reader().read_reference(f"{source}#independent-reviewer", SKILL_ROOT)
        self.assertNotIn("#wait-across-parent-turns", reviewer)
        self.assertNotIn("### Wait Across Parent Turns", reviewer)

    def test_wait_routes_select_normal_setup_failure_and_legacy_responsibilities(self):
        skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        source, normal = self.linked_output("SKILL.md", skill, "normal-wait")
        workflow = self.reader().read_reference(
            "references/task_workflow.md#wait-across-parent-turns", SKILL_ROOT)
        _, routed = self.linked_output("references/task_workflow.md", workflow, "normal-wait")
        self.assertEqual(routed, normal)
        for value in ("review_wait_wait(task_id, reviewer_ids)", "/root/...",
                      "ok=true,status=waiting,parent_may_end=true", "status=reviews_ended"):
            self.assertIn(value, normal)
            self.assertNotIn(value, workflow)
        for fragment in ("setup-and-connection", "failures-stop-and-diagnosis"):
            _, from_skill = self.linked_output("SKILL.md", skill, fragment)
            _, conditional = self.linked_output(source, normal, fragment)
            self.assertEqual(conditional, from_skill)
            title = next(line for line in conditional.splitlines() if line.startswith("## "))
            self.assertNotIn(title, normal.splitlines())
        _, setup = self.linked_output(source, normal, "setup-and-connection")
        self.assertIn("--timezone", setup)
        self.assertNotIn("--timezone", normal)
        _, failure = self.linked_output(source, normal, "failures-stop-and-diagnosis")
        for control in ("review_wait_inspect(task_id)", "review_wait_stop(task_id)"):
            self.assertIn(control, failure)
            self.assertNotIn(control, normal)
        _, legacy = self.linked_output(source, failure, "record-review-wait-decision")
        for value in ("wait-ended --repo .", "--from-stdin", "32,768", "execution_id"):
            self.assertIn(value, legacy)
            self.assertNotIn(value, normal)
        usage = self.reader().read_reference("references/usage_hooks.md#coverage-and-recovery", SKILL_ROOT)
        _, coverage = self.linked_output("references/usage_hooks.md", usage, "collection-scope")
        _, usage_legacy = self.linked_output("references/usage_hooks.md", coverage, "record-review-wait-decision")
        self.assertEqual(usage_legacy, legacy)

    def test_wait_failure_guidance_separates_turn_end_effects_and_original_continuation(self):
        source = "references/review_wait.md"
        normal = self.reader().read_reference(source + "#normal-wait", SKILL_ROOT)
        _, failure = self.linked_output(source, normal, "failures-stop-and-diagnosis")
        for condition in (
            "Connection or tool unavailable", "Normal policy OFF",
            "Configuration unreadable", "Runtime mismatch supported by evidence",
            "Project/root/binding or access admission failed", "Read failed",
            "Creation, activation, deletion, pause, send or cleanup unresolved",
            "Actual reviewers ended", "Confirmed wait readiness",
            "turn_end=report_limitation", "host_mutation=not_dispatched",
            "retained_effects=not_inspected", "end the ordinary turn",
            "Do not promise automatic", "No replay, replacement or competing cleanup",
            "unavailable service's own inspect is not a prerequisite",
        ):
            self.assertIn(condition, failure)
        _, upgrade = self.linked_output(source, failure, "runtime-upgrade-and-reconnection")
        for condition in ("schema_too_new", "alone does not prove",
                          "comparison=matching|different|unknown", "lower deployed ceiling",
                          "Do not repeat successful Setup", "stored ACTIVE"):
            self.assertIn(condition, upgrade)
        continuation_source, continuation = self.linked_output(
            source, failure, "continue-after-reviews")
        for condition in ("finalization_command", "submit_command",
                          "host_mutation=not_dispatched", "does not settle prior effects",
                          "preserves every successful stage"):
            self.assertIn(condition, continuation)
        _, recovery = self.linked_output(
            continuation_source, continuation, "recover-integrated-finalization")
        self.assertIn("original Task and generation", recovery)
        self.assertIn("confirmed registration", recovery)
        self.assertIn("ok=true,status=waiting,parent_may_end=true", normal)
        self.assertNotIn("review_wait_inspect(task_id)", normal)

    def test_receipt_input_routes_share_basis_and_recovery_without_other_input_body(self):
        source = "references/cli_contracts.md"
        manual = self.reader().read_reference(f"{source}#verification-receipt", SKILL_ROOT)
        _, structured = self.linked_output(source, manual, "structured-verification-result")
        self.assertNotIn("## Structured Verification Result", manual)
        self.assertNotIn("## Verification Receipt\n", structured)
        for option in ("--result pass", "--duration-ms <milliseconds>",
                       "--scope-coverage full", "--expected-target-generation <generation>"):
            self.assertIn(option, manual)
            self.assertNotIn(option, structured)
        for value in ('"version":1', '"duration_ms":1250', "4,096", "--from-stdin"):
            self.assertIn(value, structured)
            self.assertNotIn(value, manual)
        rules = []
        for body in (manual, structured):
            _, common = self.linked_output(source, body, "verification-receipt-rules")
            rules.append(common)
            for value in ("data.task.task_id", "data.task.review_target_generation",
                          "receipt_required", "`full`", "`partial`",
                          "64-bit", "evidence_basis_stale", "data.review_preparation",
                          "--verification-receipt-id <recorded-id>"):
                self.assertIn(value, common)
            for title in ("## Verification Receipt\n", "## Structured Verification Result"):
                self.assertNotIn(title, common)
        self.assertEqual(*rules)
        loop = self.reader().read_reference("references/task_workflow.md#bounded-operating-loop", SKILL_ROOT)
        _, from_loop = self.linked_output("references/task_workflow.md", loop, "verification-receipt-rules")
        self.assertEqual(from_loop, rules[0])

    def test_receipt_diagnosis_and_packet_schema_are_conditional_siblings(self):
        source = "references/cli_contracts.md"
        rules = self.reader().read_reference(f"{source}#verification-receipt-rules", SKILL_ROOT)
        _, diagnosis = self.linked_output(source, rules, "receipt-basis-diagnosis")
        _, edits = self.linked_output(source, rules, "verification-declaration-edits")
        _, legacy = self.linked_output(source, rules, "legacy-review-targets")
        for field in ("m21_fallback", "marker-`0`", "marker-`2`"):
            self.assertNotIn(field, rules)
            self.assertIn(field, diagnosis)
        self.assertNotIn("## Verification Declaration Edits", rules)
        self.assertIn("completion_evidence_conflict", edits)
        self.assertIn("--verification-not-required", edits)
        self.assertIn("capture_version=0", legacy)
        task_edit = self.reader().read_reference(f"{source}#task-edit", SKILL_ROOT)
        _, edit_route = self.linked_output(source, task_edit, "verification-declaration-edits")
        self.assertEqual(edit_route, edits)

        prepare = self.reader().read_reference(f"{source}#review-prepare", SKILL_ROOT)
        _, schema = self.linked_output(source, prepare, "packet-format-for-integration")
        for field in ("changed_paths_total", "changed_paths_truncated", "32,768"):
            self.assertNotIn(field, prepare)
            self.assertIn(field, schema)
        for code in ("--expected-binding", "--verification-receipt-id",
                     "review_packet_stale", "review_packet_path_unsafe", "review_packet_too_large"):
            self.assertIn(code, prepare)
        _, operation = self.linked_output(source, schema, "review-prepare")
        self.assertEqual(operation, prepare)

    def test_helper_stages_keep_common_paths_and_recovery_without_sibling_examples(self):
        source = "references/cli_contracts.md"
        operations = {
            "prepare-review-handoff": ("#### Prepare Review Handoff", "--expected-target-generation"),
            "record-review-wait-decision": ("#### Record Review Wait Decision", "wait-ended --repo ."),
            "read-review-packet": ("#### Read Review Packet", "read --repo . --packet <review-directory>/packet.json"),
            "save-review-original": ("#### Save Review Original", "--output <review-directory>/review-a.json"),
            "submit-review-originals": ("#### Submit Review Originals", "submit --repo ."),
        }
        for fragment, (heading, operation_input) in operations.items():
            with self.subTest(operation=fragment):
                body = self.reader().read_reference(f"{source}#{fragment}", SKILL_ROOT)
                self.assertIn(heading, body)
                self.assertIn(operation_input, body)
                if fragment == "read-review-packet":
                    self.assertNotIn("--role", body)
                    for rule in ("collect_command", "recovery_command", "--material-details",
                                 "immutable object ID or exact revision/path", "unknown/truncated delivery",
                                 "project reread obligations", "result_instructions",
                                 "No blob, patch, dependency list or reading ledger is saved"):
                        self.assertIn(rule, " ".join(body.split()))
                self.assertIn("### Caller-Owned Review Handoff", body)
                _, common = self.linked_output(source, body, "handoff-path-and-validation")
                for boundary in ("`.json`", "32,768", "--user-approved-reviewer", ".taskgov"):
                    self.assertIn(boundary, common)
                self.assertNotIn("#### Handoff Path And Validation", body)
                self.assertNotIn("--expected-binding", body)
                for sibling, _ in operations.values():
                    if sibling != heading:
                        self.assertNotIn(sibling, body)
                _, recovery = self.linked_output(source, body, "recover-review-handoff")
                _, from_recovery = self.linked_output(source, recovery, "handoff-path-and-validation")
                self.assertEqual(from_recovery, common)
                for sibling, _ in operations.values():
                    self.assertNotIn(sibling, from_recovery)
                for field in ("--expected-binding", "--verification-receipt-id", "ok:false"):
                    self.assertIn(field, recovery)

    def test_reviewer_reference_keeps_complete_reuse_and_conditional_recovery_rules(self):
        body = self.reader().read_reference("references/task_workflow.md#independent-reviewer", SKILL_ROOT)
        for rule in ("fixed material mappings", "recovery_command", "--material-details",
                     "Complete matching immutable bodies", "incomplete delivery",
                     "complete diff", "before/after", "not a blanket prerequisite",
                     "newly discovered", "project reread obligations",
                     "result_template", "result_instructions", "ok=true,status=saved"):
            self.assertIn(rule, body)

    def test_taskization_keeps_classifier_and_tier_routes_for_both_add_modes(self):
        source = "references/task_workflow.md"
        body = self.reader().read_reference(f"{source}#taskize-or-add-scope", SKILL_ROOT)
        for heading in ("### One-Pass Select-Split-Merge", "### Review Tier Selection"):
            self.assertIn(heading, body)
        self.linked_output(source, body, "task-add")
        self.linked_output(source, body, "batch-task-registration")
        self.linked_output(source, body, "task-contract")
        self.linked_output(source, body, "contract-revision")
        self.linked_output(source, body, "partial-add-recovery")
        self.assertNotIn('"common"', body)

    def test_registration_scenarios_keep_common_judgment_and_direct_conditional_routes(self):
        source = "references/task_workflow.md"
        normal = self.reader().read_reference(f"{source}#taskize-or-add-scope", SKILL_ROOT)
        # A single Task still receives the whole classifier, final conditions,
        # registration boundary, fallback and Tier table. Examples are not
        # silently inherited through the reader's descendant semantics.
        for required in ("**Select**", "**Split**", "**Merge**",
                         "including when the result is one Task",
                         "locally", "revision-zero Task", "one grouped question",
                         "### Registration, Contract, And Ordering",
                         "### Review Tier Selection", "| Tier 2 |", "| Tier 0 |", "| Tier 1 |"):
            self.assertIn(required, normal)
        self.assertNotIn("TG-EXAMPLE", normal)
        self.assertNotIn("approved consumer team's early start", normal)

        for route, shared in (("split-and-merge-cases", "one-pass-select-split-merge"),
                              ("design-first-registration", "taskize-or-add-scope"),
                              ("registration-example", "taskize-or-add-scope"),
                              ("explicit-mid-task-scope-addition", "taskize-or-add-scope")):
            with self.subTest(route=route):
                _, detail = self.linked_output(source, normal, route)
                _, common = self.linked_output(source, detail, shared)
                self.assertEqual(common, self.reader().read_reference(f"{source}#{shared}", SKILL_ROOT))
                if route == "design-first-registration":
                    self.assertIn("later explicit implementation-registration event", detail)
                    self.assertIn("truthful ordered", detail)
                    self.assertIn("global Merge", detail)
                elif route == "registration-example":
                    self.assertIn("--status in_progress", detail)
                    self.assertIn("--review-tier 1", detail)
                    self.assertIn("verification unspecified", detail)
                    self.assertIn("does not itself require later Contract creation", detail)
                    # The illustrative active revision-zero Task must not gain
                    # a later Contract-activation requirement from its prose.
                    _, contract = self.linked_output(source, normal, "task-contract")
                    self.assertIn("Never ask for missing Contract fields", contract)
                    self.assertIn("ready|blocked -> in_progress", contract)
                elif route == "explicit-mid-task-scope-addition":
                    self.assertIn("raise the Tier first", detail)
        _, recovery = self.linked_output(source, normal, "partial-add-recovery")
        self.assertIn("missing response is not a confirmed rollback", recovery)
        self.assertIn("do not reconstruct or rerun it", recovery)

    def test_reassessment_is_direct_conditional_guidance_with_shared_criteria(self):
        source = "references/task_workflow.md"
        normal = self.reader().read_reference(f"{source}#taskize-or-add-scope", SKILL_ROOT)
        _, proposal = self.linked_output(source, normal, "reassess-task-boundaries")
        self.assertNotIn("## Reassess Task Boundaries", normal)
        _, common = self.linked_output(source, proposal, "one-pass-select-split-merge")
        self.assertEqual(common, self.reader().read_reference(
            f"{source}#one-pass-select-split-merge", SKILL_ROOT))
        for origin, body in (
            ("SKILL.md", (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")),
            ("references/reconciliation.md", self.reader().read_reference(
                "references/reconciliation.md#reconciliation-and-test-repair", SKILL_ROOT)),
            (source, self.reader().read_reference(
                f"{source}#explicit-mid-task-scope-addition", SKILL_ROOT)),
        ):
            _, reached = self.linked_output(origin, body, "reassess-task-boundaries")
            self.assertEqual(reached, proposal)

    def test_edit_guidance_routes_to_typed_completion(self):
        source = 'references/cli_contracts.md'
        edit = self.reader().read_reference(f'{source}#task-edit', SKILL_ROOT)
        _, complete = self.linked_output(source, edit, 'task-complete')
        self.assertNotIn('--completion-commit-hash', edit)
        for option in ('--completion-evidence-kind', '--completion-revision',
                       '--verification-complete', '--review-complete'):
            self.assertIn(option, complete)

    def test_run10_representative_retrieval_comparison(self):
        # Controlled document-only cases, not a replay or total-token estimate.
        cases = (('initial', 'task_workflow.md', 'bounded-operating-loop'),
                 ('resume', 'task_workflow.md', 'task-contract'),
                 ('review', 'cli_contracts.md', 'review-provenance'))
        for phase, name, fragment in cases:
            source = (SKILL_ROOT / 'references' / name).read_text(encoding='utf-8')
            result = self.reader().read_reference(f'references/{name}#{fragment}', SKILL_ROOT)
            # The equality/content tests above establish retained information.
            before = len(source.encode('utf-8'))
            after = len(result.encode('utf-8'))
            self.assertLess(after, before)
            print(f'RETRIEVAL {phase}: full_read_bytes={before}; direct_bytes={after}; '
                  'full_read_calls=1; heading_search_plus_range_calls=2; direct_calls=1; '
                  'helper_truncations=0; direct_duplicate_sections=0; total_tokens=unmeasured')


if __name__ == "__main__":
    unittest.main()
