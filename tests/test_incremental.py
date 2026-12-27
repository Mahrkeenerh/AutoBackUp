"""Run with: PYTHONPATH=src python3 -m unittest discover tests"""

import errno
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from autobackup import backup


class IncrementalBackupTest(unittest.TestCase):
    def setUp(self):
        # AUTOBACKUP_TEST_DIR lets the tests run on the real backup filesystem
        self.tmp = Path(tempfile.mkdtemp(dir=os.environ.get("AUTOBACKUP_TEST_DIR")))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src = self.tmp / "home"
        self.dst = self.tmp / "backups"
        (self.src / "sub").mkdir(parents=True)
        self.dst.mkdir()
        (self.src / "same.txt").write_text("same")
        (self.src / "sub" / "edit.txt").write_text("one")
        patcher = mock.patch.object(backup, "notify")
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_backup(self, name, keep=5, **extra):
        time.sleep(0.02)
        return backup.perform_backup({
            "sources": [str(self.src)], "destination": str(self.dst),
            "destination_format": name, "keep_copies": keep, **extra})

    def names(self):
        return sorted(p.name for p in self.dst.iterdir())

    def inode(self, name, rel):
        return (self.dst / name / "home" / rel).stat().st_ino

    def test_links_unchanged_and_copies_changed(self):
        self.assertTrue(self.run_backup("a"))
        (self.src / "sub" / "edit.txt").write_text("two")  # same size
        (self.src / "new.txt").write_text("new")
        self.assertTrue(self.run_backup("b"))
        self.assertEqual(self.inode("a", "same.txt"), self.inode("b", "same.txt"))
        self.assertNotEqual(self.inode("a", "sub/edit.txt"), self.inode("b", "sub/edit.txt"))
        self.assertEqual((self.dst / "a/home/sub/edit.txt").read_text(), "one")
        self.assertEqual((self.dst / "b/home/sub/edit.txt").read_text(), "two")
        self.assertEqual((self.dst / "b/home/new.txt").read_text(), "new")

    def test_deleted_file_stays_in_old_backup_only(self):
        self.run_backup("a")
        (self.src / "same.txt").unlink()
        self.run_backup("b")
        self.assertTrue((self.dst / "a/home/same.txt").exists())
        self.assertFalse((self.dst / "b/home/same.txt").exists())

    def test_rotation_keeps_shared_files_readable(self):
        for name in "abc":
            self.assertTrue(self.run_backup(name, keep=2))
        self.assertEqual(self.names(), ["b", "c"])
        self.assertEqual((self.dst / "c/home/same.txt").read_text(), "same")

    def test_leftover_partial_is_discarded(self):
        self.run_backup("a")
        (self.dst / ".partial-old" / "home").mkdir(parents=True)
        self.assertTrue(self.run_backup("b"))
        self.assertEqual(self.names(), ["a", "b"])

    def test_disk_full_keeps_old_backups(self):
        self.run_backup("a", keep=1)
        (self.src / "new.txt").write_text("new")
        full = OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(backup.shutil, "copyfile", side_effect=full):
            self.assertFalse(self.run_backup("b", keep=1))
        self.assertEqual(self.names(), ["a"])

    def test_read_error_does_not_rotate_old_backups(self):
        self.run_backup("a", keep=1)
        (self.src / "new.txt").write_text("new")
        with mock.patch.object(backup.shutil, "copyfile", side_effect=OSError(errno.EIO, "I/O")):
            self.assertFalse(self.run_backup("b", keep=1))
        self.assertEqual(self.names(), ["a", "b"])
        self.assertFalse((self.dst / "b/home/new.txt").exists())

    def test_file_changed_during_copy_is_copied_again(self):
        edit = self.src / "sub" / "edit.txt"
        real = shutil.copyfile

        def racing(src, dst, **kw):
            real(src, dst, **kw)
            if src.endswith("edit.txt"):
                time.sleep(0.02)
                edit.write_text("two")

        with mock.patch.object(backup.shutil, "copyfile", side_effect=racing):
            self.run_backup("a")
        self.run_backup("b")
        self.assertEqual((self.dst / "b/home/sub/edit.txt").read_text(), "two")

    def test_low_space_never_removes_newest(self):
        self.run_backup("a")
        self.run_backup("b")
        self.assertTrue(self.run_backup("c", min_free_gb=10**9))
        self.assertEqual(self.names(), ["b", "c"])


if __name__ == "__main__":
    unittest.main()
