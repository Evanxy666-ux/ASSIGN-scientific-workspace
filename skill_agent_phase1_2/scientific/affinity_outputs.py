"""Bound predicted outputs; no missing-zero substitution or best-value selection."""
import math
import statistics
from .contracts import ScientificError, is_sha256


def _finite(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def ic50_like_nm(value):
    if not _finite(value):
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Affinity value is missing or non-finite")
    try:
        result = 1000.0 * 10.0 ** value
    except OverflowError as error:
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Derived IC50-like estimate overflows") from error
    if not math.isfinite(result) or result <= 0:
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Derived IC50-like estimate outside finite positive range")
    return result


def validate_affinity_output(output, expected_binding, *, selected_index, selected_sha256, head_sha256):
    if output.get("binding") != expected_binding:
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Affinity output has wrong job/ligand/construct identity")
    if output.get("selected_index") != selected_index or not is_sha256(selected_sha256) or len(head_sha256) != 2 or any(h != selected_sha256 for h in head_sha256):
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Selected/head coordinate identity mismatch")
    fields = ("affinity_pred_value", "affinity_pred_value1", "affinity_pred_value2", "affinity_probability_binary", "affinity_probability_binary1", "affinity_probability_binary2")
    if any(not _finite(output.get(k)) for k in fields):
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Affinity ensemble/head value missing or non-finite")
    if any(not 0 <= output[k] <= 1 for k in fields if "probability" in k):
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Affinity probability outside [0, 1]")
    if output.get("mw_correction_already_applied") is not True or not is_sha256(output.get("ensemble_logic_sha256")):
        raise ScientificError("PROTOCOL_MISMATCH", "Frozen ensemble/MW correction binding missing")
    return {"status": "PASS", "raw_affinity": {k: output[k] for k in fields}, "predicted_ic50_like_nm": ic50_like_nm(output["affinity_pred_value"]),
            "interpretation": "PREDICTED_IC50_LIKE_NOT_EXPERIMENTAL_ACTIVITY", "selected_index": selected_index, "selected_sha256": selected_sha256,
            "ensemble_logic_sha256": output["ensemble_logic_sha256"], "mw_correction_reapplied": False}


def aggregate_seeds(results, expected_seeds=(17, 29, 43)):
    seeds = [r["seed"] for r in results]
    if len(seeds) != len(set(seeds)) or set(seeds) != set(expected_seeds):
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Complete unique registered seed set required", observed=seeds, expected=expected_seeds)
    if any(r.get("scientific_status") != "ELIGIBLE" for r in results):
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Ineligible seed cannot enter aggregation")
    values = [r["affinity_pred_value"] for r in results]
    if any(not _finite(v) for v in values):
        raise ScientificError("AFFINITY_OUTPUT_INVALID", "Seed value missing or non-finite")
    # Report model-seed dispersion, not a biological confidence interval.
    return {"seeds": sorted(seeds), "n": len(values), "median_predicted_ic50_like_nm": statistics.median(ic50_like_nm(v) for v in values),
            "raw_values": values, "raw_sample_sd": statistics.stdev(values) if len(values) > 1 else None,
            "uncertainty_scope": "MODEL_SEED_DISPERSION_NOT_BIOLOGICAL_REPLICATES", "selection_rule": "ALL_REGISTERED_ELIGIBLE_SEEDS"}


def prediction_distribution(observations):
    """Type-7 sample quantiles. A failed observation is missing, never zero."""
    values = sorted(row["nm"] for row in observations if _finite(row.get("nm")) and row["nm"] > 0)
    probabilities = [r["binder"] for r in observations if _finite(r.get("binder")) and 0 <= r["binder"] <= 1]
    def quantile(p):
        if not values:
            return None
        index = (len(values) - 1) * p
        i = int(index)
        return values[i] + (index-i)*(values[math.ceil(index)]-values[i])
    return dict(n=len(values), median_nm=quantile(.5), q25=quantile(.25), q75=quantile(.75),
                min_nm=quantile(0), max_nm=quantile(1),
                binder_median=statistics.median(probabilities) if probabilities else None)
