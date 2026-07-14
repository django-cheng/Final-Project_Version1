# -*- coding: utf-8 -*-
"""PNG 平面圖規則式 CV 解析管線

流程：
1. 二值化 → 墨水罩（ink mask）
2. 形態學開運算萃取「厚筆劃」= 牆體（細線符號被濾除）
3. 距離變換偵測牆體中的實心厚塊 = 柱
4. 沿 X/Y 軸閉運算補齊牆上跨距 → 差集 = 開口（門/窗/通道候選）
5. 以開口內／開口鄰域的細線密度分類：窗（內有平行線）、門（旁有弧線）、通道（無符號）
6. 封閉所有開口後，取不與影像邊界相連的背景連通域 = 室內空間
7. 依面積啟發式分類空間（衛浴/廚房/客廳/臥室），標記給排水與瓦斯旗標
"""
import cv2
import numpy as np

try:
    import knowledge
    import ocr_scale
except ImportError:
    from . import knowledge
    from . import ocr_scale

# 記號判讀參數與房型旗標一律由知識庫（floorplan_conventions.json）外部化提供（要件1）
ROOM_TYPE_FLAGS = knowledge.load()["room_type_flags"]


def _components(mask, connectivity=8):
    n, labels, stats, cents = cv2.connectedComponentsWithStats(
        (mask > 0).astype(np.uint8), connectivity=connectivity)
    return n, labels, stats, cents


