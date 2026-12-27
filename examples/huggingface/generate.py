"""Generate text for each line of a file with a Hugging Face model.

    gpuqueue submit --vram 8 --env HF_HOME -- /path/to/venv/bin/python generate.py \
        Qwen/Qwen3-0.6B prompts.txt answers.jsonl

The environment needs torch, transformers, accelerate, and gpuqueue. Without GPUQueue around it,
the script does the same, only without progress and limit.
"""

import json
import sys
from pathlib import Path

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from gpuqueue.integrations.job import track
from gpuqueue.integrations.pytorch import limit_memory, suggest_vram_gb

model_name, prompts_file, answers_file = sys.argv[1:]
limit_memory()  # Fail here rather than take memory that other jobs were promised.

device = "cuda" if torch.cuda.is_available() else "cpu"
tokenizer = AutoTokenizer.from_pretrained(model_name)
model = AutoModelForCausalLM.from_pretrained(model_name, dtype="auto").to(device)

prompts = [line for line in Path(prompts_file).read_text().splitlines() if line.strip()]
with Path(answers_file).open("w") as answers:
    for prompt in track(prompts, name="Prompt"):
        inputs = tokenizer(prompt, return_tensors="pt").to(device)
        output = model.generate(**inputs, max_new_tokens=100)
        text = tokenizer.decode(output[0, inputs["input_ids"].shape[1] :], skip_special_tokens=True)
        answers.write(json.dumps({"prompt": prompt, "answer": text}) + "\n")
        answers.flush()

if (gigabytes := suggest_vram_gb()) is not None:
    print(f"Next time, --vram {gigabytes} should be enough for prompts like these.")
