# -*- coding: utf-8 -*-
"""AI 室內設計系統 後端主程式（FastAPI）

對應狀態圖：
  已上傳平面圖 → 圖面解析 → 待補必要定義 → 需求資料完整 → 可進入設計
核心原則：需求未完整，不得進入正式方案生成（enter-design 回 409）。
"""
import math
import os
import sys
import uuid
from typing import Optional

import cv2
import numpy as np
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import knowledge  # noqa: E402
import ocr_scale  # noqa: E402
import png_parser  # noqa: E402
import dxf_parser  # noqa: E402

app = FastAPI(title="AI 室內設計系統")
DATA = os.path.abspath(os.path.join(BASE, "..", "data"))
os.makedirs(DATA, exist_ok=True)
PROJECTS = {}

# 流程圖「必要定義（必填）」六項
DEFINITION_FIELDS = {
    "space_basic": "空間基本資料（尺寸、門窗、結構、管線）",
    "occupants": "居住成員與生活型態",
    "needs": "空間需求（房數、功能、收納）",
    "budget_schedule": "預算 / 時程 / 優先順序",
    "existing_furniture": "既有家具與設備",
    "style": "風格偏好與禁忌",
}
ROOM_TYPES = knowledge.room_types()   # 房型清單由知識庫外部化（要件4）


class CalibrateReq(BaseModel):
    x1: float
    y1: float
    x2: float
    y2: float
    real_cm: float


class TypeReq(BaseModel):
    type: str


class DefinitionsReq(BaseModel):
    space_basic: Optional[str] = None
    occupants: Optional[str] = None
    needs: Optional[str] = None
    budget_schedule: Optional[str] = None
    existing_furniture: Optional[str] = None
    style: Optional[str] = None


def _get(pid):
    p = PROJECTS.get(pid)
    if not p:
        raise HTTPException(404, "找不到專案")
    return p


def _apply_real_dims(p):
    """為每個實體附上真實尺寸（PNG 須先校正比例；DXF 內建單位）。"""
    if p["source_type"] == "png":
        s = p.get("scale_cm_per_px")
        for r in p["rooms"]:
            r["real"] = None if not s else {
                "w_cm": round(r["bbox"][2] * s, 1),
                "h_cm": round(r["bbox"][3] * s, 1),
                "area_m2": round(r["area_px"] * s * s / 10000, 2),
            }
        for coll in ("doors", "windows", "passages"):
            for e in p[coll]:
                e["real"] = None if not s else {"width_cm": round(e["span_px"] * s, 1)}
        # 牆厚、柱寬、尺寸鏈的真實尺寸（要件2/3；PNG 須先校正比例）
        wt = p.get("wall_thickness_px")
        p["wall_thickness_cm"] = round(wt * s, 1) if (s and wt) else None
        for c in p["columns"]:
            c["width_cm"] = round(c["width_px"] * s, 1) if (s and c.get("width_px")) else None
        for r in p["rooms"]:
            for seg in r.get("dimensions", []):
                seg["len_cm"] = round(seg["len"] * s, 1) if s else None
        for seg in p.get("wall_segments", []):        # 牆段長度（校正後換算）
            seg["len_cm"] = round(seg["len"] * s, 1) if s else None
    else:
        u = p["unit_to_cm"]
        for r in p["rooms"]:
            r["real"] = {
                "w_cm": round(r["bbox"][2] * u, 1),
                "h_cm": round(r["bbox"][3] * u, 1),
                "area_m2": round(r["area_cm2"] / 10000, 2),
            }
        for e in p["doors"]:
            e["real"] = {"width_cm": e["width_cm"]}
        for e in p["windows"]:
            e["real"] = {"width_cm": e["width_cm"]}
        # 柱寬與尺寸鏈的真實尺寸（要件2/3；DXF 內建單位，牆厚為中心線既定值）
        for c in p["columns"]:
            c["width_cm"] = round(c["width"] * u, 1)
        for r in p["rooms"]:
            for seg in r.get("dimensions", []):
                seg["len_cm"] = round(seg["len"] * u, 1)
        for seg in p.get("wall_segments", []):        # 牆段長度（依 DXF 單位）
            seg["len_cm"] = round(seg["len"] * u, 1)


