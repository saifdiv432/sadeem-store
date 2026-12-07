# -*- coding: utf-8 -*-
from pathlib import Path
import json
import subprocess
import sys
import unittest

SHARE_DIR = str(Path(__file__).resolve().parent.parent / "usr" / "share" / "sadeem-store")
if SHARE_DIR not in sys.path:
    sys.path.insert(0, SHARE_DIR)

from backends.queue_manager import QueueTask, TaskContext
from backends.system_backend import SystemBackend


class TestPtyLayerStream(unittest.TestCase):
    def test_next_layer_after_done_not_dropped_or_overwritten(self):
        def fake_cmd_runner(argv, _timeout):
            return subprocess.CompletedProcess(
                argv, 0, stdout=json.dumps({"deployments": [{"booted": True}]}), stderr=""
            )

        def fake_pty_runner(argv, on_line, cancel_event):
            on_line("custom layers needed: 17 (813.5 MB)", False)
            on_line("[1/17] Fetching layer aaa (323 bytes)...", True)
            on_line("[1/17] Fetching layer aaa (323 bytes)... done", True)
            # Immediate next layer (<0.25s) must NOT be dropped or overwrite [1/17] done
            on_line("[2/17] Fetching layer bbb (69.8 MB)...", True)
            on_line("[2/17] Fetching layer bbb (69.8 MB)... done", False)
            on_line("[3/17] Fetching layer ccc (64.8 MB)...", True)
            return 0, "ok"

        backend = SystemBackend(
            cmd_runner=fake_cmd_runner,
            pty_runner=fake_pty_runner,
            sleep_fn=lambda _s: None,
        )
        task = QueueTask(
            task_id="t1", app_id="sadeem-os-image", action="sys_update", title="System", backend="system"
        )
        ctx = TaskContext(task, lambda _t: None)
        res = backend.run_system_upgrade(ctx)
        self.assertTrue(res.get("ok"))
        self.assertIn("[1/17] Fetching layer aaa (323 bytes)... done", task.logs)
        self.assertIn("[2/17] Fetching layer bbb (69.8 MB)... done", task.logs)
        self.assertIn("[3/17] Fetching layer ccc (64.8 MB)...", task.logs)


if __name__ == "__main__":
    unittest.main()
