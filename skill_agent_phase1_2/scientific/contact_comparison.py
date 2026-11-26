"""Binary contact sets within a method's own declared, mapped, decidable scope."""
from .geometry_contacts import NEG, POS, UNKNOWN, THRESHOLDS

CONTRACT = "assign.method-specific-contact-comparison.v1"


def index(analysis, threshold):
    key = "plip" if threshold is None else str(float(threshold))
    states, observed = {}, set()
    for row in analysis["rows"]:
        pos = row["canonical_position"]
        state = row["states"][key]
        if type(pos) is not int or pos < 1 or pos in states or state not in {POS,NEG,UNKNOWN}:
            raise ValueError("INVALID_CANONICAL_CONTACT_STATE")
        states[pos] = (state, row.get("reason", ""))
        if row.get("observed", row.get("distance_angstrom") is not None or state != UNKNOWN):
            observed.add(pos)
    return states, observed


def side(analysis, states, observed, common):
    positive = {p for p,(s,_) in states.items() if s==POS}
    retained = positive & common
    return {"pose_id":analysis["pose_id"], "analysis_id":analysis["id"], "role":analysis["role"],
            "label":analysis["pose_label"],"source_type":analysis["source_type"],
            "provenance":analysis["provenance"],"observable":sorted(observed),
            "decidable":sorted(p for p,(s,_) in states.items() if s!=UNKNOWN),
            "positive":sorted(positive),"positive_count":len(positive),"retained":sorted(retained),
            "retained_count":len(retained),"excluded_positive":sorted(positive-common),
            "retention_ratio":len(retained)/len(positive) if positive else None}


def qualify_pair(left, right, threshold):
    for field in ("method","protocol","scope_contract","accession","sequence_sha256","region",
                  "research_id","version_id"):
        if not left.get(field) or left[field] != right.get(field):
            raise ValueError("CONTACT_PROTOCOL_OR_SCOPE_MISMATCH")
    if left["method"]=="PLIP_CHEMICAL":
        for key in ("tool_sha256","method_version"):
            if not left.get(key) or left[key]!=right.get(key):
                raise ValueError("PLIP_TOOL_DEFINITION_MISMATCH")
    if left["pose_id"] == right["pose_id"] or any(a["status"]!="COMPUTED" for a in (left,right)):
        raise ValueError("DISTINCT_QUALIFIED_ANALYSES_REQUIRED")
    roles = {left["role"], right["role"]}
    if roles=={"CANDIDATE","REFERENCE"}:
        role = "CANDIDATE_REFERENCE"
    elif roles=={"REFERENCE"}:
        role = "REFERENCE_REFERENCE"
    elif roles=={"PARENT","DERIVATIVE"}:
        if not left.get("lineage_id") or left["lineage_id"]!=right.get("lineage_id"):
            raise ValueError("CONTACT_LINEAGE_MISMATCH")
        role = "PARENT_DERIVATIVE"
    else:
        raise ValueError("CONTACT_ROLE_PAIR_UNSUPPORTED")
    if left["method"]=="HEAVY_ATOM_DISTANCE":
        if threshold not in THRESHOLDS:
            raise ValueError("FROZEN_DISTANCE_THRESHOLD_REQUIRED")
    elif left["method"]!="PLIP_CHEMICAL" or threshold is not None:
        raise ValueError("CONTACT_METHOD_OR_THRESHOLD_MISMATCH")
    return role


def compare(left, right, threshold):
    role = qualify_pair(left, right, threshold)
    return compare_scoped(left, right, threshold, role)


def compare_scoped(left, right, threshold, role, allowed_positions=None):
    """Compare two qualified analyses within their own or an explicit group scope."""
    li,lo = index(left,threshold)
    ri,ro = index(right,threshold)
    common = {p for p in li.keys() & ri.keys() if li[p][0]!=UNKNOWN and ri[p][0]!=UNKNOWN}
    if allowed_positions is not None:
        common.intersection_update(allowed_positions)
    sides = [side(a,idx,obs,common) for a,idx,obs in ((left,li,lo),(right,ri,ro))]
    a,b = [set(s["retained"]) for s in sides]
    union, inter = a|b,a&b
    sides[0]["only"],sides[1]["only"] = sorted(a-b),sorted(b-a)
    matrix = []
    for pos in sorted(li.keys() | ri.keys()):
        ls,lr = li.get(pos,(UNKNOWN,"OUTSIDE_ANALYSIS_SCOPE"))
        rs,rr = ri.get(pos,(UNKNOWN,"OUTSIDE_ANALYSIS_SCOPE"))
        matrix.append({"canonical_position":pos,"left":ls,"right":rs,"comparable":pos in common,
                       "left_reason":lr,"right_reason":rr})
    reason = "NO_COMMON_DECIDABLE_SCOPE" if not common else "EMPTY_POSITIVE_UNION" if not union else None
    return {"contract":CONTRACT,"status":"NOT_APPLICABLE" if reason else "COMPUTED","reason":reason,
            "research_id":left["research_id"],"version_id":left["version_id"],
            "method":left["method"],"protocol":left["protocol"],"threshold":threshold,
            "comparison_role":role,"left":sides[0],"right":sides[1],"common_coverage":sorted(common),
            "intersection_size":len(inter),"union_size":len(union),"shared":sorted(inter),"union":sorted(union),
            "jaccard":len(inter)/len(union) if union else None,"matrix":matrix,
            "excluded":[r for r in matrix if not r["comparable"]]}


def orient(result, first_id):
    if result["left"]["analysis_id"] == str(first_id):
        return result
    if result["right"]["analysis_id"] != str(first_id):
        raise ValueError("INVALID_COMPARISON_DIRECTION")
    def swap(row):
        return {**row, "left":row["right"], "right":row["left"],
                "left_reason":row["right_reason"],"right_reason":row["left_reason"]}
    return {**result,"left":result["right"],"right":result["left"],
            "matrix":[swap(row) for row in result["matrix"]],
            "excluded":[swap(row) for row in result["excluded"]]}
