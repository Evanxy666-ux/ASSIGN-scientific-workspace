"""Replayable, evidence-limited parent prioritization. No execution or authorization."""
import json
import math
import sys
from collections import defaultdict

from .chemical_diversity import FINGERPRINT_POLICY, distance_matrix, structure_evidence
from .contracts import digest, is_sha256


TARGET_AXES = ("predicted_median_nm", "seed_spread_nm", "reference_jaccard", "anchor_coverage")
OPPORTUNITY = "editable_property_opportunity"
OBJECTIVES = {
    "BALANCED_OPTIMIZATION": (*TARGET_AXES, OPPORTUNITY),
    "TARGET_EVIDENCE_PRIORITY": TARGET_AXES,
    "DEVELOPABILITY_OPPORTUNITY": (OPPORTUNITY,),
    "CHEMICAL_DIVERSITY": TARGET_AXES,
}
DIRECTION = {axis: (-1 if axis in TARGET_AXES[:2] else 1) for axis in (*TARGET_AXES, OPPORTUNITY)}
UNITS = dict(zip(TARGET_AXES, ("nM", "nM", "fraction", "fraction")))
POLICY_VERSION = "assign.parent-prioritization.v1.1"


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def metric_problem(axis, fact):
    if not isinstance(fact, dict) or not finite(fact.get("value")):
        return "MISSING_METRIC:" + axis
    if fact.get("status") != "QUALIFIED":
        return "INVALID_METRIC:" + axis
    if fact.get("kind") == "ADMET" and fact.get("applicability") != "ESTABLISHED":
        return "APPLICABILITY_UNVERIFIED:" + axis
    if not all(nonempty(fact.get(k)) for k in ("unit", "scope", "source")):
        return "METRIC_PROVENANCE_MISSING:" + axis
    value = fact["value"]
    if axis in UNITS and fact["unit"] != UNITS[axis]:
        return "INVALID_METRIC:" + axis
    if value < 0 or (axis == "predicted_median_nm" and value == 0):
        return "INVALID_METRIC:" + axis
    if axis in TARGET_AXES[2:] and value > 1:
        return "INVALID_METRIC:" + axis
    return None


def cohort_rows(candidates, axes, stage):
    """Merge genuine aliases only. Conflicting alias evidence cannot create a stronger record."""
    grouped, aliases, structures = defaultdict(list), {}, {}
    for item in sorted(candidates, key=lambda row: row["molecule_id"]):
        key = item["molecule_id"]
        if not nonempty(key) or key in aliases:
            raise ValueError("UNIQUE_MOLECULE_IDS_REQUIRED")
        aliases[key] = key
        reasons = []
        eligible = item.get("screening_eligible") is True
        editable = item.get("optimization_editable") is True
        if not eligible:
            reasons.append("SCREENING_INELIGIBLE")
        if not editable:
            reasons.append("EDITABILITY_UNVERIFIED")
        identity = item.get("identity_hash")
        canonical, fp, scaffold = None, None, None
        if is_sha256(identity):
            try:
                canonical, fp, scaffold = structure_evidence(
                    item.get("canonical_isomeric_smiles"), item.get("full_inchikey"))
            except ValueError:
                reasons.append("STRUCTURE_IDENTITY_UNVERIFIED")
        else:
            reasons.append("STRUCTURE_IDENTITY_UNVERIFIED")
        facts = {}
        for axis, raw in sorted((item.get("metrics") or {}).items()):
            if not isinstance(raw, dict):
                continue
            fact = {k: raw[k] for k in ("value", "unit", "scope", "source", "status", "kind", "applicability")
                    if k in raw}
            if not finite(fact.get("value")):
                fact["value"] = None
            facts[axis] = fact
        for axis in axes:
            problem = metric_problem(axis, facts.get(axis))
            if problem:
                reasons.append(problem)
        off = item.get("off_target_evidence") or {}
        if stage == "EVIDENCE_INFORMED":
            if off.get("status") != "QUALIFIED" or not all(nonempty(off.get(k)) for k in ("source", "scope")):
                reasons.append("OFF_TARGET_EVIDENCE_UNQUALIFIED")
        row = {
            "molecule_id": key, "identity_hash": identity, "full_inchikey": item.get("full_inchikey"),
            "screening_eligible": eligible, "optimization_editable": editable,
            "canonical_isomeric_smiles": canonical, "scaffold": scaffold,
            "scaffold_status": "UNAVAILABLE" if fp is None else ("RING_SCAFFOLD" if scaffold else "ACYCLIC"),
            "reason_codes": reasons, "facts": facts, "off_target_evidence": off,
            "eligibility_reasons": sorted(set(item.get("eligibility_reasons") or [])),
            "editability_reasons": sorted(set(item.get("editability_reasons") or [])),
        }
        if fp is not None:
            structures[key] = fp
        # InChIKey alone cannot distinguish every possible registered graph.
        grouped[(item.get("full_inchikey"), canonical) if canonical is not None else (None, key)].append(row)
    representatives = {}
    graph_groups = defaultdict(set)
    for group in grouped.values():
        representative = group[0]
        key = representative["molecule_id"]
        gate_fields = ("screening_eligible", "optimization_editable", "reason_codes")
        def qualification(row):
            signature = {axis: {k: v for k, v in row["facts"].get(axis, {}).items() if k != "source"}
                         for axis in axes}
            return [row['identity_hash'], signature, [row[k] for k in gate_fields], row["off_target_evidence"].get("scope")]
        if any(qualification(row) != qualification(representative) for row in group[1:]):
            representative["reason_codes"].append("ALIAS_EVIDENCE_CONFLICT")
        representative["aliases"] = [row["molecule_id"] for row in group[1:]]
        representative["alias_evidence"] = [
            {"molecule_id": row["molecule_id"], "identity_hash": row["identity_hash"],
             "sources": {axis: fact.get("source") for axis, fact in row["facts"].items()}}
            for row in group[1:]]
        representatives[key] = representative
        for row in group:
            aliases[row["molecule_id"]] = key
            if is_sha256(row["identity_hash"]):
                graph_groups[row["identity_hash"]].add(key)
    # A registry hash resolving to different molecular graphs is a hard identity collision.
    for keys in graph_groups.values():
        if len(keys) > 1:
            for key in keys:
                representatives[key]["reason_codes"].append("IDENTITY_HASH_CONFLICT")
    qualified = [row for row in representatives.values() if not row["reason_codes"]]
    for axis in axes:
        scope = {(row["facts"][axis]["unit"], row["facts"][axis]["scope"]) for row in qualified}
        if len(scope) > 1:
            for row in qualified:
                row["reason_codes"].append("INCOMPARABLE_SCOPE:" + axis)
    if stage == "EVIDENCE_INFORMED" and len({r["off_target_evidence"]["scope"] for r in qualified}) > 1:
        for row in qualified:
            row["reason_codes"].append("INCOMPARABLE_SCOPE:off_target")
    return representatives, aliases, structures

