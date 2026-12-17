"""Server-owned release grants. Only the transport can charge a physical request."""
import hashlib
import json
from pathlib import Path

INITIAL = {"uniprot": 5, "europepmc": 15, "pubmed": 10, "chembl": 42,
           "iuphar": 7, "rcsb": 15, "pubchem": 6}
UPDATE = {"uniprot": 2, "europepmc": 6, "pubmed": 4, "chembl": 16,
          "iuphar": 2, "rcsb": 6, "pubchem": 4}
SOURCE = {s: 2 * INITIAL[s] + UPDATE[s] for s in INITIAL}
OPENING = {
    "RC1.primary":6, "RC1.independent":6, "RC2.primary":10, "RC2.independent":9,
    "RC3.primary":4, "RC3.independent":2, "RC4.primary":4, "RC4.independent":5,
    "RC5.primary":3, "RC5.independent":1, "FINAL_REVIEW.reserve":6,
    "DETAIL_REVIEW.reserve":2, "INSTANCE_REVIEW.reserve":2,
}
MODES = {"candidate_rc", "formal_validation", "product"}
CONFIG_FILE = "release-budget.json"


def policy(root):
    path = Path(root) / CONFIG_FILE
    if path.is_file():
        data = json.loads(path.read_bytes())
    else:
        # Upgrades preserve the historical capped ledger. Fresh ordinary installations
        # need no special release configuration to start new, independently bounded tasks.
        ledger = Path(root) / "requests.json"
        previous = json.loads(ledger.read_bytes()) if ledger.exists() else []
        data = {"mode": "formal_validation" if any(not r.get("budget_mode") for r in previous) else "product"}
    if not isinstance(data, dict) or data.get("mode") not in MODES:
        raise ValueError("INVALID_DISCOVERY_BUDGET_POLICY")
    caps = data.get("source_package_target_caps", {})
    if not isinstance(caps, dict):
        raise ValueError("INVALID_SOURCE_PACKAGE_TARGET_CAPS")
    for wallet, source_limits in caps.items():
        if wallet not in OPENING or wallet.endswith(".reserve") or not isinstance(source_limits, dict):
            raise ValueError("INVALID_SOURCE_PACKAGE_TARGET_CAPS")
        for source, ceiling in source_limits.items():
            if source not in SOURCE or type(ceiling) is not int or not 0 <= ceiling <= SOURCE[source]:
                raise ValueError("INVALID_SOURCE_PACKAGE_TARGET_CAPS")
    return data


def new_binding(root, journey, run_id, phase, *, requested_mode=None):
    """Called under requests.lock. Persist assignment before the first network attempt."""
    from .public_evidence_transport import atomic
    path = root / "budget-bindings.json"
    bindings = json.loads(path.read_bytes()) if path.exists() else {}
    key = hashlib.sha256(json.dumps([str(journey), str(run_id)]).encode()).hexdigest()
    if key in bindings:
        return bindings[key]
    current = policy(root)
    mode = requested_mode or current["mode"]
    if mode not in MODES or mode != current["mode"]:
        raise ValueError("DISCOVERY_BUDGET_SCOPE_CHANGED")
    target = current.get("journeys", {}).get(str(journey))
    if mode == "candidate_rc" and target not in {"primary", "independent"}:
        raise ValueError("RELEASE_JOURNEY_NOT_AUTHORIZED")
    binding = {"mode": mode, "target": target, "phase": phase}
    # Historical tasks retain their original release grant even after a mode change.
    old_path = root / "requests.json"
    if old_path.exists():
        for row in json.loads(old_path.read_bytes()):
            if row["journey"] == str(journey) and row["run_id"] == str(run_id):
                binding = {"mode": row.get("budget_mode", "formal_validation"),
                           "phase": row.get("budget_phase", row["phase"]), "target": row.get("budget_target")}
                break
    bindings[key] = binding
    atomic(path, json.dumps(bindings, sort_keys=True).encode())
    return binding


def current_limits(root):
    limits = OPENING.copy()
    path = root / "budget-transfers.json"
    events = json.loads(path.read_bytes()) if path.exists() else []
    for event in events:
        limits[event["from"]] -= event["amount"]
        limits[event["to"]] += event["amount"]
    return limits, len(events)


