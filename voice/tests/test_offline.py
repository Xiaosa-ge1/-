"""断网留存队列的纯文件测试（不碰麦克风 / 网络）。"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from voice.offline import MAX_ATTEMPTS, PendingAudio  # noqa: E402


class PendingAudioTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="voice-pending-test-"))
        self.queue = PendingAudio(root=self.root, max_items=3, max_age_s=60)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_save_keeps_audio_on_disk(self):
        path = self.queue.save(b"RIFF-fake")
        self.assertIsNotNone(path)
        self.assertEqual(path.read_bytes(), b"RIFF-fake")
        self.assertEqual([p.name for p in self.queue.items()], [path.name])

    def test_items_are_oldest_first(self):
        first = self.queue.save(b"one")
        time.sleep(0.01)
        second = self.queue.save(b"two")
        self.assertEqual([p.name for p in self.queue.items()], [first.name, second.name])

    def test_queue_cap_drops_oldest(self):
        paths = []
        for i in range(5):
            time.sleep(0.005)
            paths.append(self.queue.save(f"item-{i}".encode()))
        kept = [p.name for p in self.queue.items()]
        self.assertEqual(len(kept), 3)
        self.assertNotIn(paths[0].name, kept)
        self.assertNotIn(paths[1].name, kept)
        self.assertIn(paths[-1].name, kept)

    def test_expired_files_are_pruned(self):
        path = self.queue.save(b"old")
        old = time.time() - 3600
        os.utime(path, (old, old))
        self.queue.prune()
        self.assertEqual(self.queue.items(), [])

    def test_three_failures_drop_the_file(self):
        path = self.queue.save(b"bad")
        for _ in range(MAX_ATTEMPTS):
            self.queue.fail(path)
        self.assertFalse(path.exists())
        self.assertEqual(self.queue.items(), [])

    def test_empty_audio_is_not_saved(self):
        self.assertIsNone(self.queue.save(b""))
        self.assertEqual(self.queue.items(), [])


if __name__ == "__main__":
    unittest.main()