def pareto_fronts(values):
    """Non-dominated sorting, considering the identical ordered axes for every row."""
    ids = sorted(values)
    dominates = {key: [] for key in ids}
    incoming = dict.fromkeys(ids, 0)
    for pos, left in enumerate(ids):
        for right in ids[pos + 1:]:
            a, b = values[left], values[right]
            if a == b:
                continue
            if all(x >= y for x, y in zip(a, b)):
                winner, loser = left, right
            elif all(x >= y for x, y in zip(b, a)):
                winner, loser = right, left
            else:
                continue
            dominates[winner].append(loser)
            incoming[loser] += 1
    front = [key for key in ids if incoming[key] == 0]
    result = {}
    level = 1
    while front:
        next_front = []
        for key in front:
            result[key] = level
            for loser in dominates[key]:
                incoming[loser] -= 1
                if incoming[loser] == 0:
                    next_front.append(loser)
        front = next_front
        level += 1
    return result


def validate_weights(weights, axes):
    if weights is None:
        return None
    if not isinstance(weights, dict) or set(weights) != {"axes", "band_width"}:
        raise ValueError("INVALID_PREFERENCE_POLICY")
    rules = weights["axes"]
    if (not isinstance(rules, dict) or not rules or not set(rules).issubset(axes)
            or not finite(weights["band_width"]) or not 0 < weights["band_width"] <= 1
            or not math.isfinite(1.0 / weights["band_width"])):
        raise ValueError("INVALID_PREFERENCE_POLICY")
    for rule in rules.values():
        if (not isinstance(rule, dict) or set(rule) != {"lower", "upper", "weight"}
                or not all(finite(v) for v in rule.values()) or rule["lower"] >= rule["upper"]
                or not math.isfinite(rule["upper"] - rule["lower"]) or not 0 <= rule["weight"] <= 1):
            raise ValueError("INVALID_PREFERENCE_BOUNDS")
    if not math.isclose(math.fsum(r["weight"] for r in rules.values()), 1, rel_tol=0, abs_tol=1e-12):
        raise ValueError("PREFERENCE_WEIGHTS_MUST_SUM_TO_ONE")
    return weights


