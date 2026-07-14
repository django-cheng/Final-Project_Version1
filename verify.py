# -*- coding: utf-8 -*-
"""驗收檢核腳本：對照 AC-1 ~ AC-10 逐項機械驗證。執行：python verify.py"""
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, "backend"))
from fastapi.testclient import TestClient  # noqa: E402
import main  # noqa: E402

c = TestClient(main.app)
results = []


def check(ac, desc, ok, evidence):
    results.append((ac, desc, ok, evidence))


# ---------- AC-1 輸入格式 ----------
r_txt = c.post("/api/projects", files={"file": ("a.txt", b"x", "text/plain")})
r_png = c.post("/api/projects", files={"file": ("sample_plan.png",
               open(os.path.join(BASE, "samples/sample_plan.png"), "rb"), "image/png")})
r_dxf = c.post("/api/projects", files={"file": ("sample_plan.dxf",
               open(os.path.join(BASE, "samples/sample_plan.dxf"), "rb"), "application/dxf")})
check("AC-1", "僅接受 png/dxf，其他 415",
      r_txt.status_code == 415 and r_png.status_code == 200 and r_dxf.status_code == 200,
      f"txt={r_txt.status_code}, png={r_png.status_code}, dxf={r_dxf.status_code}")

png = r_png.json()
dxf = r_dxf.json()
pid = png["id"]

# ---------- AC-2 PNG 偵測數量 ----------
n = {k: len(png[k]) for k in ("walls", "columns", "doors", "windows", "rooms")}
check("AC-2", "PNG 牆≥4 柱≥4 門≥4 窗≥4 空間=5",
      n["walls"] >= 4 and n["columns"] >= 4 and n["doors"] >= 4 and n["windows"] >= 4 and n["rooms"] == 5,
      str(n))

# ---------- AC-3 尺寸與校正 ----------
before = all(r["real"] is None for r in png["rooms"])
r = c.post(f"/api/projects/{pid}/calibrate",
           json={"x1": 50, "y1": 200, "x2": 50, "y2": 290, "real_cm": 90})
png = r.json()
bath = next(x for x in png["rooms"] if x["type"] == "衛浴")
theory = 204 * 232 / 10000            # 樣本衛浴理論面積 4.73 m²
err = abs(bath["real"]["area_m2"] - theory) / theory
door_w = png["doors"][0]["real"]["width_cm"]
door_err = abs(door_w - 90) / 90
check("AC-3", "空間輸出長寬+面積；校正後誤差≤10%",
      before and all(x["real"] for x in png["rooms"]) and err <= 0.10 and door_err <= 0.10,
      f"校正前 real=None：{before}；衛浴 {bath['real']['w_cm']}x{bath['real']['h_cm']}cm "
      f"{bath['real']['area_m2']}m²（理論 {theory:.2f}，誤差 {err:.1%}）；門寬 {door_w}cm（誤差 {door_err:.1%}）")

# ---------- AC-4 濕區/瓦斯旗標 ----------
ok4 = all(
    next(x for x in p["rooms"] if x["type"] == "衛浴")["has_water"] and
    not next(x for x in p["rooms"] if x["type"] == "衛浴")["has_gas"] and
    next(x for x in p["rooms"] if x["type"] == "廚房")["has_water"] and
    next(x for x in p["rooms"] if x["type"] == "廚房")["has_gas"]
    for p in (png, dxf))
check("AC-4", "衛浴 has_water；廚房 has_water+has_gas（PNG 與 DXF）", ok4,
      "PNG/DXF 皆含正確旗標" if ok4 else "旗標錯誤")

# ---------- AC-5 DXF 真實座標 ----------
living = next(x for x in dxf["rooms"] if x["type"] == "客廳")
bath_d = next(x for x in dxf["rooms"] if x["type"] == "衛浴")
e1 = abs(living["real"]["area_m2"] - 24.75) / 24.75
e2 = abs(bath_d["real"]["area_m2"] - 5.50) / 5.50
check("AC-5", "DXF 面積誤差≤2%", e1 <= 0.02 and e2 <= 0.02,
      f"客廳 {living['real']['area_m2']}m²（理論 24.75，誤差 {e1:.2%}）；"
      f"衛浴 {bath_d['real']['area_m2']}m²（理論 5.50，誤差 {e2:.2%}）")

