"""Closed-handle timestamp finalization and unchanged publication safeguards."""

from contextlib import contextmanager, nullcontext
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from task_governance_tool import state_paths as paths


@contextmanager
def after_create_close(path, change):
    """One real writer close followed by a caller-controlled filesystem event."""
    opened, close = paths._open_no_follow, os.close
    writer = [None]
    changed = [False]
    def capture(candidate, flags, mode=None):
        descriptor = opened(candidate, flags, mode)
        if candidate == path and flags & os.O_WRONLY:
            writer[0] = descriptor
        return descriptor
    def closed(descriptor):
        details = os.fstat(descriptor) if descriptor == writer[0] and not changed[0] else None
        close(descriptor)
        if details is not None:
            changed[0] = True
            change(path, details)
    with mock.patch.object(paths, "_open_no_follow", side_effect=capture), mock.patch.object(os, "close", side_effect=closed):
        yield changed


def finalize_time(path, details):
    os.utime(path, ns=(details.st_atime_ns, details.st_mtime_ns + 1_000_000_000))


class StateFileCreationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.root / "created.bin"
        self.payload = b"closed-handle-publication"

    def create(self):
        return paths.create_exclusive_durable_file(self.path, self.payload, root=self.root, max_bytes=128)

    def test_closed_time_change_returns_fresh_exact_identity_and_digest(self):
        native_hash = paths.hash_physical_file
        with after_create_close(self.path, finalize_time) as changed, mock.patch.object(
                paths, "hash_physical_file", wraps=native_hash) as hashing:
            result = self.create()
        self.assertTrue(changed[0])
        hashing.assert_called_once_with(self.path, root=self.root, expected_size=len(self.payload), max_bytes=128)
        self.assertEqual(result, native_hash(self.path, root=self.root))
        self.assertEqual(result.sha256, hashlib.sha256(self.payload).hexdigest())

    def test_unchanged_closed_observation_still_authenticates_the_bytes(self):
        def stable(path, details):
            os.utime(path, ns=(details.st_atime_ns, details.st_mtime_ns))
        with after_create_close(self.path, stable), mock.patch.object(paths, "hash_physical_file", wraps=paths.hash_physical_file) as hashing:
            result = self.create()
        hashing.assert_called_once()
        self.assertEqual(result, paths.hash_physical_file(self.path, root=self.root))

    def test_modified_bytes_with_restored_timestamp_are_also_rejected(self):
        def change(path, details):
            path.write_bytes(b"m" * len(self.payload))
            os.utime(path, ns=(details.st_atime_ns, details.st_mtime_ns))
        with after_create_close(self.path, change), self.assertRaises(paths.StatePathError):
            self.create()
        self.assertFalse(self.path.exists())

    def test_same_size_modified_bytes_are_rejected_and_owned_file_is_cleaned(self):
        def change(path, _):
            path.write_bytes(b"x" * len(self.payload))
        with after_create_close(self.path, change), self.assertRaises(paths.StatePathError):
            self.create()
        self.assertFalse(self.path.exists())

    def test_truncated_and_grown_files_are_rejected(self):
        for data in (b"", self.payload + b"extra"):
            with self.subTest(length=len(data)), after_create_close(self.path, lambda path, _: path.write_bytes(data)):
                with self.assertRaises(paths.StatePathError):
                    self.create()
            self.assertFalse(self.path.exists())

    def test_same_payload_in_replacement_object_is_rejected_and_preserved(self):
        retained = self.root / "retained-original"
        def replace(path, _):
            path.rename(retained)
            path.write_bytes(self.payload)
        with after_create_close(self.path, replace), self.assertRaises(paths.StatePathError):
            self.create()
        self.assertEqual(self.path.read_bytes(), self.payload)
        self.assertEqual(retained.read_bytes(), self.payload)
        self.assertNotEqual(self.path.stat().st_ino, retained.stat().st_ino)

    def test_modified_observation_during_reread_is_rejected(self):
        native_equal = paths._same_file_identity
        checks = []
        def check(path, identity):
            if path != self.path:
                return native_equal(path, identity)
            checks.append(path)
            if len(checks) == 1:
                path.write_bytes(b"y" * len(self.payload))
            return native_equal(path, identity)
        with after_create_close(self.path, finalize_time), mock.patch.object(
                paths, "_same_file_identity", side_effect=check), self.assertRaises(paths.StatePathError):
            self.create()
        self.assertGreaterEqual(len(checks), 1)
        self.assertFalse(self.path.exists())

    def test_replacement_during_reread_is_rejected_without_removing_replacement(self):
        native_equal = paths._same_file_identity
        checks = []
        retained = self.root / "retained-original"
        def check(path, identity):
            if path != self.path:
                return native_equal(path, identity)
            checks.append(path)
            if len(checks) == 1:
                path.rename(retained)
                path.write_bytes(self.payload)
            return native_equal(path, identity)
        with after_create_close(self.path, finalize_time), mock.patch.object(
                paths, "_same_file_identity", side_effect=check), self.assertRaises(paths.StatePathError):
            self.create()
        self.assertEqual(self.path.read_bytes(), self.payload)
        self.assertEqual(retained.read_bytes(), self.payload)

    def test_failed_reread_keeps_the_failure_and_never_returns_a_certificate(self):
        with after_create_close(self.path, finalize_time), mock.patch.object(paths, "hash_physical_file",
                side_effect=paths.StatePathError()), self.assertRaises(paths.StatePathError):
            self.create()
        self.assertFalse(self.path.exists())

    def test_failed_fsync_still_rejects_creation(self):
        with mock.patch.object(os, "fsync", side_effect=OSError()), self.assertRaises(paths.StatePathError):
            self.create()
        self.assertFalse(self.path.exists())

    def test_existing_destination_and_invalid_bounds_still_fail_without_changes(self):
        self.path.write_bytes(b"existing")
        with self.assertRaises(paths.StatePathError):
            self.create()
        self.assertEqual(self.path.read_bytes(), b"existing")
        for data, maximum in ((b"", 128), (self.payload, 1), (self.payload, True)):
            with self.subTest(maximum=maximum), self.assertRaises(paths.StatePathError):
                paths.create_exclusive_durable_file(self.root / "absent", data, root=self.root, max_bytes=maximum)
        self.assertFalse((self.root / "absent").exists())

    def test_configuration_evidence_viewer_and_review_marker_publish_with_fresh_identity(self):
        from task_governance_tool import setup_feature_config as config, evidence_publication as evidence
        from task_governance_tool import viewer_projection_cache as viewer, review_effect_scope as effects
        # Every function retains its own compare-before-replace/guard boundary.
        config_root = self.root / "config-owner"
        config_root.mkdir()
        target = config_root / "config" / "setup-features.json"
        with mock.patch.object(config, "create_exclusive_durable_file", side_effect=self.timestamp_creator):
            config.publish(target, config_root, None, b'{"v":1}')
            original = config.read(target, config_root)
            config.publish(target, config_root, original, b'{"v":2}')
            with self.assertRaises(ValueError):
                config.publish(target, config_root, original, b'{"v":3}')
        self.assertEqual(target.read_bytes(), b'{"v":2}')
        with mock.patch.object(evidence, "create_exclusive_durable_file", side_effect=self.timestamp_creator):
            prepared = evidence._temporary_file(self.root, root=self.root, prefix=".evidence-", data=self.payload, maximum=128)
        self.assertEqual(prepared, paths.hash_physical_file(prepared.path, root=self.root))
        output = viewer.ViewerOutputTarget(self.root / "cache.html", self.root / "db.sqlite", self.root)
        with mock.patch.object(viewer, "create_exclusive_durable_file", side_effect=self.timestamp_creator):
            published = viewer.replace_artifact(output, b"<html>fixture</html>", guard=nullcontext, cache=True)
        self.assertEqual(published, paths.hash_physical_file(output.path, root=self.root))
        marker = self.root / "task.1.dirty"
        with mock.patch.object(effects, "create_exclusive_durable_file", side_effect=self.timestamp_creator):
            effects._write_marker(marker, root=self.root)
            first = marker.read_bytes()
            effects._write_marker(marker, root=self.root)
        self.assertEqual(len(marker.read_bytes()), 32)
        self.assertNotEqual(marker.read_bytes(), first)

    def timestamp_creator(self, path, data, **kwargs):
        with after_create_close(path, finalize_time):
            return paths.create_exclusive_durable_file(path, data, **kwargs)


class CopyStateFileCreationTests(StateFileCreationTests):
    """Apply the same adversarial cases to the second creation entry."""
    def setUp(self):
        super().setUp()
        self.source_path = self.root / "copy-source.bin"
        self.source_path.write_bytes(self.payload)
        self.source = paths.hash_physical_file(self.source_path, root=self.root)

    def create(self):
        return paths.copy_physical_file_exclusive(self.source, self.path,
            source_root=self.root, destination_root=self.root, max_bytes=128)

    def test_source_change_while_destination_adopts_is_still_rejected(self):
        def change(path, details):
            finalize_time(path, details)
            self.source_path.write_bytes(b"z" * len(self.payload))
        with after_create_close(self.path, change), self.assertRaises(paths.StatePathError):
            self.create()
        self.assertFalse(self.path.exists())
        self.assertEqual(self.source_path.read_bytes(), b"z" * len(self.payload))
