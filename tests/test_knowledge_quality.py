import copy
import unittest
from knowledge.quality import scan_records

class QualityTests(unittest.TestCase):
    def test_no_mutation_and_unknown_is_not_zero(self):
        data = {"studies":[{"study_id":"S","study_type":"animal_study",
                            "population":{"species":"mouse"},"fact_ids":["F"]}],
                "facts":[{"fact_id":"F","subject_ref":"S","value_state":"Pending","value":"Pending"}]}
        original = copy.deepcopy(data)
        self.assertEqual(scan_records(data), [])
        self.assertEqual(data, original)

    def test_species_contradiction(self):
        data = {"studies":[{"study_id":"S","study_type":"clinical_trial","population":{"species":"mouse"}}]}
        self.assertEqual(scan_records(data)[0]["rule_id"], "DQ01")

    def test_numeric_pending(self):
        data = {"facts":[{"fact_id":"F","value_state":"Pending","value":0}]}
        self.assertEqual(scan_records(data)[0]["rule_id"], "DQ05")

    def test_zero_is_only_warning(self):
        data = {"studies":[{"study_id":"S","sample_size":{"enrolled":0}}]}
        finding = scan_records(data)[0]
        self.assertEqual(finding["severity"], "WARNING")
        self.assertFalse(finding["blocks_submission"])

    def test_duplicate_ids_are_not_merged(self):
        ids = [{"scheme":"NCT","value":"NCT00000001","match_status":"confirmed"}]
        data = {"studies":[{"study_id":s,"external_ids":ids} for s in ("A","B")]}
        self.assertEqual([f["rule_id"] for f in scan_records(data)], ["DQ04","DQ04"])

    def test_mixed_disease_requires_review(self):
        data = {"studies":[{"study_id":"S","title":"SCI and stroke","condition":"traumatic_sci"}]}
        self.assertEqual(scan_records(data)[0]["severity"], "WARNING")

    def test_unlinked_fact(self):
        data = {"studies":[{"study_id":"S","fact_ids":[]}],"facts":[{"fact_id":"F","subject_ref":"S"}]}
        self.assertEqual(scan_records(data)[0]["rule_id"], "DQ11")

    def test_regulatory_missing_indication(self):
        data = {"events":[{"event_id":"E","event_type":"regulatory_event","verification_status":"verified"}]}
        self.assertEqual(scan_records(data)[0]["rule_id"], "DQ09")

    def test_complete_evidence(self):
        data = {"evidence":[{"evidence_id":"E","access_status":"local_raw_snapshot",
                             "source_sha256":"a"*64,"raw_version_id":"v1"}]}
        self.assertEqual(scan_records(data, "k4"), [])

    def test_invalid_stage(self):
        with self.assertRaises(ValueError):
            scan_records({}, "commit")

    def test_animal_title_is_a_warning_not_a_verdict(self):
        data = {"studies":[{"study_id":"S","title":"Recovery in female mice",
                            "study_type":"clinical_trial","population":{"species":"human"}}]}
        hit = scan_records(data)[0]
        self.assertEqual(hit["rule_id"], "DQ13")
        self.assertEqual(hit["severity"], "WARNING")
        self.assertFalse(hit["blocks_submission"])