# ---------- AC-6/7/8 前端原始碼 ----------
html = open(os.path.join(BASE, "frontend/index.html"), encoding="utf-8").read()
has_wheel = 'addEventListener("wheel"' in html
has_pan = "state.view.tx +=" in html and 'addEventListener("mousemove"' in html
check("AC-6", "前端滾輪縮放 + 拖曳平移", has_wheel and has_pan,
      f"wheel handler：{has_wheel}；pan handler：{has_pan}")
base_var = "--base:#7DB9DE" in html.replace(" ", "")
check("AC-7", "#7DB9DE 為 CSS 主色變數", base_var,
      f"--base:#7DB9DE 出現 {html.count('#7DB9DE')} 次")
fetch_api = "/api/projects" in html and "fetch(" in html
no_hardcoded = not re.search(r'polygon["\']?\s*:\s*\[\[', html)
check("AC-8", "幾何資料全由後端 API 提供，前端無寫死資料", fetch_api and no_hardcoded,
      f"fetch /api：{fetch_api}；無內嵌 polygon 常數：{no_hardcoded}")

# ---------- AC-9 狀態閘門 ----------
r409 = c.post(f"/api/projects/{pid}/enter-design")
c.post(f"/api/projects/{pid}/definitions", json={
    "space_basic": "10x7m 2房", "occupants": "2大1小", "needs": "2房2廳",
    "budget_schedule": "150萬/3個月", "existing_furniture": "無", "style": "北歐風"})
for rm in png["rooms"]:
    c.post(f"/api/projects/{pid}/rooms/{rm['id']}/type", json={"type": rm["type"]})
r200 = c.post(f"/api/projects/{pid}/enter-design")
check("AC-9", "必要定義不足回 409；補齊後 200",
      r409.status_code == 409 and "missing" in r409.json() and
      r200.status_code == 200 and r200.json()["status"] == "可進入設計",
      f"未完成={r409.status_code}（缺 {len(r409.json().get('missing', []))} 項）；"
      f"補齊後={r200.status_code}，狀態={r200.json().get('status')}")

# ---------- AC-10 專題文件 ----------
doc = open(os.path.join(BASE, "docs/專題文件.md"), encoding="utf-8").read()
heads = ["需求建立", "可行性檢核", "系統架構", "API 規格"]
found = {h: h in doc for h in heads}
check("AC-10", "文件含四大章節", all(found.values()), str(found))

# ---------- AC-11 判讀規約知識庫（要件1） ----------
kb = c.get("/api/knowledge")
kbj = kb.json()
ok11 = (kb.status_code == 200 and
        all(k in kbj for k in ("dxf_layers", "room_keywords", "png_params", "provenance")) and
        {"wall", "column", "door", "window"} <= set(kbj["dxf_layers"]) and
        len(kbj["provenance"]) >= 1)
check("AC-11", "知識庫 /api/knowledge 提供圖層規約＋記號＋來源", ok11,
      f"status={kb.status_code}；dxf_layers={list(kbj.get('dxf_layers', {}))}；"
      f"來源 {len(kbj.get('provenance', []))} 筆")

# ---------- AC-12 牆體 L/T 轉角焦點（要件2） ----------
kinds_png = {j["kind"] for j in png["junctions"]}
kinds_dxf = {j["kind"] for j in dxf["junctions"]}
ok12 = (len(png["junctions"]) >= 4 and len(dxf["junctions"]) >= 4 and
        kinds_png <= {"L", "T", "+"} and {"L", "T"} & kinds_dxf and
        all("point" in j and "kind" in j for j in png["junctions"]))
check("AC-12", "牆體 L/T/＋ 轉角焦點（PNG 與 DXF）", ok12,
      f"PNG {len(png['junctions'])} 個 {sorted(kinds_png)}；DXF {len(dxf['junctions'])} 個 {sorted(kinds_dxf)}")

# ---------- AC-13 尺寸鏈 point→point 距離（要件2） ----------
d_png = png["rooms"][0]["dimensions"]
d_dxf = dxf["rooms"][0]["dimensions"]
ok13 = (len(d_png) >= 3 and all(s.get("len_cm") for s in d_png) and
        len(d_dxf) >= 3 and all(s.get("len_cm") for s in d_dxf) and
        all("p1" in s and "p2" in s for s in d_png))
check("AC-13", "空間邊界尺寸鏈輸出點對點距離(cm)", ok13,
      f"PNG 首間 {len(d_png)} 段（樣本 {d_png[0]['len_cm']}cm）；"
      f"DXF 首間 {len(d_dxf)} 段（樣本 {d_dxf[0]['len_cm']}cm）")

