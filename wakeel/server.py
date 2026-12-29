"""Wakeel HTTP server (stdlib). python3 -m wakeel.server [--port 8091]"""
import argparse, json, os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from .core import Wakeel, ask_brain

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = Wakeel(os.environ.get("WAKEEL_DB", os.path.join(ROOT, "wakeel.db")))

class H(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def _body(self):
        n = min(int(self.headers.get("Content-Length") or 0), 65536)
        return json.loads(self.rfile.read(n) or b"{}")
    def do_GET(self):
        u = urlparse(self.path); q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/":
                b = open(os.path.join(ROOT, "dashboard", "index.html"), "rb").read()
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
            elif u.path == "/health": self._json({"status": "ok", "name": "Wakeel", **APP.state()})
            elif u.path == "/api/state": self._json(APP.state())
            elif u.path == "/api/tasks": self._json(APP.list_tasks(q.get("passport_id"), q.get("status")))
            elif u.path == "/api/trust":
                pid = q.get("passport_id", "")
                self._json({"trust": APP.trust_score(pid), "receipts": APP.list_receipts(pid),
                            "chain": APP.verify_chain(pid)})
            else: self._json({"error": "not found"}, 404)
        except Exception as e: self._json({"error": str(e)}, 400)
    def do_POST(self):
        try:
            b = self._body()
            if self.path == "/api/passport":
                self._json(APP.create_passport(b.get("owner"), b.get("agent_name"), b.get("capabilities")))
            elif self.path == "/api/mandate":
                self._json(APP.set_mandate(b["passport_id"], b["budget_cap"], b.get("categories"),
                           b.get("deadline_days", 30), b.get("approval_threshold", 0), b.get("trust_floor", 0)))
            elif self.path == "/api/tasks":
                self._json(APP.propose_task(b["passport_id"], b["title"], b.get("category", ""),
                           b.get("amount", 0), b.get("counterparty", "")))
            elif self.path == "/api/tasks/decide":
                self._json(APP.decide_task(b["task_id"], bool(b.get("approve")), b.get("outcome", "completed")))
            elif self.path == "/api/risk-check":
                self._json(APP.risk_check(b["passport_id"], b.get("category", ""),
                           b.get("amount", 0), b.get("counterparty", "")))
            elif self.path == "/api/ask": self._json(ask_brain(b.get("prompt", "")))
            else: self._json({"error": "not found"}, 404)
        except Exception as e: self._json({"error": str(e)}, 400)
    def log_message(self, *a): pass

def main():
    p = argparse.ArgumentParser(); p.add_argument("--port", type=int,
        default=int(os.environ.get("PORT", "8091"))); a = p.parse_args()
    print(f"Wakeel وكيلك on http://0.0.0.0:{a.port}")
    ThreadingHTTPServer(("0.0.0.0", a.port), H).serve_forever()

if __name__ == "__main__": main()
