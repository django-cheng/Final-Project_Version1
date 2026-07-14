# -*- coding: utf-8 -*-
"""DXF 平面圖解析管線

流程：
1. 讀取 $INSUNITS 決定單位換算（mm/cm/m/inch → cm）
2. 依圖層名稱關鍵字分流實體：牆 / 柱 / 門 / 窗 / 文字標籤
3. 牆中心線 unary_union + polygonize → 封閉空間多邊形
4. 文字標籤落點指定房型；無標籤時退回面積啟發式
5. 輸出真實尺寸（cm / m²），標記給排水與瓦斯旗標
"""
import math
import ezdxf
from shapely.geometry import LineString, Point
from shapely.ops import polygonize, unary_union

try:
    import knowledge
except ImportError:
    from . import knowledge

# $INSUNITS → cm
UNIT_TO_CM = {0: 1.0, 1: 2.54, 4: 0.1, 5: 1.0, 6: 100.0}

# 圖層命名規約與房型關鍵字由知識庫（floorplan_conventions.json）外部化提供（要件1）
_layer_kind = knowledge.dxf_layer_kind
_type_from_text = knowledge.room_type_from_text


def _ring_dimensions(coords):
    """封閉環座標 → 尺寸鏈（要件2）：[{p1,p2,len,orientation}]（世界單位）。"""
    dims = []
    for a, b in zip(coords, coords[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length < 1e-6:
            continue
        dims.append({"p1": [round(a[0], 1), round(a[1], 1)],
                     "p2": [round(b[0], 1), round(b[1], 1)],
                     "len": round(length, 1),
                     "orientation": "h" if abs(dx) >= abs(dy) else "v"})
    return dims


def _dxf_junctions(segments):
    """牆段端點/交點 → L(2 臂正交)/T(3 臂)/+(4 臂) 轉角（要件2，世界座標）。"""
    def sector(ax, ay, bx, by):
        return round(math.atan2(by - ay, bx - ax) / (math.pi / 4)) % 8

    def on_seg(p, a, b):
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        if L < 1e-6:
            return False
        cross = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
        if abs(cross) / L > 1.0:                  # 垂距容差 1 單位
            return False
        t = ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / (L * L)
        return 0.02 < t < 0.98

    uniq = []
    for s in segments:
        for p in (tuple(s[0]), tuple(s[1])):
            if all(math.hypot(p[0] - q[0], p[1] - q[1]) > 1.0 for q in uniq):
                uniq.append(p)
    out = []
    for p in uniq:
        sectors = set()
        for s in segments:
            a, b = s[0], s[1]
            if math.hypot(p[0] - a[0], p[1] - a[1]) < 1.0:
                sectors.add(sector(a[0], a[1], b[0], b[1]))
            elif math.hypot(p[0] - b[0], p[1] - b[1]) < 1.0:
                sectors.add(sector(b[0], b[1], a[0], a[1]))
            elif on_seg(p, a, b):
                sectors.add(sector(a[0], a[1], b[0], b[1]))
                sectors.add(sector(b[0], b[1], a[0], a[1]))
        na = len(sectors)
        if na == 2:
            s = sorted(sectors)
            if min((s[1] - s[0]) % 8, (s[0] - s[1]) % 8) == 4:   # 兩臂相反 = 直牆
                continue
            kind = "L"
        elif na == 3:
            kind = "T"
        elif na >= 4:
            kind = "+"
        else:
            continue
        out.append({"point": [round(p[0], 1), round(p[1], 1)], "kind": kind})
    return out


def _merge_wall_runs(segments, tol=2.0):
    """牆段長度辨識：同向共線的牆中心線合併重疊/相接區間 → 連續牆段。
    牆長＝轉角到轉角整段（開口以門/窗圖層表示，不斷開中心線）。
    回傳 [{id,p1,p2,len,orientation}]（世界單位，len 由 main 換算 cm）。"""
    horiz, vert, out = {}, {}, []

    def _add(groups, coord, a, b):
        g = groups.setdefault(round(coord / tol), {"coord": coord, "spans": []})
        g["spans"].append((min(a, b), max(a, b)))

    for a, b in segments:
        if abs(a[1] - b[1]) <= tol:                    # 水平
            _add(horiz, a[1], a[0], b[0])
        elif abs(a[0] - b[0]) <= tol:                  # 垂直
            _add(vert, a[0], a[1], b[1])
        else:                                          # 斜牆：單段輸出，不合併
            out.append({"p1": list(a), "p2": list(b), "orientation": "d",
                        "len": math.hypot(b[0] - a[0], b[1] - a[1])})
    for groups, orient in ((horiz, "h"), (vert, "v")):
        for g in groups.values():
            fixed = g["coord"]
            spans = sorted(g["spans"])
            merged, cur = [], list(spans[0])
            for s0, s1 in spans[1:]:
                if s0 <= cur[1] + tol:
                    cur[1] = max(cur[1], s1)
                else:
                    merged.append(cur)
                    cur = [s0, s1]
            merged.append(cur)
            for s0, s1 in merged:
                p1 = [s0, fixed] if orient == "h" else [fixed, s0]
                p2 = [s1, fixed] if orient == "h" else [fixed, s1]
                out.append({"p1": p1, "p2": p2, "orientation": orient, "len": s1 - s0})
    for i, s in enumerate(out):
        s["id"] = f"WS{i+1}"
        s["len"] = round(float(s["len"]), 1)
        s["p1"] = [round(float(s["p1"][0]), 1), round(float(s["p1"][1]), 1)]
        s["p2"] = [round(float(s["p2"][0]), 1), round(float(s["p2"][1]), 1)]
    return out


def parse_dxf(path):
    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    unit_to_cm = UNIT_TO_CM.get(doc.header.get("$INSUNITS", 0), 1.0)

    wall_lines, wall_segments = [], []
    columns, doors, windows, labels = [], [], [], []

    for e in msp:
        t = e.dxftype()
        kind = _layer_kind(e.dxf.layer)
        if t in ("TEXT", "MTEXT"):
            txt = e.dxf.text if t == "TEXT" else e.text
            ins = e.dxf.insert
            labels.append({"text": txt.strip(), "pos": (float(ins.x), float(ins.y))})
        elif kind == "wall":
            if t == "LINE":
                seg = [(e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)]
                wall_lines.append(LineString(seg)); wall_segments.append(seg)
            elif t == "LWPOLYLINE":
                pts = [(p[0], p[1]) for p in e.get_points()]
                if e.closed:
                    pts.append(pts[0])
                for a, b in zip(pts, pts[1:]):
                    wall_lines.append(LineString([a, b])); wall_segments.append([list(a), list(b)])
        elif kind == "column" and t == "LWPOLYLINE":
            pts = [(p[0], p[1]) for p in e.get_points()]
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            cw, ch = max(xs) - min(xs), max(ys) - min(ys)
            columns.append({"id": f"C{len(columns)+1}", "polygon": [list(p) for p in pts],
                            "bbox": [min(xs), min(ys), cw, ch],
                            "width": round(min(cw, ch), 1)})   # 柱寬（要件3）
        elif kind == "door" and t == "ARC":
            doors.append({"id": f"D{len(doors)+1}",
                          "center": [float(e.dxf.center.x), float(e.dxf.center.y)],
                          "radius": float(e.dxf.radius),
                          "start_angle": float(e.dxf.start_angle),
                          "end_angle": float(e.dxf.end_angle),
                          "width_cm": round(float(e.dxf.radius) * unit_to_cm, 1)})
        elif kind == "window" and t == "LINE":
            p1 = (float(e.dxf.start.x), float(e.dxf.start.y))
            p2 = (float(e.dxf.end.x), float(e.dxf.end.y))
            windows.append({"id": f"W{len(windows)+1}", "line": [list(p1), list(p2)],
                            "width_cm": round(math.dist(p1, p2) * unit_to_cm, 1)})

    # 空間多邊形：牆中心線平面圖形化
    merged = unary_union(wall_lines)
    polys = [p for p in polygonize(merged) if p.area > 0]

    rooms = []
    for poly in sorted(polys, key=lambda p: p.area, reverse=True):
        minx, miny, maxx, maxy = poly.bounds
        room = {
            "id": f"R{len(rooms)+1}",
            "polygon": [[round(x, 1), round(y, 1)] for x, y in poly.exterior.coords],
            "bbox": [round(minx, 1), round(miny, 1), round(maxx - minx, 1), round(maxy - miny, 1)],
            "centroid": [round(poly.centroid.x, 1), round(poly.centroid.y, 1)],
            "area_cm2": poly.area * unit_to_cm ** 2,
            "dimensions": _ring_dimensions(list(poly.exterior.coords)),   # 尺寸鏈（要件2）
            "type": "未定義",
            "type_confirmed": False,
            "has_water": False, "has_gas": False,
            "_poly": poly,
        }
        rooms.append(room)

    # 文字標籤 → 房型
    for lb in labels:
        pt = Point(lb["pos"])
        t = _type_from_text(lb["text"])
        for room in rooms:
            if room["_poly"].contains(pt):
                room["label"] = lb["text"]
                if t:
                    room["type"] = t
                break

    # 無標籤者退回面積啟發式
    untyped = [r for r in rooms if r["type"] == "未定義"]
    if untyped and len(untyped) == len(rooms):
        order = sorted(rooms, key=lambda r: r["area_cm2"])
        order[0]["type"] = "衛浴"
        if len(order) >= 3:
            order[1]["type"] = "廚房"
        order[-1]["type"] = "客廳"
        for r in rooms:
            if r["type"] == "未定義":
                r["type"] = "臥室"

    for r in rooms:
        r.update(knowledge.room_type_flags(r["type"]))
        r.pop("_poly")

    # 畫布範圍
    all_x, all_y = [], []
    for seg in wall_segments:
        for p in seg:
            all_x.append(p[0]); all_y.append(p[1])
    bounds = ([min(all_x), min(all_y), max(all_x), max(all_y)]
              if all_x else [0, 0, 100, 100])

    return {
        "source_type": "dxf",
        "unit_to_cm": unit_to_cm,
        "bounds": bounds,
        "walls": wall_segments,
        "wall_segments": _merge_wall_runs(wall_segments),            # 牆段長度
        "wall_thickness_cm": knowledge.default_wall_thickness_cm(),  # 中心線牆既定厚（要件3）
        "wall_is_centerline": True,
        "columns": columns,
        "doors": doors,
        "windows": windows,
        "passages": [],
        "rooms": rooms,
        "junctions": _dxf_junctions(wall_segments),                  # L/T 轉角（要件2）
    }
