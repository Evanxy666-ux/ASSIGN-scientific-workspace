import pytest
from fastapi import HTTPException

from skill_agent_phase1_2.backend import m22_release_controls as controls
from skill_agent_phase1_2.backend import m22_validation as budget


def test_maintenance_disables_startup_recovery_even_if_enabled(monkeypatch):
    monkeypatch.setenv("ASSIGN_DISCOVERY_RECOVER_ON_START", "1")
    for setting in ("1", "invalid"):
        monkeypatch.setenv("ASSIGN_RELEASE_QUIESCENT", setting)
        assert controls.quiescent() and not controls.may_resume_discovery()
    monkeypatch.delenv("ASSIGN_RELEASE_QUIESCENT")
    assert controls.may_resume_discovery()
    monkeypatch.setenv("ASSIGN_DISCOVERY_RECOVER_ON_START", "0")
    assert not controls.may_resume_discovery()


def test_budget_units_are_separate_and_product_is_untouched(monkeypatch):
    budget.check_limits({"distance": 1}, {"distance": 1, "plip": 1})
    for used, request in [({"plip": 1}, {"plip": 1}), ({}, {"group": 1}),
                          ({"global": 1}, {"global": 1}), ({"figures": 10}, {"figures": 1})]:
        with pytest.raises(HTTPException):
            budget.check_limits(used, request)
    with pytest.raises(ValueError):
        budget.check_limits({}, {"unknown": 1})
    monkeypatch.delenv("ASSIGN_M22_ACCEPTANCE", raising=False)
    budget.reserve(None, "unused", "unused", "unused", {"distance": 1})
