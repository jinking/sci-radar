import unittest
from knowledge.compiler.wiki_compiler import _study_roles

class AttributionDisplayTests(unittest.TestCase):
    def test_pending_role_not_asserted(self):
        self.assertEqual(_study_roles({'entity_role': '临床试验申办方', 'attribution_status': 'pending'}), '归属待核验')

    def test_conflict_role_not_asserted(self):
        self.assertEqual(_study_roles({'role': '研究主导方', 'attribution_status': 'conflict_open'}), '归属待核验')

    def test_missing_status_fails_closed(self):
        self.assertEqual(_study_roles({'role': '研究主导方'}), '归属待核验')

    def test_verified_role_retained(self):
        self.assertEqual(_study_roles({'entity_role': '研究主导方', 'attribution_status': 'verified'}), '研究主导方')

    def test_verified_without_role(self):
        self.assertEqual(_study_roles({'attribution_status': 'verified'}), '关联方')

class AttributionStageTests(unittest.TestCase):
    def test_pending_link_does_not_promote_confirmed_study(self):
        from knowledge.compiler.study_policy import partition_entity_studies
        from knowledge.compiler.snapshot_compiler import classify_entity_research_stage
        ctx = {
            "entity_to_studies": {"E": ["S"]},
            "entity_to_relations": {"E": [{"from_ref": "E", "to_ref": "S", "attribution_status": "pending"}]},
            "studies": {"S": {"identity_status": "confirmed", "condition": "spinal_cord_injury",
                             "study_type": "clinical_trial", "design": {"phase": "Phase 3"}}},
            "entity_to_cases": {}, "entity_to_events": {}, "cases": {}, "evidence": {}
        }
        self.assertEqual(partition_entity_studies("E", ctx), ([], ["S"], []))
        result = classify_entity_research_stage("E", ctx, {})
        self.assertEqual(result["registered_studies"], [])
        self.assertEqual(result["pending_studies"], ["S"])

    def test_verified_link_keeps_study(self):
        from knowledge.compiler.study_policy import partition_entity_studies
        ctx = {"entity_to_studies":{"E":["S"]},
               "entity_to_relations":{"E":[{"from_ref":"E","to_ref":"S","attribution_status":"verified", "relation_type":"participates_in_study", "entity_role":"临床试验参与中心"}]},
               "studies":{"S":{"identity_status":"confirmed","condition":"spinal_cord_injury"}}}
        self.assertEqual(partition_entity_studies("E", ctx), (["S"], [], []))

class ContextRoleTests(unittest.TestCase):
    def context(self, roles):
        return {
            "entity_to_studies": {"E": ["S"]},
            "entity_to_relations": {"E": [
                {"from_ref": "E", "to_ref": "S", "attribution_status": "verified",
                 "relation_type": "participates_in_study", "entity_role": role}
                for role in roles]},
            "studies": {"S": {"identity_status": "confirmed", "condition": "spinal_cord_injury",
                              "study_type": "clinical_trial", "design": {"phase": "Phase 3"}}},
            "entity_to_cases": {}, "entity_to_events": {}, "cases": {}, "evidence": {}
        }

    def test_reference_and_licence_do_not_establish_stage(self):
        from knowledge.compiler.study_policy import partition_entity_studies
        for role in ("外部参考研究", "技术授权方"):
            self.assertEqual(partition_entity_studies("E", self.context([role])), ([], [], ["S"]))

    def test_independent_verified_participation_preserved(self):
        from knowledge.compiler.study_policy import partition_entity_studies
        ctx = self.context(["外部参考研究", "临床试验申办方"])
        self.assertEqual(partition_entity_studies("E", ctx), (["S"], [], []))

    def test_unknown_role_or_relation_type_is_pending(self):
        from knowledge.compiler.study_policy import partition_entity_studies
        ctx = self.context(["未知角色"])
        self.assertEqual(partition_entity_studies("E", ctx), ([], ["S"], []))
        ctx = self.context(["临床试验申办方"])
        ctx["entity_to_relations"]["E"][0]["relation_type"] = "references_case"
        self.assertEqual(partition_entity_studies("E", ctx), ([], ["S"], []))


class CaseAttributionTests(unittest.TestCase):
    def test_case_identity_alone_cannot_promote_entity(self):
        from knowledge.compiler.study_policy import eligible_entity_cases
        ctx = {"entity_to_cases": {"E": ["C"]}, "entity_to_relations": {"E": []},
               "cases": {"C": {"identity_status": "confirmed", "study_id": "S"}},
               "studies": {"S": {"identity_status": "confirmed", "condition": "spinal_cord_injury"}}}
        self.assertEqual(eligible_entity_cases("E", ctx), [])
        rel = {"from_ref": "E", "to_ref": "C", "relation_type": "references_case",
               "entity_role": "临床试验参与中心", "attribution_status": "pending"}
        ctx["entity_to_relations"]["E"] = [rel]
        self.assertEqual(eligible_entity_cases("E", ctx), [])
        rel["attribution_status"] = "verified"
        self.assertEqual(eligible_entity_cases("E", ctx), ["C"])
        rel["entity_role"] = "外部参考研究"
        self.assertEqual(eligible_entity_cases("E", ctx), [])

    def test_unverified_case_population_not_attributed(self):
        from knowledge.compiler.intelligence_compiler import _extract_population_summary
        ctx = {"entity_to_studies": {"E": []}, "entity_to_cases": {"E": ["C"]},
               "entity_to_relations": {"E": []},
               "cases": {"C": {"identity_status": "confirmed", "study_id": "S", "ais_grade": "C"}},
               "studies": {"S": {"identity_status": "confirmed", "condition": "spinal_cord_injury"}}}
        self.assertNotIn("AIS: C", _extract_population_summary("E", ctx))
