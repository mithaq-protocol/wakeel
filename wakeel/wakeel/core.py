"""Wakeel core: passport, mandate, tasks, receipts, trust, Mithaq risk-check.

Honesty rules: starts empty, no fake users/money. Amounts are mandate
limits in abstract units until a real payment rail is connected.
Trust Score is evidence-only: null until signed receipts exist.
"""
import hashlib, json, os, sqlite3, time, urllib.request, uuid

def _id(p): return p + "_" + uuid.uuid4().hex[:16]
def _now(): return int(time.time())
def sha(obj): return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

SCHEMA = """
CREATE TABLE IF NOT EXISTS passports(id TEXT PRIMARY KEY, owner TEXT, agent_name TEXT,
  capabilities TEXT, created INTEGER, passport_hash TEXT);
CREATE TABLE IF NOT EXISTS mandates(id TEXT PRIMARY KEY, passport_id TEXT, budget_cap REAL,
  categories TEXT, deadline INTEGER, approval_threshold REAL, trust_floor REAL, created INTEGER);
CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, passport_id TEXT, title TEXT, category TEXT,
  amount REAL, counterparty TEXT, status TEXT, risk TEXT, created INTEGER, decided INTEGER);
CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY, task_id TEXT, passport_id TEXT,
  outcome TEXT, amount REAL, receipt_hash TEXT, prev_hash TEXT, created INTEGER);
"""