def _contour_polys(mask, epsilon=3.0):
    cnts, _ = cv2.findContours((mask > 0).astype(np.uint8),
                               cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    polys = []
    for c in cnts:
        approx = cv2.approxPolyDP(c, epsilon, True)
        polys.append(approx.reshape(-1, 2).astype(int).tolist())
    return polys


def _poly_dimensions(poly):
    """多邊形連續邊 → 尺寸鏈（要件2）：[{p1,p2,len,orientation}]。
    座標為原生像素；point 對 point 的距離供前端以數字標註。"""
    dims, n = [], len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = (dx * dx + dy * dy) ** 0.5
        if length < 6:                       # 濾除多邊形化殘留的極短邊
            continue
        dims.append({"p1": [round(float(a[0]), 1), round(float(a[1]), 1)],
                     "p2": [round(float(b[0]), 1), round(float(b[1]), 1)],
                     "len": round(float(length), 1),
                     "orientation": "h" if abs(dx) >= abs(dy) else "v"})
    return dims


def _wall_junctions(walls, thickness):
    """偵測牆體轉角焦點（要件2）：L(2 臂正交) / T(3 臂) / +(4 臂)。
    以角點候選為中心，於環上取樣統計「牆臂」數分類。回傳 [{point,kind}]。"""
    H, W = walls.shape
    t = int(thickness) if thickness and thickness > 4 else 16
    r = max(10, int(t * 1.6))                # 取樣環半徑：略超過牆厚，落在牆臂上
    corners = cv2.goodFeaturesToTrack(walls, maxCorners=300,
                                      qualityLevel=0.08, minDistance=max(8, t))
    if corners is None:
        return []
    angs = np.linspace(0, 2 * np.pi, 72, endpoint=False)
    cos, sin = np.cos(angs), np.sin(angs)
    out = []
    for c in corners:
        cx, cy = int(c[0][0]), int(c[0][1])
        xs = np.clip((cx + r * cos).astype(int), 0, W - 1)
        ys = np.clip((cy + r * sin).astype(int), 0, H - 1)
        ring = (walls[ys, xs] > 0).astype(int)
        if ring.all() or not ring.any():
            continue
        seq = np.roll(ring, -int(np.argmin(ring)))   # 對齊到無牆處，避免弧段跨界
        arms, j, n = [], 0, len(seq)
        while j < n:
            if seq[j]:
                k = j
                while k < n and seq[k]:
                    k += 1
                arms.append((j + k - 1) / 2.0 * (2 * np.pi / n))
                j = k
            else:
                j += 1
        na = len(arms)
        if na == 2:
            d = abs(arms[0] - arms[1])
            d = min(d, 2 * np.pi - d)
            if abs(d - np.pi) < 0.5:          # 兩臂近乎相反 = 直牆，非轉角
                continue
            kind = "L"
        elif na == 3:
            kind = "T"
        elif na >= 4:
            kind = "+"
        else:
            continue
        out.append({"point": [cx, cy], "kind": kind})
    dedup = []
    for jn in out:                             # 去重：距離小於牆厚者視為同一轉角
        if all((jn["point"][0] - d["point"][0]) ** 2 +
               (jn["point"][1] - d["point"][1]) ** 2 > (t * 1.2) ** 2 for d in dedup):
            dedup.append(jn)
    return dedup


def _wall_segments(solid, thickness):
    """牆段長度辨識：於「牆體＋開口補齊」遮罩上，沿水平/垂直開運算萃取每段直牆。
    牆長＝轉角到轉角的整段長度（含牆上門窗開口跨距；門/窗寬另有自身標註）。
    回傳 [{id,p1,p2,len,orientation,thick_px}]，len 為像素，校正後由 main 換算 cm。"""
    t = int(thickness) if thickness and thickness > 4 else 16
    open_len = (2 * t + 5) | 1          # 開運算核長：略超過牆厚 → 濾除交叉向牆與柱塊
    min_len = max(3 * t, 40)            # 過短者多為柱塊/雜訊，不視為牆段
    segs = []
    for orient in ("h", "v"):
        ker = cv2.getStructuringElement(
            cv2.MORPH_RECT, (open_len, 1) if orient == "h" else (1, open_len))
        runs = cv2.morphologyEx(solid, cv2.MORPH_OPEN, ker)
        n, _labels, stats, _ = _components(runs)
        for i in range(1, n):
            x, y, w, h, _a = stats[i]
            span, thick = (w, h) if orient == "h" else (h, w)
            if span < min_len:
                continue
            if orient == "h":
                p1, p2 = [float(x), y + h / 2.0], [float(x + w), y + h / 2.0]
            else:
                p1, p2 = [x + w / 2.0, float(y)], [x + w / 2.0, float(y + h)]
            segs.append({"id": f"WS{len(segs)+1}",
                         "p1": [round(p1[0], 1), round(p1[1], 1)],
                         "p2": [round(p2[0], 1), round(p2[1], 1)],
                         "len": round(float(span), 1), "orientation": orient,
                         "thick_px": int(thick)})
    return segs


def parse_png(image_bgr):
    P = knowledge.png_params()               # 判讀參數由知識庫提供（要件1）
    WALL_MIN_THICKNESS = P["wall_min_thickness_px"]
    MAX_OPENING_SPAN = P["opening_max_span_px"]
    MIN_OPENING_SPAN = P["opening_min_span_px"]
    MIN_ROOM_AREA = P["min_room_area_px"]
    COLUMN_DIST_T = P["column_dist_threshold_px"]

    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    _, ink = cv2.threshold(gray, 128, 255, cv2.THRESH_BINARY_INV)
    H, W = ink.shape

    # 1. 牆體 = 厚筆劃（奇數 kernel 避免形態學位移）
    wk = WALL_MIN_THICKNESS | 1
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (wk, wk))
    walls = cv2.morphologyEx(ink, cv2.MORPH_OPEN, k)

    # 2. 細線層（門弧、窗線等符號）
    thin = cv2.subtract(ink, cv2.dilate(walls, np.ones((3, 3), np.uint8)))

    # 3. 柱：距離變換厚塊
    dist = cv2.distanceTransform(walls, cv2.DIST_L2, 5)
    col_seed = (dist > COLUMN_DIST_T).astype(np.uint8) * 255
    columns = []
    n, labels, stats, _ = _components(col_seed)
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if area < 30:
            continue
        grow = int(dist[labels == i].max())
        bx, by = max(0, x - grow), max(0, y - grow)
        bw, bh = min(W, x + w + grow) - bx, min(H, y + h + grow) - by
        # 柱寬（要件3）：方/矩形實心塊短邊 ≈ 2×柱芯最大距離值
        columns.append({"id": f"C{len(columns)+1}", "bbox": [int(bx), int(by), int(bw), int(bh)],
                        "width_px": int(2 * grow)})

    # 牆厚估計（要件3）：距離變換脊線值 ×2，並排除柱區避免高估
    ridge = (dist >= cv2.dilate(dist, np.ones((5, 5), np.uint8)) - 1e-3) & (dist > 1.5)
    col_mask = np.zeros((H, W), np.uint8)
    for c in columns:
        bx, by, bw, bh = c["bbox"]
        col_mask[by:by + bh, bx:bx + bw] = 1
    th_vals = 2.0 * dist[ridge & (col_mask == 0)]
    wall_thickness_px = round(float(np.median(th_vals)), 1) if th_vals.size else None

    # 4. 開口偵測：沿軸向閉運算（奇數 kernel + 白邊 padding 避免邊界暈邊）
    PAD = MAX_OPENING_SPAN + 40
    wp = cv2.copyMakeBorder(walls, PAD, PAD, PAD, PAD, cv2.BORDER_CONSTANT, value=0)
    span_k = MAX_OPENING_SPAN | 1
    kh = cv2.getStructuringElement(cv2.MORPH_RECT, (span_k, 1))
    kv = cv2.getStructuringElement(cv2.MORPH_RECT, (1, span_k))
    closed = (cv2.morphologyEx(wp, cv2.MORPH_CLOSE, kh) |
              cv2.morphologyEx(wp, cv2.MORPH_CLOSE, kv))[PAD:-PAD, PAD:-PAD]
    gap_mask = cv2.subtract(closed, cv2.dilate(walls, np.ones((3, 3), np.uint8)))

    def side_band_wall_ratio(x, y, w, h):
        """開口長邊兩側鄰帶的牆體像素比例。真實開口兩側是空間；
        牆柱相鄰造成的假開口，長邊緊貼平行牆 → 比例高。"""
        depth = 16
        ratios = []
        if w >= h:   # 水平開口 → 檢查上下帶
            bands = [(max(0, y - depth), y, x, x + w), (y + h, min(H, y + h + depth), x, x + w)]
        else:        # 垂直開口 → 檢查左右帶
            bands = [(y, y + h, max(0, x - depth), x), (y, y + h, x + w, min(W, x + w + depth))]
        for y0, y1, x0, x1 in bands:
            n_px = max(1, (y1 - y0) * (x1 - x0))
            ratios.append(np.count_nonzero(walls[y0:y1, x0:x1]) / n_px)
        return max(ratios)

    doors, windows, passages = [], [], []
    n, labels, stats, _ = _components(gap_mask)
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        span, thick = max(w, h), min(w, h)
        if not (MIN_OPENING_SPAN <= span <= MAX_OPENING_SPAN and
                WALL_MIN_THICKNESS - 2 <= thick <= 40):
            continue
        if side_band_wall_ratio(x, y, w, h) > 0.4:   # 假開口（緊貼平行牆）
            continue
        # 開口內細線量（窗符號在開口內畫平行線）
        inside = int(np.count_nonzero(thin[y:y + h, x:x + w]))
        # 開口鄰域細線量（門弧畫在開口旁的房間側）
        r = int(span * 1.2)
        ex, ey = max(0, x - r), max(0, y - r)
        ring = int(np.count_nonzero(thin[ey:min(H, y + h + r), ex:min(W, x + w + r)])) - inside
        rec = {"bbox": [int(x), int(y), int(w), int(h)], "span_px": int(span),
               "orientation": "h" if w >= h else "v"}
        if inside > span * 2:
            rec["id"] = f"W{len(windows)+1}"
            windows.append(rec)
        elif ring > span * 1.2:
            rec["id"] = f"D{len(doors)+1}"
            doors.append(rec)
        else:
            rec["id"] = f"P{len(passages)+1}"
            passages.append(rec)

    # 5. 空間分割：封閉開口後取內部連通域
    solid = walls | cv2.dilate(gap_mask, np.ones((5, 5), np.uint8))
    inv = cv2.bitwise_not(solid)
    n, labels, stats, cents = _components(inv, connectivity=4)
    rooms = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if x == 0 or y == 0 or x + w >= W or y + h >= H:   # 與邊界相連 = 室外
            continue
        if area < MIN_ROOM_AREA:
            continue
        m = (labels == i).astype(np.uint8) * 255
        poly = _contour_polys(m)[0]
        rooms.append({
            "id": f"R{len(rooms)+1}",
            "polygon": poly,
            "bbox": [int(x), int(y), int(w), int(h)],
            "area_px": int(area),
            "centroid": [float(cents[i][0]), float(cents[i][1])],
            "dimensions": _poly_dimensions(poly),   # 尺寸鏈（要件2）
            "type": "未定義",
            "type_confirmed": False,
            "has_water": False,
            "has_gas": False,
        })

    _classify_rooms(rooms)

    auto_scale = ocr_scale.estimate_scale(gray, walls)   # OCR 尺寸標註比對自動比例尺

    return {
        "source_type": "png",
        "canvas": {"width": int(W), "height": int(H)},
        "walls": _contour_polys(walls),
        "wall_segments": _wall_segments(solid, wall_thickness_px),  # 牆段長度
        "wall_thickness_px": wall_thickness_px,     # 牆厚（要件3）
        "wall_is_centerline": False,
        "columns": columns,
        "doors": doors,
        "windows": windows,
        "passages": passages,
        "rooms": rooms,
        "junctions": _wall_junctions(walls, wall_thickness_px),  # L/T 轉角（要件2）
        "auto_scale": auto_scale,                   # OCR 自動比例尺（MVA2017 法）
    }


def _classify_rooms(rooms):
    """面積啟發式初判（信心低，須經使用者「需求確認」）：
    最小 → 衛浴；次小 → 廚房；最大 → 客廳；其餘 → 臥室"""
    if len(rooms) < 2:
        return
    order = sorted(rooms, key=lambda r: r["area_px"])
    guesses = {}
    guesses[order[0]["id"]] = "衛浴"
    if len(rooms) >= 3:
        guesses[order[1]["id"]] = "廚房"
    guesses[order[-1]["id"]] = "客廳"
    for r in rooms:
        r["type"] = guesses.get(r["id"], "臥室")
        r.update(ROOM_TYPE_FLAGS[r["type"]])


def apply_room_type(room, room_type):
    room["type"] = room_type
    room["type_confirmed"] = True
    room.update(ROOM_TYPE_FLAGS.get(room_type, ROOM_TYPE_FLAGS["未定義"]))
