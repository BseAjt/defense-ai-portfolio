import json, unittest
from test_phase1_p0 import load, block, response
class Phase2(unittest.TestCase):
    def setUp(self):
        self.q=load("defense-ao-qualifier/src/qualifier.py","q2")
        self.c=load("defense-incident-classifier/src/classifier.py","c2")
        self.agent=self.c.IncidentClassifier()
        self.valid=dict(priority="P1",category="reseau",subcategory="demo",impact_scope="site",
            assigned_team=self.c.ROUTING_TABLE["reseau"],confidence=.8,classification_rationale="Fictif",
            suggested_actions=["Review"],sovereign_flag=False)
        self.doc="Fictional supporting quotation for the assessment."
        self.items=[dict(criterion=k,score=8,justification="Synthetic",red_flags=[],evidence=self.doc) for k in self.q.WEIGHTS]
    def parse(self,v):
        return self.agent._parse_response(json.dumps(v),"test")
    def test_strict_valid(self):
        self.assertEqual(self.parse(self.valid).priority,"P1")
        self.assertFalse(self.parse(self.valid).abstained)
    def test_invalid_variants(self):
        for key,value in [("priority","P9"),("confidence",True),("confidence","0.8"),("confidence",float("nan")),("confidence",2),("category","unknown"),("impact_scope","unknown"),("sovereign_flag","false"),("suggested_actions","text"),("assigned_team","wrong")]:
            with self.subTest(key=key,value=value):
                r=self.parse(dict(self.valid,**{key:value}))
                self.assertTrue(r.abstained);self.assertEqual(r.priority,"REVIEW")
    def test_missing_extra_duplicate(self):
        for raw in [json.dumps({k:v for k,v in self.valid.items() if k!="priority"}),json.dumps(dict(self.valid,extra=1)), '{"priority":"P1","priority":"P2"}',"[]","not JSON"]:
            self.assertTrue(self.agent._parse_response(raw,"x").abstained)
    def test_no_silent_fallback(self):
        r=self.agent._parse_response("bad","x")
        self.assertFalse(self.c.run_evals(r,"Synthetic incident")["passed"])
        self.assertIn("REVIEW",self.c.render_classification(r))
    def scores(self,items=None):
        return self.q.deterministic_decision([self.q.validated_criterion(x,self.doc) for x in (self.items if items is None else items)])
    def test_score(self):
        self.assertEqual(self.scores(),(80,"GO"))
    def test_veto(self):
        self.items[0]["red_flags"]=["Fictional blocker"]
        self.assertEqual(self.scores(),(80,"NO-GO"))
    def test_missing_duplicate(self):
        for rows in [self.items[:-1],self.items[:-1]+[self.items[0]]]:
            with self.assertRaises(ValueError): self.scores(rows)
    def test_evidence_and_type(self):
        for key,value in [("evidence","invented supporting passage"),("score",True),("score",11)]:
            row=dict(self.items[0],**{key:value})
            with self.assertRaises(ValueError):self.q.validated_criterion(row,self.doc)
    def test_agent_overrides_model_score(self):
        a=self.q.AOQualifierAgent()
        metadata=dict(reference="DEMO",entite_adjudicatrice="Fiction",objet="Demo",valeur_estimee="N/A",date_limite_remise="N/A")
        verdict=dict(decision="NO-GO",score_global=0,synthese="Model suggestion",conditions=[],next_steps=[])
        a.client.messages.create.side_effect=[response(blocks=[block("extract_metadata",metadata)]+[block("score_criterion",x) for x in self.items]+[block("emit_go_nogo",verdict)]),response(reason="end_turn")]
        r=a.qualify(self.doc)
        self.assertEqual((r.score_global,r.decision),(80,"GO"))
    def test_copy_parity(self):
        from pathlib import Path
        root=Path(__file__).resolve().parents[1]
        p="defense-incident-classifier/src/classifier.py"
        self.assertEqual((root/p).read_bytes(),(root/"defense-portfolio-projects"/p).read_bytes())
