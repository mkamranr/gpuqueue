"""Submit job.py and show its progress until it ends."""

import sys
import time
from pathlib import Path

from gpuqueue import GPUQueue

with GPUQueue() as queue:
    receipt = queue.submit(
        command=[sys.executable, Path(__file__).with_name("job.py").resolve()],
        name="progress-example",
        vram_gb=1,
    )
    while not (job := queue.get_job(receipt.id)).status.is_terminal:
        print(f"{job.status}: {job.progress_percent or 0:.0f}% {job.progress_message or ''}")
        time.sleep(0.2)
    print(f"{job.status}: {job.progress_percent or 0:.0f}%")
