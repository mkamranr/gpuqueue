"""Queue a video for LTX-2's own command, unmodified.

    python submit.py /path/to/LTX-2 "Waves roll onto a beach at sunset." beach.mp4

LTX-2 and its models must be installed as its README describes, with the models in models/ltx-2.5.
Set GPUQUEUE_API_KEY first; see docs/sdk.md.
"""

import os
import sys
from pathlib import Path

from gpuqueue import GPUQueue

VRAM_GB = 24
"""An assumption, not a measurement. Look at the real use in the dashboard and adjust it."""

directory, prompt, output = Path(sys.argv[1]).resolve(), sys.argv[2], Path(sys.argv[3]).resolve()
models = directory / os.environ.get("LTX_MODELS", "models/ltx-2.5")
files = {
    "--transformer-path": "diffusion_models/ltx-2.5-22b-distilled-transformer-bf16.safetensors",
    "--text-encoder-path": "text_encoders/gemma4-12b-with-proj-ltx-2.5-bf16.safetensors",
    "--video-vae-path": "vae/ltx-2.5-video-vae-bf16.safetensors",
    "--audio-vae-path": "vae/ltx-2.5-audio-vae-bf16.safetensors",
    "--spatial-upsampler-path": (
        "latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors"
    ),
}
command: list[str | Path] = [directory / ".venv/bin/python", "-m", "ltx_pipelines.distilled"]
for option, name in files.items():
    if not (models / name).is_file():
        sys.exit(f"Missing model: {models / name}")
    command += [option, models / name]
command += ["--quantization", "fp8-cast", "--offload", "cpu"]  # Slower, but needs less memory.
command += ["--num-frames", "121", "--prompt", prompt, "--output-path", output]

with GPUQueue() as queue:
    job = queue.submit(
        command, name=output.stem, working_dir=directory, vram_gb=VRAM_GB, timeout_seconds=7200
    )
    print(job.id)
