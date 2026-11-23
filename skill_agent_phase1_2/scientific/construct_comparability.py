"""Comparability is a scientific gate, never a cross-construct minimum picker."""
from .contracts import ComparabilityAssessment, is_sha256

KEYS = ("target", "isoform", "canonical_sequence_sha256", "construct_segments", "construct_sequence_sha256", "protocol_sha256", "model_weights_sha256", "msa_policy_sha256", "template_policy_sha256", "pose_layer", "seed_policy", "qc_policy_sha256")
PROHIBITED = ("MINIMUM_ACROSS_CONSTRUCTS", "SELECT_LOWEST_ATTEMPT", "MISSING_SEED_AS_ZERO", "EXPERIMENTAL_POTENCY_CLAIM")


def assess_comparability(left, right, *, comparison="PARENT_DERIVATIVE"):
    missing = tuple(k for k in KEYS if k not in left or k not in right)
    differences = tuple(k for k in KEYS if left.get(k) != right.get(k))
    for obj in (left, right):
        identity = obj.get("ligand_identity", {})
        if not identity.get("isomeric_smiles") or not identity.get("inchikey") or not is_sha256(identity.get("sdf_sha256")) or "stereo" not in identity:
            missing += ("full_ligand_identity",)
        if obj.get("scientific_status") != "ELIGIBLE":
            missing += ("scientific_eligibility",)
        missing += tuple(k for k in KEYS if k.endswith("sha256") and not is_sha256(obj.get(k)))
        if not isinstance(obj.get("construct_segments"), (list, tuple)) or not obj["construct_segments"]:
            missing += ("construct_segments",)
        if obj.get("pose_layer") not in {"AFFINITY_SELECTED", "STRUCTURE_PREDICTION"}:
            missing += ("pose_layer",)
        if not isinstance(obj.get("seed_policy"), (list, tuple)) or not obj["seed_policy"]:
            missing += ("seed_policy",)
    if missing:
        return ComparabilityAssessment("HOLD", tuple(sorted(set(missing))), "NONE", PROHIBITED, "Complete identity and scientific qualification")
    if differences:
        return ComparabilityAssessment("NOT_COMPARABLE", differences, "STRATIFIED_EXPLORATORY_ONLY", PROHIBITED + ("POTENCY_IMPROVEMENT_FOLD",), "Recalculate matched construct/protocol under a new approved job")
    if left.get("classification") == "C" or right.get("classification") == "C" or comparison == "TARGET_FISHING":
        return ComparabilityAssessment("EXPLORATORY_ONLY", (), "LOCAL_CONTEXT_OR_CROSS_TARGET_HYPOTHESES", PROHIBITED + ("FORMAL_MAIN_RANKING", "VALIDATED_SELECTIVITY"))
    if comparison == "REPLICATE" and left["ligand_identity"] != right["ligand_identity"]:
        return ComparabilityAssessment("NOT_COMPARABLE", ("ligand_identity",), "NONE", PROHIBITED, "Use the same full selected-ligand identity for replicate aggregation")
    return ComparabilityAssessment("COMPARABLE", (), "PREDICTED_EVIDENCE_UNDER_MATCHED_PROTOCOL", PROHIBITED)
