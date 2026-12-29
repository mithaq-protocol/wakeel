"""Wakeel v2: multi-agent, approval queue, export, trust chart, filters, HTTP."""
import csv, io, json, os, socket, subprocess, sys, time, unittest, urllib.request
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from wakeel.core import Wakeel

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

class V2(unittest.TestCase):
    def setUp(self):
        self.w = Wakeel()
        self.a = self.w.create_passport("محمد", "جبّار", ["بحث"])
        self.b = self.w.create_passport("محمد", "مساعد السفر", ["حجز"])
        self.other = self.w.create_passport("سارة", "وكيلها", [])
        for p, cap in ((self.a, 500), (self.b, 200)):
            self.w.set_mandate(p["id"], cap, ["تسوق", "سفر"], 30, 100)

    # --- multi-agent ---
    def test_many_passports_per_owner(self):
        self.assertEqual([p["agent_name"] for p in self.w.list_passports("محمد")],
                         ["جبّار", "مساعد السفر"])
        self.assertEqual(len(self.w.list_passports()), 3)
        fleet = self.w.owner_agents("محمد")
        self.assertEqual(fleet["agents_total"], 2)
        self.assertTrue(all(a["mandate"] for a in fleet["agents"]))
        self.assertEqual(self.w.state()["owners"], 2)

    def test_mandate_history_newest_active(self):
        self.w.set_mandate(self.a["id"], 900, ["تسوق"], 10, 50)
        hist = self.w.list_mandates(self.a["id"])
        self.assertEqual([m["budget_cap"] for m in hist], [900, 500])
        self.assertEqual(self.w.get_mandate(self.a["id"])["budget_cap"], 900)
        self.assertEqual(len(self.w.list_mandates(owner="محمد")), 3)
        # other agent's mandate untouched
        self.assertEqual(self.w.get_mandate(self.b["id"])["budget_cap"], 200)

    def test_agents_isolated_trust_and_tasks(self):
        t = self.w.propose_task(self.a["id"], "حجز", "سفر", 50, "شركة")
        self.w.decide_task(t["id"], True)
        self.assertEqual(self.w.trust_score(self.a["id"])["score"], 100)
        self.assertIsNone(self.w.trust_score(self.b["id"])["score"])
        self.assertEqual(self.w.list_tasks(passport_id=self.b["id"]), [])

    # --- approval queue ---
    def test_queue_oldest_first_owner_wide(self):
        t1 = self.w.propose_task(self.b["id"], "أولى", "سفر", 150, "شركة")
        t2 = self.w.propose_task(self.a["id"], "ثانية", "تسوق", 20, "متجر")
        self.w.propose_task(self.a["id"], "محظورة", "تسوق", 9999, "متجر")
        q = self.w.approval_queue(owner="محمد")
        self.assertEqual([t["id"] for t in q["queue"]], [t1["id"], t2["id"]])
        self.assertEqual(q["pending"], 2)
        self.assertEqual(q["over_threshold"], 1)  # 150 > threshold 100
        self.assertEqual(q["queue"][0]["agent_name"], "مساعد السفر")
        self.assertIn("waiting_seconds", q["queue"][0])
        self.assertEqual(self.w.approval_queue(passport_id=self.a["id"])["pending"], 1)

    def test_bulk_decide_reports_bad_ids(self):
        ids = [self.w.propose_task(self.a["id"], f"م{i}", "تسوق", 10, "متجر")["id"]
               for i in range(3)]
        r = self.w.decide_many(ids + ["tsk_missing"], True)
        self.assertEqual((r["decided_total"], r["errors_total"]), (3, 1))
        self.assertEqual(self.w.approval_queue(owner="محمد")["pending"], 0)
        self.assertEqual(len(self.w.list_receipts(self.a["id"])), 3)
        self.assertTrue(self.w.verify_chain(self.a["id"])["valid"])

    # --- receipts export ---
    def _seed_receipts(self):
        for title, amt, ok in (("حجز, فندق", 50, True), ("شراء", 30, False)):
            t = self.w.propose_task(self.a["id"], title, "سفر", amt, "شركة")
            self.w.decide_task(t["id"], ok)
        t = self.w.propose_task(self.b["id"], "تذكرة", "سفر", 80, "شركة")
        self.w.decide_task(t["id"], True)

    def test_export_csv_parses(self):
        self._seed_receipts()
        rows = list(csv.DictReader(io.StringIO(
            self.w.export_receipts(passport_id=self.a["id"], fmt="csv"))))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["agent_name"], "جبّار")
        self.assertEqual(len(rows[0]["receipt_hash"]), 64)
        owner_rows = list(csv.DictReader(io.StringIO(
            self.w.export_receipts(owner="محمد", fmt="csv"))))
        self.assertEqual(len(owner_rows), 3)  # both agents

    def test_export_json_and_empty_honest(self):
        self._seed_receipts()
        d = json.loads(self.w.export_receipts(owner="محمد", fmt="json"))
        self.assertEqual(d["count"], 3)
        self.assertTrue(all(c["valid"] for c in d["chains"].values()))
        empty = json.loads(Wakeel().export_receipts(fmt="json"))
        self.assertEqual((empty["count"], empty["receipts"]), (0, []))
        self.assertEqual(len(Wakeel().export_receipts(fmt="csv").strip().splitlines()), 1)
        with self.assertRaises(ValueError):
            self.w.export_receipts(fmt="xml")

    # --- trust history / chart data ---
    def test_trust_history_cumulative(self):
        self.assertEqual(self.w.trust_history(self.a["id"])["points"], [])
        self.assertIsNone(self.w.trust_history(self.a["id"])["current"]["score"])
        for outcome in ("completed", "completed", "failed", "completed"):
            t = self.w.propose_task(self.a["id"], "مهمة", "تسوق", 10, "متجر")
            self.w.decide_task(t["id"], True, outcome=outcome)
        # rejection is not evidence: no extra point
        t = self.w.propose_task(self.a["id"], "مرفوضة", "تسوق", 10, "متجر")
        self.w.decide_task(t["id"], False)
        h = self.w.trust_history(self.a["id"])
        self.assertEqual([p["score"] for p in h["points"]], [100, 100, 67, 75])
        self.assertEqual((h["min_score"], h["max_score"]), (67, 100))
        self.assertEqual(h["current"]["score"], 75)

    # --- task history filters ---
    def test_task_filters(self):
        self.w.propose_task(self.a["id"], "حجز فندق", "سفر", 80, "فندق النور")
        self.w.propose_task(self.a["id"], "شراء حذاء", "تسوق", 40, "متجر")
        big = self.w.propose_task(self.a["id"], "شراء سيارة", "تسوق", 9999, "معرض")
        self.w.propose_task(self.b["id"], "حجز طيران", "سفر", 120, "شركة")
        w = self.w
        self.assertEqual(len(w.list_tasks(owner="محمد")), 4)
        self.assertEqual(len(w.list_tasks(category="سفر")), 2)
        self.assertEqual(len(w.list_tasks(q="حجز")), 2)
        self.assertEqual(len(w.list_tasks(q="النور")), 1)  # counterparty search
        self.assertEqual(len(w.list_tasks(min_amount=50, max_amount=200)), 2)
        self.assertEqual([t["id"] for t in w.list_tasks(status="blocked")], [big["id"]])
        self.assertEqual(len(w.list_tasks(decision="block")), 1)
        amounts = [t["amount"] for t in w.list_tasks(sort="amount_asc")]
        self.assertEqual(amounts, sorted(amounts))
        self.assertEqual(len(w.list_tasks(limit=2)), 2)
        self.assertEqual(len(w.list_tasks(limit=2, offset=3)), 1)
        now = int(time.time())
        self.assertEqual(len(w.list_tasks(since=now - 60, until=now + 60)), 4)
        self.assertEqual(w.list_tasks(until=now - 3600), [])
        with self.assertRaises(ValueError): w.list_tasks(status="bogus")
        with self.assertRaises(ValueError): w.list_tasks(sort="bogus")

    def test_state_v2(self):
        s = self.w.state()
        self.assertEqual(s["version"], "2.0.0")
        self.assertEqual(s["pending_approval"], 0)