def transfer(root, donor, recipient, amount, reason):
    """Transfer unspent package.target units; changes to both dimensions are atomic."""
    from .public_evidence_transport import atomic, lock, utc
    root = Path(root)
    with lock(root / "requests.lock"):
        if policy(root)["mode"] != "candidate_rc":
            raise ValueError("TRANSFER_NOT_AUTHORIZED")
        path = root / "requests.json"
        rows = json.loads(path.read_bytes()) if path.exists() else []
        limits, revision = current_limits(root)
        if (donor not in limits or recipient not in limits or donor == recipient or type(amount) is not int
                or amount < 1 or not isinstance(reason, str) or not reason.strip()):
            raise ValueError("INVALID_BUDGET_TRANSFER")
        destinations = {"FINAL_REVIEW.reserve":"RC1", "DETAIL_REVIEW.reserve":"RC2",
                        "INSTANCE_REVIEW.reserve":"RC4"}
        if donor in destinations and recipient.split(".")[0] != destinations[donor]:
            raise ValueError("PROTECTED_RESERVE")
        spent = {}
        for key in (donor, recipient):
            group, target = key.split(".")
            spent[key] = [r for r in rows if r.get("budget_mode") == "candidate_rc" and
                          r.get("work_package") == group and r.get("budget_target") == target]
        used = {key:len(values) for key, values in spent.items()}
        if limits[donor] - used[donor] < amount:
            raise ValueError("TRANSFER_EXCEEDS_UNSPENT_GRANT")
        if donor.startswith("RC2.") and limits[donor] - used[donor] - amount < max(
                0, 4 - sum(bool(r.get("detail_request")) for r in spent[donor])):
            raise ValueError("PROTECTED_DETAIL_ALLOWANCE")
        item = {"from":donor, "to":recipient, "amount":amount, "reason":reason.strip(),
                "at":utc(), "revision":revision + 1, "used":used,
                "before":{donor:limits[donor], recipient:limits[recipient]},
                "remaining":{donor:limits[donor] - used[donor] - amount,
                             recipient:limits[recipient] - used[recipient] + amount}}
        path = root / "budget-transfers.json"
        events = json.loads(path.read_bytes()) if path.exists() else []
        events.append(item)
        atomic(path, json.dumps(events, indent=2, sort_keys=True).encode())
        return item


def allowance(root, rows, binding, journey, run_id, source, package, detail=None):
    if source not in SOURCE:
        return 0
    mode, phase = binding["mode"], binding["phase"]
    current = policy(root)
    if current["mode"] != mode:
        return 0
    if mode == "product":
        task_rows = [r for r in rows if r.get("budget_mode") == mode and r["journey"] == journey
                     and r["run_id"] == run_id]
        source_caps = INITIAL if phase == "initial" else UPDATE
        return max(0, min(sum(source_caps.values()) - len(task_rows),
                          source_caps[source] - sum(r["source"] == source for r in task_rows)))
    release = [r for r in rows if r.get("budget_mode") != "product"]
    source_used = sum(r["source"] == source for r in release)
    limits = [240 - len(release), SOURCE[source] - source_used]
    # A release wallet may reserve a scarce official source across authenticated
    # journeys. Failed attempts, redirects and retries are already ledger rows.
    caps = current.get("source_package_target_caps", {})
    target = binding.get("target")
    if caps and target is None and any(k.startswith(package+".") for k in caps):
        return 0
    source_cap = caps.get(f"{package}.{target}", {}).get(source)
    if source_cap is not None:
        charged = sum(r.get("budget_mode") == mode and r.get("budget_target") == target
                      and r.get("work_package") == package and r["source"] == source for r in release)
        limits.append(source_cap - charged)
    if mode == "candidate_rc":
        rc = [r for r in release if r.get("budget_mode") == mode]
        grants, _ = current_limits(root)
        target = binding["target"]
        wallet = f"{package}.{target}"
        spent = [r for r in rc if r.get("work_package") == package and r.get("budget_target") == target]
        left = grants.get(wallet, 0) - len(spent)
        limits.extend([151 - len(release), 60 - len(rc), left])
        if package == "RC2" and detail is False:
            detail_used = sum(r["source"] == "chembl" and bool(r.get("detail_request")) for r in spent)
            limits.append(left - max(0, 4 - detail_used))
        if package == "RC1" and source == "europepmc":
            limits.append(left - max(0, 2 - sum(r["source"] == "pubmed" for r in spent)))
    else:
        initial = [r for r in release if r.get("budget_phase", r["phase"]) == "initial"]
        non_initial = [r for r in release if r.get("budget_phase", r["phase"]) != "initial"]
        if phase == "initial":
            limits.extend([2 * INITIAL[source] - sum(r["source"] == source for r in initial),
                           INITIAL[source] - sum(r["source"] == source and r["journey"] == journey for r in initial)])
        else:
            limits.append(40 - len(non_initial))
            if phase == "update":
                limits.append(UPDATE[source] - sum(r["source"] == source for r in non_initial))
    return max(0, min(limits))
