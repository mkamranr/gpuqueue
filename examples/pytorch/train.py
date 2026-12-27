"""An ordinary PyTorch script. It knows nothing about GPUQueue.

    gpuqueue submit --vram 2 -- /path/to/venv/bin/python train.py

``cuda`` is the GPU that GPUQueue assigned, because the job sees no other.
"""

import torch

device = "cuda" if torch.cuda.is_available() else "cpu"
print(f"Training on {torch.cuda.get_device_name() if device == 'cuda' else 'the CPU'}", flush=True)

torch.manual_seed(0)
x = torch.randn(4096, 32, device=device)
y = (x @ torch.randn(32, 1, device=device)).tanh()
model = torch.nn.Sequential(torch.nn.Linear(32, 256), torch.nn.ReLU(), torch.nn.Linear(256, 1)).to(
    device
)
optimizer = torch.optim.Adam(model.parameters(), lr=3e-3)

for step in range(1, 301):
    loss = torch.nn.functional.mse_loss(model(x), y)
    optimizer.zero_grad()
    loss.backward()
    optimizer.step()
    if step % 100 == 0:
        print(f"step {step}: loss {loss.item():.4f}", flush=True)
