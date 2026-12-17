"""Operator-controlled startup and maintenance boundary, separate from scientific policy."""
import os


def quiescent():
    value = os.environ.get("ASSIGN_RELEASE_QUIESCENT", "0")
    return value != "0"  # Fail closed for an invalid maintenance setting.


def may_resume_discovery():
    return not quiescent() and os.environ.get("ASSIGN_DISCOVERY_RECOVER_ON_START", "1") == "1"
