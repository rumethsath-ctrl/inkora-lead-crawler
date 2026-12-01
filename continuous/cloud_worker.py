"""Run the INKORA research collectors continuously on a Linux cloud host."""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
STOP_GRACE_SECONDS = 10


@dataclass(frozen=True)
class Task:
    name: str
    command: tuple[str, ...]
    timeout_seconds: int


def build_tasks(role: str, state_dir: Path, shards: int) -> list[Task]:
    if role == "website":
        return [Task("website-finder", (
            sys.executable, "-u", str(ROOT / "enrich_sites.py"),
            "--minutes", "10", "--workers", "8", "--batch", "50",
            "--pending-state", str(state_dir / "pending.enc"),
        ), 14 * 60)]

    directory = state_dir / f"shards-{shards}"
    directory.mkdir(parents=True, exist_ok=True)
    return [
        Task(f"worldwide-{index + 1}/{shards}", (
            sys.executable, "-u", str(ROOT / "continuous" / "worldwide.py"),
            "--state", str(directory / f"shard-{index}.json"),
            "--shard", str(index), "--shards", str(shards),
            "--areas", "6", "--extended-areas", "8", "--industry-areas", "2",
            "--restaurant-areas", "2",
        ), 20 * 60)
        for index in range(shards)
    ]


def log(message: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat(timespec='seconds')}] {message}", flush=True)


def terminate_group(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def run_bounded(task: Task, stopping: Event) -> int | None:
    process = subprocess.Popen(task.command, cwd=ROOT, start_new_session=True)
    deadline = time.monotonic() + task.timeout_seconds
    while (status := process.poll()) is None:
        remaining = deadline - time.monotonic()
        if stopping.is_set() or remaining <= 0:
            terminate_group(process)
            if stopping.is_set():
                return None
            log(f"{task.name} exceeded its {task.timeout_seconds}s limit")
            return 124
        stopping.wait(min(1, remaining))
    return status


def retry_delay(failures: int) -> int:
    return min(600, 60 * (2 ** min(failures - 1, 4)))


def run_forever(tasks: list[Task], interval_seconds: int, stopping: Event, runner=run_bounded) -> None:
    due = [0.0] * len(tasks)
    failures = [0] * len(tasks)
    while not stopping.is_set():
        index = min(range(len(tasks)), key=due.__getitem__)
        if stopping.wait(max(0, due[index] - time.monotonic())):
            break
        task = tasks[index]
        log(f"{task.name} started")
        status = runner(task, stopping)
        if status is None or stopping.is_set():
            break
        if status == 0:
            failures[index] = 0
            delay = interval_seconds
        else:
            failures[index] += 1
            delay = retry_delay(failures[index])
        due[index] = time.monotonic() + delay
        log(f"{task.name} exited {status}; next eligible in {delay}s")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("worldwide", "website"))
    parser.add_argument("--state-dir", type=Path, default=Path("/data"))
    parser.add_argument("--shards", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--interval-seconds", type=int, default=120)
    args = parser.parse_args(argv)
    if not 30 <= args.interval_seconds <= 3600:
        parser.error("--interval-seconds must be between 30 and 3600")
    try:
        endpoint = urlsplit(os.environ.get("VERCEL_APP_URL", "").strip())
        valid_endpoint = endpoint.scheme == "https" and endpoint.hostname and endpoint.username is None
    except ValueError:
        valid_endpoint = False
    if not valid_endpoint or len(os.environ.get("WEBHOOK_SECRET", "").strip()) < 16:
        parser.error("Configure the private INKORA HTTPS app URL and webhook secret")
    if endpoint.path not in ("", "/") or endpoint.query or endpoint.fragment:
        parser.error("Configure the INKORA app origin without a path or query parameters")

    import fcntl  # Cloud runtime is Linux, where this advisory lock lasts until exit.

    state_dir = args.state_dir.resolve()
    state_dir.mkdir(parents=True, exist_ok=True)
    stopping = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopping.set())
    with (state_dir / f".{args.role}.lock").open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log(f"{args.role} is already running on this volume")
            return 2
        run_forever(build_tasks(args.role, state_dir, args.shards), args.interval_seconds, stopping)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
