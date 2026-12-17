"""Observe the original single-process Boltz 2.2.1 parser without replacing its Target."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path

from .m22_native_pose_chemistry import MEMBERS, capture_target, installed_source, require, sha

MAIN_SHA = "b5ded4dac1552af2e079c335d56e64ea580b4d5ca0202a9542385ce3e318c3b3"
YAML_SHA = "19115132d0c3e0f4383c8a40fd2d638f4bd1684bb62e565dfe0e2b375cd4acda"


@dataclass
class CaptureState:
    owner: int
    entered: int = 0
    failures: int = 0
    completed: int = 0
    capture_sha256: str = ""
    graph_sha256: str = ""

    def check(self):
        require(self.owner == os.getpid() and (self.entered, self.failures, self.completed) == (1, 0, 1),
                "BOLTZ_ORIGINAL_PREPROCESSING_CAPTURE_UNAVAILABLE")


@contextmanager
def _observe_parser(native, original, path, destination, *, run_id, attempt_id, stage3b):
    input_bytes = path.read_bytes()
    require(0 < len(input_bytes) <= 1024*1024, "NATIVE_CHEM_INPUT_SIZE")
    destination.mkdir(exist_ok=False)
    state = CaptureState(os.getpid())

    def observe(path_arg, ccd, mol_dir, boltz2=False):
        state.entered += 1
        try:
            require(state.owner == os.getpid() and state.entered == 1 and boltz2 is True
                    and Path(path_arg).resolve(strict=True) == path and path.read_bytes() == input_bytes,
                    "BOLTZ_CAPTURE_JOB_SCOPE_MISMATCH")
            target = original(path_arg, ccd, mol_dir, boltz2)
            require(path.read_bytes() == input_bytes, "BOLTZ_CAPTURE_INPUT_CHANGED")
            options = {"stage3b": True} if stage3b else {}
            capture, graph = capture_target(target, input_bytes, run_id=run_id, attempt_id=attempt_id, **options)
            for name, raw in (("graph", graph), ("capture", capture)):
                with (destination / MEMBERS[name]).open("xb") as stream:
                    stream.write(raw)
            state.graph_sha256 = sha(graph)
            state.capture_sha256 = sha(capture)
            state.completed += 1
            return target
        except BaseException:
            state.failures += 1
            raise

    native.parse_yaml = observe
    try:
        yield state
        state.check()
    finally:
        native.parse_yaml = original


@contextmanager
def capture_when_parsed(input_path, destination, *, run_id, attempt_id, stage3b=False):
    """The Stage 3B runner also checks the yielded latch before the Trainer exists."""
    from boltz import main as native
    from boltz.data.parse import schema as native_schema
    from boltz.data.parse import yaml as native_yaml
    from boltz.data.write import writer as native_writer
    expected_source = installed_source()
    require(native_yaml.parse_boltz_schema is native_schema.parse_boltz_schema
            and sha(Path(native_schema.__file__).read_bytes()) == expected_source["schema_sha256"]
            and sha(Path(native_writer.__file__).read_bytes()) == expected_source["writer_sha256"]
            and native.parse_yaml is native_yaml.parse_yaml and sha(Path(native.__file__).read_bytes()) == MAIN_SHA
            and sha(Path(native_yaml.__file__).read_bytes()) == YAML_SHA, "BOLTZ_CAPTURE_ENTRYPOINT_MISMATCH")
    with _observe_parser(native, native.parse_yaml, Path(input_path).resolve(strict=True), Path(destination),
                         run_id=run_id, attempt_id=attempt_id, stage3b=stage3b) as state:
        yield state
