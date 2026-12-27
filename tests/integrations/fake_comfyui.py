"""Stands in for ComfyUI's main.py. Its messages are copied from the real one.

It "runs" any workflow of the node types Save, Fail, Crash, and Hang.
"""

import argparse
import http.server
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from websockets.datastructures import Headers
from websockets.http11 import Request, Response
from websockets.sync.server import ServerConnection, serve

parser = argparse.ArgumentParser()
parser.add_argument("--listen")
parser.add_argument("--port", type=int)
parser.add_argument("--output-directory", type=Path)
parser.add_argument("--reserve-vram")
parser.add_argument("--disable-auto-launch", action="store_true")
parser.add_argument("--fail-to-start", action="store_true")
arguments = parser.parse_args()
print("arguments", json.dumps(sys.argv[1:]), flush=True)
if arguments.fail_to_start:
    sys.exit("no module named torch")

sockets: dict[str, ServerConnection] = {}
history: dict[str, Any] = {}


def execute(prompt_id: str, prompt: dict[str, Any], client: str) -> None:
    def send(event: str, **data: Any) -> None:
        sockets[client].send(json.dumps({"type": event, "data": {"prompt_id": prompt_id, **data}}))

    time.sleep(0.2)  # So that it is followed from the start.
    outputs, messages, status = {}, [], "success"
    states: dict[str, Any] = {}
    for node_id, node in prompt.items():
        kind = node["class_type"]
        if kind == "Crash":
            os._exit(3)
        if kind == "Hang":
            time.sleep(60)
        states[node_id] = {"value": 1, "max": 2, "state": "running"}
        send("progress_state", nodes=states)
        if kind == "Fail":
            error = {"node_id": node_id, "node_type": kind, "exception_message": "out of paint\n"}
            messages, status = [["execution_start", {}], ["execution_error", error]], "error"
            break
        states[node_id] = {"value": 2, "max": 2, "state": "finished"}
        name = f"{node['inputs']['name']}.png"
        (arguments.output_directory / name).write_text(json.dumps(node["inputs"]))
        images = [{"filename": name, "subfolder": "", "type": "output"}]
        preview = [{"filename": "p.png", "subfolder": "", "type": "temp"}]
        outputs[node_id] = {"images": images, "previews": preview, "animated": [False]}
    history[prompt_id] = {
        "outputs": outputs,
        "status": {"status_str": status, "completed": status == "success", "messages": messages},
    }
    send("executing", node=None)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_: Any) -> None: ...

    def answer(self, status: int, body: Any) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = body["prompt"]
        for node_id, node in prompt.items():
            if node["class_type"] in ("Unknown", "Partly"):
                problem = {"message": "Value not in list", "details": "ckpt: 'x' not in []"}
                errors = {node_id: {"class_type": node["class_type"], "errors": [problem]}}
                if node["class_type"] == "Partly":
                    self.answer(200, {"prompt_id": "p", "node_errors": errors})
                    return
                error = {"message": "Prompt outputs failed validation", "details": ""}
                self.answer(400, {"error": error, "node_errors": errors})
                return
        prompt_id = f"prompt-{len(history)}"
        threading.Thread(
            target=execute, args=(prompt_id, prompt, body["client_id"]), daemon=True
        ).start()
        self.answer(200, {"prompt_id": prompt_id, "number": 1, "node_errors": {}})


def plain(connection: ServerConnection, request: Request) -> Response | None:
    """Answer GET requests that are not for the socket."""
    if request.path.startswith("/ws"):
        return None
    if request.path == "/system_stats":
        body: Any = {}
    else:
        prompt_id = request.path.removeprefix("/history/")
        body = {prompt_id: history[prompt_id]} if prompt_id in history else {}
    data = json.dumps(body).encode()
    headers = Headers({"Content-Length": str(len(data)), "Connection": "close"})
    return Response(200, "OK", headers, data)


def follow(connection: ServerConnection) -> None:
    assert connection.request
    client = connection.request.path.partition("clientId=")[2]
    sockets[client] = connection
    connection.send(json.dumps({"type": "status", "data": {"sid": client}}))
    connection.send(b"\x00\x00\x00\x01preview")
    connection.wait_closed()


if __name__ == "__main__":
    # The library only reads GET requests, so a small proxy sends each kind to its own server.
    import socket

    posts = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    gets = serve(follow, "127.0.0.1", 0, process_request=plain)
    for server in (posts, gets):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    listener = socket.create_server((arguments.listen, arguments.port))

    def pipe(source: socket.socket, target: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                target.sendall(data)
            target.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    while True:
        incoming, _ = listener.accept()
        first = incoming.recv(65536)
        port = posts.server_address[1] if first[:4] == b"POST" else gets.socket.getsockname()[1]
        outgoing = socket.create_connection(("127.0.0.1", port))
        outgoing.sendall(first)
        for pair in ((incoming, outgoing), (outgoing, incoming)):
            threading.Thread(target=pipe, args=pair, daemon=True).start()
