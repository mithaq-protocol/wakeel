"""Wakeel HTTP server v2 (stdlib). python3 -m wakeel.server [--port 8091]

Render: startCommand `python3 -m wakeel.server --port $PORT` (render.yaml).
"""
import argparse, json, os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from .core import Wakeel, ask_brain, VERSION

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = Wakeel(os.environ.get("WAKEEL_DB", os.path.join(ROOT, "wakeel.db")))

def _num(q, key, cast=float):
    v = q.get(key)
    return cast(v) if v not in (None, "") else None

class H(BaseHTTPRequestHandler):
    def _send(self, b, ctype, code=200, extra=None):
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(b)
    def _json(self, obj, code=200):
        self._send(json.dumps(obj, ensure_ascii=False).encode(),
                   "application/json; charset=utf-8", code)
    def _body(self):
        n = min(int(self.headers.get("Content-Length") or 0), 65536)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        u = urlparse(self.path); q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/":
                b = open(os.path.join(ROOT, "dashboard", "index.html"), "rb").read()
                self._send(b, "text/html; charset=utf-8")
            elif u.path == "/health":
                self._json({"status": "ok", "name": "Wakeel", **APP.state()})
            elif u.path == "/api/state": self._json(APP.state())
            # multi-agent
            elif u.path == "/api/passports":
                self._json(APP.list_passports(q.get("owner") or None))
            elif u.path == "/api/agents":  # one owner's fleet + summaries
                self._json(APP.owner_agents(q.get("owner", "")))
            elif u.path == "/api/mandates":
                self._json(APP.list_mandates(q.get("passport_id") or None,
                                             q.get("owner") or None))
            # approval queue (pending only, oldest first)
            elif u.path == "/api/approvals":
                self._json(APP.approval_queue(q.get("passport_id") or None,
                                              q.get("owner") or None))
            # task history with filters
            elif u.path == "/api/tasks":
                self._json(APP.list_tasks(
                    passport_id=q.get("passport_id") or None,
                    status=q.get("status") or None,
                    owner=q.get("owner") or None,
                    category=q.get("category") or None,
                    q=q.get("q") or None,
                    decision=q.get("decision") or None,
                    min_amount=_num(q, "min_amount"), max_amount=_num(q, "max_amount"),
                    since=_num(q, "since", int), until=_num(q, "until", int),
                    sort=q.get("sort") or "created_desc",
                    limit=_num(q, "limit", int), offset=_num(q, "offset", int) or 0))
            # trust + chart data
            elif u.path == "/api/trust":
                pid = q.get("passport_id", "")
                self._json({"trust": APP.trust_score(pid),
                            "history": APP.trust_history(pid),
                            "receipts": APP.list_receipts(pid),
                            "chain": APP.verify_chain(pid)})
            elif u.path == "/api/trust/history":
                self._json(APP.trust_history(q.get("passport_id", "")))
            # receipts export (download)
            elif u.path == "/api/receipts/export":
                fmt = (q.get("format") or "json").lower()
                data = APP.export_receipts(q.get("passport_id") or None,
                                           q.get("owner") or None, fmt)
                ctype = ("text/csv; charset=utf-8" if fmt == "csv"
                         else "application/json; charset=utf-8")
                self._send(data.encode(), ctype, extra={
                    "Content-Disposition":
                        f'attachment; filename="wakeel-receipts.{fmt}"'})
            elif u.path == "/api/receipts":
                self._json(APP.list_receipts(q.get("passport_id") or None,
                                             q.get("owner") or None))
            else: self._json({"error": "not found"}, 404)
        except Exception as e: self._json({"error": str(e)}, 400)

    def do_POST(self):
        try:
            b = self._body()
            if self.path == "/api/passport":
                self._json(APP.create_passport(b.get("owner"), b.get("agent_name"),
                                               b.get("capabilities")))
            elif self.path == "/api/mandate":
                self._json(APP.set_mandate(b["passport_id"], b["budget_cap"],
                           b.get("categories"), b.get("deadline_days", 30),
                           b.get("approval_threshold", 0), b.get("trust_floor", 0)))
            elif self.path == "/api/tasks":
                self._json(APP.propose_task(b["passport_id"], b["title"],
                           b.get("category", ""), b.get("amount", 0),
                           b.get("counterparty", "")))
            elif self.path == "/api/tasks/decide":
                self._json(APP.decide_task(b["task_id"], bool(b.get("approve")),
                                           b.get("outcome", "completed")))
            elif self.path == "/api/tasks/decide-bulk":
                self._json(APP.decide_many(b.get("task_ids") or [],
                                           bool(b.get("approve")),
                                           b.get("outcome", "completed")))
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
    print(f"Wakeel وكيلك v{VERSION} on http://0.0.0.0:{a.port}")
    ThreadingHTTPServer(("0.0.0.0", a.port), H).serve_forever()

if __name__ == "__main__": main()
