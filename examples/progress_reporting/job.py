"""A job that reports its progress. It needs nothing but the standard library."""

import json
import os
import time
import urllib.request


def report(percent: float, message: str) -> None:
    request = urllib.request.Request(
        os.environ["GPUQUEUE_PROGRESS_URL"],
        json.dumps({"progress_percent": percent, "progress_message": message}).encode(),
        {
            "Authorization": "Bearer " + os.environ["GPUQUEUE_PROGRESS_TOKEN"],
            "Content-Type": "application/json",
        },
    )
    try:
        urllib.request.urlopen(request, timeout=5).close()
    except OSError as exc:
        print(f"Could not report progress: {exc}")  # Not a reason to stop working.


STEPS = 5
for step in range(1, STEPS + 1):
    time.sleep(0.3)  # Real work goes here.
    report(100 * step / STEPS, f"Finished step {step} of {STEPS}")
