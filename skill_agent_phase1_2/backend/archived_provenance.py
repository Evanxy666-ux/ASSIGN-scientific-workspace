"""Serve the bytes bound to a migrated run. This reader never opens a live research database."""
import hashlib
import json
import os
import re
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import JSONResponse, Response


DIGEST = re.compile(r"[0-9a-f]{64}")
MEDIA = {"application/json", "application/pdf", "application/xml", "text/xml", "text/plain",
         "chemical/x-cif", "chemical/x-pdb", "chemical/x-mdl-sdfile", "application/octet-stream",
         "image/png", "image/jpeg", "application/zip"}


def _missing(state, item, reason):
    raise HTTPException(409, {"code": "ARCHIVED_PROVENANCE_OBJECT_MISSING",
                             "dataset_version": state.get("dataset_version"),
                             "object_id": item.get("object_id", item.get("id")),
                             "reason": reason})


def _blob(state, item, expected):
    if not isinstance(expected, str) or not DIGEST.fullmatch(expected):
        _missing(state, item, "冻结回执缺少原件 SHA-256")
    setting = os.environ.get("ASSIGN_ARCHIVED_PROVENANCE_ROOT")
    if not setting:
        _missing(state, item, "本实例未挂载历史溯源仓")
    try:
        root = (Path(setting).resolve(strict=True) / "blobs").resolve(strict=True)
        target = (root / expected[:2] / expected).resolve(strict=True)
        if not target.is_relative_to(root) or not target.is_file():
            _missing(state, item, "冻结文件不在溯源仓内")
        raw = target.read_bytes()
    except (OSError, RuntimeError):
        _missing(state, item, "找不到或无法读取当时冻结的原件")
    if hashlib.sha256(raw).hexdigest() != expected:
        _missing(state, item, "冻结原件哈希与当时回执不同")
    return raw


def resolve(state, n, j, view=None):
    if not state.get("is_archived_m23") or state.get("provenance_source") == "LIVE_20872":
        raise HTTPException(404, "ARCHIVED_SOURCE_NOT_FOUND")
    try:
        if n < 0 or j < 0:
            raise IndexError
        item = state["actual_observations"][n]["evidence"][j]
    except (IndexError, KeyError, TypeError):
        raise HTTPException(404, "ARCHIVED_SOURCE_NOT_FOUND")
    if (not item.get("object_id") or not item.get("object_kind") or item.get("source_scope") != state.get("provenance_source")
            or item.get("dataset_version") != state.get("dataset_version")):
        _missing(state, item, "冻结对象或数据版本绑定不完整")
    if item.get("missing_reason"):
        _missing(state, item, item["missing_reason"])
    raw = _blob(state, item, item.get("sha256"))
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
               "X-Assign-Dataset-Version": state["dataset_version"]}
    if view is None:
        media = item.get("content_type", "application/octet-stream").split(";")[0]
        if media not in MEDIA:
            media = "application/octet-stream"
        return Response(raw, media_type=media, headers={**headers, "ETag": '"'+item["sha256"]+'"'})
    if view != "comparison":
        raise HTTPException(400, "UNSUPPORTED_SOURCE_VIEW")
    comp = item.get("comparison") or {}
    ticket = comp.get("ticket") or {}
    expected = comp.get("pair_sha256")
    if not expected or ticket.get("artifact_hash") != expected:
        _missing(state, item, "缺少当时配对与原始比较文件的绑定")
    payload = raw if expected == item.get("sha256") else _blob(state, item, expected)
    try:
        doc = json.loads(payload)
        if (doc["research_id"] != str(state["study_id"]) or doc["method"] != "HEAVY_ATOM_DISTANCE"
                or doc["threshold"] != ticket["threshold"] or doc["contract"] != "assign.method-specific-contact-comparison.v1"
                or doc["left"]["pose_id"] != ticket.get("left_pose_id", ticket.get("left_pose"))
                or doc["right"]["pose_id"] != ticket.get("right_pose_id", ticket.get("right_pose"))):
            _missing(state, item, "原件中的研究、方法、阈值或构象不匹配")
    except (ValueError, KeyError, TypeError):
        _missing(state, item, "冻结比较数据格式无效")
    return JSONResponse({"study_id": str(state["study_id"]), "run_id": str(state["id"]),
                      "archived": True, "dataset_version": state["dataset_version"],
                      "provenance_source": state["provenance_source"], "provenance_badge": state["provenance_badge"],
                      "ticket": ticket, "document": doc}, headers=headers)
