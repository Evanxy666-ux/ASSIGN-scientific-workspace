"""Trusted, single-input Boltz preprocessing hook; this module never launches a task.

The separately authorized external runner wraps its original Boltz invocation with
capture_when_parsed(input_path, new_capture_directory, run_id=..., attempt_id=...).
Use the real parser's returned Target, an isolated new output directory and single-process
preprocessing. A cached/skipped or out-of-process parse yields no capture. Install this
adapter only in the reviewed execution context, never from an uploaded prediction package.

After an original model CIF exists, run m22_native_pose_chemistry export against the
unchanged YAML, capture.json, preprocessed.sdf and that CIF. Put the returned attachment
descriptor under native_pose_ligands in prediction-import.json (adjust paths relative to
the exchange root). Bind the printed map_sha256 under pose_chemistry_sha256[rank] in
the reviewed v2 runtime receipt. Capture bytes and derived pose evidence are immutable.
"""
from contextlib import contextmanager
from pathlib import Path

from .m22_native_pose_chemistry import MEMBERS, capture_target, installed_source, require, sha

MAIN_SHA = "b5ded4dac1552af2e079c335d56e64ea580b4d5ca0202a9542385ce3e318c3b3"
YAML_SHA = "19115132d0c3e0f4383c8a40fd2d638f4bd1684bb62e565dfe0e2b375cd4acda"


@contextmanager
def capture_when_parsed(input_path, destination, *, run_id, attempt_id):
    """Observe only an exact-version native preprocessing call in the trusted runner."""
    import os
    from boltz import main as native
    from boltz.data.parse import yaml as native_yaml
    expected_source = installed_source()
    from boltz.data.parse import schema as native_schema
    from boltz.data.write import writer as native_writer
    require(native_yaml.parse_boltz_schema is native_schema.parse_boltz_schema
            and sha(Path(native_schema.__file__).read_bytes()) == expected_source["schema_sha256"]
            and sha(Path(native_writer.__file__).read_bytes()) == expected_source["writer_sha256"],
            "BOLTZ_CAPTURE_ENTRYPOINT_MISMATCH")
    original = native.parse_yaml
    require(original is native_yaml.parse_yaml and sha(Path(native.__file__).read_bytes()) == MAIN_SHA
            and sha(Path(native_yaml.__file__).read_bytes()) == YAML_SHA, "BOLTZ_CAPTURE_ENTRYPOINT_MISMATCH")
    path, destination = Path(input_path).resolve(strict=True), Path(destination)
    require(path.is_file() and 0 < path.stat().st_size <= 1024*1024, "NATIVE_CHEM_INPUT_SIZE")
    input_bytes = path.read_bytes()
    destination.mkdir(exist_ok=False)
    captured = []
    owner = os.getpid()

    def observe(path_arg, ccd, mol_dir, boltz2=False):
        require(os.getpid() == owner and Path(path_arg).resolve(strict=True) == path and boltz2 is True
                and not captured and path.read_bytes() == input_bytes, "BOLTZ_CAPTURE_JOB_SCOPE_MISMATCH")
        target = original(path_arg, ccd, mol_dir, boltz2)
        require(path.read_bytes() == input_bytes, "BOLTZ_CAPTURE_INPUT_CHANGED")
        capture, graph = capture_target(target, input_bytes, run_id=run_id, attempt_id=attempt_id)
        for name, raw in (("graph",graph), ("capture",capture)):
            with (destination / MEMBERS[name]).open("xb") as stream:
                stream.write(raw)
        captured.append(sha(capture))
        return target

    native.parse_yaml = observe
    try:
        yield
    finally:
        native.parse_yaml = original
    require(len(captured) == 1, "BOLTZ_ORIGINAL_PREPROCESSING_CAPTURE_UNAVAILABLE")
