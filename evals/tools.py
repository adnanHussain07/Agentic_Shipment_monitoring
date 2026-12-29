"""Starts the eval tools and makes sure none of them can hang forever."""

import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Final

import psutil
from shipdesk_core.paths import repo_root

PROMPTFOO_DIR: Final = repo_root() / "evals" / "promptfoo"
PROMPTFOO: Final = PROMPTFOO_DIR / "node_modules" / "promptfoo" / "dist" / "src" / "entrypoint.js"
# note: the same number the `timeout` command uses
TIMED_OUT: Final = 124


class ToolMissing(RuntimeError):
    pass


def promptfoo(*args: str) -> list[str]:
    node = shutil.which("node")
    if node is None or not PROMPTFOO.exists():
        raise ToolMissing("promptfoo is missing. Run `npm ci` in evals/promptfoo first.")
    return [node, str(PROMPTFOO), *args]


def start(command: list[str], env: Mapping[str, str], cwd: Path) -> "subprocess.Popen[bytes]":
    return subprocess.Popen(command, env=dict(env), cwd=cwd)  # noqa: S603


def finish(process: "subprocess.Popen[bytes]", seconds: float) -> int:
    try:
        return process.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        # note: promptfoo starts a python worker of its own, that one has to stop too
        children = psutil.Process(process.pid).children(recursive=True)
        for running in [*children, process]:
            try:
                running.kill()
            except psutil.NoSuchProcess:
                continue
        process.wait()
        return TIMED_OUT
