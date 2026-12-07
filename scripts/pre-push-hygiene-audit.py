"""Report Git history findings and whether the reviewed ASSIGN commit can be pushed."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.error import URLError
from urllib.request import Request, urlopen


BASELINE = "2b442bc"
TARGET = "Evanxy666-ux/ASSIGN-scientific-workspace"
HANDOFF_STATE = Path("D:/ASSIGN/qa/m3-agent-handoff/handoff_state.json")
PUBLIC_REPO_AUTH = Path("D:/ASSIGN/qa/m3-agent-handoff/user_public_repo_authorization.json")
MAX_BLOB_BYTES = 10_000_000
FORBIDDEN_DIRECTORIES = {
    b"artifacts", b"environments", b"postgres", b"qa", b"releases", b"runtime", b"secrets",
}
FORBIDDEN_EXTENSIONS = (b".ckpt", b".dpapi", b".dump", b".ppk")
CONTENT_RULES = {
    "API_KEY": re.compile(rb"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{16,}"),
    "GITHUB_TOKEN": re.compile(rb"(?<![A-Za-z0-9_])(?:ghp_|gho_|ghu_|ghs_|ghr_|github_pat_)[A-Za-z0-9_]{16,}"),
    "LOCAL_USER_HOME_PATH": re.compile(
        rb"(?i)(?:[a-z]:[\\/]+users|/users|/home)[\\/]+"
        rb"(?!(?:public|default|all users|user|your_user|example|placeholder|runner|ubuntu|root|test|alice|bob)"
        rb"(?:[\\/\"\x27\s]|$))[a-z0-9._-]+[\\/]"
    ),
    "PRIVATE_KEY": re.compile(
        rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"
        rb"|PuTTY-User-Key-File-[23]:"
    ),
    "PLAINTEXT_PASSWORD": re.compile(
        rb"""(?im)^\s*["']?(?:password|ssh_password|pgpassword|db_password)["']?"""
        rb"""\s*[:=]\s*(["'])([A-Za-z0-9_!@#$%^&*.+/?~-]{8,})\1"""
    ),
}
PLACEHOLDER_PASSWORD_PREFIXES = (b"your_", b"changeme", b"example", b"placeholder")
HEX_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


class ScanError(Exception):
    """Expected failure with a safe diagnostic that contains no Git output."""


class Git:
    def __init__(self, repo):
        self.command = [
            "git", "--no-optional-locks", "--no-replace-objects", "--no-lazy-fetch",
            "-c", f"safe.directory={repo.as_posix()}", "-C", str(repo),
        ]

    def read(self, *args, input_data=None):
        result = subprocess.run(
            [*self.command, *args], input=input_data, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, check=False,
        )
        if result.returncode:
            raise ScanError(f"GIT_{args[0].upper().replace('-', '_')}_FAILED")
        return result.stdout

    def commit(self, name):
        return self.read("rev-parse", "--verify", "--end-of-options", name + "^{commit}").strip()


def query_visibility():
    """Use existing GitHub CLI authorization, or confirm public access anonymously."""
    try:
        result = subprocess.run(
            ["gh", "repo", "view", f"github.com/{TARGET}", "--json", "nameWithOwner,visibility"],
            env={**os.environ, "GH_PROMPT_DISABLED": "1"},
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False, timeout=15,
        )
        if result.returncode == 0:
            repo = json.loads(result.stdout)
            if repo.get("nameWithOwner", "").casefold() == TARGET.casefold():
                visibility = repo.get("visibility")
                if visibility in {"PRIVATE", "PUBLIC", "INTERNAL"}:
                    return visibility
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
        pass

    try:
        request = Request(
            f"https://api.github.com/repos/{TARGET}",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "ASSIGN-hygiene-audit"},
        )
        with urlopen(request, timeout=15) as response:
            repo = json.load(response)
        if (
            repo.get("full_name", "").casefold() == TARGET.casefold()
            and repo.get("visibility") == "public"
            and repo.get("private") is False
        ):
            return "PUBLIC"
    except (URLError, OSError, ValueError, AttributeError):
        pass
    return "UNKNOWN"


def content_findings(content):
    variants = (content,)
    if b"\x00" in content:
        variants += (content.replace(b"\x00", b""),)
    for rule, pattern in CONTENT_RULES.items():
        for variant in variants:
            hits = pattern.finditer(variant)
            if rule == "PLAINTEXT_PASSWORD":
                if any(not hit[2].lower().startswith(PLACEHOLDER_PASSWORD_PREFIXES) for hit in hits):
                    yield rule
                    break
            elif next(hits, None):
                yield rule
                break


