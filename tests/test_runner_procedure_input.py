"""Closed procedure inputs, shared scope and canonical storage boundaries."""

from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


SCRIPTS_ROOT = Path(__file__).resolve().parents[1] / "task-governance-tool" / "scripts"
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

from task_governance_tool.task_values import TaskValidationError
from task_governance_tool.tasks import TaskRepositoryError, ensure_git_preflight_outside_transaction
from task_governance_tool.verification_procedure import (
    approve_verification_procedure,
    decode_procedure_document,
    decode_verification_procedure_input,
    procedure_resolver,
    restore_procedure,
)


CRITERIA = tuple(f"sha256:{i:064x}" for i in range(1, 66))
SHARED_PATH = "docs/検証.json"


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def step(**overrides):
    return {
        "argv": ["--case", "対象"], "cwd": ".", "entrypoint": "checks/verify.py",
        "mode": "script", "output_byte_limit": 1_048_576, "step_id": "verify",
        "windows_limits": {"memory_mib": 128, "process_limit": 4}, **overrides,
    }


def legacy_steps(**overrides):
    second = step(timeout_seconds=10, cpu_seconds=5, **overrides)
    first = second.copy()
    first.update(first.pop("windows_limits"))
    return first, second


def draft(**overrides):
    return {"version": 3, "steps": [step()], **overrides}


def inline(value):
    return {"kind": "inline", "draft": value}


def sized_draft(size):
    # Include required JSON escaping, multibyte text, empty and duplicate arguments.
    argv = ["漢", "", '"', "\\"] + ["x" * 4096] * 15 + [""]
    value = draft(steps=[step(argv=argv)])
    argv[-1] = "y" * (size - len(compact(value)))
    return value


def shared_bytes(value, criteria=CRITERIA[:1]):
    return compact({"version": 1, "criteria": criteria, "draft": value})


def resolve_input(value):
    return procedure_resolver(repo=Path.cwd(), before_git=lambda: None)(value)


def read_shared(raw, *, digest=None, mode="100644", legacy=False):
    reference = {
        "kind": "shared", "path": SHARED_PATH,
        "digest": digest or "sha256:" + sha256(raw).hexdigest(),
    }

    def git_stream(repo, arguments, collect, **kwargs):
        if arguments == ["--literal-pathspecs", "ls-tree", "--full-tree", "-z", "HEAD", "--", SHARED_PATH]:
            collect(f"{mode} blob {'a' * 40}\t{SHARED_PATH}\0".encode("utf-8"))
        elif arguments == ["cat-file", "blob", "a" * 40]:
            collect(raw[:-1])
            collect(raw[-1:])
        else:
            raise AssertionError(arguments)

    # Keep the real bounded Git reader and tree parser, including chunk overflow.
    with patch("task_governance_tool.git_snapshot.run_git_stream", side_effect=git_stream):
        if legacy:
            return approve_verification_procedure(reference, repo=Path.cwd(), verification="Check")
        return resolve_input(reference)


