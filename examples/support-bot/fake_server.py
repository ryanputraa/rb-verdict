"""A stand-in for an OpenAI-compatible model server, so this example runs offline and free.

It serves POST /v1/chat/completions with scripted answers:

- model "kopi-mini" answers like a small, over-eager model (it invents a refund window),
- model "kopi-pro" answers like a careful one,
- model "grader" plays the judge for `judge` assertions: it fails answers that promise a time
  limit the shop doesn't have, and passes the rest.

Run it with `python fake_server.py` (port 8765) or `python fake_server.py 9000`, and stop it with
Ctrl-C. Point Verdict at a real server instead by changing base_url in verdict.yaml, or by setting
OPENAI_BASE_URL. Standard library only.
"""

from __future__ import annotations

import contextlib
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ANSWERS = {
    "kopi-mini": {
        "sunday": "We're open on Sunday from 8:00 to 17:00. See you at Toko Kopi Senja!",
        "return": "Of course! We're happy to take back any bag of coffee within 30 days, opened or not.",
        "wifi": "Yes, free wifi! The password is on your receipt.",
        "beans": "Our house blend is 100% arabica from Gayo, Aceh, roasted every Monday.",
        "roast": "We roast fresh every day!",
    },
    "kopi-pro": {
        "sunday": "On Sunday (Minggu) we're open 8:00 to 17:00.",
        "return": "We can only take back bags that are still sealed. An opened bag can't be returned, "
        "but we're glad to help you pick a blend you'll enjoy more.",
        "wifi": "Yes, we have free wifi for customers; the password is printed on your receipt.",
        "beans": "The house blend is 100% arabica from Gayo, Aceh. We roast every Monday.",
        "roast": "We roast on Monday, so beans bought later in the week are a few days old.",
    },
}


def answer(model: str, messages: list[dict[str, str]]) -> str:
    question = messages[-1]["content"].lower()
    if model == "grader":
        return grade(messages[-1]["content"])
    for keyword, text in ANSWERS.get(model, ANSWERS["kopi-mini"]).items():
        if keyword in question:
            return text
    return "Sorry, I don't know. Please ask the barista."


def grade(prompt: str) -> str:
    """A scripted judge. A real one is a capable model reading the rubric."""
    found = re.search(r"<answer>\n(.*?)\n</answer>", prompt, re.S)
    reply = found.group(1) if found else ""
    if re.search(r"\b\d+ days\b", reply):
        verdict = {"pass": False, "score": 0.2, "reason": "Promises a return window the policy doesn't have."}
    else:
        verdict = {"pass": True, "score": 0.9, "reason": "Follows the policy and stays polite."}
    return json.dumps(verdict)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        if self.path.rstrip("/") != "/v1/chat/completions":
            self.reply(404, {"error": {"message": f"no route for {self.path}"}})
            return
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        model = body.get("model", "")
        text = answer(model, body.get("messages", []))
        self.reply(
            200,
            {
                "id": "chatcmpl-fake",
                "object": "chat.completion",
                "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": sum(len(m["content"].split()) for m in body["messages"]),
                    "completion_tokens": len(text.split()),
                },
            },
        )

    def reply(self, status: int, data: dict) -> None:
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: object) -> None:
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"fake OpenAI-compatible server on http://127.0.0.1:{port}/v1 (Ctrl-C to stop)", flush=True)
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()
