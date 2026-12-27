"""The same training as train.py, with progress in the dashboard and a memory limit.

    gpuqueue submit --vram 2 -- /path/to/venv/bin/python train_with_helpers.py

The environment needs torch and gpuqueue.
"""

import torch

from gpuqueue.integrations.job import track
from gpuqueue.integrations.pytorch import limit_memory, suggest_vram_gb

print(f"PyTorch may use {limit_memory() or 'any number of'} MB", flush=True)
device = "cuda" if torch.cuda.is_available() else "cpu"

torch.manual_seed(0)
x = torch.randn(4096, 32, device=device)
y = (x @ torch.randn(32, 1, device=device)).tanh()
model = torch.nn.Sequential(torch.nn.Linear(32, 256), torch.nn.ReLU(), torch.nn.Linear(256, 1)).to(
    device
)
optimizer = torch.optim.Adam(model.parameters(), lr=3e-3)

for _ in track(range(3000)):
    loss = torch.nn.functional.mse_loss(model(x), y)
    optimizer.zero_grad()
    loss.backward()
    optimizer.step()
print(f"Final loss: {loss.item():.4f}")
if (gigabytes := suggest_vram_gb()) is not None:
    print(f"Next time, --vram {gigabytes} should be enough.")
