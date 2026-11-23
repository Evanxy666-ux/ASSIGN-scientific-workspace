"""Export a labeled synthetic study report with the same application renderer."""
import argparse
import hashlib
import json
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New directory for synthetic demo reports")
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from skill_agent_phase1_2.backend.prediction_report import render_report

    seeds = [{"seed":seed, "predicted_nm":value, "predicted_binder_probability":probability,
              "contact_events":events, "canonical_residues":residues}
             for seed,value,probability,events,residues in [(17,100,0.5,2,1),(29,200,0.6,3,2),(43,300,0.4,2,1)]]
    summary = {"provenance":"SIMULATED", "research_id":"SIMULATED-REVIEW",
               "run_id":"SIMULATED-REVIEW-1","molecules":[{
                   "molecule_id":"SIMULATED-MOLECULE","target_accession":"SIMULATED-TARGET",
                   "predicted_median_nm":200,"predicted_range_nm":[100,300],"common_coverage":[],
                   "consensus_residues":[],"jaccard":None,"seeds":seeds}]}
    data = (json.dumps(summary, ensure_ascii=False, sort_keys=True, indent=2)+"\n").encode()
    snapshot = hashlib.sha256(data).hexdigest()
    outputs = {"SIMULATED-summary.json":data}
    for lang in ("zh","en"):
        for kind in ("html","pdf"):
            outputs[f"SIMULATED-{lang}.{kind}"] = render_report(summary,lang,kind,"SIMULATED · "+snapshot)
    outputs["SIMULATED-predictions.csv"]=render_report(summary,"en","csv",snapshot)
    manifest={name:hashlib.sha256(raw).hexdigest() for name,raw in outputs.items()}
    args.output.mkdir(parents=True,exist_ok=False)
    for name,raw in outputs.items():
        (args.output/name).write_bytes(raw)
    (args.output/"manifest.json").write_text(json.dumps({"provenance":"SIMULATED","sha256":manifest},indent=2),encoding="utf8")
    print("SIMULATED reviewer reports:",args.output)


if __name__=="__main__":
    main()
