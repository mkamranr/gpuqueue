"""Submit a command, wait for it, and print its output.

Set GPUQUEUE_API_KEY first; see docs/sdk.md.
"""

import sys

from gpuqueue import GPUQueue

with GPUQueue() as queue:
    job = queue.submit(
        command=[sys.executable, "-c", "import os; print(os.environ['CUDA_VISIBLE_DEVICES'])"],
        name="basic-example",
        vram_gb=1,
    )
    print(f"Submitted {job.id}")
    result = queue.wait(job.id, timeout=300, poll_interval=0.5)
    print(f"{result.status}: {result.error_message or 'no errors'}")
    print(queue.get_logs(job.id).text, end="")
