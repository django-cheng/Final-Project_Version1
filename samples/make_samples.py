# -*- coding: utf-8 -*-
"""產生測試樣本平面圖：sample_plan.png、sample_plan.dxf、sample_plan_dim.png
佈局：客廳、主臥、次臥、廚房、衛浴（PNG 比例 1px = 1cm；DXF 單位 cm）
sample_plan_dim.png 另加尺寸線與數字標註，供 OCR 自動比例尺辨識（ocr_scale.py）驗證。
"""
import os
import cv2
import numpy as np
from PIL import Image, ImageDraw
import ezdxf

OUT = os.path.dirname(os.path.abspath(__file__))

# 尺寸標註字型須與 backend/ocr_scale.py 的內建模板一致
DIM_FONT = cv2.FONT_HERSHEY_SIMPLEX
DIM_FS = 0.9
DIM_TH = 2


def make_png(path):
    W, H = 1100, 800
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    K = (0, 0, 0)

    def wall(x0, y0, x1, y1):
        d.rectangle([x0, y0, x1 - 1, y1 - 1], fill=K)

    # 外牆（厚 20px），留窗與大門開口
    wall(40, 40, 200, 60); wall(350, 40, 1060, 60)                                   # 上牆（客廳窗 200-350）
    wall(40, 740, 150, 760); wall(270, 740, 1060, 760)                               # 下牆（廚房窗 150-270）
    wall(40, 40, 60, 200); wall(40, 290, 60, 760)                                    # 左牆（大門 200-290）
    wall(1040, 40, 1060, 150); wall(1040, 270, 1060, 530); wall(1040, 650, 1060, 760)  # 右牆（主臥窗 150-270、次臥窗 530-650）

    # 內牆（厚 16px）
    wall(592, 60, 608, 150); wall(592, 240, 608, 550); wall(592, 640, 608, 740)      # V1（主臥門 150-240、次臥門 550-640）
    wall(60, 492, 150, 508); wall(240, 492, 450, 508); wall(540, 492, 592, 508)      # H1（廚房開口 150-240、衛浴門 450-540）
    wall(372, 508, 388, 740)                                                         # V2 廚衛隔牆
    wall(608, 392, 1040, 408)                                                        # H2 臥室隔牆

    # 柱（45x45 實心）
    for cx, cy in [(40, 40), (1015, 40), (40, 715), (1015, 715), (578, 478), (358, 478)]:
        d.rectangle([cx, cy, cx + 45, cy + 45], fill=K)

    # 門符號（細線弧 + 門扇，線寬 2px）
    def door(hx, hy, leaf, r=90):
        d.arc([hx - r, hy - r, hx + r, hy + r], 0, 90, fill=K, width=2)
        d.line([hx, hy, leaf[0], leaf[1]], fill=K, width=2)

    door(60, 200, (150, 200))    # 大門（開向客廳）
    door(608, 150, (698, 150))   # 主臥門
    door(608, 550, (698, 550))   # 次臥門
    door(450, 508, (450, 598))   # 衛浴門

    # 窗符號（開口內 3 條細平行線，線寬 2px）
    for y in (44, 50, 56):
        d.line([200, y, 350, y], fill=K, width=2)       # 客廳窗
    for y in (744, 750, 756):
        d.line([150, y, 270, y], fill=K, width=2)       # 廚房窗
    for x in (1044, 1050, 1056):
        d.line([x, 150, x, 270], fill=K, width=2)       # 主臥窗
        d.line([x, 530, x, 650], fill=K, width=2)       # 次臥窗

    img.save(path)
    return path


def make_dxf(path):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 5  # 5 = 公分
    msp = doc.modelspace()
    for name, color in [("WALL", 7), ("COLUMN", 8), ("DOOR", 1), ("WINDOW", 5), ("ROOM_TEXT", 3)]:
        doc.layers.add(name, color=color)

    def line(p1, p2, layer="WALL"):
        msp.add_line(p1, p2, dxfattribs={"layer": layer})

    # 牆中心線（連續，開口以門/窗圖層符號表示）
    msp.add_lwpolyline([(50, 50), (1050, 50), (1050, 750), (50, 750)], close=True,
                       dxfattribs={"layer": "WALL"})
    line((600, 50), (600, 750))      # V1
    line((50, 500), (600, 500))      # H1
    line((380, 500), (380, 750))     # V2
    line((600, 400), (1050, 400))    # H2

    # 柱（45x45 封閉多段線）
    for cx, cy in [(50, 50), (1050, 50), (50, 750), (1050, 750), (600, 500), (380, 500)]:
        s = 22.5
        msp.add_lwpolyline([(cx - s, cy - s), (cx + s, cy - s), (cx + s, cy + s), (cx - s, cy + s)],
                           close=True, dxfattribs={"layer": "COLUMN"})

    # 門（弧 r=90 = 門寬 90cm + 門扇線）
    def door(hx, hy, a0, a1, leaf):
        msp.add_arc((hx, hy), 90, a0, a1, dxfattribs={"layer": "DOOR"})
        line((hx, hy), leaf, layer="DOOR")

    door(50, 290, 270, 0, (140, 290))    # 大門（左外牆）
    door(600, 150, 0, 90, (690, 150))    # 主臥門
    door(600, 550, 0, 90, (690, 550))    # 次臥門
    door(450, 500, 270, 0, (450, 590))   # 衛浴門

    # 窗（線長 = 窗寬）
    for p1, p2 in [((200, 50), (350, 50)), ((150, 750), (270, 750)),
                   ((1050, 150), (1050, 270)), ((1050, 530), (1050, 650))]:
        line(p1, p2, layer="WINDOW")

    # 房間文字標籤
    for txt, pos in [("客廳", (325, 275)), ("廚房", (215, 625)), ("衛浴", (490, 625)),
                     ("主臥", (825, 225)), ("次臥", (825, 575))]:
        msp.add_text(txt, height=30, dxfattribs={"layer": "ROOM_TEXT", "insert": pos})

    doc.saveas(path)
    return path


