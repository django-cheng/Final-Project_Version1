# AI 室內設計系統｜圖面解析與需求檢核

從室內設計師實務流程出發：正式設計前先完成「需求建立」與「可行性檢核」——讀懂平面圖的
牆、柱、門、窗，確認各空間用途與尺寸，並定位衛浴、廚房等受管線約束的空間。後端自動解析
圖面，前端讓使用者確認需求；需求未完整時，系統不得進入正式設計。

## 主要功能

- **圖面解析**：PNG（規則式 CV）與 DXF（圖層＋幾何）自動辨識牆／柱／門／窗／空間
- **判讀規約知識庫**：CAD 圖層命名（AIA/NCS）與記號啟發式外部化為 JSON，驅動解析並提供凡例
- **尺寸量測**：牆體 L/T 轉角焦點、空間邊界尺寸鏈（點對點距離）、牆厚／柱寬／窗寬、牆段長度
- **空間辨識**：客廳／餐廳／臥室／廚房／衛浴／浴室／廁所／書房／玄關／陽台，房型以淡色標示
- **自訂格線**：可調間隔的底稿格線，換算每格面積與各空間格數
- **格局評估與專業建議**：方正度／長寬比／畸零、採光／樑柱／動線／四向立面（傳統製圖 knowhow）
- **OCR 自動比例尺**：讀圖上尺寸標註自動推定 `cm/px`（Dodge MVA2017 法）；內建模板 OCR 為主，
  真實掃描圖自動升級 **EasyOCR** 深度引擎
- **可行性閘門**：六項必要定義＋五項檢核未完成時，`enter-design` 回 409

## 執行方式

```bash
pip install -r requirements.txt
python -m uvicorn backend.main:app --port 8000
# 瀏覽器開啟 http://127.0.0.1:8000
```

測試樣本（`samples/`）：`sample_plan.png`（1px=1cm，大門 90cm 可校正）、`sample_plan.dxf`
（單位 cm）、`sample_plan_dim.png`（含尺寸標註，OCR 自動定比例）、`sample_plan_dim_scan.png`
（真實字型，驗證 EasyOCR 升級）。重新產生樣本：`python samples/make_samples.py`。

## 驗收測試

```bash
python verify.py      # AC-1 ~ AC-21 逐項機械驗證
```

> Windows 主控台若顯示編碼錯誤，請先 `set PYTHONIOENCODING=utf-8`（PowerShell：`$env:PYTHONIOENCODING="utf-8"`）。

## 技術架構

Python FastAPI、OpenCV（規則式 CV）、ezdxf + shapely（DXF 幾何）、EasyOCR（可選，OCR 升級）、
原生 Canvas（單一 HTML 檔、無前端框架）。詳見 [`docs/專題文件.md`](docs/專題文件.md)。
