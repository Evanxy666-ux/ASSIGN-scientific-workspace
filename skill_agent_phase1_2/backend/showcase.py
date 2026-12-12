"""Read-only, fixed-name local media. The owner session and origin checks run first."""
from functools import lru_cache
from hashlib import file_digest
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from starlette.responses import FileResponse

FILES = {"intro": "ASSIGN_v0.7_Intro_15s_1080p60.mp4",
         "full": "ASSIGN_v0.7_Showcase_Full_1080p60.mp4",
         "poster": "ASSIGN_v0.7_Poster_1080p.png"}
PLATES = ("directory", "screening", "literature", "prediction", "fishing", "design", "reports",
          "pipeline", "cases", "reference", "wizard", "pose", "admet", "library", "table", "appendix",
          "figure1", "figure2", "figure3", "figure4", "molecule", "featured")


def media_directory(settings):
    ports = urlsplit(settings.origin).port, urlsplit("http://" + settings.api_host).port
    if ports == (46770, 46771):
        return Path("D:/ASSIGN/qa/v070-astral-showcase/promo")
    if ports == (20770, 20771):
        return Path("D:/ASSIGN/media/promo")
    return None


@lru_cache(maxsize=48)
def digest(path, version):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def router(root):
    api = APIRouter(prefix="/api/v1/showcase")

    def available(relative):
        if not relative or root is None:
            return None
        path = root / relative
        try:
            if path.resolve(strict=True) != path.absolute() or not path.is_file():
                return None
            meta = path.stat()
            if meta.st_size > 0 and meta.st_nlink == 1:
                return path, (meta.st_size, meta.st_mtime_ns, meta.st_ino)
        except (OSError, RuntimeError):
            pass
        return None

    def serve(relative, content_type, attachment=False):
        match = available(relative)
        if match is None:
            raise HTTPException(404, "SHOWCASE_MEDIA_NOT_FOUND")
        path, version = match
        return FileResponse(path, media_type=content_type, filename=path.name if attachment else None,
                            headers={"X-Content-SHA256": digest(path, version),
                                     "Cache-Control": "private, no-cache", "Accept-Ranges": "bytes"})

    @api.get("/status")
    def status():
        return {"videos": {k: bool(available(v)) for k, v in FILES.items()},
                "plates": [name for name in PLATES if available("plates/" + name + ".png")]}

    @api.api_route("/video/{kind}", methods=["GET", "HEAD"])
    def video(kind: str):
        return serve(FILES.get(kind), "image/png" if kind == "poster" else "video/mp4", True)

    @api.api_route("/plate/{name}", methods=["GET", "HEAD"])
    def plate(name: str):
        key = name.removesuffix(".png")
        return serve("plates/" + key + ".png" if key in PLATES else None, "image/png")

    return api
