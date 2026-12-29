"""Starts the page with fixed settings, so none of them depends on a file on this machine."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from streamlit.web import cli

# note: not used here. if the page can't be loaded, fail at the start and not at the first visitor
from app.ui import client, rows  # noqa: F401


def arguments(host: str, port: int) -> list[str]:
    settings = {
        "server.address": host,
        "server.port": port,
        "server.headless": "true",
        "server.fileWatcherType": "none",
        "server.enableXsrfProtection": "true",
        "server.enableCORS": "true",
        # note: without this it asks a server on the internet for our address, only to print it
        "browser.serverAddress": "127.0.0.1",
        # note: streamlit sends usage data unless told not to
        "browser.gatherUsageStats": "false",
        "client.toolbarMode": "minimal",
        # note: the default is red, wrong for a button that says approve
        "theme.primaryColor": "#2563eb",
        # note: a stack trace is for the log, not for the browser
        "client.showErrorDetails": "none",
    }
    page = Path(__file__).parent / "main.py"
    return ["streamlit", "run", str(page), *(f"--{k}={v}" for k, v in settings.items())]


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="address to listen on")
    parser.add_argument("--port", type=int, default=8501)
    args = parser.parse_args(argv)
    sys.argv = arguments(args.host, args.port)
    cli.main()


if __name__ == "__main__":
    main()
