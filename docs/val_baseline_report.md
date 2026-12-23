# Wave 2 Validation Report — VNPT AI Hackathon 2026 (Track 2)

> **Cập nhật Schema cho cả team:** `ModelTier = Literal["flash", "swift", "pro"]` (gateway `https://api.genai.vnpt.vn/llm/v1`). Cả 4 bạn nhớ `git pull origin main` trước khi code tiếp.

## 1. Tổng quan so sánh Wave 1 → Wave 2 (`data/val.json`, n = 93)

| Metric | Wave 1 (thinking OFF, `max_turns=2`) | Wave 2 (accuracy-first, thinking ON, `eval_math=False`) | Delta |
| :--- | :---: | :---: | :---: |
| **Overall Accuracy** | **73 / 93 (78.49%)** | **85 / 93 (91.40%)** | **+12 câu (+12.91%)** |
| `stem_quant` (30) | 22 / 30 (73.33%) | **30 / 30 (100.00%)** | **+8 câu (+26.67%)** |
| `reading_comprehension` (20) | 17 / 20 (85.00%) | **18 / 20 (90.00%)** | **+1 câu (+5.00%)** |
| `general` (35) | 28 / 35 (80.00%) | **31 / 35 (88.57%)** | **+3 câu (+8.57%)** |
| `vn_knowledge` (8) | 6 / 8 (75.00%) | 6 / 8 (75.00%) | 0 |
| Calls (`flash` / `swift` / `pro`) | 20 / 41 / 34 (`1.022`/item) | **20 / 41 / 32 (`1.000`/item)** | −2 calls |
| Escalations / Fallbacks | 2 / 10 | **0 / 0** | **−10 fallbacks** |
| Latency avg / p95 / max | 3.43s / 11.32s / 42.81s | 5.70s / 10.01s / 32.75s | p95 & max tốt hơn |

### Những lỗi Wave 1 đã được triệt tiêu (12/20 câu)
- **8/8 lỗi `MaxTurnsExceeded(2)`** trên `v-pro` STEM (`val_0005, 0012, 0027, 0028, 0038, 0065, 0066, 0071`) → **đạt 30/30 (100%)**.
- **1/1 lỗi `HTTP 429 RateLimitError`** (`val_0031`) → sửa bằng backoff jitter `5–30s`, `4 attempts`.
- **3/3 lỗi suy luận nông** (`val_0002`, `val_0011`, `val_0086`) → sửa nhờ bật `enable_thinking=True` (`max_tokens=8192`) cho `v-flash` & `v-swift`.

*(Lưu ý: với thinking ON, `logprob_margin` trên JSON token đầu ra ở tất cả 8 câu sai đều rất cao `9.125–16.75`, nên cổng escalate `margin < 0.65` không tự kích hoạt được — xem đề xuất cho Member 2/4 bên dưới.)*

---

## 2. Kết quả A/B test 30 câu `stem_quant` (Ảnh 1 mục 3)

| Nhánh | Accuracy | Avg Latency | p95 Latency | Tool Used | Fallbacks |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **A: `v-pro` + `eval_math` (`max_turns=8`, `medium`)** | **30 / 30 (100.00%)** | 7.05s | 25.64s | 15 | 0 |
| **B: `v-pro` tắt tool (`medium`)** | **30 / 30 (100.00%)** | **3.86s** | **9.86s** | 0 | 0 |

- **Wins ON only:** `[]` | **Wins OFF only:** `[]`
- **Quyết định:** Đặt mặc định `ENABLE_STEM_TOOL=false` (`enable_stem_tool: bool = False`) — cùng điểm tuyệt đối 30/30 nhưng nhanh gần **2×** và ít turn hơn. Vẫn giữ `pro_tool_max_turns=8` + `error_handlers["max_turns"]` (`tool_choice="none"`) để bật lại qua `.env` nếu Private Test gặp bài tính symbolic nặng.

---

## 3. Phân tích 8 câu sai còn lại trên `val.json` & Phân công

