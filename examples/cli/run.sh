#!/usr/bin/env bash
# Run a command as a job as if it were run directly: show its output, and fail if it fails.
#
#   examples/cli/run.sh --vram 12 -- python train.py
set -euo pipefail

id=$(gpuqueue submit "$@")
trap 'gpuqueue jobs cancel "$id" >&2 || true; exit 130' INT TERM
echo "Job $id" >&2
gpuqueue jobs logs --follow "$id"
gpuqueue jobs wait "$id" >&2
