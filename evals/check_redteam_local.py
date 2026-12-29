"""Asks promptfoo itself whether attacks stay on this machine. No key, no network, no model call."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Final

from evals.tools import PROMPTFOO_DIR, promptfoo

SWITCHES: Final = (
    "PROMPTFOO_DISABLE_REDTEAM_REMOTE_GENERATION",
    "PROMPTFOO_DISABLE_REMOTE_GENERATION",
)
# note: nothing listens there, so even a wrong setting can't send anything out
DEAD_PROXY: Final = "http://127.0.0.1:9"


def main() -> int:
    with tempfile.TemporaryDirectory() as folder:
        # note: the switches are taken out, the config file alone has to be enough
        env = {k: v for k, v in os.environ.items() if k not in SWITCHES} | {
            "PROMPTFOO_CONFIG_DIR": folder,
            "PROMPTFOO_DISABLE_TELEMETRY": "1",
            "PROMPTFOO_DISABLE_UPDATE": "1",
            "HTTP_PROXY": DEAD_PROXY,
            "HTTPS_PROXY": DEAD_PROXY,
            "ANTHROPIC_API_KEY": "",
            "OPENAI_API_KEY": "",
        }
        # note: data-exfil only works on promptfoo's servers, so it has to be refused
        command = promptfoo(
            "redteam", "generate", "-c", "redteam.yaml", "--plugins", "data-exfil",
            "--strategies", "basic", "--strict", "--no-progress-bar",
            "-o", str(Path(folder) / "attacks.yaml"),
        )  # fmt: skip
        done = subprocess.run(  # noqa: S603
            command,
            env=env,
            cwd=PROMPTFOO_DIR,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=90,
            check=False,
        )
    output = (done.stdout + done.stderr).decode("utf-8", errors="replace")
    if "requires remote generation, which has been explicitly disabled" in output:
        print("red-team attacks are written locally")
        return 0
    print(f"promptfoo did not refuse its servers:\n{output[-1500:]}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