class RunnerProcedureInputTests(unittest.TestCase):
    def resolve(self, value):
        return resolve_input(inline(value))

    def test_canonical_draft_boundary_is_independent_of_both_wrappers(self):
        for size in (65_535, 65_536, 65_537):
            value = sized_draft(size)
            canonical = compact(value)
            self.assertEqual(len(canonical), size)
            for count in (0, 1, 64):
                with self.subTest(size=size, criteria=count):
                    raw = shared_bytes(value, CRITERIA[:count]) if count else compact(inline(value))
                    self.assertGreater(len(raw), 65_536)

                    def resolve():
                        if count:
                            return read_shared(raw)
                        return resolve_input(decode_procedure_document(raw))

                    if size > 65_536:
                        with self.assertRaises(TaskValidationError):
                            resolve()
                    else:
                        result = resolve()
                        self.assertEqual(result.draft_bytes(), canonical)
                        self.assertEqual(result.criteria, CRITERIA[:count])
                        result.require_scope(CRITERIA[0])
                        self.assertEqual(result, restore_procedure(
                            canonical, shared_path=result.shared_path,
                            shared_digest=result.shared_digest, criteria=result.criteria,
                        ))

    def test_raw_document_boundary_applies_to_stdin_and_each_git_blob(self):
        for size in (262_143, 262_144, 262_145):
            with self.subTest(size=size):
                raw = json.dumps(inline(draft()), ensure_ascii=True).encode().ljust(size)
                blob = shared_bytes(draft(), CRITERIA[:64]).ljust(size)
                if size <= 262_144:
                    value = decode_procedure_document(raw)
                    self.assertEqual(resolve_input(value).draft_bytes(), compact(draft()))
                    self.assertEqual(read_shared(blob).draft_bytes(), compact(draft()))
                    self.assertEqual(decode_procedure_document(blob)["draft"], draft())
                else:
                    for payload in (raw, blob):
                        with self.assertRaises(TaskValidationError):
                            decode_procedure_document(payload)
                    with self.assertRaises(TaskValidationError) as error:
                        read_shared(blob)
                    self.assertEqual(error.exception.code, "verification_procedure_unavailable")

    def test_shared_scope_survives_restore_and_raw_digest_covers_whitespace(self):
        criteria = tuple(reversed(CRITERIA[:64]))
        raw = shared_bytes(draft(), criteria)
        result = read_shared(raw, mode="100755")
        self.assertEqual(result.criteria, criteria)
        self.assertEqual(result.shared_path, SHARED_PATH)
        self.assertEqual(result.shared_digest, "sha256:" + sha256(raw).hexdigest())
        restored = restore_procedure(
            result.draft_bytes(), criteria=criteria,
            shared_path=SHARED_PATH, shared_digest=result.shared_digest,
        )
        for procedure in (result, restored):
            procedure.require_scope(criteria[0])
            procedure.require_scope(criteria[-1])
            with self.assertRaises(TaskValidationError) as error:
                procedure.require_scope(CRITERIA[64])
            self.assertEqual(error.exception.code, "verification_procedure_scope_mismatch")
        with self.assertRaises(TaskValidationError) as error:
            read_shared(raw + b" ", digest=result.shared_digest)
        self.assertEqual(error.exception.code, "verification_procedure_changed")
        with self.assertRaises(TaskValidationError):
            read_shared(raw, mode="120000")

    def test_shared_reference_and_scope_are_closed(self):
        for criteria in ((), CRITERIA, CRITERIA[:1] * 2, ("unexpected",), (True,)):
            with self.subTest(criteria=len(criteria)), self.assertRaises(TaskValidationError):
                read_shared(shared_bytes(draft(), criteria))
            with self.assertRaises(TaskValidationError):
                restore_procedure(compact(draft()), shared_path=SHARED_PATH,
                                  shared_digest=CRITERIA[0], criteria=criteria)
        for metadata in (
            {"shared_path": SHARED_PATH}, {"shared_digest": CRITERIA[0]}, {"criteria": CRITERIA[:1]},
            {"shared_path": "../escape.json", "shared_digest": CRITERIA[0], "criteria": CRITERIA[:1]},
        ):
            with self.assertRaises(TaskValidationError):
                restore_procedure(compact(draft()), **metadata)
        with patch("task_governance_tool.git_snapshot.run_git_stream") as git:
            for value in (
                {**inline(draft()), "digest": CRITERIA[0]},
                {"kind": "shared", "path": "../escape.json", "digest": CRITERIA[0]},
                {"kind": "shared", "path": SHARED_PATH, "digest": "bad"},
                {"kind": "shared", "path": SHARED_PATH, "digest": CRITERIA[0], "draft": draft()},
            ):
                with self.assertRaises(TaskValidationError):
                    resolve_input(value)
            git.assert_not_called()

    def test_transaction_check_precedes_only_shared_git_acquisition(self):
        connection = SimpleNamespace(in_transaction=True)
        check = Mock(side_effect=lambda: ensure_git_preflight_outside_transaction(connection))
        shared = {"kind": "shared", "path": SHARED_PATH, "digest": CRITERIA[0]}
        resolve = procedure_resolver(repo=Path.cwd(), before_git=check)
        with patch("task_governance_tool.git_snapshot.run_git_stream") as git:
            resolved = resolve(inline(draft()))
            self.assertEqual(resolved.draft_bytes(), compact(draft()))
            check.assert_not_called()
            with self.assertRaises(TaskRepositoryError) as error:
                resolve(shared)
            self.assertEqual(error.exception.code, "internal_error")
            check.assert_called_once_with()
            git.assert_not_called()

    def test_steps_arguments_and_unicode_are_canonical_and_ordered(self):
        literal = "漢" * 1365 + "a"
        args = ["", "B", "A", literal] + [""] * 65
        steps = [step(step_id="first", argv=args)]
        steps.extend(step(step_id=f"check-{n}") for n in range(14))
        steps.append(step(mode="module", entrypoint="tests.focused", windows_limits=None))
        canonical = compact(draft(steps=steps))
        raw = json.dumps({"steps": steps, "version": 3}, sort_keys=True).encode()
        result = self.resolve(decode_procedure_document(raw))
        self.assertEqual(result.draft_bytes(), canonical)
        self.assertEqual(result.steps[0].argv, tuple(args))
        self.assertEqual(result.steps[-1].ordinal, 16)
        self.assertIsNone(result.steps[-1].memory_mib)
        self.assertEqual(restore_procedure(canonical), result)
        for invalid in ([], steps + [step(step_id="extra")], [step(), step()], [step(argv=[literal + "b"])]):
            with self.assertRaises(TaskValidationError):
                self.resolve(draft(steps=invalid))

    def test_reject_legacy_time_fields_and_unrecognized_members_or_types(self):
        invalid = (
            {"timeout_seconds": 20}, {"cpu_seconds": 20}, {"command": "arbitrary"},
            {"shell": False}, {"path_lookup": False}, {"output_byte_limit": True},
            {"windows_limits": {"memory_mib": 128}}, {"windows_limits": {"memory_mib": 128, "process_limit": 0}},
            {"cwd": "../checks"}, {"entrypoint": "/absolute.py"}, {"mode": "module", "entrypoint": "bad-path"},
            {"argv": [None]}, {"argv": ["bad\nargument"]}, {"argv": ["\ud800"]},
        )
        for update in invalid:
            with self.subTest(field=tuple(update)), self.assertRaises(TaskValidationError):
                self.resolve(draft(steps=[step(**update)]))
        for value in (draft(version=2), draft(version=True), draft(trusted_local=True), draft(steps=[{}])):
            with self.assertRaises(TaskValidationError):
                self.resolve(value)

    def test_reject_bad_framing_and_noncanonical_storage(self):
        for raw in (
            b"\xff", b"{}{}", b'{"version":1,"version":1}', b'{"steps":[{"a":1,"a":2}]}',
            b'{"version":3.0}', b'{"version":NaN}', b'{"criteria":[],"draft":Infinity}',
        ):
            with self.assertRaises(TaskValidationError):
                decode_procedure_document(raw)
            with self.assertRaises(TaskValidationError):
                read_shared(raw)
        for raw in (compact(draft()) + b" ", json.dumps(draft(), sort_keys=True).encode()):
            with self.assertRaises(TaskValidationError):
                restore_procedure(raw)

    def test_private_literal_rejected_before_grammar_on_input_and_restore(self):
        secret = "api_key=FIXTURE_SECRET"
        for key in ("step_id", "mode", "entrypoint", "argv", "cwd"):
            value = draft(steps=[step(**{key: [secret] if key == "argv" else secret})])
            for check in (self.resolve, lambda v: restore_procedure(compact(v)), lambda v: read_shared(shared_bytes(v))):
                with self.subTest(key=key), self.assertRaises(TaskValidationError) as error:
                    check(value)
                self.assertEqual(error.exception.code, "privacy_rejected")
                self.assertNotIn(secret, str(error.exception))
        with self.assertRaises(TaskValidationError) as error:
            self.resolve(draft(steps=[step(argv=[secret]), step(cwd=5)]))
        self.assertEqual(error.exception.code, "invalid_argument")

    def test_legacy_inputs_retain_version_and_byte_limits(self):
        legacy = draft(version=2, steps=[step(cpu_seconds=10, timeout_seconds=20)])
        raw = compact(inline(legacy)).ljust(65_536)
        self.assertEqual(decode_verification_procedure_input(raw), inline(legacy))
        with self.assertRaises(TaskValidationError):
            decode_verification_procedure_input(raw + b" ")
        with self.assertRaises(TaskValidationError) as error:
            read_shared(shared_bytes(legacy).ljust(65_537), legacy=True)
        self.assertEqual(error.exception.code, "verification_procedure_unavailable")
        with self.assertRaises(TaskValidationError):
            approve_verification_procedure(inline(draft()), repo=Path.cwd(), verification="Check")
        with self.assertRaises(TaskValidationError):
            self.resolve(legacy)

    def test_legacy_forms_and_time_fields_share_sanitized_replacement_guidance(self):
        marker = "fixture-private-argument"
        first, old = legacy_steps(argv=[marker])
        forms = (
            draft(version=1, steps=[first]), draft(version=2, steps=[old]),
            draft(steps=[old]), draft(steps=[step(argv=[marker], cpu_seconds=5)]),
            draft(steps=[step(argv=[marker], timeout_seconds=10)]),
        )
        messages = set()
        for value in forms:
            for check in (resolve_input, self.resolve, lambda v: read_shared(shared_bytes(v))):
                with self.subTest(version=value["version"]), self.assertRaises(TaskValidationError) as error:
                    check(value)
                self.assertEqual(error.exception.code, "invalid_argument")
                messages.add(error.exception.message)
        self.assertEqual(len(messages), 1)
        message = messages.pop()
        for hint in ("inline", "shared", "version 3", "timeout_seconds", "cpu_seconds"):
            self.assertIn(hint, message)
        for literal in (marker, SHARED_PATH, "checks/verify.py"):
            self.assertNotIn(literal, message)

    def test_guidance_does_not_override_privacy_for_recognized_steps(self):
        secret = "api_key=FIXTURE_SECRET"
        first, second = legacy_steps(argv=[secret])
        shapes = (
            [first], [second], [step(argv=[secret])],
            [dict(second, windows_limits=None)],
            [step(step_id="bad id"), dict(first, step_id="last")],
            [dict(second, timeout_seconds=0, argv=[]), step(step_id="last", cwd=secret)],
        )
        for shape, steps in enumerate(shapes):
            for version in (1, 2, 3):
                value = draft(version=version, steps=steps)
                for check in (self.resolve, lambda v: read_shared(shared_bytes(v)), resolve_input):
                    with self.subTest(shape=shape, version=version, route=check.__name__):
                        with self.assertRaises(TaskValidationError) as error:
                            check(value)
                        self.assertEqual(error.exception.code, "privacy_rejected")
                        self.assertEqual(error.exception.field, "Runner Plan draft")
                        self.assertNotIn(secret, str(error.exception))

    def test_malformed_step_anywhere_precedes_the_entire_privacy_scan(self):
        secret = "api_key=FIXTURE_SECRET"
        first, second = legacy_steps()
        malformed = (
            dict(first, unknown="extra"), dict(first, process_limit=None),
            dict(second, cpu_seconds=True), dict(second, windows_limits={"process_limit": 1}),
            step(timeout_seconds=10), step(cpu_seconds=5), step(argv=[None]),
        )
        for index, invalid in enumerate(malformed):
            value = draft(steps=[dict(second, argv=[secret]), invalid])
            for check in (self.resolve, lambda v: read_shared(shared_bytes(v)), resolve_input):
                with self.subTest(case=index, route=check.__name__):
                    with self.assertRaises(TaskValidationError) as error:
                        check(value)
                    self.assertEqual(error.exception.code, "invalid_argument")
                    self.assertNotIn(secret, str(error.exception))

    def test_current_authoring_still_recognizes_only_the_two_plan_shapes(self):
        secret = "api_key=FIXTURE_SECRET"
        for version, old in enumerate(legacy_steps(), start=1):
            value = draft(version=version, steps=[old])
            result = approve_verification_procedure(inline(value), repo=Path.cwd(), verification="Check")
            self.assertEqual(json.loads(result.draft_bytes()), value)
            for shaped, code in (
                (dict(old, argv=[secret]), "privacy_rejected"),
                (step(argv=[secret]), "invalid_argument"),
            ):
                with self.assertRaises(TaskValidationError) as error:
                    approve_verification_procedure(
                        inline(draft(version=version, steps=[shaped])), repo=Path.cwd(), verification="Check",
                    )
                self.assertEqual(error.exception.code, code)
