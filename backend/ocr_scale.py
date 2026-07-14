# -*- coding: utf-8 -*-
"""OCR 自動比例尺辨識（尺寸/距離計算）。

研究依據：
- Dodge et al., "Parsing Floor Plan Images"（MVA 2017）：分割牆體、辨識物件後，
  以 OCR 讀取圖上尺寸標註估計比例尺，取得正確比例後即可依實際尺度換算。
  https://bjornstenger.github.io/papers/dodge_mva2017.pdf
- CPN-Floor：對牆/門/窗/比例尺做關鍵點偵測（位置誤差 <1% 圖幅），比例尺以
  YOLOv8＋Shi–Tomasi 角點偵測端點＋OCR 讀數字（準確率 >95%）。
- OCR 框架路線（PaddleOCR/Tesseract/EasyOCR）＋PDF 紙張尺寸/DPI 建像素↔公制映射。

本模組落實「尺寸標註比對法」：對裸 PNG（無 PDF metadata）最為適用——
OCR 讀出圖上的尺寸數字，找出其鄰近的「尺寸線」像素長度，兩者相除即得 cm/px，
免 DPI、免人工兩點校正。多筆標註取穩健中位數並回報信心。

OCR 引擎採可插拔設計：若環境已安裝 pytesseract / easyocr 則優先使用；
否則退回本模組內建的 cv2 數字模板比對（零額外相依，離線可用）。
"""
import cv2
import numpy as np

try:
    import knowledge
except ImportError:
    from . import knowledge

# 內建數字模板的字型參數（樣本尺寸標註須以相同參數繪製，見 make_samples.py）
FONT = cv2.FONT_HERSHEY_SIMPLEX
FONT_SCALE = 0.9
FONT_THICK = 2
_NORM = (20, 28)          # 數字比對正規化尺寸
_ACCEPT = 0.72            # 單一數字接受門檻
_TEMPLATES = None


# ---------- 可插拔 OCR 引擎偵測 ----------
def _engine():
    """回傳可用的外部 OCR 引擎名稱（'tesseract'/'easyocr'），無則 None。"""
    try:
        import pytesseract  # noqa: F401
        from shutil import which
        if which("tesseract"):
            return "tesseract"
    except Exception:
        pass
    try:
        import easyocr  # noqa: F401
        return "easyocr"
    except Exception:
        pass
    return None


