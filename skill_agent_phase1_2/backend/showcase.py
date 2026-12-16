"""Read-only, fixed-name local media. The owner session and origin checks run first."""
import json
import re
from functools import lru_cache
from hashlib import file_digest
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException
from starlette.responses import FileResponse

FILES = {"intro": "ASSIGN_v0.8.2_Intro_15s_1080p60.mp4",
         "full": "ASSIGN_v0.8.2_Showcase_Full_1080p60.mp4",
         "poster": "ASSIGN_v0.8.2_Poster_1080p.png"}
AUDIOS = {"intro": "ASSIGN_v0.8.2_Intro_15s_48k.m4a",
          "full": "ASSIGN_v0.8.2_Showcase_Full_48k.m4a",
          "bgm": "ASSIGN_v0.8.2_Showcase_BGM_48k.m4a"}
SUBTITLES = {"en": "ASSIGN_v0.8.2_Showcase_Subtitles_EN.vtt",
             "zh": "ASSIGN_v0.8.2_Showcase_Subtitles_ZH.vtt"}
PLATES = ("directory", "screening", "literature", "prediction", "fishing", "design", "reports",
          "pipeline", "cases", "reference", "wizard", "pose", "admet", "library", "table", "appendix",
          "figure1", "figure2", "figure3", "figure4", "molecule", "figure5", "figure6", "figure7")


def media_directory(settings):
    ports = urlsplit(settings.origin).port, urlsplit("http://" + settings.api_host).port
    if ports == (46770, 46771):
        return Path("D:/ASSIGN/qa/v082-biological-english-showcase/promo")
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
        return FileResponse(path, media_type=content_type, filename=path.name,
                            content_disposition_type="attachment" if attachment else "inline",
                            headers={"X-Content-SHA256": digest(path, version),
                                     "Cache-Control": "private, no-cache", "Accept-Ranges": "bytes"})

    def captured_facts():
        snapshot = available("capture.json")
        if not snapshot or snapshot[1][0] > 65536:
            return None
        try:
            doc = json.loads(snapshot[0].read_bytes())
            for name in PLATES:
                plate = available("plates/" + name + ".png")
                if not plate or digest(*plate) != doc["plates"][name]["sha256"]:
                    return None
            f = doc["facts"]
            # Export only numeric measurements and verified display identifiers.
            out = {}
            for key in ("parent", "child", "lead", "reference"):
                if not re.fullmatch(r"(?:[0-9]{1,12}(?:-[A-Z]{1,3}[0-9]{1,4})?|PPTN|9J0[IB])", f[key]):
                    return None
                out[key] = f[key]
            for key in ("ic50", "jaccard", "plip", "retention", "childPlip"):
                if f[key] is not None and not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,10})?", f[key]):
                    return None
                out[key] = f[key]
            for key in ("rows", "unique", "endpoints", "columns", "appendix"):
                if type(f[key]) is not int or not 0 < f[key] < 100000:
                    return None
                out[key] = f[key]
            if (f["figures"] not in ([1,3,4], [1,2,3,4], list(range(1,8)))
                    or any(type(n) is not int for n in f["figures"])):
                return None
            return dict(out, figures=f["figures"], rule=f["rule"] is True,
                        polished=f["polished"] is True and doc.get("fact_lock") == "PASSED")
        except (OSError, ValueError, TypeError, KeyError):
            return None

    @api.get("/status")
    def status():
        return {"audios": {k: bool(available(v)) for k, v in AUDIOS.items()},
                "subtitles": {k: bool(available(v)) for k, v in SUBTITLES.items()},
                "facts": captured_facts(), "videos": {k: bool(available(v)) for k, v in FILES.items()},
                "plates": [name for name in PLATES if available("plates/" + name + ".png")]}

    @api.get("/video/{kind}")
    @api.head("/video/{kind}", include_in_schema=False)
    def video(kind: str, download: str = "0"):
        return serve(FILES.get(kind), "image/png" if kind == "poster" else "video/mp4", download == "1")

    @api.get("/audio/{kind}")
    @api.head("/audio/{kind}", include_in_schema=False)
    def audio(kind: str):
        return serve(AUDIOS.get(kind), "audio/mp4")

    @api.get("/subtitles/{lang}")
    @api.head("/subtitles/{lang}", include_in_schema=False)
    def subtitles(lang: str):
        return serve(SUBTITLES.get(lang), "text/vtt")

    @api.get("/plate/{name}")
    @api.head("/plate/{name}", include_in_schema=False)
    def plate(name: str):
        key = name.removesuffix(".png")
        return serve("plates/" + key + ".png" if key in PLATES else None, "image/png")

    return api
