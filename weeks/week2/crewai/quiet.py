"""Import this before crewai. It switches off everything that would send data to CrewAI."""

import os
from typing import Final

from shipdesk_core.paths import repo_root

SWITCHES: Final = {
    "CREWAI_DISABLE_TELEMETRY": "true",
    "CREWAI_DISABLE_TRACKING": "true",
    "CREWAI_TRACING_ENABLED": "false",
    "CREWAI_DISABLE_VERSION_CHECK": "true",
    "OTEL_SDK_DISABLED": "true",
}

# note: set, not setdefault. a leftover value in the environment must not switch it back on
os.environ.update(SWITCHES)
os.environ["CREWAI_STORAGE_DIR"] = str(repo_root() / "data" / "crewai")