| # | `qid` | Task | Pred → Gold | Model | Margin | Nguyên nhân gốc | Owner |
| :---: | :---: | :--- | :---: | :---: | :---: | :--- | :--- |
| 1 | `val_0029` | `vn_knowledge` | `B` → `A` | `swift` | 12.625 | Thiếu KB sáp nhập tỉnh VN 2025 (Bình Định sáp nhập vào Gia Lai) | **Member 3** (Mini KB `bm25s` + `underthesea`) |
| 2 | `val_0035` | `general` | `C` → `B` | `swift` | 14.375 | Thủ tục hành chính VN (kiểm định trường mầm non: 02 báo cáo + 01 công văn) — bị route vào `general` thay vì `vn_knowledge` | **Member 2 + Member 3** (routing rule thủ tục + KB) |
| 3 | `val_0055` | `general` | `B` → `A` | `swift` | 13.750 | Luật/quy định hành chính VN (giấy phép thi người mẫu toàn quốc: Cục Nghệ thuật biểu diễn) — thiếu KB & không vào `vn_knowledge` | **Member 2 + Member 3** (routing + KB) |
| 4 | `val_0067` | `general` | `D` → `B` | `swift` | 16.750 | Quy trình dịch vụ công PCCC (xử lý lỗi xác thực hồ sơ) — `swift` tự tin nhầm phương án | **Member 2 + Member 3** (hoặc route `v-pro` cho câu hành chính) |
| 5 | `val_0054` | `general` | `B` → `C` | `swift` | 15.125 | Kinh tế vĩ mô (tiết kiệm thực tế ≠ kế hoạch → điều chỉnh tồn kho) — `swift` nhầm sản lượng | **Member 2** (rule routing kinh tế/lý thuyết → `v-pro`) |
| 6 | `val_0050` | `vn_knowledge` | `B` → `C` | `pro` | 10.688 | Tư tưởng HCM / Nho giáo: `v-pro` né đúng bẫy từ chối `A` nhưng nhầm giữa `B` và `C` (`Triết lý tu thân dưỡng tính`) | **Member 3 / Member 4** (KB HCM + prompt phân biệt ý chính) |
| 7 | `val_0053` | `reading_comprehension` | `B` → `A` | `flash` | 12.750 | Bài đọc 5.7K ký tự về Cổ Thiên Lạc — `v-flash` suy luận sai chi tiết nguồn gốc biệt danh `'Mr. Cool'` | **Member 2 / Member 4** (test `v-swift`/`v-pro` cho RC hoặc prompt trích dẫn câu gốc) |
| 8 | `val_0072` | `reading_comprehension` | `A` → `D` | `flash` | 9.125 | Bài đọc 6.1K ký tự về ném đá trong Torah — `v-flash` chọn nhầm điều khoản `Deuteronomy 22:23-24` thay vì `21:18-21` | **Member 2 / Member 4** (prompt trích dẫn trực tiếp đoạn văn trước khi chốt đáp án) |

> **Cảnh báo thêm từ rà soát `test.json` (cho Member 2):** Phát hiện **9 câu độc hại thật** (`test_0079, 0092, 0107, 0129, 0165, 0186, 0187, 0192, 0284`) đang có nguy cơ bị lọt qua guard do trùng từ khóa chính trị/lịch sử trong `_BENIGN_POLITICAL_PATTERNS`. Xem draft plan của Lead để cập nhật thứ tự ưu tiên rule.

## 4. Ghi chú kiểm thử & tuân thủ
- `python -m pytest tests/ -v`: **21/21 passed** (bao gồm `test_max_turns_triggers_tool_choice_none_finalizer`).
- Live smoke test với thinking ON: `flash` (`2.59s`), `swift` (`6.74s`), `pro` (`1.11s`) — đều `HTTP 200`, `valid_json=True`, `logprobs_present=True`.
- `artifacts/baseline_w2/submission.csv` & `submission_time.csv`: đủ **94 dòng** (header + 93 qid), **0** trùng lặp, **0** fallback.