def preferences(values, axes, weights):
    if weights is None:
        return {}, dict.fromkeys(values, 0)
    parts, bands = {}, {}
    for key, vector in values.items():
        terms = {}
        for axis, rule in sorted(weights["axes"].items()):
            direction = DIRECTION[axis]
            raw = vector[axes.index(axis)] * direction
            norm = min(1, max(0, (raw - rule["lower"]) / (rule["upper"] - rule["lower"])))
            terms[axis] = rule["weight"] * (norm if direction > 0 else 1 - norm)
        parts[key] = terms
        bands[key] = math.floor(math.fsum(terms.values()) / weights["band_width"])
    return parts, bands


def select(values, axes, distances, pinned, k, objective, weights):
    fronts = pareto_fronts(values)
    parts, bands = preferences(values, axes, weights)
    order = list(pinned)
    nearest = {}
    remaining = set(values).difference(order)
    while len(order) < k and remaining:
        choices = sorted(remaining)
        if not order or objective != "CHEMICAL_DIVERSITY":
            best = min(fronts[key] for key in choices)
            choices = [key for key in choices if fronts[key] == best]
            best_band = max(bands[key] for key in choices)
            choices = [key for key in choices if bands[key] == best_band]
        if order:
            # Include human locks from the first addition.
            distance = {key: min(distances[key][i] for i in order) for key in choices}
            winner = min(choices, key=lambda key: (-distance[key], fronts[key], -bands[key], key))
            neighbor = min(order, key=lambda key: (distances[winner][key], key))
            nearest[winner] = {"molecule_id": neighbor, "tanimoto": 1.0 - distances[winner][neighbor]}
        else:
            winner = min(choices, key=lambda key: (math.fsum(distances[key][v] for v in choices), key))
        order.append(winner)
        remaining.remove(winner)
    return order, fronts, nearest, parts


def sensitivity(values, axes, distances, pinned, k, objective, weights, nominal, nominal_fronts, steps):
    report = {}
    for key in sorted(values):
        report[key] = {"molecule_id": key, "locked": key in pinned, "nominal_selected": key in nominal,
                       "selected_count": 0, "front_changed_count": 0, "alternatives": set()}
    scenarios = 0
    # Vary one candidate and one axis at a time; never perturb the immutable source.
    for key, vector in sorted(values.items()):
        if key in pinned:
            continue
        for axis, delta in sorted(steps.items()):
            ix = axes.index(axis)
            for sign in (-1, 1):
                variant = list(vector)
                raw = vector[ix] * DIRECTION[axis] + sign * delta
                if raw < 0 or (axis == "predicted_median_nm" and raw <= 0):
                    continue
                if axis in TARGET_AXES[2:] and raw > 1:
                    continue
                variant[ix] = DIRECTION[axis] * raw
                changed = {**values, key: tuple(variant)}
                chosen, front, _, _ = select(changed, axes, distances, pinned, k, objective, weights)
                scenarios += 1
                removed = set(nominal).difference(chosen)
                added = set(chosen).difference(nominal)
                for other, row in report.items():
                    row["selected_count"] += int(other in chosen)
                    row["front_changed_count"] += int(nominal_fronts[other] != front[other])
                    if other in removed:
                        row["alternatives"].update(added)
                    if other in added:
                        row["alternatives"].update(removed)
    for row in report.values():
        row["alternatives"] = sorted(row["alternatives"])
    return {"status": "ASSESSED" if scenarios else "NOT_REQUESTED", "meaning": "NUMERIC_SENSITIVITY_ONLY",
            "scenario_count": scenarios, "perturbed_axes": steps, "candidates": list(report.values())}

