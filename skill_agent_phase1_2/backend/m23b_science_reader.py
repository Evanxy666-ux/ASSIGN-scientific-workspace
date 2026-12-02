"""Three separately pinned source readers using the shared safe GET-only science gateway."""
from types import SimpleNamespace
from urllib.parse import urlsplit

from .m23_reviewed_reader import scoped_reader_app
from .m23b_science import CASES, RID, registry, require


def reader_app(native, case):
    spec, view, _ = registry(case)
    cfg=native.state.settings
    addr=urlsplit(cfg.dsn)
    require(cfg.origin==view["reader_origin"] and addr.port==spec["port"]
            and addr.path=="/"+CASES[case][0] and addr.username=="assign_reviewed_reader",
            "B_SOURCE_READER_SCOPE")
    main=SimpleNamespace(origin=spec["service_origin"])
    origins={v["reader_origin"] for v in spec["views"].values()}|{main.origin}
    return scoped_reader_app(native,cfg,main,view,{RID},origins)
