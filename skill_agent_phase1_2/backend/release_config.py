"""Operator-controlled native scientific executables; browser input cannot select a path."""
import os
from pathlib import Path


def model_python(kind):
    if kind not in {"ADMET", "PLIP"}:
        raise ValueError("UNKNOWN_LOCAL_MODEL_RUNTIME")
    path = Path(os.environ.get("ASSIGN_" + kind + "_PYTHON", ""))
    if not path.is_absolute() or not path.is_file():
        raise ValueError(kind + "_OPERATOR_RUNTIME_REQUIRED")
    return str(path)
