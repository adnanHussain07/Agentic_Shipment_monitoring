#!/usr/bin/env sh
# note: same as `uv run poe evals`, for shells and CI
set -eu
cd "$(dirname "$0")/.."
exec uv run python -m evals.run_evals "$@"
