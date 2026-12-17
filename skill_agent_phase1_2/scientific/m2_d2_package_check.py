"""ASSIGN D2 external preflight. Reads bound assets; never imports the model or the runner."""
import argparse
import csv
import hashlib
import io
import json
import re
import shutil
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

def need(ok, code):
    if not ok:
        raise ValueError(code)

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def file_sha(path):
    h=hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda:stream.read(1024*1024),b""):
            h.update(block)
    return h.hexdigest()

def member(root, name):
    pos=PurePosixPath(name)
    need(isinstance(name,str) and name==pos.as_posix() and not pos.is_absolute() and not set(pos.parts)&{"",".",".."} and
         re.fullmatch(r"[A-Za-z0-9._/-]+",name) and ":" not in name,"D2_INVALID_RELATIVE_PATH")
    target=root.joinpath(*pos.parts)
    need(all(not p.is_symlink() for p in [target,*target.parents] if p==root or root in p.parents),"D2_LINK_FORBIDDEN")
    return target

def entries(rows):
    result={}
    for row in rows:
        name=row["name"]
        need(name not in result and re.fullmatch("[a-f0-9]{64}",row["sha256"]) and
             type(row["size_bytes"]) is int and row["size_bytes"]>0,"D2_INPUT_MANIFEST_INVALID")
        result[name]=row
    return result

def checked_file(root,entry):
    f=member(root,entry["name"])
    need(f.is_file() and f.stat().st_size==entry["size_bytes"] and file_sha(f)==entry["sha256"],
         "D2_FILE_MISSING_OR_CHANGED/"+entry["name"])
    return f

def check(root,dependency_dir=None,runner=None,weights=None,install=None,job_path=None,cache_path=None):
    manifest=json.loads((root/"manifest.json").read_bytes())
    for name,h in manifest["member_hashes"].items():
        need(file_sha(member(root,name))==h,"D2_EXPORT_HASH_MISMATCH/"+name)
    case=root/"d2"
    spec=json.loads((case/"JOB_SPEC.json").read_bytes())
    abi=json.loads((case/"RUNNER_CONTRACT.json").read_bytes())
    need(spec["execution_authorized"] is False and spec["grant"]["explicit_authorization"] is False,
         "D2_PACKAGE_MUST_BE_UNAUTHORIZED")
    allfiles=entries(json.loads((case/"INPUT_MANIFEST.json").read_bytes()))
    required=entries(abi["external_sources"])
    need(set(required)<=set(allfiles),"D2_INPUT_MANIFEST_INCOMPLETE")
    for name,entry in allfiles.items():
        if name not in required:
            checked_file(case/"package",entry)
        else:
            need(required[name]==entry,"D2_REQUIRED_SOURCE_CONFLICT")
            if dependency_dir is not None:
                checked_file(dependency_dir,entry)
    cfg=json.loads((case/"package/input/input.yaml").read_bytes())
    protein,ligand=(next(iter(x.values())) for x in cfg["sequences"])
    need(sha(protein["sequence"].encode())==spec["construct"]["sequence_sha256"] and
         ligand["smiles"]==spec["molecule"]["isomeric_smiles"] and
         cfg["properties"]==[{"affinity":{"binder":ligand["id"]}}],"D2_YAML_SOURCE_CONFLICT")
    for path,h in ((protein["msa"],spec["msa"]["raw_sha256"]),("input/processed_msa.npz",spec["msa"]["processed_reference_sha256"]),
                   ("input/molecule.sdf",spec["molecule"]["sdf_sha256"]),("input/constraint-binding.json",spec["constraints"]["manifest_sha256"])):
        need(allfiles[path]["sha256"]==h,"D2_JOB_SPEC_ARTIFACT_CONFLICT")
    csvname="05_manifest/PROTOCOL_D2_VALIDATION_MANIFEST.csv"
    fields=list(csv.DictReader(io.StringIO((case/"package"/csvname).read_text("utf8"))))
    need(len(fields)==1,"D2_EXACTLY_ONE_JOB_REQUIRED")
    row=fields[0]
    need(row["expected_inchikey"]==spec["molecule"]["inchikey"] and int(row["seed"])==spec["seed"] and
         row["input_yaml_hash"]==allfiles["input/input.yaml"]["sha256"] and
         row["protein_sequence_sha256"]==spec["construct"]["sequence_sha256"] and
         row["expected_argv_json"]==json.dumps(abi["argv_template"],separators=(",",":")) and
         spec["protocol"]["selection"]["method"]=="IPTM_BEST_IDX" and
         spec["protocol"]["affinity"]["diffusion_samples"]==5,"D2_JOB_OR_STAGE_CONFLICT")
    if runner is not None:
        need(runner.is_file() and file_sha(runner)==abi["runner"]["sha256"],"D2_EXTERNAL_RUNNER_CONFLICT")
    if weights is not None:
        for name,h in spec["model_weights"].items():
            need(file_sha(member(weights,name))==h,"D2_EXTERNAL_WEIGHT_CONFLICT")
    if install is not None:
        need(dependency_dir is not None and runner is not None and not install.exists() and
             install.parent.is_dir(),"D2_FRESH_DEST_AND_VERIFIED_DEPENDENCIES_REQUIRED")
        need(job_path and cache_path and all(re.fullmatch(r"/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+",v)
             and ".." not in PurePosixPath(v).parts for v in (job_path,cache_path)),"D2_EXTERNAL_LAYOUT_REQUIRED")
        with TemporaryDirectory(dir=install.parent,prefix="assign-d2-check-") as scratch:
            output=Path(scratch)/"export"
            package=output/"package"
            for name,entry in allfiles.items():
                src=checked_file(dependency_dir if name in required else case/"package",entry)
                file=member(package,name)
                file.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(src,file)
            argv=[v.replace("{JOB}",job_path).replace("{CACHE}",cache_path) for v in abi["argv_template"]]
            row["expected_argv_json"]=json.dumps(argv,separators=(",",":"))
            with (package/csvname).open("w",encoding="utf8",newline="") as stream:
                writer=csv.DictWriter(stream,fieldnames=list(row),lineterminator="\n")
                writer.writeheader()
                writer.writerow(row)
            spec["output_directory"]=job_path+"/outputs"
            assembled=[{"name":n,"size_bytes":(package/n).stat().st_size,"sha256":file_sha(package/n)} for n in sorted(allfiles)]
            for name,data in (("JOB_SPEC.json",spec),("INPUT_MANIFEST.json",assembled),("RUNNER_CONTRACT.json",abi)):
                (output/name).write_text(json.dumps(data,sort_keys=True,ensure_ascii=True,indent=2),encoding="utf8")
            output.rename(install)
    return {"offline_input":"PASS","private_sources":"HASH_VERIFIED" if dependency_dir else "EXTERNAL",
            "runner":"HASH_VERIFIED" if runner else "EXTERNAL","model_weights":"HASH_VERIFIED" if weights else "EXTERNAL",
            "assembled":install is not None,"executions":0,"execution_authorized":False}

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root",type=Path)
    parser.add_argument("--runner",type=Path)
    parser.add_argument("--weights",type=Path)
    parser.add_argument("--assemble",type=Path)
    parser.add_argument("--execution-directory")
    parser.add_argument("--cache-directory")
    args=parser.parse_args()
    print(json.dumps(check(Path(__file__).resolve().parent,args.source_root,args.runner,args.weights,args.assemble,
                           args.execution_directory,args.cache_directory),sort_keys=True))

