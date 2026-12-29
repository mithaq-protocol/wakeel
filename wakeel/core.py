"""Wakeel core v2: passports, mandates, tasks, receipts, trust, Mithaq risk-check.

v2 adds: multi-agent support (many passports/mandates per owner),
approval queue (+ bulk decide), receipts export (CSV/JSON),
trust-score history/chart data, and task-history filters.

Honesty rules: starts empty, no fake users/money. Amounts are mandate
limits in abstract units until a real payment rail is connected.
Trust Score is evidence-only: null until signed receipts exist, and
the chart has no points until real evidence receipts exist.
"""
import csv, hashlib, io, json, os, sqlite3, time, urllib.request, uuid

VERSION = "2.0.0"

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
CREATE INDEX IF NOT EXISTS idx_passports_owner ON passports(owner);
CREATE INDEX IF NOT EXISTS idx_tasks_passport_status ON tasks(passport_id, status);
CREATE INDEX IF NOT EXISTS idx_receipts_passport ON receipts(passport_id);
"""

TASK_STATUSES = ("pending_approval", "approved", "rejected", "blocked")
TASK_SORTS = {
    "created_desc": "t.created DESC, t.rowid DESC",
    "created_asc": "t.created ASC, t.rowid ASC",
    "amount_desc": "t.amount DESC, t.rowid DESC",
    "amount_asc": "t.amount ASC, t.rowid ASC",
}
RECEIPT_FIELDS = ("id", "task_id", "passport_id", "agent_name", "owner",
                  "outcome", "amount", "receipt_hash", "prev_hash", "created")

class Wakeel:
    def __init__(self, db=":memory:"):
        self.db = sqlite3.connect(db, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA); self.db.commit()

    # --- passport (multi-agent: an owner may hold many) ---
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

    @staticmethod
    def _passport_row(r):
        d = dict(r); d["capabilities"] = json.loads(d["capabilities"]); return d

    def get_passport(self, pid):
        r = self.db.execute("SELECT * FROM passports WHERE id=?", (pid,)).fetchone()
        return self._passport_row(r) if r else None

    def list_passports(self, owner=None):
        """All passports, or only one owner's agents (exact owner match)."""
        if owner:
            rows = self.db.execute(
                "SELECT * FROM passports WHERE owner=? ORDER BY created, rowid", (owner,))
        else:
            rows = self.db.execute("SELECT * FROM passports ORDER BY created, rowid")
        return [self._passport_row(r) for r in rows]

    def owner_agents(self, owner):
        """One owner's whole fleet: each agent + active mandate + trust + queue size."""
        if not owner: raise ValueError("owner required")
        out = []
        for p in self.list_passports(owner):
            counts = {s: 0 for s in TASK_STATUSES}
            for r in self.db.execute(
                    "SELECT status, COUNT(*) c FROM tasks WHERE passport_id=? GROUP BY status",
                    (p["id"],)):
                counts[r["status"]] = r["c"]
            out.append({**p, "mandate": self.get_mandate(p["id"]),
                        "mandates_total": len(self.list_mandates(p["id"])),
                        "trust": self.trust_score(p["id"]),
                        "task_counts": counts,
                        "pending_approval": counts["pending_approval"],
                        "receipts": len(self.list_receipts(p["id"]))})
        return {"owner": owner, "agents": out, "agents_total": len(out),
                "pending_approval_total": sum(a["pending_approval"] for a in out)}

    # --- mandate (history kept; newest is the active one) ---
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

    @staticmethod
    def _mandate_row(r):
        d = dict(r); d["categories"] = json.loads(d["categories"])
        d["expired"] = _now() > d["deadline"]; return d

    def get_mandate(self, passport_id):
        r = self.db.execute(
            "SELECT * FROM mandates WHERE passport_id=? ORDER BY created DESC, rowid DESC",
            (passport_id,)).fetchone()
        return self._mandate_row(r) if r else None

    def list_mandates(self, passport_id=None, owner=None):
        """Mandate history, newest first — per passport, or across an owner's agents."""
        q = ("SELECT m.* FROM mandates m JOIN passports p ON p.id=m.passport_id WHERE 1=1")
        args = []
        if passport_id: q += " AND m.passport_id=?"; args.append(passport_id)
        if owner: q += " AND p.owner=?"; args.append(owner)
        rows = self.db.execute(q + " ORDER BY m.created DESC, m.rowid DESC", args)
        return [self._mandate_row(r) for r in rows]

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
        return {"id": tid, "passport_id": passport_id, "title": title, "category": category,
                "amount": float(amount or 0), "counterparty": counterparty,
                "status": status, "risk": risk, "created": ts}

    def list_tasks(self, passport_id=None, status=None, owner=None, category=None,
                   q=None, decision=None, min_amount=None, max_amount=None,
                   since=None, until=None, sort="created_desc", limit=None, offset=0):
        """Task history with filters. q searches title+counterparty (substring).
        since/until are epoch seconds on created. decision filters the Mithaq
        risk decision (allow/review/block)."""
        if status and status not in TASK_STATUSES:
            raise ValueError(f"status must be one of {TASK_STATUSES}")
        if sort not in TASK_SORTS:
            raise ValueError(f"sort must be one of {tuple(TASK_SORTS)}")
        sql = ("SELECT t.*, p.owner, p.agent_name FROM tasks t "
               "JOIN passports p ON p.id=t.passport_id WHERE 1=1")
        args = []
        if passport_id: sql += " AND t.passport_id=?"; args.append(passport_id)
        if owner: sql += " AND p.owner=?"; args.append(owner)
        if status: sql += " AND t.status=?"; args.append(status)
        if category: sql += " AND t.category=?"; args.append(category)
        if q:
            sql += " AND (t.title LIKE ? OR t.counterparty LIKE ?)"
            args += [f"%{q}%", f"%{q}%"]
        if min_amount is not None: sql += " AND t.amount>=?"; args.append(float(min_amount))
        if max_amount is not None: sql += " AND t.amount<=?"; args.append(float(max_amount))
        if since is not None: sql += " AND t.created>=?"; args.append(int(since))
        if until is not None: sql += " AND t.created<=?"; args.append(int(until))
        sql += f" ORDER BY {TASK_SORTS[sort]}"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"; args += [max(0, int(limit)), max(0, int(offset or 0))]
        out = []
        for r in self.db.execute(sql, args):
            d = dict(r); d["risk"] = json.loads(d["risk"])
            if decision and d["risk"].get("decision") != decision: continue
            out.append(d)
        return out

    def approval_queue(self, passport_id=None, owner=None):
        """Pending tasks awaiting the owner, oldest first (fair queue),
        enriched with agent, mandate threshold and waiting time."""
        now = _now()
        items = []
        for t in self.list_tasks(passport_id=passport_id, owner=owner,
                                 status="pending_approval", sort="created_asc"):
            m = self.get_mandate(t["passport_id"])
            thr = m["approval_threshold"] if m else None
            items.append({**t, "waiting_seconds": max(0, now - t["created"]),
                          "approval_threshold": thr,
                          "over_threshold": bool(thr is not None and t["amount"] > thr),
                          "mandate_expired": bool(m and m["expired"])})
        return {"queue": items, "pending": len(items),
                "over_threshold": sum(1 for i in items if i["over_threshold"])}

    def decide_task(self, task_id, approve, outcome="completed"):
        r = self.db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not r: raise ValueError("task not found")
        if r["status"] != "pending_approval": raise ValueError(f"task is {r['status']}")
        status = "approved" if approve else "rejected"
        self.db.execute("UPDATE tasks SET status=?, decided=? WHERE id=?", (status, _now(), task_id))
        self.db.commit()
        receipt = self._receipt(r, outcome if approve else "rejected_by_owner")
        return {"id": task_id, "status": status, "receipt": receipt}

    def decide_many(self, task_ids, approve, outcome="completed"):
        """Bulk approve/reject from the queue. Bad ids are reported, not fatal."""
        done, errors = [], []
        for tid in task_ids or []:
            try: done.append(self.decide_task(tid, approve, outcome))
            except Exception as e: errors.append({"id": tid, "error": str(e)})
        return {"decided": done, "errors": errors,
                "decided_total": len(done), "errors_total": len(errors)}

    # --- signed receipts: SHA-256 hash chain (per passport) ---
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

    def list_receipts(self, passport_id=None, owner=None):
        q = ("SELECT r.*, p.owner, p.agent_name FROM receipts r "
             "JOIN passports p ON p.id=r.passport_id WHERE 1=1")
        args = []
        if passport_id: q += " AND r.passport_id=?"; args.append(passport_id)
        if owner: q += " AND p.owner=?"; args.append(owner)
        return [dict(r) for r in self.db.execute(q + " ORDER BY r.created, r.rowid", args)]

    def export_receipts(self, passport_id=None, owner=None, fmt="json"):
        """Receipts export as a string. fmt: 'csv' or 'json'.
        Empty fleet exports an honest empty file (header / count 0)."""
        fmt = (fmt or "json").lower()
        if fmt not in ("csv", "json"): raise ValueError("format must be csv or json")
        recs = self.list_receipts(passport_id=passport_id, owner=owner)
        if fmt == "csv":
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=RECEIPT_FIELDS, extrasaction="ignore")
            w.writeheader()
            for r in recs:
                # Neutralise spreadsheet formula injection in text cells.
                w.writerow({k: ("'" + str(r[k]) if isinstance(r.get(k), str)
                                and r[k][:1] in "=+-@" else r.get(k))
                            for k in RECEIPT_FIELDS})
            return buf.getvalue()
        chains = {}
        for pid in {r["passport_id"] for r in recs}:
            chains[pid] = self.verify_chain(pid)
        return json.dumps({
            "wakeel_version": VERSION, "exported_at": _now(),
            "passport_id": passport_id, "owner": owner, "count": len(recs),
            "chains": chains, "receipts": recs,
            "honesty": "إيصالات حقيقية من هذا النظام فقط — لا مال ولا مستخدمون وهميون",
        }, ensure_ascii=False, indent=2)

    def verify_chain(self, passport_id):
        prev = "GENESIS"
        recs = self.list_receipts(passport_id)
        for r in recs:
            if r["prev_hash"] != prev: return {"valid": False, "broken_at": r["id"]}
            body = {"id": r["id"], "task_id": r["task_id"], "passport_id": r["passport_id"],
                    "outcome": r["outcome"], "amount": r["amount"],
                    "prev_hash": r["prev_hash"], "ts": r["created"]}
            if sha(body) != r["receipt_hash"]: return {"valid": False, "broken_at": r["id"]}
            prev = r["receipt_hash"]
        return {"valid": True, "receipts": len(recs)}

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

    def trust_history(self, passport_id):
        """Chart data: cumulative trust score after each evidence receipt.
        rejected_by_owner is not evidence and adds no point. No evidence
        -> empty points and score null (never a fabricated line)."""
        points, done, bad = [], 0, 0
        for r in self.list_receipts(passport_id):
            if r["outcome"] == "completed": done += 1
            elif r["outcome"] in ("failed", "disputed"): bad += 1
            else: continue
            points.append({"ts": r["created"], "receipt_id": r["id"],
                           "outcome": r["outcome"],
                           "score": round(100 * done / (done + bad)),
                           "evidence": done + bad, "completed": done,
                           "failed_or_disputed": bad})
        cur = self.trust_score(passport_id)
        return {"passport_id": passport_id, "current": cur, "points": points,
                "min_score": min((p["score"] for p in points), default=None),
                "max_score": max((p["score"] for p in points), default=None),
                "note": None if points else "لا نقاط بعد — الرسم يبدأ من أول إيصال دليل حقيقي"}

    def state(self):
        n = lambda t: self.db.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
        owners = self.db.execute(
            "SELECT COUNT(DISTINCT owner) c FROM passports").fetchone()["c"]
        pending = self.db.execute(
            "SELECT COUNT(*) c FROM tasks WHERE status='pending_approval'").fetchone()["c"]
        return {"version": VERSION, "passports": n("passports"), "owners": owners,
                "mandates": n("mandates"), "tasks": n("tasks"),
                "pending_approval": pending, "receipts": n("receipts"),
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