# ---------- 內建 cv2 數字模板 OCR ----------
def _templates():
    global _TEMPLATES
    if _TEMPLATES is None:
        _TEMPLATES = {}
        for ch in "0123456789":
            (w, h), base = cv2.getTextSize(ch, FONT, FONT_SCALE, FONT_THICK)
            img = np.zeros((h + base + 6, w + 6), np.uint8)
            cv2.putText(img, ch, (3, h + 3), FONT, FONT_SCALE, 255, FONT_THICK, cv2.LINE_8)
            ys, xs = np.where(img > 0)
            crop = img[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
            _TEMPLATES[ch] = (cv2.resize(crop, _NORM, interpolation=cv2.INTER_NEAREST) > 0).astype(np.uint8)
    return _TEMPLATES


def _match_digit(crop):
    a = (cv2.resize(crop, _NORM, interpolation=cv2.INTER_NEAREST) > 0).astype(np.uint8)
    best, score = None, -1.0
    for ch, tb in _templates().items():
        s = 1.0 - np.count_nonzero(a != tb) / float(_NORM[0] * _NORM[1])
        if s > score:
            score, best = s, ch
    return best, score


def _recognize_builtin(gray):
    """以連通元件切出數字，依列/水平鄰近組成數字串。回傳 tokens。"""
    _, binv = cv2.threshold(gray, 128, 255, cv2.THRESH_BINARY_INV)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(binv, 8)
    comps = []
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        if 10 <= h <= 46 and 3 <= w <= 42 and a >= 12 and w <= h * 1.4:   # 數字狀元件
            comps.append({"x": x, "y": y, "w": w, "h": h, "lab": i, "cy": y + h / 2, "cx": x + w / 2})
    if not comps:
        return []
    comps.sort(key=lambda c: (c["cy"], c["x"]))
    rows, used = [], [False] * len(comps)
    for i, c in enumerate(comps):
        if used[i]:
            continue
        row = [c]
        used[i] = True
        for j in range(i + 1, len(comps)):
            if not used[j] and abs(comps[j]["cy"] - c["cy"]) <= c["h"] * 0.6:
                row.append(comps[j])
                used[j] = True
        row.sort(key=lambda r: r["x"])
        rows.append(row)
    tokens = []
    for row in rows:
        group = [row[0]]
        for prev, cur in zip(row, row[1:]):
            if cur["x"] - (prev["x"] + prev["w"]) <= prev["h"] * 0.9:
                group.append(cur)
            else:
                tokens.append(_assemble(group, lab))
                group = [cur]
        tokens.append(_assemble(group, lab))
    return [t for t in tokens if t]


def _assemble(group, lab):
    text, conf = "", []
    for c in group:
        crop = (lab[c["y"]:c["y"] + c["h"], c["x"]:c["x"] + c["w"]] == c["lab"]).astype(np.uint8) * 255
        ch, s = _match_digit(crop)
        if s < _ACCEPT:
            return None
        text += ch
        conf.append(s)
    x0 = min(c["x"] for c in group)
    y0 = min(c["y"] for c in group)
    x1 = max(c["x"] + c["w"] for c in group)
    y1 = max(c["y"] + c["h"] for c in group)
    return {"text": text, "value": int(text), "bbox": [int(x0), int(y0), int(x1 - x0), int(y1 - y0)],
            "cx": (x0 + x1) / 2.0, "cy": (y0 + y1) / 2.0, "conf": round(float(np.mean(conf)), 2)}


def _recognize_tesseract(gray):
    import pytesseract
    data = pytesseract.image_to_data(gray, config="--psm 11 -c tessedit_char_whitelist=0123456789",
                                     output_type=pytesseract.Output.DICT)
    out = []
    for i, txt in enumerate(data["text"]):
        t = (txt or "").strip()
        if t.isdigit():
            x, y, w, h = data["left"][i], data["top"][i], data["width"][i], data["height"][i]
            out.append({"text": t, "value": int(t), "bbox": [x, y, w, h],
                        "cx": x + w / 2.0, "cy": y + h / 2.0, "conf": 0.99})
    return out


_EASY_READER = None


def _easyocr_reader():
    """延遲初始化 EasyOCR Reader（載入深度模型較慢，快取為單例）。"""
    global _EASY_READER
    if _EASY_READER is None:
        import easyocr
        _EASY_READER = easyocr.Reader(["en"], gpu=False, verbose=False)
    return _EASY_READER


def _recognize_easyocr(gray):
    res = _easyocr_reader().readtext(gray, allowlist="0123456789")
    out = []
    for box, text, conf in res:
        t = "".join(ch for ch in str(text) if ch.isdigit())
        if not t:
            continue
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
        out.append({"text": t, "value": int(t), "bbox": [int(x0), int(y0), int(x1 - x0), int(y1 - y0)],
                    "cx": (x0 + x1) / 2.0, "cy": (y0 + y1) / 2.0, "conf": round(float(conf), 2)})
    return out


def recognize_tokens(gray, engine=None):
    """回傳數字 tokens：[{text,value,bbox,cx,cy,conf}]。
    engine=None 用內建模板；'tesseract'/'easyocr' 用外部引擎，失敗則回退內建。"""
    try:
        if engine == "tesseract":
            return _recognize_tesseract(gray)
        if engine == "easyocr":
            return _recognize_easyocr(gray)
    except Exception:
        pass
    return _recognize_builtin(gray)


# ---------- 尺寸線偵測與比例估計 ----------
def _dimension_lines(gray, walls):
    """在「細線層」(ink−牆) 上以 Hough 抓長直線＝尺寸線。回傳 [(mx,my,length,orient)]。"""
    _, ink = cv2.threshold(gray, 128, 255, cv2.THRESH_BINARY_INV)
    thin = cv2.subtract(ink, cv2.dilate(walls, np.ones((3, 3), np.uint8)))
    lines = cv2.HoughLinesP(thin, 1, np.pi / 180, threshold=50, minLineLength=80, maxLineGap=10)
    segs = []
    if lines is None:
        return segs
    for l in lines:
        x1, y1, x2, y2 = (int(v) for v in np.asarray(l).reshape(-1)[:4])
        dx, dy = x2 - x1, y2 - y1
        length = float(np.hypot(dx, dy))
        if length < 60:
            continue
        if abs(dx) >= abs(dy) * 4:
            orient = "h"
        elif abs(dy) >= abs(dx) * 4:
            orient = "v"
        else:
            continue                      # 僅取水平/垂直尺寸線
        segs.append(((x1 + x2) / 2.0, (y1 + y2) / 2.0, length, orient))
    return segs


def _scale_from_tokens(tokens, segs):
    """數字 token 配對最近尺寸線，scale=value/length；多筆取穩健中位數，回報信心。"""
    evid = []
    for tk in tokens:
        best, bestd = None, 1e9
        for (mx, my, length, orient) in segs:
            d = np.hypot(tk["cx"] - mx, tk["cy"] - my)
            if d < bestd:
                bestd, best = d, (length, orient)
        if best and bestd <= max(80, best[0] * 0.6) and best[0] >= 60:
            evid.append({"text": tk["text"], "value": tk["value"], "length_px": round(best[0], 1),
                         "orient": best[1], "scale": tk["value"] / best[0], "dist": round(float(bestd), 1)})
    if not evid:
        return {"ok": False, "reason": "未找到可配對的尺寸標註", "tokens": [t["text"] for t in tokens]}
    scales = sorted(e["scale"] for e in evid)
    med = scales[len(scales) // 2]
    kept = [e for e in evid if abs(e["scale"] - med) / med <= 0.15]      # 濾離群 >15%
    if kept:
        scales = sorted(e["scale"] for e in kept)
        med = scales[len(scales) // 2]
    spread = (max(scales) - min(scales)) / med if len(scales) > 1 else 0.0
    conf = round(max(0.0, min(1.0, 1.0 - spread)) * (0.6 + 0.4 * min(1, len(kept) / 2)), 2)
    return {"ok": True, "cm_per_px": round(med, 5), "confidence": conf, "n_evidence": len(kept),
            "evidence": kept or evid, "method": "dimension-annotation matching (Dodge MVA2017)"}


def walls_mask(gray):
    """以與 png_parser 相同方式萃取牆體遮罩（供 OCR 比例估計重算之用）。"""
    _, ink = cv2.threshold(gray, 128, 255, cv2.THRESH_BINARY_INV)
    wk = knowledge.png_params()["wall_min_thickness_px"] | 1
    return cv2.morphologyEx(ink, cv2.MORPH_OPEN,
                            cv2.getStructuringElement(cv2.MORPH_RECT, (wk, wk)))


def estimate_scale(gray, walls, allow_external=False):
    """自動比例尺（尺寸標註比對，Dodge MVA2017）。
    先用內建模板 OCR（快、確定性、離線）；allow_external=True 且內建配對失敗時，
    才升級到較重的外部引擎（EasyOCR / Tesseract，適用真實掃描圖）。"""
    segs = _dimension_lines(gray, walls)
    res = _scale_from_tokens(_recognize_builtin(gray), segs)
    if res.get("ok"):
        res["engine"] = "builtin"
        res["scale_text"] = None
        return res
    eng = _engine() if allow_external else None        # 外部引擎僅在明確允許時啟用
    if eng:
        res2 = _scale_from_tokens(recognize_tokens(gray, eng), segs)
        res2["engine"] = eng
        res2["scale_text"] = None
        if res2.get("ok"):
            return res2
        res = res2
    res["engine"] = "builtin"
    res["external_available"] = bool(_engine())        # 前端可據此提示「可用 OCR 引擎升級」
    res.setdefault("scale_text", None)
    return res


def estimate_scale_from_bgr(bgr, allow_external=False):
    """便利函式：由 BGR 影像自算灰階與牆遮罩後估計比例尺。"""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    return estimate_scale(gray, walls_mask(gray), allow_external=allow_external)