def _checks(p):
    """可行性檢核（對應流程圖：資料是否完整？／必要定義領域）。"""
    rooms = p["rooms"]
    defs = p["definitions"]
    items = []
    scale_ok = p["source_type"] == "dxf" or bool(p.get("scale_cm_per_px"))
    scale_note = {"auto-ocr": "OCR 自動辨識尺寸標註", "manual": "已完成兩點校正"}.get(
        p.get("scale_source"), "請以 OCR 自動辨識或圖上點兩點校正")
    items.append({"key": "scale", "label": "比例尺 / 單位已確立", "ok": scale_ok,
                  "note": "DXF 內建真實單位" if p["source_type"] == "dxf" else scale_note})
    n_ok = sum(1 for r in rooms if r["type_confirmed"])
    items.append({"key": "rooms", "label": "空間房型已全數確認", "ok": n_ok == len(rooms) and rooms,
                  "note": f"{n_ok}/{len(rooms)} 間已確認"})
    missing = [DEFINITION_FIELDS[k] for k in DEFINITION_FIELDS if not (defs.get(k) or "").strip()]
    items.append({"key": "definitions", "label": "六項必要定義已填寫", "ok": not missing,
                  "note": ("缺：" + "、".join(m.split("（")[0] for m in missing)) if missing else "已完整"})
    has_water = any(r.get("has_water") for r in rooms)
    has_gas = any(r.get("has_gas") for r in rooms)
    items.append({"key": "wet", "label": "給排水空間（衛浴/浴室/廁所）已定位", "ok": has_water,
                  "note": "濕區給排水管線為固定約束，格局異動須重新檢核" if has_water else "尚未指定任何濕區空間"})
    items.append({"key": "gas", "label": "瓦斯／給排水空間（廚房）已定位", "ok": has_gas,
                  "note": "廚房濕區與瓦斯管線為固定約束" if has_gas else "尚未指定廚房空間"})
    return items


def _status(p):
    if not all(i["ok"] for i in _checks(p)):
        return "待補必要定義"
    return "可進入設計" if p.get("design_entered") else "需求資料完整"


def _apply_layout_quality(p):
    """格局品質（傳統 knowhow：方正均衡、畸零少、忌長形）。
    方正度＝空間面積 / 外接矩形面積；長寬比＝長邊 / 短邊。比值與單位無關，免校正即可判。"""
    lq = knowledge.layout_quality()
    rect_min = lq.get("rectangularity_good", 0.85)
    aspect_long = lq.get("aspect_long", 2.2)
    unit2 = (p.get("unit_to_cm", 1.0) ** 2) if p["source_type"] == "dxf" else 1.0
    for r in p["rooms"]:
        w, h = r["bbox"][2], r["bbox"][3]
        bbox_area = (w * h) or 1
        area = r["area_px"] if p["source_type"] == "png" else (r["area_cm2"] / unit2)
        rect = round(min(1.0, area / bbox_area), 2)
        aspect = round(max(w, h) / (min(w, h) or 1), 2)
        tags = ["方正" if rect >= rect_min else "畸零"]
        if aspect >= aspect_long:
            tags.append("長形")
        r["quality"] = {"rectangularity": rect, "aspect_ratio": aspect, "tags": tags}


def _advisories(p):
    """專業設計建議（非強制閘門）：依三篇傳統 knowhow 產出採光/結構/格局/動線/立面評估。"""
    rooms, std = p["rooms"], knowledge.dimension_standards()
    ele = knowledge.elevation_standards()
    out = []
    nwin = len(p.get("windows", []))
    out.append({"key": "daylight", "label": "採光｜窗戶配置", "level": "good" if nwin else "warn",
                "note": f"偵測到 {nwin} 處窗戶開口，確認各空間採光" if nwin else "未偵測到窗戶，請確認採光"})
    out.append({"key": "structure", "label": "結構｜樑柱位置", "level": "info",
                "note": f"偵測到 {len(p.get('columns', []))} 支柱，設計時避開壓迫並可整合畸零"})
    odd = [r["id"] for r in rooms if "畸零" in r.get("quality", {}).get("tags", [])]
    longs = [r["id"] for r in rooms if "長形" in r.get("quality", {}).get("tags", [])]
    out.append({"key": "squareness", "label": "格局｜方正與畸零", "level": "warn" if odd else "good",
                "note": ("畸零空間：" + "、".join(odd) + "，可整合為收納") if odd else "各空間方正均衡，畸零少"})
    if longs:
        out.append({"key": "aspect", "label": "格局｜長形空間", "level": "info",
                    "note": "長形空間：" + "、".join(longs) + "，注意動線與採光"})
    dmin = std.get("door_min_cm", 70)
    narrow = []
    for coll in ("doors", "passages"):
        for e in p.get(coll, []):
            w = (e.get("real") or {}).get("width_cm")
            if w and w < dmin:
                narrow.append(f"{e['id']}({w}cm)")
    out.append({"key": "circulation", "label": "動線｜通道／門寬", "level": "warn" if narrow else "good",
                "note": ("偏窄：" + "、".join(narrow)) if narrow
                else f"門/通道達標（門≥{dmin}cm、走道≥{std.get('corridor_min_cm', 60)}cm、輪椅≥{std.get('corridor_comfort_cm', 90)}cm）"})
    out.append({"key": "elevation", "label": "立面｜四向立面待補", "level": "info",
                "note": f"每空間需{'/'.join(ele.get('directions', []))}四向立面圖，標註門高{ele.get('door_height_cm')}、"
                        f"檯面{ele.get('counter_height_cm')}、吊櫃底{ele.get('upper_cabinet_bottom_cm')}cm"})
    return out


def _payload(p):
    _apply_real_dims(p)
    _apply_layout_quality(p)
    q = dict(p)
    q["checks"] = _checks(p)
    q["advisories"] = _advisories(p)
    q["status"] = _status(p)
    q["definition_fields"] = DEFINITION_FIELDS
    q["room_types"] = ROOM_TYPES
    return q


