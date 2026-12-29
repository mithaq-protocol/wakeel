import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from wakeel.core import Wakeel, ask_brain

class T(unittest.TestCase):
    def setUp(self):
        self.w = Wakeel()
        self.p = self.w.create_passport("محمد", "جبّار", ["بحث", "شراء"])
        self.w.set_mandate(self.p["id"], 500, ["تسوق", "سفر"], 30, 100)
    def test_passport_hash(self): self.assertEqual(len(self.p["passport_hash"]), 64)
    def test_empty_honest(self):
        w = Wakeel(); self.assertEqual(w.state()["passports"], 0)
        self.assertIsNone(w.trust_score("x")["score"])
    def test_over_cap_blocked(self):
        t = self.w.propose_task(self.p["id"], "شراء كبير", "تسوق", 900, "متجر")
        self.assertEqual(t["status"], "blocked"); self.assertEqual(t["risk"]["decision"], "block")
    def test_bad_category_blocked(self):
        t = self.w.propose_task(self.p["id"], "شيء", "قمار", 10, "x")
        self.assertEqual(t["status"], "blocked")
    def test_self_deal_blocked(self):
        t = self.w.propose_task(self.p["id"], "صفقة", "تسوق", 10, "محمد")
        self.assertEqual(t["status"], "blocked")
    def test_approve_receipt_chain_trust(self):
        t = self.w.propose_task(self.p["id"], "حجز", "سفر", 50, "شركة طيران")
        self.assertEqual(t["status"], "pending_approval")
        d = self.w.decide_task(t["id"], True)
        self.assertEqual(len(d["receipt"]["receipt_hash"]), 64)
        self.assertTrue(self.w.verify_chain(self.p["id"])["valid"])
        self.assertEqual(self.w.trust_score(self.p["id"])["score"], 100)
    def test_reject_receipt(self):
        t = self.w.propose_task(self.p["id"], "حجز", "سفر", 50, "x")
        d = self.w.decide_task(t["id"], False)
        self.assertEqual(d["status"], "rejected")
        self.assertEqual(d["receipt"]["outcome"], "rejected_by_owner")
    def test_no_mandate_blocks(self):
        p2 = self.w.create_passport("سارة", "وكيلها", [])
        self.assertEqual(self.w.risk_check(p2["id"], "تسوق", 1, "x")["decision"], "block")
    def test_brain_hook_honest(self):
        self.assertEqual(ask_brain("مرحبا", {})["mode"], "not_connected")
    def test_tamper_detected(self):
        t = self.w.propose_task(self.p["id"], "حجز", "سفر", 50, "x")
        self.w.decide_task(t["id"], True)
        self.w.db.execute("UPDATE receipts SET amount=9999"); self.w.db.commit()
        self.assertFalse(self.w.verify_chain(self.p["id"])["valid"])

if __name__ == "__main__": unittest.main()
