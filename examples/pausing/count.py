"""Work that can be paused, and carries on where it was. Standard library only.

    gpuqueue submit --vram 1 --pausable -- /path/to/venv/bin/python count.py 300 count.state
    gpuqueue jobs pause JOB_ID
    gpuqueue jobs resume JOB_ID

The environment needs gpuqueue, or a copy of its ``integrations/job.py``.
"""

import sys
import time
from pathlib import Path

from gpuqueue.integrations.job import PAUSED_EXIT_CODE, pause_requested, report_progress

steps, state = int(sys.argv[1]), Path(sys.argv[2])
done = int(state.read_text()) if state.exists() else 0
print(f"Starting after step {done}", flush=True)

while done < steps:
    time.sleep(0.05)  # The work of one step.
    done += 1
    report_progress(100 * done / steps, f"Step {done} of {steps}")
    if pause_requested():
        # Write aside, then rename: a crash must not leave half a state behind.
        unfinished = state.with_suffix(".new")
        unfinished.write_text(str(done))
        unfinished.replace(state)
        sys.exit(PAUSED_EXIT_CODE)

state.unlink(missing_ok=True)
print(f"Finished all {steps} steps", flush=True)