@app.post("/api/projects")
async def create_project(file: UploadFile = File(...)):
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in (".png", ".dxf"):
        raise HTTPException(415, "僅接受 .png 或 .dxf 平面圖檔")
    pid = uuid.uuid4().hex[:8]
    raw = await file.read()
    path = os.path.join(DATA, pid + ext)
    with open(path, "wb") as f:
        f.write(raw)
    if ext == ".png":
        img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise HTTPException(400, "PNG 影像無法解析")
        p = png_parser.parse_png(img)
        p["scale_cm_per_px"] = None
        p["scale_source"] = None
        a = p.get("auto_scale") or {}     # OCR 讀尺寸標註自動定比例（信心足夠才採用）
        if a.get("ok") and a.get("confidence", 0) >= 0.5:
            p["scale_cm_per_px"] = a["cm_per_px"]
            p["scale_source"] = "auto-ocr"
    else:
        try:
            p = dxf_parser.parse_dxf(path)
        except Exception as ex:
            raise HTTPException(400, f"DXF 解析失敗：{ex}")
    p["id"] = pid
    p["filename"] = file.filename
    p["definitions"] = {k: "" for k in DEFINITION_FIELDS}
    p["design_entered"] = False
    PROJECTS[pid] = p
    return _payload(p)


@app.get("/api/knowledge")
def get_knowledge():
    """平面圖判讀規約知識庫（要件1）：CAD 圖層命名、記號啟發式、房型關鍵字與出處。"""
    return knowledge.load()


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    return _payload(_get(pid))


@app.get("/api/projects/{pid}/image")
def get_image(pid: str):
    p = _get(pid)
    if p["source_type"] != "png":
        raise HTTPException(404, "DXF 專案無點陣底圖")
    return FileResponse(os.path.join(DATA, pid + ".png"), media_type="image/png")


@app.post("/api/projects/{pid}/calibrate")
def calibrate(pid: str, req: CalibrateReq):
    p = _get(pid)
    if p["source_type"] != "png":
        raise HTTPException(400, "DXF 具真實單位，無需校正")
    d = math.dist((req.x1, req.y1), (req.x2, req.y2))
    if d < 1:
        raise HTTPException(400, "兩點距離過近")
    if req.real_cm <= 0:
        raise HTTPException(400, "實際距離須為正值")
    p["scale_cm_per_px"] = req.real_cm / d
    p["scale_source"] = "manual"
    return _payload(p)


@app.post("/api/projects/{pid}/auto-scale")
def auto_scale(pid: str):
    """套用 OCR 尺寸標註自動辨識的比例尺（MVA2017 法）。無可用標註時回 422。"""
    p = _get(pid)
    if p["source_type"] != "png":
        raise HTTPException(400, "DXF 具真實單位，無需比例辨識")
    a = p.get("auto_scale") or {}
    if not a.get("ok"):
        # 內建辨識失敗 → 重讀影像並允許外部引擎（EasyOCR）辨識真實掃描圖字型
        bgr = cv2.imread(os.path.join(DATA, pid + ".png"))
        if bgr is not None:
            a = ocr_scale.estimate_scale_from_bgr(bgr, allow_external=True)
            p["auto_scale"] = a
    if not a.get("ok"):
        raise HTTPException(422, a.get("reason", "圖面未偵測到可辨識的尺寸標註"))
    p["scale_cm_per_px"] = a["cm_per_px"]
    p["scale_source"] = "auto-ocr"
    return _payload(p)


@app.post("/api/projects/{pid}/rooms/{rid}/type")
def set_room_type(pid: str, rid: str, req: TypeReq):
    p = _get(pid)
    if req.type not in ROOM_TYPES:
        raise HTTPException(400, f"房型須為：{'、'.join(ROOM_TYPES)}")
    room = next((r for r in p["rooms"] if r["id"] == rid), None)
    if not room:
        raise HTTPException(404, "找不到該空間")
    png_parser.apply_room_type(room, req.type)
    return _payload(p)


@app.post("/api/projects/{pid}/definitions")
def set_definitions(pid: str, req: DefinitionsReq):
    p = _get(pid)
    for k in DEFINITION_FIELDS:
        v = getattr(req, k)
        if v is not None:
            p["definitions"][k] = v
    return _payload(p)


@app.post("/api/projects/{pid}/enter-design")
def enter_design(pid: str):
    """核心原則：必要定義不足時，系統不得直接進入正式設計。"""
    p = _get(pid)
    failed = [i for i in _checks(p) if not i["ok"]]
    if failed:
        return JSONResponse(status_code=409, content={
            "detail": "必要定義不足，系統不得直接進入正式設計",
            "missing": [f"{i['label']}（{i['note']}）" for i in failed],
        })
    p["design_entered"] = True
    return _payload(p)


app.mount("/", StaticFiles(directory=os.path.join(BASE, "..", "frontend"), html=True), name="static")
