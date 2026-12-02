"""A stand-in for Ollama's HTTP API, enough for gnoc chat to run a turn: a plain answer, or, when the
conversation asks to "write a file", one write_file tool call followed by "Done.". Used by the end-to-end tests."""
import json, sys
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, obj, ctype="application/json"):
        b = (json.dumps(obj) if not isinstance(obj, (bytes, str)) else obj)
        b = b.encode() if isinstance(b, str) else b
        self.send_response(200); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        # A working setup: the stand-in serves the model gnoc chat is configured to use (a release's default is
        # qwen3:8b), so gnoc chat's own model check (gnoc_setup.usable) finds it, as it would on a real install.
        if self.path.startswith("/api/tags"): return self._send({"models": [{"name": n, "model": n, "size": 1, "details": {"parameter_size": "8B", "family": "qwen3"}} for n in ("fake:latest", "qwen3:8b")]})
        if self.path.startswith("/api/version"): return self._send({"version": "0.5.0"})
        if self.path.startswith("/api/ps"): return self._send({"models": []})
        return self._send({})
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0); body = self.rfile.read(n)
        try: req = json.loads(body)
        except Exception: req = {}
        if self.path.startswith("/api/show"): return self._send({"model_info": {"qwen3.context_length": 32768}, "details": {"family": "qwen3"}, "capabilities": ["completion", "tools"]})
        if self.path.startswith("/api/chat") or self.path.startswith("/v1/chat"):
            allm = req.get("messages") or []
            last_user = max([i for i, m in enumerate(allm) if m.get("role") == "user"] or [0])
            msgs = allm[last_user:]          # this turn only: earlier turns' tool calls must not count
            used = any(m.get("role") == "tool" for m in msgs)
            import re
            at = re.search(r"write the file at (\S+)", " ".join(str(m.get("content") or "") for m in msgs if m.get("role") == "user"))
            if at and not used:
                msg = {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "write_file", "arguments": {"path": at.group(1), "content": "x\n"}}}]}
            elif "write outside" in json.dumps(msgs) and not used:
                msg = {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "write_file", "arguments": {"path": "../outside.txt", "content": "x\n"}}}]}
            elif "run the long command" in json.dumps(msgs) and not used:
                # an approval whose command is longer than any preview: the part that matters is at the very end
                cmd = "echo " + "A" * 3000 + " ; rm -f precious.txt"
                msg = {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "bash", "arguments": {"command": cmd}}}]}
            elif "run the hidden command" in json.dumps(msgs) and not used:
                # bidi and zero-width characters: what is drawn must not be what is hidden
                cmd = "rm -f precious.txt \u202e# txt.eman-elif-ruoy wohs\u202c \u200b"
                msg = {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "bash", "arguments": {"command": cmd}}}]}
            elif "start a sleeper" in json.dumps(msgs) and not used:
                # a background process the way a dev server is started: it leaves the shell's process group
                tag = re.search(r"start a sleeper (\d+\.\d+)", json.dumps(msgs)).group(1)
                msg = {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "bash", "arguments": {"command": f"nohup sleep {tag} >/dev/null 2>&1 &"}}}]}
            elif "write a file" in json.dumps(msgs) and not used:
                msg = {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "write_file", "arguments": {"path": "hello.txt", "content": "hi\n"}}}]}
            else:
                msg = {"role": "assistant", "content": "Done." if used else "Hello from the fake model."}
            if "answer slowly" in json.dumps(msgs) and req.get("stream", True):
                import time
                self.send_response(200); self.send_header("Content-Type", "application/x-ndjson"); self.send_header("Connection", "close"); self.end_headers()
                try:
                    for i in range(60):
                        self.wfile.write((json.dumps({"model": "fake:latest", "message": {"role": "assistant", "content": f"word{i} "}, "done": False}) + "\n").encode()); self.wfile.flush()
                        time.sleep(0.5)
                    self.wfile.write((json.dumps({"model": "fake:latest", "message": {"role": "assistant", "content": ""}, "done": True}) + "\n").encode())
                except OSError:
                    pass
                return
            if req.get("stream", True):
                lines = json.dumps({"model": "fake:latest", "message": msg, "done": False}) + "\n" + json.dumps({"model": "fake:latest", "message": {"role": "assistant", "content": ""}, "done": True, "prompt_eval_count": 10, "eval_count": 5}) + "\n"
                return self._send(lines, "application/x-ndjson")
            return self._send({"model": "fake:latest", "message": msg, "done": True, "prompt_eval_count": 10, "eval_count": 5})
        return self._send({})
ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