class HttpV2(unittest.TestCase):
    """Render start command shape: python3 -m wakeel.server --port $PORT"""
    @classmethod
    def setUpClass(cls):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); cls.port = s.getsockname()[1]; s.close()
        env = {**os.environ, "WAKEEL_DB": os.path.join(ROOT, "tests", "_tmp_http.db")}
        if os.path.exists(env["WAKEEL_DB"]): os.remove(env["WAKEEL_DB"])
        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "wakeel.server", "--port", str(cls.port)],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.base = f"http://127.0.0.1:{cls.port}"
        for _ in range(50):
            try:
                cls.get("/health"); return
            except Exception: time.sleep(0.1)
        raise RuntimeError("server did not start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate(); cls.proc.wait(timeout=5)
        p = os.path.join(ROOT, "tests", "_tmp_http.db")
        if os.path.exists(p): os.remove(p)

    @classmethod
    def get(cls, path):
        with urllib.request.urlopen(cls.base + path, timeout=5) as r:
            return r.status, r.headers, r.read().decode()
    @classmethod
    def post(cls, path, body):
        req = urllib.request.Request(cls.base + path, method="POST",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())

    def test_http_flow(self):
        _, _, health = self.get("/health")
        self.assertEqual(json.loads(health)["version"], "2.0.0")
        _, _, home = self.get("/")
        self.assertIn("Approval Queue", home); self.assertIn("chart", home)
        p = self.post("/api/passport", {"owner": "محمد", "agent_name": "جبّار",
                                        "capabilities": ["بحث"]})
        p2 = self.post("/api/passport", {"owner": "محمد", "agent_name": "ثانٍ",
                                         "capabilities": []})
        for pid in (p["id"], p2["id"]):
            self.post("/api/mandate", {"passport_id": pid, "budget_cap": 500,
                      "categories": ["سفر"], "deadline_days": 30,
                      "approval_threshold": 100})
        _, _, agents = self.get("/api/agents?owner=" + urllib.request.quote("محمد"))
        self.assertEqual(json.loads(agents)["agents_total"], 2)
        t = self.post("/api/tasks", {"passport_id": p["id"], "title": "حجز",
                      "category": "سفر", "amount": 50, "counterparty": "شركة"})
        _, _, q = self.get("/api/approvals?passport_id=" + p["id"])
        self.assertEqual(json.loads(q)["pending"], 1)
        _, _, filtered = self.get(f"/api/tasks?passport_id={p['id']}"
                                  "&status=pending_approval&min_amount=10")
        self.assertEqual(len(json.loads(filtered)), 1)
        r = self.post("/api/tasks/decide-bulk", {"task_ids": [t["id"]], "approve": True})
        self.assertEqual(r["decided_total"], 1)
        _, headers, csv_body = self.get(
            f"/api/receipts/export?format=csv&passport_id={p['id']}")
        self.assertIn("text/csv", headers["Content-Type"])
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertEqual(len(csv_body.strip().splitlines()), 2)
        _, _, hist = self.get("/api/trust/history?passport_id=" + p["id"])
        self.assertEqual(json.loads(hist)["points"][0]["score"], 100)

if __name__ == "__main__": unittest.main()