def path_findings(path):
    parts = path.lower().split(b"/")
    if FORBIDDEN_DIRECTORIES.intersection(parts[:-1]):
        yield "FORBIDDEN_DIRECTORY"
    name = parts[-1]
    if name.endswith(FORBIDDEN_EXTENSIONS):
        yield "FORBIDDEN_EXTENSION"
    if name == b".env" or name.startswith((b"known_hosts", b"id_rsa", b"id_ed25519")):
        yield "FORBIDDEN_CREDENTIAL_PATH"


def object_inventory(git, object_ids):
    fmt = "--batch-check=%(objectname) %(objecttype) %(objectsize)"
    lines = git.read("cat-file", fmt, input_data=b"\n".join(sorted(object_ids)) + b"\n")
    inventory = {}
    for line in lines.splitlines():
        fields = line.split()
        if len(fields) != 3:
            raise ScanError("GIT_OBJECT_MISSING")
        oid, kind, size = fields
        inventory[oid] = (kind, int(size))
    if set(inventory) != object_ids:
        raise ScanError("GIT_OBJECT_INVENTORY_INCOMPLETE")
    return inventory


def read_object_contents(git, objects, inventory):
    """Read selected small objects through one persistent Git process."""
    with subprocess.Popen(
        [*git.command, "cat-file", "--batch"], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as process:
        try:
            for oid in objects:
                kind, size = inventory[oid]
                process.stdin.write(oid + b"\n")
                process.stdin.flush()
                expected = [oid, kind, str(size).encode("ascii")]
                if process.stdout.readline().split() != expected:
                    raise ScanError("GIT_OBJECT_BATCH_HEADER_MISMATCH")
                content = process.stdout.read(size)
                if len(content) != size or process.stdout.read(1) != b"\n":
                    raise ScanError("GIT_OBJECT_BATCH_TRUNCATED")
                yield oid, content
            process.stdin.close()
            if process.wait():
                raise ScanError("GIT_OBJECT_BATCH_FAILED")
        finally:
            if process.poll() is None:
                process.kill()


def scan_history(git, base, head):
    if git.read("rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ScanError("SHALLOW_HISTORY")
    git.read("merge-base", "--is-ancestor", base.decode("ascii"), head.decode("ascii"))
    commit_range = (base + b".." + head).decode("ascii")
    commits = git.read("rev-list", "--reverse", "--topo-order", commit_range).splitlines()
    reachable = set(git.read("rev-list", "--objects", "--no-object-names", commit_range).splitlines())

    # Preserve every historical path even when Git lists a reused blob only once.
    blob_paths = {}
    entries = {}
    for commit in commits or [head]:
        listing = git.read("ls-tree", "-r", "-z", commit.decode("ascii"))
        for line in listing.split(b"\0"):
            if line:
                payload, path = line.split(b"\t", 1)
                _mode, kind, oid = payload.split()
                entries.setdefault((oid, path), commit)
                if kind == b"blob":
                    blob_paths.setdefault(oid, set()).add(path)

    inventory = object_inventory(git, reachable | set(blob_paths))
    blobs = {oid for oid, (kind, _size) in inventory.items() if kind == b"blob"}
    if blobs != set(blob_paths):
        raise ScanError("GIT_BLOB_PATH_INVENTORY_INCOMPLETE")
    findings = []

    def add(rule, oid, commit, path=None):
        finding = {"rule": rule, "object": oid.decode("ascii"), "commit": commit.decode("ascii")}
        if path is not None:
            finding["path"] = (
                "<REDACTED>" if any(content_findings(path)) else path.decode("utf-8", "backslashreplace")
            )
        if oid in blobs:
            finding["size_bytes"] = inventory[oid][1]
        findings.append(finding)

    for (oid, path), commit in entries.items():
        for rule in path_findings(path):
            add(rule, oid, commit, path)
    for oid in sorted(blobs):
        if inventory[oid][1] > MAX_BLOB_BYTES:
            for path in sorted(blob_paths[oid]):
                add("BLOB_TOO_LARGE", oid, entries[oid, path], path)

    readable = sorted(oid for oid in blobs if inventory[oid][1] <= MAX_BLOB_BYTES)
    for oid, content in read_object_contents(git, [*commits, *readable], inventory):
        for rule in content_findings(content):
            if oid in blobs:
                for path in sorted(blob_paths[oid]):
                    add(rule, oid, entries[oid, path], path)
            else:
                add(rule, oid, oid)
    return len(commits), len(blobs), findings


def public_repo_authorized(path):
    try:
        authorization = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    if not isinstance(authorization, dict):
        return False
    target = authorization.get("target_repository")
    return (
        authorization.get("schema_version") == "1.0"
        and isinstance(target, str)
        and target.casefold() == TARGET.casefold()
        and authorization.get("allow_public_push") is True
    )


def formally_approved(commit, tree):
    try:
        state = json.loads(HANDOFF_STATE.read_text(encoding="utf-8-sig"))
        phase = state["phase"]
        lock = state["approved_artifact_lock"]
        review = state["agy_review"]
        submission = state["codex_submission"]
        manifest = lock["release_manifest_sha256"]
        return (
            state["schema_version"] == "1.2"
            and phase in {"PHASE_A", "PHASE_B"}
            and state["status"] == "FORMAL_APPROVED"
            and state["gate"] == "TAG_AND_PUSH"
            and state["active_owner"] == "CODEX"
            and review["verdict"] == "FORMAL_APPROVED"
            and review["reviewed_gate"] == submission["gate"] == "FORMAL_CUTOVER"
            and lock["approved_phase"] == review["reviewed_phase"] == submission["phase"] == phase
            and lock["commit_sha"] == review["reviewed_commit_sha"] == submission["commit_sha"] == commit
            and lock["tree_sha"] == submission["tree_sha"] == tree
            and (review.get("approved_tree_sha") or tree) == tree
            and HEX_SHA256.fullmatch(manifest) is not None
            and review["release_manifest_sha256"] == submission["release_manifest_sha256"] == manifest
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Local ASSIGN Git worktree.")
    parser.add_argument("--head", default="HEAD", help="Commit to audit, resolved once before scanning.")
    parser.add_argument("--public-auth-file", type=Path, default=PUBLIC_REPO_AUTH,
                        help="Local public repository authorization JSON.")
    args = parser.parse_args(argv)
    git = Git(args.repo.resolve())
    report = {
        "schema_version": "1",
        "observed_at_utc": datetime.now(timezone.utc).isoformat(),
        "target_repository": TARGET,
        "max_blob_size_bytes": MAX_BLOB_BYTES,
        "history_status": "INCOMPLETE",
        "findings": [],
        "push_allowed": False,
    }
    blockers = []
    try:
        base, head = git.commit(BASELINE), git.commit(args.head)
        sha = head.decode("ascii")
        tree = git.read("rev-parse", sha + "^{tree}").strip().decode("ascii")
        report.update(base_commit=base.decode("ascii"), commit_sha=sha, tree_sha=tree)
        commits, blobs, findings = scan_history(git, base, head)
        report.update(
            history_status="BLOCKED" if findings else "CLEAN",
            commits_scanned=commits, blobs_scanned=blobs, findings=findings,
        )
        if findings:
            blockers.append("HISTORY_FINDINGS")
    except ScanError as error:
        blockers.append("HISTORY_SCAN_INCOMPLETE")
        report["scan_error"] = str(error)
    except (OSError, ValueError):
        blockers.append("HISTORY_SCAN_INCOMPLETE")
        report["scan_error"] = "LOCAL_GIT_IO_OR_FORMAT_ERROR"

    visibility = query_visibility()
    report["repository_visibility"] = visibility
    report["public_push_authorized"] = visibility == "PUBLIC" and public_repo_authorized(args.public_auth_file)
    if visibility == "PUBLIC":
        if not report["public_push_authorized"]:
            blockers.append("PUBLIC_REPO_REQUIRES_USER_CONFIRMATION")
    elif visibility != "PRIVATE":
        blockers.append("PRIVATE_REPO_NOT_CONFIRMED")
    if not formally_approved(report.get("commit_sha"), report.get("tree_sha")):
        blockers.append("FORMAL_APPROVAL_REQUIRED")
    report["push_blockers"] = blockers
    report["push_allowed"] = not blockers
    print(json.dumps(report, indent=2, sort_keys=True))
    return 2 if blockers else 0


if __name__ == "__main__":
    sys.exit(main())