def make_png_dimensioned(src, dst, pad=(100, 100, 30, 30)):
    """讀取乾淨平面圖，加白邊並繪製尺寸線＋數字（cm）標註，供 OCR 自動比例尺辨識。
    因原圖 1px=1cm，尺寸線標註值＝其像素長度，故理論比例尺 = 1.0 cm/px。"""
    base = cv2.imread(src)
    t, l, b, r = pad
    img = cv2.copyMakeBorder(base, t, b, l, r, cv2.BORDER_CONSTANT, value=(255, 255, 255))
    K = (0, 0, 0)

    def dim_line(x1, y1, x2, y2, value, tx, ty):
        cv2.line(img, (x1, y1), (x2, y2), K, 2, cv2.LINE_8)
        if x1 == x2:                                   # 垂直：端點加水平短刻度
            cv2.line(img, (x1 - 6, y1), (x1 + 6, y1), K, 2)
            cv2.line(img, (x2 - 6, y2), (x2 + 6, y2), K, 2)
        else:                                          # 水平：端點加垂直短刻度
            cv2.line(img, (x1, y1 - 6), (x1, y1 + 6), K, 2)
            cv2.line(img, (x2, y2 - 6), (x2, y2 + 6), K, 2)
        cv2.putText(img, str(value), (tx, ty), DIM_FONT, DIM_FS, K, DIM_TH, cv2.LINE_8)

    # 建築外牆原始範圍 x:40..1060 (1020px)、y:40..760 (720px)，加左/上白邊後平移
    # 注意：數字文字須與尺寸線分離，避免筆劃與線相連而破壞 OCR 連通元件
    dim_line(l + 40, 55, l + 1060, 55, 1020, l + 500, 34)          # 總寬 1020cm
    dim_line(84, t + 40, 84, t + 760, 720, 8, t + 400)             # 總高 720cm（線在數字右側）
    dim_line(l + 40, 92, l + 340, 92, 300, l + 150, 82)            # 局部 300cm
    cv2.imwrite(dst, img)
    return dst


def make_png_dimensioned_scan(src, dst, pad=(100, 100, 30, 30)):
    """尺寸樣本的「真實字型」版：數字以 Arial(TrueType) 繪製，內建 HERSHEY 模板讀不出，
    用以驗證系統自動升級到 EasyOCR 深度引擎辨識真實掃描圖。"""
    from PIL import ImageFont
    base = cv2.imread(src)
    t, l, b, r = pad
    img = cv2.copyMakeBorder(base, t, b, l, r, cv2.BORDER_CONSTANT, value=(255, 255, 255))
    K = (0, 0, 0)

    def dline(x1, y1, x2, y2):
        cv2.line(img, (x1, y1), (x2, y2), K, 2, cv2.LINE_8)
        if x1 == x2:
            cv2.line(img, (x1 - 6, y1), (x1 + 6, y1), K, 2); cv2.line(img, (x2 - 6, y2), (x2 + 6, y2), K, 2)
        else:
            cv2.line(img, (x1, y1 - 6), (x1, y1 + 6), K, 2); cv2.line(img, (x2, y2 - 6), (x2, y2 + 6), K, 2)

    dline(l + 40, 55, l + 1060, 55); dline(84, t + 40, 84, t + 760); dline(l + 40, 92, l + 340, 92)
    pim = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    d = ImageDraw.Draw(pim)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 30)
    except Exception:
        font = ImageFont.load_default()
    d.text((l + 490, 16), "1020", fill=(0, 0, 0), font=font)
    d.text((6, t + 380), "720", fill=(0, 0, 0), font=font)
    d.text((l + 150, 62), "300", fill=(0, 0, 0), font=font)
    cv2.imwrite(dst, cv2.cvtColor(np.array(pim), cv2.COLOR_RGB2BGR))
    return dst


if __name__ == "__main__":
    p1 = make_png(os.path.join(OUT, "sample_plan.png"))
    p2 = make_dxf(os.path.join(OUT, "sample_plan.dxf"))
    p3 = make_png_dimensioned(os.path.join(OUT, "sample_plan.png"),
                              os.path.join(OUT, "sample_plan_dim.png"))
    p4 = make_png_dimensioned_scan(os.path.join(OUT, "sample_plan.png"),
                                   os.path.join(OUT, "sample_plan_dim_scan.png"))
    for pth in (p1, p2, p3, p4):
        print("OK:", pth)
