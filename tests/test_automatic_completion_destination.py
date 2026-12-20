"""Project-relative reservation keys must agree with handoff directory identity."""

import os
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import SkipTest, TestCase, mock, skipUnless

from tests.m14_test_support import SOURCE_SCRIPTS_ROOT  # initializes imports
from task_governance_tool import review_handoff_transport as handoff


def short_name(parent):
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetShortPathNameW(str(parent), buffer, len(buffer))
    if not 0 < length < len(buffer):
        raise OSError("Windows short name unavailable")
    short = Path(buffer.value).name
    if short == parent.name:
        raise SkipTest("Short names are disabled on this volume")
    return short


class AutomaticDestinationTests(TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(TemporaryDirectory())).resolve()

    def key(self, name):
        return handoff.destination_key(self.repo, name)

    def test_creation_preserves_reservation_at_each_depth(self):
        name = "Reviews/Next/Slot"
        initial = self.key(name)
        self.assertRegex(initial[0], r"^sha256:[0-9a-f]{64}$")
        self.assertFalse((self.repo / "Reviews").exists())
        self.assertNotEqual(initial, self.key("Reviews/Next"))
        self.assertNotEqual(initial, self.key("Reviews/Next/Other"))
        parent = self.repo
        for part in name.split("/"):
            parent /= part
            parent.mkdir()
            with self.subTest(parent=parent):
                self.assertEqual(self.key(name), initial)
                same = handoff.same_handoff_directory(self.repo, name, name.lower())
                self.assertEqual(self.key(name.lower()) == initial, same)

    def test_missing_names_follow_platform_comparison(self):
        for left, right in (("Slot", "SLOT"), ("é", "É"), ("ß", "ss"), ("ς", "Σ"),
                            ("\U00010400", "\U00010428"), ("é", "e\u0301")):
            with self.subTest(left=left, right=right):
                same = handoff.same_handoff_directory(self.repo, left, right)
                self.assertEqual(self.key(left) == self.key(right), same)

    def test_posix_keeps_exact_spelling(self):
        with mock.patch.object(handoff, "os", SimpleNamespace(name="posix")):
            self.assertNotEqual(self.key("Slot"), self.key("slot"))
            self.assertNotEqual(self.key("é"), self.key("e\u0301"))
            self.assertNotEqual(self.key("REVIEW~1"), self.key("review~1"))

    @skipUnless(os.name == "nt", "Windows short names")
    def test_all_missing_components_must_be_unambiguous(self):
        (self.repo / "present").mkdir()
        for name in ("REVIEW~1", "present/review~2/slot", "new/日本語~1.ABC/slot", "a/b/AB~12345.ext"):
            with self.subTest(name=name), self.assertRaisesRegex(handoff.HandoffError, "handoff_path_unsafe"):
                self.key(name)
        for name in ("notes~v", "LongReview~1", "file~1.long", "A~1.x.y"):
            with self.subTest(name=name):
                before = self.key(name)
                (self.repo / name).mkdir()
                self.assertEqual(before, self.key(name.upper()))

    @skipUnless(os.name == "nt", "Windows short names")
    def test_existing_short_name_is_equivalent_but_cannot_be_reserved(self):
        parent = self.repo / "Long review directory"
        long = parent.name + "/Slot"
        expected = self.key(long)
        parent.mkdir()
        short = short_name(parent) + "/Slot"
        self.assertTrue(handoff.same_handoff_directory(self.repo, short, long))
        self.assertEqual(self.key(long), expected)
        with self.assertRaisesRegex(handoff.HandoffError, "handoff_path_unsafe"):
            self.key(short)
        literal = self.repo / "TEMP~1"
        literal.mkdir()
        with self.assertRaisesRegex(handoff.HandoffError, "handoff_path_unsafe"):
            self.key(literal.name + "/Slot")

    @skipUnless(os.name == "nt", "Windows per-directory case sensitivity")
    def test_missing_descendants_inherit_their_nearest_parent_setting(self):
        parent = self.repo / "reviews"
        parent.mkdir()
        with mock.patch.object(handoff, "_windows_case_sensitive", side_effect=lambda p: p == parent):
            self.assertNotEqual(self.key("reviews/new/Slot"), self.key("reviews/new/slot"))

    def test_unsafe_destinations_are_not_keyed(self):
        (self.repo / "file").touch()
        for name in ("../slot", ".taskgov/slot", "file/slot", "x" * 4085):
            with self.subTest(name=name), self.assertRaisesRegex(handoff.HandoffError, "handoff_path_unsafe"):
                self.key(name)
        link = SimpleNamespace(st_mode=stat.S_IFLNK)
        if os.name == "nt":
            link = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        with mock.patch.object(handoff, "_directory_entry", return_value=link):
            with self.assertRaisesRegex(handoff.HandoffError, "handoff_path_unsafe"):
                self.key("link/slot")

    def test_pending_component_appearing_during_observation_is_rejected(self):
        with mock.patch.object(handoff, "_directory_entry", side_effect=[None, self.repo.stat()]):
            with self.assertRaisesRegex(handoff.HandoffError, "handoff_file_changed"):
                self.key("next/slot")