def recommend(candidates, *, objective, k, locked_ids=(), stage="EARLY",
              perturbations=None, weights=None):
    """Consume server-bound rows only. Receipts contain no permission or queued work."""
    if objective not in OBJECTIVES or stage not in {"EARLY", "EVIDENCE_INFORMED"}:
        raise ValueError("UNKNOWN_RECOMMENDATION_POLICY")
    if type(k) is not int or not 0 <= k <= 100:
        raise ValueError("INVALID_REQUESTED_COUNT")
    if not isinstance(candidates, (list, tuple)) or len(candidates) > 100:
        raise ValueError("INVALID_CANDIDATE_SET")
    if not all(isinstance(row, dict) and nonempty(row.get("molecule_id")) for row in candidates):
        raise ValueError("REGISTERED_MOLECULE_ID_REQUIRED")
    if not isinstance(locked_ids, (list, tuple)) or not all(nonempty(v) for v in locked_ids):
        raise ValueError("INVALID_LOCKS")
    axes = OBJECTIVES[objective]
    weights = validate_weights(weights, axes)
    rows, aliases, structures = cohort_rows(candidates, axes, stage)
    values = {key: tuple(row["facts"][axis]["value"] * DIRECTION[axis] for axis in axes)
              for key, row in rows.items() if not row["reason_codes"]}
    pinned = sorted({aliases.get(key, key) for key in locked_ids})
    resolved = set(values)
    scientific_eligible = sum(row["screening_eligible"] for row in rows.values())
    if len(pinned) > k or not set(pinned) <= resolved:
        status = "INVALID_LOCKS"
    elif k > scientific_eligible:
        status = "INSUFFICIENT_ELIGIBLE"
    elif k > len(resolved):
        status = "INSUFFICIENT_COMPARABLE"
    else:
        status = "READY"
    distances = distance_matrix({key: structures[key] for key in resolved}) if resolved else {}
    requested_k = 0 if status == "INVALID_LOCKS" else k
    locks = [] if status == "INVALID_LOCKS" else pinned
    order, fronts, nearest, parts = select(values, axes, distances, locks, requested_k, objective, weights)
    selected = set(order)
    for key, row in rows.items():
        row.update(selected=key in selected, locked=key in pinned, front=fronts.get(key),
                   nearest_selected=nearest.get(key), preference_contributions=parts.get(key))
        if key in selected:
            if key in pinned:
                reason = "USER_LOCKED"
            elif objective == "CHEMICAL_DIVERSITY":
                reason = "DIVERSITY_PRIORITY_SELECTED"
            else:
                reason = "PARETO_DIVERSITY_SELECTED"
            row["reason_codes"].append(reason)
        elif not row["reason_codes"]:
            row["reason_codes"].append("INVALID_LOCKS" if status == "INVALID_LOCKS" else "OUTSIDE_REQUESTED_COUNT")
        if key in resolved and key not in selected and selected:
            neighbor = min(selected, key=lambda v: (distances[key][v], v))
            row["nearest_selected"] = {"molecule_id": neighbor, "tanimoto": 1.0 - distances[key][neighbor]}
    if perturbations is None:
        # Technical display-resolution checks; these tolerances do not represent model uncertainty.
        perturbations = {axis: .001 for axis in axes if axis != OPPORTUNITY}
        if values and OPPORTUNITY in axes:
            first = rows[next(iter(values))]
            if first["facts"][OPPORTUNITY]["unit"] == "Da":
                perturbations[OPPORTUNITY] = .001
    if (not isinstance(perturbations, dict) or not set(perturbations).issubset(axes)
            or not all(finite(step) and step > 0 for step in perturbations.values())):
        raise ValueError("INVALID_SENSITIVITY_POLICY")
    robust = sensitivity(values, axes, distances, locks, requested_k, objective, weights, order, fronts,
                         perturbations if status != "INVALID_LOCKS" and requested_k else {})
    from rdkit import rdBase
    receipt = {"schema_version": "CandidateRecommendation.v1", "policy_version": POLICY_VERSION,
               "objective": objective, "stage": stage, "k": k, "status": status,
               "off_target_role": "MATCHED_EVIDENCE_GATE_ONLY" if stage == "EVIDENCE_INFORMED" else "NOT_USED_TO_RANK",
               "fingerprint_policy": {**FINGERPRINT_POLICY, "rdkit_version": rdBase.rdkitVersion},
               "comparison_axes": [{"name": axis, "direction": "MAX" if DIRECTION[axis] > 0 else "MIN"}
                                   for axis in axes],
               "weights": weights, "locked_ids": pinned, "recommended_ids": order,
               "shortfall": k - len(order), "screening_eligible_count": scientific_eligible,
               "editable_count": sum(row["screening_eligible"] and row["optimization_editable"] for row in rows.values()),
               "comparable_count": len(values), "candidates": [rows[key] for key in sorted(rows)],
               "robustness": robust, "interpretation": "PREDECLARED_RESEARCH_PREFERENCE"}
    return {**receipt, "content_sha256": digest(receipt)}


def main():
    try:
        wire = sys.stdin.buffer.read(8_000_001)
        if len(wire) > 8_000_000:
            raise ValueError("RECOMMENDATION_INPUT_TOO_LARGE")
        request = json.loads(wire)
        result = recommend(**request)
    except (KeyError, TypeError, ValueError, ImportError) as exc:
        # Avoid reflecting source data, schema values or local paths in the public error.
        reason = str(exc)
        if not reason.isupper() or not reason.replace("_", "").isalnum():
            reason = "RECOMMENDATION_INPUT_OR_ENVIRONMENT_INVALID"
        print(json.dumps({"error": reason}))
        return 2
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
