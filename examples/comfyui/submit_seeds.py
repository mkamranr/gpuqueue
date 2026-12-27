"""Queue one ComfyUI job per seed.

    python submit_seeds.py /path/to/ComfyUI model.safetensors 1 2 3

Needs GPUQueue's optional part "comfyui"; see docs/integrations.md. Set GPUQUEUE_API_KEY first; see
docs/sdk.md.
"""

import sys
from pathlib import Path

from gpuqueue import GPUQueue

comfyui, checkpoint, *seeds = sys.argv[1:]
workflow = Path(__file__).with_name("workflow.json").resolve()

with GPUQueue() as queue:
    for seed in seeds:
        job = queue.submit(
            command=[
                *(sys.executable, "-m", "gpuqueue", "comfyui", workflow),
                *("--comfyui", Path(comfyui).resolve()),
                *("--set", f"3.seed={seed}", "--set", f"4.ckpt_name={checkpoint}"),
            ],
            name=f"comfyui-seed-{seed}",
            vram_gb=8,  # Adjust to the model.
        )
        print(job.id)
