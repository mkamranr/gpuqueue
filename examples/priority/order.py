"""Show that waiting jobs run in order of priority.

A first job takes a whole GPU while three others queue up behind it.
Set GPUQUEUE_API_KEY first; see docs/sdk.md.
"""

import sys
import time

from gpuqueue import GPUQueue
from gpuqueue.sdk import Priority

with GPUQueue() as queue:
    # One GPU for all, or they would not have to wait for each other.
    gpu = next(gpu.uuid for gpu in queue.list_gpus() if gpu.enabled)

    def submit(name: str, seconds: float, priority: Priority) -> str:
        return queue.submit(
            command=[sys.executable, "-c", f"import time; time.sleep({seconds})"],
            name=name,
            gpu=gpu,
            vram_gb=1,
            exclusive=True,
            priority=priority,
        ).id

    first = submit("blocker", 3, "critical")
    while queue.get_job(first).status != "RUNNING":
        time.sleep(0.1)
    waiting: list[Priority] = ["low", "normal", "high"]
    others = [submit(priority, 0.2, priority) for priority in waiting]
    print("Submitted: low, normal, high")
    jobs = [queue.wait(job_id, timeout=120, poll_interval=0.2) for job_id in others]
    jobs.sort(key=lambda job: job.started_at or job.created_at)
    print("Ran:       " + ", ".join(job.name or "" for job in jobs))