class Wakeel:
    def __init__(self, db=":memory:"):
        self.db = sqlite3.connect(db, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA); self.db.commit()

    # --- passport ---
    def create_passport(self, owner, agent_name, capabilities):
        if not owner or not agent_name: raise ValueError("owner and agent_name required")
        caps = [c.strip() for c in (capabilities or []) if str(c).strip()]
        pid, ts = _id("wkl"), _now()
        h = sha({"id": pid, "owner": owner, "agent": agent_name, "caps": caps, "ts": ts})
        self.db.execute("INSERT INTO passports VALUES (?,?,?,?,?,?)",
                        (pid, owner, agent_name, json.dumps(caps, ensure_ascii=False), ts, h))
        self.db.commit()
        return {"id": pid, "owner": owner, "agent_name": agent_name, "capabilities": caps,
                "passport_hash": h, "created": ts}

    def get_passport(self, pid):
        r = self.db.execute("SELECT * FROM passports WHERE id=?", (pid,)).fetchone()
        if not r: return None
        d = dict(r); d["capabilities"] = json.loads(d["capabilities"]); return d

    # --- mandate ---
    def set_mandate(self, passport_id, budget_cap, categories, deadline_days,
                    approval_threshold, trust_floor=0):
        if not self.get_passport(passport_id): raise ValueError("passport not found")
        if float(budget_cap) < 0 or float(approval_threshold) < 0: raise ValueError("negative limit")
        mid, ts = _id("mnd"), _now()
        deadline = ts + int(deadline_days) * 86400
        self.db.execute("INSERT INTO mandates VALUES (?,?,?,?,?,?,?,?)",
                        (mid, passport_id, float(budget_cap),
                         json.dumps(categories or [], ensure_ascii=False), deadline,
                         float(approval_threshold), float(trust_floor or 0), ts))
        self.db.commit()
        return self.get_mandate(passport_id)

    def get_mandate(self, passport_id):
        r = self.db.execute("SELECT * FROM mandates WHERE passport_id=? ORDER BY created DESC",
                            (passport_id,)).fetchone()
        if not r: return None
        d = dict(r); d["categories"] = json.loads(d["categories"])
        d["expired"] = _now() > d["deadline"]; return d

    # --- Mithaq risk-check (local rules, same hard blocks as Mithaq Verify) ---
    def risk_check(self, passport_id, category, amount, counterparty):
        m = self.get_mandate(passport_id)
        reasons, score = [], 0
        if not m:
            return {"decision": "block", "risk_score": 100, "reasons": ["لا تفويض (mandate) للوكيل"],
                    "source": "mithaq-local-rules"}
        amount = float(amount or 0)
        if amount > m["budget_cap"]: reasons.append("تجاوز سقف التفويض"); score += 60
        if m["expired"]: reasons.append("التفويض منتهٍ"); score += 60
        if m["categories"] and category not in m["categories"]:
            reasons.append("فئة غير مسموحة في التفويض"); score += 50
        p = self.get_passport(passport_id)
        if counterparty and p and counterparty.strip().lower() in (p["owner"].lower(), p["agent_name"].lower()):
            reasons.append("تعامل مع النفس ممنوع"); score += 80
        ts = self.trust_score(passport_id)["score"]
        if ts is None: reasons.append("لا دليل ثقة بعد (Trust Score = null)"); score += 35
        elif ts < m["trust_floor"]: reasons.append("الثقة تحت الحد الأدنى للتفويض"); score += 50
        if amount > m["approval_threshold"]:
            reasons.append("فوق حد الموافقة — يحتاج إذن المالك"); score += 20
        score = min(score, 100)
        decision = "block" if score >= 60 else "review" if score >= 20 else "allow"
        return {"decision": decision, "risk_score": score, "reasons": reasons,
                "source": "mithaq-local-rules"}

    # --- tasks: agent proposes, owner decides ---
    def propose_task(self, passport_id, title, category, amount, counterparty=""):
        if not self.get_passport(passport_id): raise ValueError("passport not found")
        risk = self.risk_check(passport_id, category, amount, counterparty)
        status = "blocked" if risk["decision"] == "block" else "pending_approval"
        tid, ts = _id("tsk"), _now()
        self.db.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (tid, passport_id, title, category, float(amount or 0), counterparty,
                         status, json.dumps(risk, ensure_ascii=False), ts, None))
        self.db.commit()
        return {"id": tid, "title": title, "category": category, "amount": float(amount or 0),
                "counterparty": counterparty, "status": status, "risk": risk}

    def list_tasks(self, passport_id=None, status=None):
        q, args = "SELECT * FROM tasks WHERE 1=1", []
        if passport_id: q += " AND passport_id=?"; args.append(passport_id)
        if status: q += " AND status=?"; args.append(status)
        rows = self.db.execute(q + " ORDER BY created DESC", args).fetchall()
        out = []
        for r in rows:
            d = dict(r); d["risk"] = json.loads(d["risk"]); out.append(d)
        return out

    def decide_task(self, task_id, approve, outcome="completed"):
        r = self.db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not r: raise ValueError("task not found")
        if r["status"] != "pending_approval": raise ValueError(f"task is {r['status']}")
        status = "approved" if approve else "rejected"
        self.db.execute("UPDATE tasks SET status=?, decided=? WHERE id=?", (status, _now(), task_id))
        self.db.commit()
        receipt = self._receipt(r, outcome if approve else "rejected_by_owner")
        return {"id": task_id, "status": status, "receipt": receipt}

    # --- signed receipts: SHA-256 hash chain ---
    def _receipt(self, task_row, outcome):
        prev = self.db.execute("SELECT receipt_hash FROM receipts WHERE passport_id=? "
                               "ORDER BY created DESC, rowid DESC", (task_row["passport_id"],)).fetchone()
        prev_hash = prev["receipt_hash"] if prev else "GENESIS"
        rid, ts = _id("rcp"), _now()
        body = {"id": rid, "task_id": task_row["id"], "passport_id": task_row["passport_id"],
                "outcome": outcome, "amount": task_row["amount"], "prev_hash": prev_hash, "ts": ts}
        h = sha(body)
        self.db.execute("INSERT INTO receipts VALUES (?,?,?,?,?,?,?,?)",
                        (rid, task_row["id"], task_row["passport_id"], outcome,
                         task_row["amount"], h, prev_hash, ts))
        self.db.commit()
        return {**body, "receipt_hash": h}

    def list_receipts(self, passport_id):
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM receipts WHERE passport_id=? ORDER BY created, rowid", (passport_id,))]

    def verify_chain(self, passport_id):
        prev = "GENESIS"
        for r in self.list_receipts(passport_id):
            if r["prev_hash"] != prev: return {"valid": False, "broken_at": r["id"]}
            body = {"id": r["id"], "task_id": r["task_id"], "passport_id": r["passport_id"],
                    "outcome": r["outcome"], "amount": r["amount"],
                    "prev_hash": r["prev_hash"], "ts": r["created"]}
            if sha(body) != r["receipt_hash"]: return {"valid": False, "broken_at": r["id"]}
            prev = r["receipt_hash"]
        return {"valid": True, "receipts": len(self.list_receipts(passport_id))}

    # --- trust score: evidence only ---
    def trust_score(self, passport_id):
        recs = self.list_receipts(passport_id)
        done = [r for r in recs if r["outcome"] == "completed"]
        bad = [r for r in recs if r["outcome"] in ("failed", "disputed")]
        if not done and not bad:
            return {"score": None, "evidence": 0,
                    "note": "لا دليل بعد — الدرجة null حتى أول إيصال موقع"}
        score = round(100 * len(done) / (len(done) + len(bad)))
        return {"score": score, "evidence": len(done) + len(bad),
                "completed": len(done), "failed_or_disputed": len(bad)}

    def state(self):
        n = lambda t: self.db.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
        return {"passports": n("passports"), "mandates": n("mandates"),
                "tasks": n("tasks"), "receipts": n("receipts"),
                "brain": "live" if os.environ.get("JABAR_BRAIN_URL") else "not_connected",
                "honesty": "يبدأ فارغاً — لا مستخدمين ولا مال وهمي"}

def ask_brain(prompt, environ=None):
    """JABAR brain hook: env JABAR_BRAIN_URL (OpenAI-compatible), no key in code."""
    env = os.environ if environ is None else environ
    url = (env.get("JABAR_BRAIN_URL") or "").rstrip("/")
    if not url:
        return {"mode": "not_connected",
                "response": "عقل جبّار غير موصول بعد — عيّن JABAR_BRAIN_URL ليتكلم وكيلك."}
    req = urllib.request.Request(url + "/v1/chat/completions",
        data=json.dumps({"model": env.get("JABAR_BRAIN_MODEL", "qwen3:14b"),
                         "messages": [{"role": "system", "content": "أنت وكيلك Wakeel، وكيل موثوق بهوية وميثاق. أجب بالعربية."},
                                      {"role": "user", "content": prompt}]}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        out = json.loads(r.read())
    return {"mode": "live", "response": out["choices"][0]["message"]["content"]}
