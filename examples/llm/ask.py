"""Send each line of a file to a server with an OpenAI-compatible API. Standard library only.

It is started by ``gpuqueue with-server``, which sets GPUQUEUE_SERVER_URL; see docs/integrations.md.

    python ask.py MODEL prompts.txt
"""

import json
import os
import sys
import urllib.request
from pathlib import Path

model, prompts_file = sys.argv[1:]
url = os.environ["GPUQUEUE_SERVER_URL"] + "/v1/chat/completions"
for prompt in Path(prompts_file).read_text().splitlines():
    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 100}
    request = urllib.request.Request(
        url, json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request) as response:
        answer = json.load(response)["choices"][0]["message"]["content"]
    print(f"> {prompt}\n{answer}\n", flush=True)
