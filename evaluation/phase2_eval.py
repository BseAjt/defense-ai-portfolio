"""Offline fixture evaluator; measures policy/parser conformance, NOT LLM accuracy."""
import argparse, json, pathlib, sys
from collections import Counter
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tests"))
from test_phase1_p0 import load
def metrics(rows, labels, critical):
    matrix={a:{b:0 for b in labels} for a in labels}
    for r in rows:
        matrix[r["expected"]][r["actual"]]+=1
    per={}
    for label in labels:
        tp=matrix[label][label]
        support=sum(matrix[label].values())
        predicted=sum(matrix[x][label] for x in labels)
        p=tp/predicted if predicted else 0
        r=tp/support if support else 0
        per[label]={"precision":p,"recall":r,"f1":2*p*r/(p+r) if p+r else 0,"support":support}
    return {"count":len(rows),"accuracy":sum(r["expected"]==r["actual"] for r in rows)/len(rows),
            "macro_f1":sum(v["f1"] for v in per.values())/len(per),
            "critical_recall":per[critical]["recall"],"per_class":per,"confusion_matrix":matrix,
            "errors":[r for r in rows if r["actual"]!=r["expected"] or not r.get("score_ok",True)]}
def evaluate(split="test"):
    q=load("defense-ao-qualifier/src/qualifier.py","eval_qualifier")
    c=load("defense-incident-classifier/src/classifier.py","eval_classifier").IncidentClassifier()
    ao=[]; incidents=[]
    for row in json.loads((ROOT/"evaluation/ao_synthetic_v1.json").read_text()):
        if row["split"]!=split: continue
        try:
            score,actual=q.deterministic_decision([q.validated_criterion(v,row["document"]) for v in row["criteria"]])
        except ValueError:
            score,actual=None,"REVIEW"
        ao.append({"id":row["id"],"expected":row["expected"],"actual":actual,"score_ok":score==row["expected_score"]})
    for row in json.loads((ROOT/"evaluation/incidents_synthetic_v1.json").read_text()):
        if row["split"]!=split: continue
        output=c._parse_response(json.dumps(row["mock_output"]),row["id"])
        incidents.append({"id":row["id"],"expected":row["expected"],"actual":"REVIEW" if output.abstained else output.priority})
    result={"mode":"offline_fixture_conformance","split":split,"llm_calls":0,"human_reviewed":False,
            "ao":metrics(ao,["GO","GO CONDITIONNEL","NO-GO","REVIEW"],"NO-GO"),
            "incidents":metrics(incidents,["P1","P2","P3","P4","REVIEW"],"P1")}
    result["gate_passed"]=all(result[k]["macro_f1"]>=.85 and result[k]["critical_recall"]>=.95 and not result[k]["errors"] for k in ("ao","incidents"))
    return result
if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--split",choices=["dev","test"],default="test")
    p.add_argument("--output",type=pathlib.Path)
    args=p.parse_args()
    report=evaluate(args.split)
    raw=json.dumps(report,indent=2,ensure_ascii=False)
    print(raw)
    if args.output: args.output.write_text(raw,encoding="utf-8")
    raise SystemExit(0 if report["gate_passed"] else 1)
