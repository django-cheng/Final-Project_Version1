# -*- coding: utf-8 -*-
"""平面圖判讀規約知識庫載入器（要件1）。

將 CAD 圖層命名規約（AIA/NCS）與 PNG 記號啟發式參數外部化為 JSON，
供 png_parser / dxf_parser 判讀牆・柱・門・窗・房型，並經 /api/knowledge
提供前端凡例。規約來源見 JSON 內 `provenance`。
"""
import json
import os

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "knowledge", "floorplan_conventions.json")
_KB = None


def load():
    """讀取並快取知識庫 JSON。"""
    global _KB
    if _KB is None:
        with open(_PATH, encoding="utf-8") as f:
            _KB = json.load(f)
    return _KB


def dxf_layer_kind(layer_name):
    """DXF 圖層名 → 實體種類（wall/column/door/window），無對應回 None。"""
    u = (layer_name or "").upper()
    for kind, spec in load()["dxf_layers"].items():
        if any(k.upper() in u for k in spec["keywords"]):
            return kind
    return None


def room_type_from_text(text):
    """文字標籤 → 房型（依知識庫關鍵字順序，較特定者優先），無對應回 None。"""
    u = (text or "").upper()
    for rule in load()["room_keywords"]:
        if any(k.upper() in u for k in rule["keywords"]):
            return rule["type"]
    return None


def png_params():
    """PNG 規則式 CV 的可調參數（像素）。"""
    return dict(load()["png_params"])


def room_type_flags(room_type):
    """房型 → 管線約束旗標（has_water / has_gas）。"""
    flags = load()["room_type_flags"]
    return dict(flags.get(room_type, flags["未定義"]))


def room_types():
    """可選房型清單（含「未定義」）。"""
    return list(load()["room_types_order"])


def default_wall_thickness_cm():
    """DXF 中心線牆的既定牆厚（cm）。"""
    return float(load().get("default_wall_thickness_cm", 12.0))


def dimension_standards():
    """動線／門寬等專業尺寸標準（cm）。來源：設計家、100 室內設計。"""
    return dict(load().get("dimension_standards", {}))


def elevation_standards():
    """立面圖標準：四向立面與標準高度（cm）。來源：里揚設計 立面圖。"""
    return dict(load().get("elevation_standards", {}))


def layout_quality():
    """格局品質門檻：方正度／長寬比。來源：100 室內設計 格局評估。"""
    return dict(load().get("layout_quality", {}))