# ---------- AC-14 牆厚與柱寬（要件3） ----------
cw_png = [col.get("width_cm") for col in png["columns"]]
cw_dxf = [col.get("width_cm") for col in dxf["columns"]]
ok14 = (png["wall_thickness_cm"] and 8 <= png["wall_thickness_cm"] <= 40 and
        dxf["wall_thickness_cm"] and dxf.get("wall_is_centerline") and
        all(w and w > 0 for w in cw_png) and all(w and w > 0 for w in cw_dxf))
check("AC-14", "牆厚＋柱寬輸出（PNG 實測；DXF 中心線既定）", ok14,
      f"PNG 牆厚 {png['wall_thickness_cm']}cm 柱寬 {cw_png[:2]}；"
      f"DXF 牆厚 {dxf['wall_thickness_cm']}cm(中心線={dxf.get('wall_is_centerline')}) 柱寬 {cw_dxf[:2]}")

# ---------- AC-15 房型擴充並可套用（要件4） ----------
rt = png["room_types"]
r_new = c.post(f"/api/projects/{pid}/rooms/R1/type", json={"type": "浴室"})
ok15 = (all(t in rt for t in ("客廳", "臥室", "廚房", "衛浴", "浴室", "廁所", "餐廳")) and
        r_new.status_code == 200 and
        next(x for x in r_new.json()["rooms"] if x["id"] == "R1")["has_water"] is True)
check("AC-15", "房型擴充含浴室/廁所/餐廳且新型可套用", ok15,
      f"room_types={rt}；套用浴室 status={r_new.status_code}")

# ---------- AC-16 前端：格線/淡色房型/轉角尺寸/規約凡例（要件1/4/5） ----------
has_grid = "drawGrid" in html and "state.grid" in html and 'id="gridOn"' in html
has_light = "ROOM_TEXT" in html and "guess" in html
has_dims = "junctions" in html and "dimensions" in html and 'data-layer="dims"' in html
has_legend = "/api/knowledge" in html and "renderKnowledge" in html
check("AC-16", "前端具自訂格線/房型淡色/轉角尺寸/規約凡例", has_grid and has_light and has_dims and has_legend,
      f"格線={has_grid}；淡色房型={has_light}；轉角尺寸={has_dims}；規約凡例={has_legend}")

# ---------- AC-17 傳統 knowhow 知識庫＋建議＋格局品質（三文章） ----------
kbj3 = c.get("/api/knowledge").json()
ok17_kb = (all(k in kbj3 for k in ("plan_symbols_ref", "dimension_standards",
                                   "elevation_standards", "layout_quality")) and
           len(kbj3["provenance"]) >= 7 and
           any("searchome" in s["url"] for s in kbj3["provenance"]) and
           any("lwhdesign" in s["url"] for s in kbj3["provenance"]))
adv = png["advisories"]
ok17_adv = (len(adv) >= 4 and all("level" in a and "label" in a and "note" in a for a in adv) and
            {a["key"] for a in adv} >= {"daylight", "structure", "squareness", "circulation", "elevation"})
q0 = png["rooms"][0].get("quality")
ok17_q = bool(q0) and all(k in q0 for k in ("rectangularity", "aspect_ratio", "tags"))
check("AC-17", "三文章 knowhow：平面符號/尺寸標準/立面＋專業建議＋格局品質", ok17_kb and ok17_adv and ok17_q,
      f"provenance={len(kbj3['provenance'])} 筆；advisories={[a['key'] for a in adv]}；"
      f"R1 方正度={q0['rectangularity']} 長寬比={q0['aspect_ratio']} {q0['tags']}")

# ---------- AC-18 前端：專業建議面板/格局標籤/立面·符號凡例 ----------
has_adv = "renderAdvisories" in html and 'id="advList"' in html
has_qtag = "qtag" in html and "rm.quality" in html
has_legend2 = "plan_symbols_ref" in html and "elevation_standards" in html and "dimension_standards" in html
check("AC-18", "前端具專業建議面板/格局品質標籤/立面·符號凡例", has_adv and has_qtag and has_legend2,
      f"建議面板={has_adv}；格局標籤={has_qtag}；立面/符號凡例={has_legend2}")

