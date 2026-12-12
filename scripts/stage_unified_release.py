"""Build an immutable product release and its launcher pointers only from a frozen Git SHA."""
from pathlib import Path
import argparse,hashlib,json,os,re,shutil,subprocess,sys
from unified_ops_protection import D, OLD, ACCEPT, hash_file, require, read, put, now
from unified_ops_replica import verified_proof

def git(path,*args):
    return subprocess.check_output(["git","-c","safe.directory="+path.as_posix(),"-C",str(path),*args],text=True).strip()
def immutable(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.exists():require(path.read_bytes()==data,"immutable destination differs");return
    with path.open("xb") as f:f.write(data)
def stage_d2_provider(repo, deployment_root, previous):
    """Publish the Git-managed profile after matching the current pinned D2 manifest."""
    source = repo / "config/d2-input-provider/profile-v2.json"
    profile = source.read_bytes()
    digest = hashlib.sha256(profile).hexdigest()
    require(digest == previous["provider_sha256"], "Git-managed D2 provider differs from pinned profile")
    relative = "runtime/d2-input-provider/profile-v2.json"
    target = deployment_root / relative
    require(target.resolve() == target, "indirect D2 runtime provider path")
    immutable(target, profile)
    return dict(previous, provider_relative_path=relative, provider_sha256=digest)

def launcher_for_release(original, old_sha, old_runtime, new_sha, new_runtime):
    """Update the release pins, preserving previously configured launcher settings."""
    for reference in (old_sha, new_sha):
        require(re.fullmatch("[0-9a-f]{40}", reference), "invalid launcher release SHA")
    for reference in (old_runtime, new_runtime):
        require(re.fullmatch("[0-9a-f]{64}", reference), "invalid launcher runtime hash")
    require(original.count(old_sha.encode()) == 1 and original.count(old_runtime.encode()) == 1,
            "unexpected launcher version binding")
    launcher = original.replace(old_sha.encode(), new_sha.encode()).replace(old_runtime.encode(), new_runtime.encode())
    defaults = {
        b"ASSIGN_AGENT_AUTH_MODE": b"local-byok",
        b"ASSIGN_ARCHIVED_PROVENANCE_ROOT": rb"D:\ASSIGN\runtime\m23-archived-provenance",
        b"ASSIGN_LOOPBACK_WEB_PORT": b"20770",
        b"ASSIGN_DISCOVERY_RECOVER_ON_START": b"0",
    }
    additions = []
    for name, value in defaults.items():
        assignment = rb'(?im)^\s*set\s+"?' + re.escape(name) + rb'='
        count = len(re.findall(assignment, launcher))
        require(count <= 1, "duplicate launcher environment assignment")
        if not count:
            additions.append(b'set "' + name + b'=' + value + b'"')
    if additions:
        newline = b"\r\n" if b"\r\n" in launcher else b"\n"
        marker = re.search(rb"(?im)^setlocal\b[^\r\n]*(?:\r\n|\n)", launcher)
        require(marker is not None, "unknown launcher grammar")
        offset = marker.end()
        launcher = launcher[:offset] + newline.join(additions) + newline + launcher[offset:]
    return launcher

def check_receipts(path,required,sha,scope):
    rat=read(path)
    require(rat["release_sha"]==sha and rat["env"]==scope,"acceptance index binding mismatch")
    for case in required:
        item=rat["gates"][case];f=Path(item["path"]).resolve(strict=True)
        require(f.is_relative_to(ACCEPT.resolve()) and hash_file(f)==item["sha256"],"gate file not bound: "+case)
        receipt=read(f)
        require(receipt["gate"]==case and receipt["release_sha"]==sha and receipt["environment"]==scope and receipt["status"]=="PASS","gate not passed: "+case)
    return rat
def verify_web_api_binding(work,port):
    routes=read(work/".next/routes-manifest.json")["rewrites"]
    if isinstance(routes,dict):
        require(not routes.get("beforeFiles") and not routes.get("fallback"),"unverified secondary rewrite")
        routes=routes["afterFiles"]
    require(len(routes)==1 and routes[0].get("source")=="/api/v1/:path*" and
            routes[0].get("destination")==f"http://127.0.0.1:{port}/api/v1/:path*","incorrect browser API binding")

def verify_existing_stage(receipt,sha,proof_file,evidence,work):
    result=read(receipt)
    require(result["new"]==sha and result["old"]==OLD and result["status"]=="PASS","staged release identity changed")
    require(result["protection_sha256"]==hash_file(proof_file) and result["isolation_sha256"]==hash_file(evidence),"staged release evidence changed")
    require(result["git_tree"]==git(work.parents[1],"rev-parse","HEAD^{tree}") and
            result["build_id"]==(work/".next/BUILD_ID").read_text().strip(),"staged build changed")
    require(result["old_pointer"]==hash_file(receipt.parent/"old.cmd") and result["new_pointer"]==hash_file(receipt.parent/"new.cmd"),"staged launcher changed")
    for manifest in ("old_manifest","new_manifest"):
        digest=result[manifest]
        require(re.fullmatch("[0-9a-f]{64}",digest) and hash_file(D/"runtime/m2-releases"/(digest+".json"))==digest,"release manifest changed")
    require(result["routes_sha256"]==hash_file(work/".next/routes-manifest.json"),"staged browser routes changed")
    verify_web_api_binding(work,20771)

def stage(sha,proof_file,evidence):
    root,doc=verified_proof(proof_file)
    require(re.fullmatch(r"[0-9a-f]{40}",sha) and sha!=OLD,"invalid frozen SHA")
    index=check_receipts(evidence,("V1","V3A","V5","V6"),sha,"isolation")
    require(index["protection_sha256"]==hash_file(proof_file),"acceptance used a different capture")
    repo=Path(__file__).resolve().parents[1];require(git(repo,"rev-parse","HEAD")==sha and not git(repo,"status","--porcelain","--untracked-files=no"),"working tree is not frozen")
    dst=D/"releases"/sha;work=dst/"skill_agent_phase1_2/web";deps=repo/"skill_agent_phase1_2/web"
    directory=ACCEPT/("release-"+sha)
    receipt=directory/"RELEASE_STAGED.json"
    if receipt.exists():
        require(git(dst,"rev-parse","HEAD")==sha and not git(dst,"status","--porcelain","--untracked-files=no"),"staged source changed")
        verify_existing_stage(receipt,sha,proof_file,evidence,work)
        print(str(receipt));return
    live=D/"Open-ASSIGN.cmd"
    require(sha.encode() not in live.read_bytes(),"cannot build in the active launcher release")
    for role in ("API","Web"):
        service_file=D/"runtime/service"/(role+".json")
        role_record=read(service_file)
        require(role_record.get("release_sha")!=sha and sha not in json.dumps(role_record),"cannot rebuild a currently running release")
    if not dst.exists():
        subprocess.run(["git","-c","core.autocrlf=false","clone","--no-checkout","--no-hardlinks","--local",str(repo),str(dst)],check=True)
        git(dst,"-c","core.autocrlf=false","checkout","--detach",sha)
    require(git(dst,"rev-parse","HEAD")==sha and git(dst,"rev-parse","HEAD^{tree}")==git(repo,"rev-parse","HEAD^{tree}") and not git(dst,"status","--porcelain","--untracked-files=no"),"staging differs from frozen source")
    require(hash_file(work/"package-lock.json")==hash_file(deps/"package-lock.json"),"dependency lock mismatch")
    if not (work/"node_modules").is_dir():shutil.copytree(deps/"node_modules",work/"node_modules",symlinks=True)
    # Build for production's actual API origin; no dependency downloads or scientific execution.
    env=dict(os.environ,ASSIGN_LOOPBACK_API_PORT="20771",ASSIGN_LOOPBACK_WEB_PORT="20770",NEXT_TELEMETRY_DISABLED="1",npm_config_offline="true")
    subprocess.run(["node",str(work/"node_modules/next/dist/bin/next"),"build","--webpack"],cwd=work,env=env,check=True,timeout=600)
    verify_web_api_binding(work,20771)
    old=read(root/"config/runtime/service/Web.json")["m2_manifest"]
    cfg_file=D/"runtime/m2-releases"/(old+".json");require(hash_file(cfg_file)==old,"old M2 manifest changed")
    cfg=read(cfg_file)
    require(set(cfg)=={"contract","release_sha","profile","provider_relative_path","provider_sha256"} and cfg["release_sha"]==OLD and cfg["profile"]=="product","invalid old M2 contract")
    require(hash_file(D/cfg["provider_relative_path"])==cfg["provider_sha256"],"D2 provider manifest changed")
    cfg=stage_d2_provider(dst,D,cfg)
    cfg["release_sha"]=sha;raw=json.dumps(cfg,separators=(",",":"),ensure_ascii=False).encode()
    mh=hashlib.sha256(raw).hexdigest();immutable(D/"runtime/m2-releases"/(mh+".json"),raw)
    directory=ACCEPT/("release-"+sha);directory.mkdir(exist_ok=True)
    live=D/"Open-ASSIGN.cmd";original=(root/"config/Open-ASSIGN.cmd").read_bytes()
    require(live.read_bytes()==original and original.count(OLD.encode())==original.count(old.encode())==1,"original launcher drift")
    n=launcher_for_release(original,OLD,old,sha,mh)
    immutable(directory/"old.cmd",original);immutable(directory/"new.cmd",n)
    result=dict(status="PASS",old=OLD,new=sha,old_manifest=old,new_manifest=mh,build_id=(work/".next/BUILD_ID").read_text().strip(),routes_sha256=hash_file(work/".next/routes-manifest.json"),git_tree=git(dst,"rev-parse","HEAD^{tree}"),old_pointer=hash_file(directory/"old.cmd"),new_pointer=hash_file(directory/"new.cmd"),protection=str(Path(proof_file).resolve()),protection_sha256=hash_file(proof_file),isolation_evidence=str(Path(evidence).resolve()),isolation_sha256=hash_file(evidence))
    immutable(directory/"RELEASE_STAGED.json",json.dumps(result,indent=2).encode());print(str(directory/"RELEASE_STAGED.json"))
if __name__=="__main__":
    a=argparse.ArgumentParser(description=__doc__);a.add_argument("--sha",required=True);a.add_argument("--protection",required=True,type=Path);a.add_argument("--evidence",required=True,type=Path);o=a.parse_args();stage(o.sha,o.protection,o.evidence)
