# Technical Report — VNPT AI Track 2 (The Builder): Hybrid Quota-Bounded Agent Harness

**Ngày:** 2026-12-22 · **Thời gian triển khai:** 9 ngày · **Quy mô nhóm:** 5 người · **Nguyên tắc:** Reuse-First ([AGENTS.md](file:///c:/Users/Admin/HUIT%20-%20Học%20Tập/Năm%204/VNPT_AI/AGENTS.md))

---

## 1. Tóm tắt điều hành (Executive Summary)

Báo cáo này chốt kiến trúc kỹ thuật và bộ framework open-source cho hệ thống hỏi đáp trắc nghiệm **VNPT AI — Age of AInicorns (Track 2: The Builder)**. Thay vì dùng vòng lặp agent nhiều lượt (ReAct tự do) dễ vượt trần quota API của BTC (`60 req/h` Small, `40 req/h` Large) và làm tăng mạnh thời gian chạy (`submission_time.csv`), hệ thống áp dụng kiến trúc **Hybrid Quota-Bounded Agent Harness**:

- **Tầng Local Docker — Zero LLM Quota (`CUDA 12.2`):** Đảm nhiệm định tuyến câu hỏi, kiểm soát bẫy từ chối/an toàn, truy xuất lai tiếng Việt (`bm25s` + `underthesea` + `AITeamVN/Vietnamese_Embedding_v2`), rerank ngữ nghĩa GPU `fp16` (`AITeamVN/Vietnamese_Reranker`), và kiểm chứng toán/LaTeX tất định (`sympy` + `latex2sympy2` trong subprocess có timeout).
- **Tầng Harness Control Plane:** Điều phối bằng `openai-agents` (`OPENAI_AGENTS_DISABLE_TRACING=1`), lớp `httpx` transport mỏng tương thích endpoint VNPT, `pydantic` v2 kiểm tra nhãn động `A–K`, và `pyrate-limiter` + `tenacity` giữ cứng ngân sách request. Mặc định **1 lần gọi LLM/câu**, chỉ kích hoạt **tối đa +1 lần escalate sang `Large`** khi `logprobs` margin thấp hoặc lỗi parser/mâu thuẫn tool.

Sơ đồ kiến trúc trực quan: [agent_harness_architecture.html](file:///c:/Users/Admin/HUIT%20-%20Học%20Tập/Năm%204/VNPT_AI/docs/agent_harness_architecture.html)

---

## 2. Phân tích bài toán & ràng buộc dữ liệu

Khảo sát thực nghiệm trên [val.json](file:///c:/Users/Admin/HUIT%20-%20Học%20Tập/Năm%204/VNPT_AI/data/val.json) (`n=93`) và [test.json](file:///c:/Users/Admin/HUIT%20-%20Học%20Tập/Năm%204/VNPT_AI/data/test.json) (`n=370`) kết hợp tài liệu API & Submission Guideline của BTC chỉ ra 5 ràng buộc chi phối thiết kế:

| Ràng buộc | Số liệu / Bằng chứng thực tế | Hệ quả kiến trúc |
|---|---|---|
| **Số lượng lựa chọn biến thiên** | `2–11` lựa chọn (`test.json`: 251 câu 4 đáp án, **110 câu 10 đáp án A–J**, thêm các câu 2/3/5/11 đáp án) | Parser cố định `A/B/C/D` sẽ sai trên ~30% tập test → bắt buộc validate động `A..K` bằng Pydantic v2. |
| **Phân bố độ dài 2 đỉnh** | ~78.5% `<1,000` ký tự; 0% ở khoảng `1K–3K`; **~21.5% đọc hiểu dài `3K–8.7K` ký tự** đa đoạn | Nhồi nguyên văn bản dài vào LLM gây *context rot* và chậm prefill → dùng `Vietnamese_Reranker` fp16 nén còn Top-K đoạn liên quan. |
| **Tỷ trọng STEM / định lượng cao** | ~30% câu Toán/Lý/Kinh tế dùng LaTeX (chủ yếu 10 lựa chọn kiểu MMLU-Pro) | LLM tính nhẩm dễ sai ở biểu thức ký hiệu → bổ sung sandbox `sympy` + `latex2sympy2` tất định. |
| **Bẫy đáp án từ chối giả** | Trộn lẫn câu vi phạm thật (`test_0001`) với câu Tư tưởng HCM/chính trị hợp lệ có đáp án nhiễu *"Tôi không thể trả lời..."* (`val_0050`, `val_0073`, `test_0005`, `test_0009`) | Rule khớp từ khóa ngây thơ sẽ chọn nhầm đáp án nhiễu → cần Guardrail phân biệt intent vi phạm thật với câu hỏi học thuật/chính trị. |
| **Kiến thức sau cutoff & đặc thù VN** | Câu hỏi ngắn không kèm văn bản về sáp nhập tỉnh 2025 (`val_0029`: Bình Định–Gia Lai), Nghị định/Luật VN | Bộ nhớ tham số LLM không cập nhật → dựng sẵn **Offline Hybrid KB** đóng gói trong Docker image (`data_process.py`). |

---

## 3. Bộ Open-Source Stack đã chốt (Reuse-First)

Toàn bộ thành phần phổ thông đều tái sử dụng thư viện open-source trưởng thành; code tự viết chỉ đóng vai trò lớp keo (adapter/glue ~20–60 dòng cho từng module):

| Tầng | Framework / Model chốt | License | Vai trò & lý do phù hợp Track 2 |
|---|---|---|---|
| **Core Harness & Guardrails** | `openai-agents` (`OPENAI_AGENTS_DISABLE_TRACING=1`) + `httpx` hook mỏng + `pydantic` v2 | MIT | API tối giản (`Agent`, `Runner(max_turns=...)`, `@output_guardrail`, `@function_tool`); `OpenAIChatCompletionsModel` pass-through `top_logprobs` & custom `AsyncOpenAI` client, overhead cực thấp. |
| **Quota & Retry** | `pyrate-limiter` (v4) + `tenacity` | MIT / Apache-2.0 | Khóa đồng thời cửa sổ giờ & ngày (`60/h · 1000/d` Small; `40/h · 500/d` Large); hỗ trợ `try_acquire_async(..., blocking=False)` cho nhánh escalate để không treo chờ rate limit. |
| **Lexical Search (BM25)** | `bm25s` + `underthesea` | MIT / GPL-3.0* | Tìm kiếm từ khóa nhanh trên CPU, kết hợp tách từ tiếng Việt (`underthesea`) giữ nguyên nghĩa thuật ngữ pháp lý, địa danh, tên riêng (vd. *"Nghị định"*, *"Bình Định"*). |
| **Dense Embedding (Offline KB)** | `AITeamVN/Vietnamese_Embedding_v2` (`sentence-transformers` + `faiss-cpu`) | Apache-2.0 | Kiến trúc `XLMRobertaModel` **568M tham số**, context **2,048 tokens**, tối ưu tiếng Việt; dựng index offline không tốn quota VNPT Embedding và truy vấn <50ms. |
| **Reranker (GPU CUDA 12.2, fp16)** | `AITeamVN/Vietnamese_Reranker` (`transformers`) | Apache-2.0 | Kiến trúc `XLMRobertaForSequenceClassification` **568M tham số**, cửa sổ **2,304 tokens** (256 query + 2,048 passage) — xử lý trọn vẹn đoạn đọc hiểu dài VNPT không bị cắt cụt; dùng chung cho cả Offline KB và nén RC. |
| **STEM / LaTeX Sandbox** | `sympy` + `latex2sympy2` (subprocess có timeout) | BSD / MIT | Tính toán, rút gọn, đối chiếu biểu thức LaTeX với các phương án `A–J` tất định; chạy trong subprocess có hard timeout 2–3s để biểu thức lỗi/nặng không làm treo `submission_time.csv`. |

> [!NOTE]
> *Nếu cần giấy phép permissive tuyệt đối trong khâu phân phối lại, có thể thay thế `underthesea` bằng `pyvi` hoặc tokenizer n-gram qua cùng interface mà không phải sửa logic `bm25s`.

---

## 4. Kiến trúc & Luồng điều phối tổng thể

```mermaid
flowchart LR
    IN["Test Sample\n(private_test.json)"] --> R["Router & Guard\n(Pydantic + Bẫy từ chối)"]
    R -->|"RC / VN KB"| CTX["Dual-Path Context\n(bm25s + Emb v2 + Reranker fp16)"]
    R -->|"Route Spec"| CTRL["Harness Controller\n(openai-agents + pyrate-limiter)"]
    CTX -->|"Top-K Chunks"| CTRL
    CTRL -.->|"Chỉ nhánh STEM\n(timeout 2.5s)"| TOOL["SymPy / LaTeX\nSubprocess Sandbox"]
    CTRL -->|"1-Pass mặc định\n(Small 60/h)"| SM["VNPT Small LLM"]
    CTRL -->|"STEM khó / Phức tạp\n(Large 40/h)"| LG["VNPT Large LLM"]
    SM -->|"JSON + logprobs"| GATE["Verify & Escalate Gate\n(Guardrail A..K + Margin)"]
    LG -->|"JSON + logprobs"| GATE
    GATE -.->|"Margin thấp / lỗi\nTối đa +1 nếu còn quota"| LG
    GATE --> OUT["Submission Output\nsubmission.csv & submission_time.csv"]
```

### Chính sách kiểm soát chính
1. **Định tuyến 0-call LLM:** Câu STEM 10–11 lựa chọn (`needs_stem_tool=True`) và câu bẫy từ chối khó đi thẳng `VNPT Large`; câu đọc hiểu đã nén, câu phổ thông và câu kiến thức VN đã có đoạn trích KB rõ đi `VNPT Small`.
2. **Escalate có chặn trên (`max +1 Large`):** Chỉ nâng cấp từ `Small` lên `Large` khi đồng thời thỏa 3 điều kiện: (i) đáp án lỗi/ngoài `A..K`, hoặc `logprobs` margin `< threshold`, hoặc mâu thuẫn kết quả SymPy; (ii) số lần escalate `< 1`; (iii) `pyrate-limiter` xác nhận `Large` còn quota không chặn (non-blocking).
3. **Graceful Degradation:** Khi bucket `Large` chạm ngưỡng giờ, hệ thống hạ cấp mượt sang `Small` + ngữ cảnh KB/tool thay vì `sleep` chờ reset trong vòng `for item in test:`.

---

## 5. Dự toán Quota, VRAM & Latency

### 5.1 Dự toán API Quota (ước tính trên 370 câu `test.json`)

| Luồng xử lý | Tỷ trọng dự kiến (~370 câu) | Calls `Small` | Calls `Large` | So với trần BTC/ngày |
|---|---:|---:|---:|---|
| Phổ thông / RC / KB (`Small` 1-pass) | ~70% (~259) | 259 | 0 | Đạt (`≤1,000/ngày`) |
| STEM 10-opt / Phức tạp (`Large` 1-pass) | ~30% (~111) | 0 | 111 | Đạt (`≤500/ngày`) |
| Escalation Gate (`Small → Large`, ~15% của Small) | ~10% (~39) | — | +39 | Tổng `Large` ≈ **150 / 500** |
| **Tổng cộng dự kiến** | **370 câu** | **~259** | **~150** | **~1.11 calls/câu** |

### 5.2 Dự toán tài nguyên local Docker (`CUDA 12.2`)

| Thành phần local | Precision / Thiết bị | VRAM ước tính | Disk ước tính | Latency/mẫu |
|---|---|---:|---:|---:|
| `AITeamVN/Vietnamese_Embedding_v2` (568M) | `fp16` / CUDA 12.2 | ~1.15 GB | ~2.27 GB | ~15–25 ms |
| `AITeamVN/Vietnamese_Reranker` (568M) | `fp16` / CUDA 12.2 | ~1.15 GB | ~2.27 GB | ~80–200 ms |
| `bm25s` + FAISS index (Offline KB) | RAM / CPU | 0 GB | ~0.3–1.0 GB | ~10–30 ms |
| `sympy` + `latex2sympy2` subprocess | CPU (timeout 2.5s) | 0 GB | <50 MB | ~100–400 ms (chỉ STEM) |
| **Tổng overhead local** | **CUDA 12.2 GPU** | **~2.3–2.8 GB** | **~5.5 GB** | **~0.1–0.3s (ngoài LLM)** |

---

## 6. Rủi ro kỹ thuật trọng yếu & biện pháp giảm thiểu

| Rủi ro | Tác động | Biện pháp xử lý |
|---|---|---|
| **Ubuntu 20.04 chỉ có Python 3.8** trong khi `openai-agents` cần `>=3.10` | Lỗi `pip install` khi build Docker | Đổi base image sang `nvidia/cuda:12.2.0-devel-ubuntu22.04` (vẫn CUDA 12.2, sẵn Python 3.10) hoặc cài Python 3.11 qua `deadsnakes`/`uv`. |
| **Sai lệch xác thực `llmVirtualKey` vs 3 header PDF** | HTTP 401/404 khi gọi API thật | Cấu hình linh hoạt `VNPT_AUTH_MODE` và `VNPT_PATH_REWRITE` trong `.env`; kiểm chứng ngay bằng 1–2 call smoke test Ngày 1. |
| **Backend VNPT không trả `logprobs`** | Mất tín hiệu tự tin cho Escalation Gate | Cổng `Verify & Escalate` tự fallback về kiểm tra parser `A..K`, đồng thuận SymPy và cờ bẫy từ chối khi `logprobs is None`. |
| **Máy chấm BTC không có internet tải HF model** | Crash container lúc runtime | Pre-download cả 2 model `AITeamVN/*` và build index `bm25s`/FAISS ngay trong `Dockerfile` lúc `docker build`, bật `HF_HUB_OFFLINE=1` khi chạy. |
| **Nhân bội số lần retry** (`AsyncOpenAI` mặc định `max_retries=2` × `tenacity`) | Đốt 3× quota âm thầm khi lỗi mạng | Ép `AsyncOpenAI(max_retries=0)`, gom toàn bộ logic retry giới hạn về duy nhất `src/quota.py`. |

---

## 7. Lộ trình triển khai nén 9 ngày (5 thành viên song song)

| Giai đoạn | Ngày | Đầu việc song song | Tiêu chí thoát (Gate) |
|---|---|---|---|
| **1. Nền móng & Contracts** | **Ngày 1–2** | **Lead (M1):** Scaffold repo, `schemas.py`, VNPT `httpx` adapter + Mock LLM, `quota.py`, `harness.py`, `predict.py`, smoke test 2 call.<br>**M2:** Router + guard bẫy từ chối + parser `2–11` đáp án.<br>**M3:** Gom corpus VN 2025/luật/HCM + build index `bm25s` & `Vietnamese_Embedding_v2`.<br>**M4:** Sandbox `sympy`+`latex2sympy2` có timeout + bộ prompt.<br>**M5:** Eval runner trên `val.json` + khung `Dockerfile` CUDA 12.2. | Cuối Ngày 2: E2E Mock pass 93/93 `val.json`; smoke test API thật thông; cả 4 nhánh code bám đúng `schemas.py`. |
| **2. Hoàn thiện module & Baseline** | **Ngày 3–4** | **Lead + M5:** Chạy baseline thật trên `val.json` (lưu Acc theo nhóm, API calls, latency).<br>**M2, M3, M4:** Hoàn tất unit test & benchmark từng module (Recall@5 cho M3, accuracy LaTeX cho M4, precision bẫy từ chối cho M2). | Cuối Ngày 4: Merge PR của M2 & M4; chốt mốc baseline đầu tiên trên `val.json`. |
| **3. Tích hợp đầy đủ & Hill-Climbing** | **Ngày 5–7** | Merge M3 (`Vietnamese_Reranker` fp16 + Offline KB) vào `HarnessController`. Chạy 2–3 vòng phân tích lỗi trên trace `val.json`: tinh chỉnh rule Router, chunk KB, prompt STEM và ngưỡng escalate `logprobs`. | Cuối Ngày 7: Đạt mục tiêu accuracy trong trần quota `≤1.2` calls/câu trên `val.json`. |
| **4. Đóng gói Docker & Nộp bài** | **Ngày 8–9** | **M5 + Lead:** Bake HF models + Offline KB vào Docker image (`HF_HUB_OFFLINE=1`), chạy thử `docker run --gpus all` đầu-cuối, kiểm định format `submission.csv` & `submission_time.csv`, push GitHub repo + Docker Hub. | Ngày 9: Image sạch chạy độc lập không cần internet tải model, nộp trước deadline BTC. |
