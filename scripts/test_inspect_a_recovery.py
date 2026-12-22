import copy
import hashlib
import unittest

from editorial_policy import policy, fingerprint
from inspect_a_recovery import recovery

class ExactRecoveryTests(unittest.TestCase):
    def setUp(self):
        rows = [dict(id=k, title="Major economic announcement", summary="Evidence", source="Fixture", url="https://example.invalid/"+k,
                     published_at="2026-12-22T08:00:00+00:00", country="US", tier="tier1", section="tier1", category="economy")
                for k in ("keep-id", "missing-id")]
        self.pack = dict(batch_id=hashlib.sha256(b"keep-id\nmissing-id").hexdigest()[:20],
                         generated_beijing="2026-12-22 17:00",candidate_count=2,meta={},items=rows)
        self.audit = dict(batch_id=self.pack["batch_id"],generated_beijing=self.pack["generated_beijing"],items=[
            dict(rows[0],decision="keep", score=85,confidence=.9,title_zh="重大经济消息公布",screening_reason_zh="具有明确的新进展",reason_zh="影响经济预期",event_key="announcement",provenance={"method":"live_api_response"}),
            dict(rows[1],decision="failed",provenance={"method":"not_completed"})])
        self.fp=fingerprint(policy())

    def run_plan(self, p=None,a=None,fp=None):
        return recovery(p or self.pack,a or self.audit,fp or self.fp,self.fp)

    def test_preserves_exact_input_for_missing_row(self):
        r=self.run_plan()
        self.assertEqual(r["provisionally_valid_ids"],["keep-id"])
        self.assertEqual([x["id"] for x in r["recovery"]],["missing-id"])
        self.assertEqual(r["recovery"][0]["request"]["summary"],"Evidence")
        self.assertEqual(r["recovery"][0]["request"]["time_check"],"eligible")

    def test_cannot_reuse_wrong_policy_or_duplicate_audit(self):
        with self.assertRaises(ValueError): self.run_plan(fp="wrong")
        a=copy.deepcopy(self.audit)
        a["items"][1]=a["items"][0]
        with self.assertRaises(ValueError): self.run_plan(a=a)

    def test_altered_input_and_low_confidence_are_retried(self):
        for field,value in (("summary","other evidence"),("confidence",0.1)):
            a=copy.deepcopy(self.audit)
            a["items"][0][field]=value
            r=self.run_plan(a=a)
            self.assertEqual(len(r["recovery"]),2)

if __name__=="__main__":
    unittest.main()
