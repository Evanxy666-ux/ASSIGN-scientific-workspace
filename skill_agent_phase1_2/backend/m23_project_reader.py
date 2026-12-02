"""Read-only source pages for the two versioned project progress datasets."""
from types import SimpleNamespace
from urllib.parse import urlsplit

from .m23_project_progress_data import check, scope
from .m23_reviewed_reader import scoped_reader_app


def reader_app(native, study_id):
    main = SimpleNamespace(origin="http://127.0.0.1:43770", api_host="127.0.0.1:43771")
    registry, view, _ = scope(main, study_id)
    settings = native.state.settings
    addr = urlsplit(settings.dsn)
    source_origin = "http://127.0.0.1:" + str(view["port"])
    check(settings.origin == source_origin and settings.api_host == urlsplit(source_origin).netloc
          and addr.hostname == "127.0.0.1" and addr.port == registry["pg_port"]
          and addr.path == "/" + view["database"] and addr.username == "assign_reviewed_reader",
          "PROJECT_READER_SCOPE", 403)
    return scoped_reader_app(native, settings, main, view, {study_id}, {main.origin, source_origin})
