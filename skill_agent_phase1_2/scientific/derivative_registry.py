"""Immutable derivative records for the platform repository; failures retained."""
from typing import Protocol
from .contracts import digest, is_sha256
from .edit_validation import EditValidationError


class DerivativeRepository(Protocol):
    def get(self, record_id): ...
    def insert_immutable(self, record_id, record): ...


def derivative_record(parent, proposal, validation=None):
    if not is_sha256(parent.get("identity_hash")) or proposal.get("parent_identity_sha256") != parent["identity_hash"] or not proposal.get("proposal_id"):
        raise EditValidationError("PARENT_PROPOSAL_IDENTITY_MISMATCH")
    product = (validation or {}).get("identity")
    qualified = bool(validation and validation.get("status") == "PASS" and validation.get("scientific_status") == "EDIT_AND_CHEMICAL_IDENTITY_QUALIFIED" and product and is_sha256(product.get("identity_hash")))
    if qualified and validation.get("operations") != (proposal.get("proposal") or {}).get("operations"):
        raise EditValidationError("VALIDATED_OPERATIONS_DIFFER_FROM_PROPOSAL")
    status = "QUALIFIED_FOR_EVALUATION" if qualified else "HOLD"
    if qualified and product["identity_hash"] == parent["identity_hash"]:
        status = "NO_CHEMICAL_CHANGE"
    if proposal.get("mode") == "TEST_DOUBLE":
        status = "TEST_DOUBLE_NOT_RESEARCH_DERIVATIVE"
    record = {"parent_identity_hash": parent["identity_hash"], "parent_id": proposal["parent_id"], "proposal_id": proposal["proposal_id"],
              "product_identity": product, "operations": (proposal.get("proposal") or {}).get("operations"), "proposal_status": proposal["status"],
              "provider_receipt": proposal["provider_receipt"], "validation": validation, "status": status, "mode": proposal["mode"],
              "new_affinity_prediction": False, "evaluation_required": ["IDENTITY", "CONSTRUCT", "D2", "QC", "PLIP", "ADMET", "COMPARABILITY"],
              "experimental_nomination": False, "source_unknown_stereo_not_enumerated": True}
    return {"derivative_record_id": "derivative-"+digest(record), **record}


class DerivativeRegistry:
    def __init__(self, repository):
        self.repository = repository

    def register(self, parent, proposal, validation=None):
        record = derivative_record(parent, proposal, validation)
        old = self.repository.get(record["derivative_record_id"])
        if old is not None:
            if old != record:
                raise EditValidationError("IMMUTABLE_DERIVATIVE_RECORD_CONFLICT")
            return {"record": old, "duplicate": True}
        self.repository.insert_immutable(record["derivative_record_id"], record)
        return {"record": record, "duplicate": False}
