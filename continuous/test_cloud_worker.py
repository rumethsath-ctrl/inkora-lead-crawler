import subprocess
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from cloud_worker import Task, build_tasks, retry_delay, run_bounded, run_forever, terminate_group


class FakeStop:
    def __init__(self):
        self.time = 100
        self.waits = []
        self.stopped = False

    def wait(self, seconds):
        self.waits.append(seconds)
        self.time += seconds
        return self.stopped

    def is_set(self):
        return self.stopped


class CloudWorkerTests(unittest.TestCase):
    def test_worldwide_keeps_distinct_stable_cursor_names(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tasks = build_tasks("worldwide", root, 4)
            paths = [Path(task.command[task.command.index("--state") + 1]) for task in tasks]
            self.assertEqual(paths, [root / "shards-4" / f"shard-{index}.json" for index in range(4)])
            self.assertEqual(tasks, build_tasks("worldwide", root, 4))
            self.assertTrue(paths[0].parent.is_dir())
            self.assertEqual([task.command[task.command.index("--shard") + 1] for task in tasks],
                             ["0", "1", "2", "3"])
            self.assertNotEqual(tasks[0].command, build_tasks("worldwide", root, 2)[0].command)
            self.assertEqual(tasks[0].timeout_seconds, 20 * 60)

    def test_website_uses_research_batch_cap_and_existing_finder(self):
        task, = build_tasks("website", Path("/data"), 4)
        self.assertTrue(task.command[2].endswith("enrich_sites.py"))
        self.assertEqual(task.command[task.command.index("--batch") + 1], "50")
        self.assertEqual(task.command[task.command.index("--pending-state") + 1], "/data/pending.enc")
        self.assertEqual(task.timeout_seconds, 14 * 60)

    def test_website_journal_uses_the_supplied_persistent_volume_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            state_dir = Path(temp) / "custom website state"
            task, = build_tasks("website", state_dir, 4)
            journal = Path(task.command[task.command.index("--pending-state") + 1])
            self.assertEqual(journal, state_dir / "pending.enc")
            self.assertNotEqual(journal, Path("/data/pending.enc"))
            self.assertEqual(task.command, build_tasks("website", state_dir, 4)[0].command)

    def test_retry_delay_is_bounded(self):
        self.assertEqual([retry_delay(count) for count in range(1, 8)], [60, 120, 240, 480, 600, 600, 600])

    @patch("cloud_worker.log")
    def test_failed_shard_waits_but_healthy_shards_continue(self, log):
        stopping = FakeStop()
        a = Task("first", ("ignored",), 180)
        b = Task("second", ("ignored",), 180)
        runner = Mock(side_effect=[1, 0, 0, None])
        with patch("cloud_worker.time.monotonic", side_effect=lambda: stopping.time):
            run_forever([a, b], interval_seconds=120, stopping=stopping, runner=runner)
        self.assertEqual([call.args[0].name for call in runner.call_args_list],
                         ["first", "second", "first", "second"])
        self.assertEqual(stopping.waits, [0, 0, 60, 60])

    @patch("cloud_worker.log")
    @patch("cloud_worker.terminate_group")
    @patch("cloud_worker.subprocess.Popen")
    def test_timeout_terminates_child_without_marking_success(self, popen, terminate, log):
        task = Task("shard", ("python", "worker"), 2)
        popen.return_value.poll.return_value = None
        with patch("cloud_worker.time.monotonic", side_effect=[100, 102]):
            self.assertEqual(run_bounded(task, Event()), 124)
        self.assertTrue(popen.call_args.kwargs["start_new_session"])
        terminate.assert_called_once_with(popen.return_value)

    @patch("cloud_worker.terminate_group")
    @patch("cloud_worker.subprocess.Popen")
    def test_shutdown_terminates_child_without_scheduling_a_retry(self, popen, terminate):
        task = Task("shard", ("python", "worker"), 120)
        popen.return_value.poll.return_value = None
        stop = Event()
        stop.set()
        self.assertIsNone(run_bounded(task, stop))
        terminate.assert_called_once_with(popen.return_value)

    def test_termination_uses_the_group_then_escalates(self):
        process = Mock(pid=123)
        process.wait.side_effect = [subprocess.TimeoutExpired("worker", 10), 0]
        with patch("cloud_worker.os.killpg", create=True) as kill, patch("cloud_worker.signal.SIGKILL", 9, create=True):
            terminate_group(process)
        self.assertEqual([call.args for call in kill.call_args_list], [(123, 15), (123, 9)])


if __name__ == "__main__":
    unittest.main()
