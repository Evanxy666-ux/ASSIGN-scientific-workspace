"""Validate both v0.8.0 exports before rendering offline, read-only browser plates."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

HOME = Path("D:/ASSIGN")
QA = HOME / "qa/v082-biological-english-showcase"
SOURCE = HOME / "exports/v080-full-loop-recording"
STUDY = "1df9f10d-c6d9-40bc-9363-ed56e2c5220f"
PINS = {"zh":"d12148f27879a061a572ac18647c4f412bb8ec163c14de84c14cb61ab9cb05cc",
        "en":"13bff43a9999ff1954b5adecee0b155464d05875876ece9d1c82caeead9d28db"}


def check(value, reason):
    if not value:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def evidence_steps(snapshot, reports):
    """Count distinct exported evidence per card, not live database totals."""
    steps = {
        "screening": len({row["id"] for row in snapshot["screens"]}),
        "references": len({row["pdb_entry"] for row in snapshot["experimental_references"]}),
        "binding": len({seed["run_id"] for g in snapshot["groups"] for seed in g["seeds"]}),
        "fishing": len({row["id"] for row in snapshot["fishing"]}),
        "design": len({row["id"] for row in snapshot["campaign"]["items"] if row.get("admet")}),
        "reports": len({row["id"] for row in reports}),
    }
    check(all(steps.values()), "Incomplete exported pipeline")
    return steps


def extract():
    dest = QA / "evidence"
    check(dest.resolve() == dest, "Indirect evidence destination")
    dest.mkdir(exist_ok=True)
    receipt = json.loads((SOURCE/"FULL_LOOP_RECEIPT.json").read_bytes())
    check(receipt["study_id"] == STUDY and receipt["complete"], "Wrong source study")
    reports = []
    for lang, pin in sorted(PINS.items()):
        path = SOURCE / (lang+".zip")
        report = receipt["reports"][lang]
        check(sha(path.read_bytes()) == report["exports"]["zip"] == pin, "Changed source archive")
        with ZipFile(path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            check(len(set(archive.namelist())) == len(archive.namelist()), "Duplicate archive path")
            for name, checksum in manifest["files"].items():
                check(sha(archive.read(name)) == checksum, "Changed exported evidence")
            raw = archive.read("snapshot.json")
            check(sha(raw) == manifest["snapshot_sha256"] == report["snapshot_sha256"], "Wrong snapshot")
            article = json.loads(archive.read("chapters.json"))
            check(article["snapshot_sha256"] == sha(raw) and article["narrative_mode"] == "deterministic"
                  and len(article["figures"]) == 7, "Unexpected manuscript")
            reports.append(dict(**report, article=article, locale=lang, narrative_mode=article["narrative_mode"],
                                nominated_molecules=receipt["probes"], created_at=None))
            if lang != "en":
                continue
            s = json.loads(raw)
            check(s["research_id"] == STUDY and s["capture_kind"] == "NATIVE_POSE", "Wrong structure source")
            for i in range(1,8):
                svg = archive.read(f"figures/figure-{i}.svg")
                check(sha(svg) == article["figures"][i-1]["svg_sha256"], "Figure digest")
                (dest/f"figure-{i}.svg").write_bytes(svg)
            pose = archive.read("evidence/"+s["capture"])
            check(sha(pose) == s["capture"] and pose.startswith(b"\x89PNG"), "Structure provenance")
            (dest/"pose.png").write_bytes(pose)
    groups = s["groups"]
    screen = s["screens"][0]
    fish, campaign = s["proteins"], s["campaign"]
    parent = next(g for g in groups if g["name"] == "89380218" and g["accession"] == "Q15391")
    ref = next(r for r in parent["references"] if r["name"].startswith("9J0I"))
    check(len(groups) == 14 and sum(len(g["seeds"]) for g in groups) == 64, "Prediction count")
    check(all(len(g["seeds"]) == (5 if g["accession"]=="Q15391" else 3) for g in groups), "Seed count")
    check((fish["pockets"],fish["count"],len(fish["windows"])) == (100,85,3), "Fishing count")
    check((screen["row_count"],screen["unique_count"],campaign["total_slots"],campaign["geometry"]) ==
          (14,13,38,12), "Screen or campaign mismatch")
    check(not s["plip_pairs"] and not s["plip"], "PLIP registration changed")
    items = [item for item in campaign["items"] if item.get("admet")]
    check(len(items)==12 and all(len(r["admet"])==41 for r in items), "Incomplete ADMET")
    article = reports[0]["article"]
    facts = dict(parent=parent["name"], child="89380218-SC1", reference="9J0I", lead="PPTN",
                 rows=screen["row_count"], unique=screen["unique_count"], endpoints=41, columns=len(article["table"]["columns"]),
                 appendix=len(article["provenance_appendix"]), figures=list(range(1,8)), rule=False, polished=False,
                 ic50=f'{parent["median_nm"]:.4f}', jaccard=f'{ref["jaccard"]:.4f}', retention=None, childPlip=None, plip=None)
    check(facts["child"] in receipt["probes"] and facts["ic50"]=="11.6526" and facts["jaccard"]=="0.5714", "Caption drift")
    from collections import Counter
    sites = Counter(p for g in groups if g["role"]=="PRIMARY_TARGET" for p in g["consensus"])
    check(len(parent["consensus"])==25 and len(sites.most_common(24))==24, "Consensus panel changed")
    steps = evidence_steps(s, reports)
    check(steps["binding"]==64 and steps["reports"]==2 and steps["design"]==12, "Incomplete study export")
    result = dict(steps=steps, reports=reports, groups=groups, proteins=fish, campaign=campaign, facts=facts, sources=PINS,
                  references=s["experimental_references"], study=STUDY, pose_sha256=s["capture"],
                  molecules=[{k:m[k] for k in ("name","svg")} for m in s["molecules"] if m["name"] in ("PPTN","89380218")])
    (dest/"replay.json").write_bytes(json.dumps(result,ensure_ascii=False).encode())
    print("Verified both manuscripts and snapshot facts", facts)


if __name__ == "__main__":
    extract()
