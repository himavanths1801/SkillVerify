"""Shared helpers for the code runner tests (no tests here). A fake command executor stands in for the processes the
runner starts, so the normal suite never talks to Docker. Fake clock; nothing really waits except tiny thread hand-offs."""
import itertools
import threading
import time

import pytest

from api import runner, settings
from api.runner import Executor, Process

CODE_MARK = "CODE-MARK-5f1"       # unique text inside the student's code; it must never reach a log or saved data
OUTPUT_MARK = "OUTPUT-MARK-5f2"   # unique text a program prints; same


class FakeProcess(Process):
    """A program that prints ``out``/``err`` (bytes, or an iterator of byte chunks) and ends with ``code``.
    ``hang``: it never ends by itself, only when killed. ``exit_first``: output is only readable after wait() returned."""

    def __init__(self, out=b"", err=b"", code=0, hang=False, gate=None, exit_first=False, write_error=None,
                 close_error=None):
        self.out, self.err = self._chunks(out), self._chunks(err)
        self.code, self.hang, self.gate, self.exit_first = code, hang, gate, exit_first
        self.write_error, self.close_error = write_error, close_error
        self.stdin, self.stdin_closed, self.killed = bytearray(), False, threading.Event()
        self.waited, self.reads = threading.Event(), 0

    @staticmethod
    def _chunks(data):
        if isinstance(data, bytes):
            return iter([data] if data else [])
        return iter(data)

    def write_stdin(self, data):
        if self.write_error:
            raise self.write_error
        self.stdin.extend(data)

    def close_stdin(self):
        self.stdin_closed = True
        if self.close_error:
            raise self.close_error

    def _read(self, source):
        if self.exit_first:
            self.waited.wait(5)
            time.sleep(0.05)  # the waiter thread has recorded the exit by now
        chunk = next(source, b"")
        self.reads += 1
        if not chunk and self.hang:
            self.killed.wait(5)
        return chunk

    def read_stdout(self, size):
        return self._read(self.out)

    def read_stderr(self, size):
        return self._read(self.err)

    def wait(self):
        if self.gate is not None:
            self.gate.wait(5)
        if self.hang:
            self.killed.wait(5)
            return 137
        self.waited.set()
        return self.code

    def kill(self):
        self.killed.set()


class FakeExecutor(Executor):
    """Records every argument list. ``answers`` maps a command's first words to (code, output) for quick commands."""

    def __init__(self, process=None, answers=None, start_error=None, on_start=None):
        self.process, self.answers, self.start_error, self.on_start = process, answers or {}, start_error, on_start
        self.started, self.quick_calls, self.processes = [], [], []

    def start(self, args):
        assert isinstance(args, list) and all(isinstance(a, str) for a in args)
        self.started.append(list(args))
        if self.start_error:
            raise self.start_error
        if self.on_start:
            self.on_start()
        process = self.process() if callable(self.process) else self.process or FakeProcess()
        self.processes.append(process)
        return process

    def quick(self, args, timeout):
        assert isinstance(args, list) and timeout > 0
        self.quick_calls.append(list(args))
        for prefix, answer in self.answers.items():
            if args[:len(prefix.split())] == prefix.split():
                return answer
        return 0, ""


class ManualClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


GOOD_DOCKER = {"docker version": (0, "27.0\n"), "docker image inspect": (0, "sha256:abc\n")}


def sandbox_env(monkeypatch, **environ):
    """Prime the sandbox settings from ``environ`` (strings); the real environment and .env are never read."""
    monkeypatch.setattr(settings, "_sandbox_cache", settings.load_sandbox(environ, runner.IMAGES))


@pytest.fixture
def run_clock(monkeypatch):
    fake = ManualClock()
    monkeypatch.setattr(runner, "_clock", fake)
    return fake


@pytest.fixture(autouse=True)
def primed_sandbox(monkeypatch):
    sandbox_env(monkeypatch)


def endless(chunk=b"x" * 500):
    return itertools.repeat(chunk)