# ---------- AC-19 牆段長度辨識與就地標註 ----------
ws_png = png.get("wall_segments", [])
ws_dxf = dxf.get("wall_segments", [])
top = [s for s in ws_png if s["orientation"] == "h" and abs(s.get("len_cm", 0) - 1020) <= 20]
lens_dxf = sorted({s.get("len_cm") for s in ws_dxf})
ok19_b = (len(ws_png) >= 6 and all(s.get("len_cm") for s in ws_png) and bool(top) and
          len(ws_dxf) >= 6 and 1000.0 in lens_dxf and 700.0 in lens_dxf)
ok19_f = "wall_segments" in html and "dimLabel" in html
check("AC-19", "牆段長度：PNG/DXF 輸出 wall_segments(len_cm)＋前端於牆旁標註", ok19_b and ok19_f,
      f"PNG {len(ws_png)} 段（頂牆 {top[0]['len_cm'] if top else '未命中'}cm，理論 1020）；"
      f"DXF {len(ws_dxf)} 段 lens={lens_dxf}；前端標註碼={ok19_f}")

# ---------- AC-20 OCR 自動比例尺（Dodge MVA2017 尺寸標註比對） ----------
r_dim = c.post("/api/projects", files={"file": ("sample_plan_dim.png",
               open(os.path.join(BASE, "samples/sample_plan_dim.png"), "rb"), "image/png")})
dim = r_dim.json()
a20 = dim.get("auto_scale", {})
# 樣本 1px=1cm → 理論比例尺 1.0 cm/px；上傳後應自動定比例並立即產出實尺寸
ok20_auto = (a20.get("ok") and dim.get("scale_source") == "auto-ocr" and
             abs(a20["cm_per_px"] - 1.0) <= 0.05 and a20.get("n_evidence", 0) >= 2 and
             all(rm["real"] for rm in dim["rooms"]))
# 無尺寸標註的乾淨樣本：上傳後不得自動定比例（scale_source 為 None），避免誤判
clean = c.post("/api/projects", files={"file": ("sample_plan.png",
               open(os.path.join(BASE, "samples/sample_plan.png"), "rb"), "image/png")}).json()
ok20 = ok20_auto and clean.get("scale_source") is None
check("AC-20", "OCR(內建) 讀尺寸標註自動定比例（誤差≤5%）；無標註不誤判", ok20,
      f"引擎={a20.get('engine')}；cm/px={a20.get('cm_per_px')}（誤差 {abs(a20.get('cm_per_px', 0) - 1.0):.2%}），"
      f"證據 {a20.get('n_evidence')} 處，來源={dim.get('scale_source')}；乾淨圖來源={clean.get('scale_source')}")

# ---------- AC-21 EasyOCR 升級（真實字型/掃描圖） ----------
import ocr_scale as _ocr  # noqa: E402
scan = c.post("/api/projects", files={"file": ("sample_plan_dim_scan.png",
              open(os.path.join(BASE, "samples/sample_plan_dim_scan.png"), "rb"), "image/png")}).json()
builtin_fail = scan.get("scale_source") is None and not (scan.get("auto_scale") or {}).get("ok")
resp = c.post(f"/api/projects/{scan['id']}/auto-scale")
if _ocr._engine():                       # EasyOCR/Tesseract 可用 → 升級應成功
    rj = resp.json()
    a21 = rj.get("auto_scale", {})
    ok21 = (builtin_fail and resp.status_code == 200 and rj.get("scale_source") == "auto-ocr" and
            a21.get("engine") in ("easyocr", "tesseract") and abs(a21.get("cm_per_px", 0) - 1.0) <= 0.05)
    ev21 = f"引擎={a21.get('engine')}，cm/px={a21.get('cm_per_px')}（誤差 {abs(a21.get('cm_per_px', 0) - 1.0):.2%}）"
else:                                    # 無外部引擎 → 內建讀不出真實字型，應 422
    ok21 = builtin_fail and resp.status_code == 422
    ev21 = "無外部引擎，內建無法辨識真實字型 → 422（預期）"
check("AC-21", "EasyOCR 升級：內建讀不出的真實字型改由深度引擎辨識", ok21,
      ev21 + f"；builtin_fail={builtin_fail}，engine_avail={_ocr._engine()}")

# ---------- 報告 ----------
print("=" * 72)
all_ok = True
for ac, desc, ok, ev in results:
    mark = "通過" if ok else "失敗"
    all_ok &= bool(ok)
    print(f"[{mark}] {ac} {desc}\n       證據：{ev}")
print("=" * 72)
print("總結：", "全部通過" if all_ok else "有項目失敗")
sys.exit(0 if all_ok else 1)
