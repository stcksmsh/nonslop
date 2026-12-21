"""A canned Anthropic Messages API, so the whole pipeline runs without a model or a key.

It answers by counting the tool results already in the conversation: first the shell
commands below, one per turn, then a closing sentence. The entry file it writes solves
nothing; only the plumbing is under test.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

USAGE = {"input_tokens": 1000, "output_tokens": 100, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}


def commands(entry: str, commit: bool) -> list[str]:
    steps = [f"echo \"print('canned')\" >> {entry}.py", "touch requirements.txt"]
    if commit:
        steps += [f"git add {entry}.py requirements.txt || true",
                  "git commit -m 'Add the canned step' -m 'So the work has a commit.' || true",
                  "git push origin HEAD || true"]
    return steps


def next_block(body: dict, steps: list[str]) -> dict:
    """The content block that answers this request."""
    done = sum(1 for message in body.get("messages", []) if isinstance(message.get("content"), list)
               for block in message["content"] if block.get("type") == "tool_result")
    has_shell = any(tool.get("name") == "Bash" for tool in body.get("tools", []))
    if has_shell and done < len(steps):
        return {"type": "tool_use", "id": f"toolu_{time.time_ns()}", "name": "Bash",
                "input": {"command": steps[done], "description": "canned step"}}
    return {"type": "text", "text": "Done."}


def events(message: dict, block: dict) -> list[tuple[str, dict]]:
    if block["type"] == "tool_use":
        start = {**block, "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
    else:
        start = {"type": "text", "text": ""}
        delta = {"type": "text_delta", "text": block["text"]}
    opening = {**message, "content": [], "stop_reason": None}
    return [
        ("message_start", {"message": opening}),
        ("content_block_start", {"index": 0, "content_block": start}),
        ("content_block_delta", {"index": 0, "delta": delta}),
        ("content_block_stop", {"index": 0}),
        ("message_delta", {"delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
                           "usage": {"output_tokens": USAGE["output_tokens"]}}),
        ("message_stop", {}),
    ]


class Stub(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, entry: str, commit: bool = True, delay: float = 0.0, port: int = 0):
        super().__init__(("127.0.0.1", port), Handler)
        self.steps = commands(entry, commit)
        self.delay = delay

    def __enter__(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.shutdown()
        self.server_close()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, content_type: str, data: bytes):
        self.send_response(200)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply("application/json", b"{}")

    do_HEAD = do_GET

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        path = self.path.split("?")[0]
        if path.endswith("/count_tokens"):
            return self.reply("application/json", b'{"input_tokens": 1000}')
        if not path.endswith("/v1/messages"):
            return self.reply("application/json", b"{}")
        time.sleep(self.server.delay)
        block = next_block(body, self.server.steps)
        message = {"id": f"msg_{time.time_ns()}", "type": "message", "role": "assistant", "model": body.get("model"),
                   "content": [block], "stop_sequence": None, "usage": USAGE,
                   "stop_reason": "tool_use" if block["type"] == "tool_use" else "end_turn"}
        if not body.get("stream"):
            return self.reply("application/json", json.dumps(message).encode())
        text = "".join(f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n"
                       for name, data in events(message, block))
        self.reply("text/event-stream", text.encode())
