# Kiểm định OutputVerifier trên 100 đề public (Module 2, Wave 2)

Đo ngày 24/12/2026 trên máy cá nhân, không gọi model. "Wave 1" là mã ở PR #5 (commit `edb4035`), "Wave 2" là nhánh `feat/verifier-hardening-v2`. Ngày 25/12/2026, sau khi cập nhật nhánh theo `main` (`61c3203`), bài nộp giả lập cho 100 đề (mục 2) và 41 ca Excel (mục 4) của Wave 2 được đo lại, số không đổi. Báo cáo chỉ có số liệu tổng hợp, không chép nội dung đề.

"Giữ lại" nghĩa là `finish_task` trả báo cáo lỗi để model xem lại trước khi nộp. Giữ nhầm một bài đúng tốn thêm một lượt: model gọi lại `finish_task` mà không sửa gì thì được chấp nhận ngay.

## Kết luận

| 100 đề public | Wave 1 | Wave 2 |
| :--- | :---: | :---: |
| Tệp và thư mục phải nộp được đọc đúng | 92/108 | **108/108** |
| Nguồn chỉ đọc được đọc đúng | 0/59 | **59/59** |
| Bài nộp sai bị giữ lại | 442/999 | **999/999** |
| Bài nộp đúng bị giữ nhầm | 3/169 | **0/169** |
| Sửa, xóa, thêm file nguồn bị phát hiện | 255/294 | **294/294** |
| Thời gian trung bình mỗi lần kiểm | 0,05 giây | 0,08 giây |

- Số của Wave 2 đo sau khi đã sửa mã theo chính 100 đề này. Với đề lạ nên trông đợi thấp hơn: lần chạy đầu trên 217 đề tự viết bắt được 82% bài sai và giữ nhầm 11% bài đúng; với 90 đề cố ý dùng câu khó thì giữ nhầm 29% (mục 3).
- Nên giữ `always_confirm=False` cho tới khi có số đo với model thật (mục 5).
- Chưa chạy với model thật, vì máy này không có API key.

## 1. Đọc đề: tỷ lệ sót và nhầm theo mẫu câu

Mỗi đề được gắn nhãn đúng bằng tay rồi so với kết quả đọc. Mỗi ô ghi tỷ lệ sót (false negative) / nhầm (false positive). Nhầm tính trên số đường dẫn mã trả về; ở các dòng "không cần", "không cấm", "không bắt buộc" thì tính trên số đề. Cột "Nháp" là bản Wave 2 viết xong trước khi xem đề, nên cho biết quy tắc xử lý câu chữ chưa gặp tốt đến đâu.

| Mẫu câu trong đề | Số lượt | Wave 1 | Nháp | Wave 2 |
| :--- | :---: | :---: | :---: | :---: |
| **Tệp phải nộp (`MISSING_FILE`)** | | | | |
| "ghi … vào `<tệp>`" | 51 | 0% / 0% | 0% / 0% | 0% / 0% |
| "lưu … vào `<tệp>`" | 8 | 0% / 0% | 0% / 0% | 0% / 0% |
| "ghi `<tệp>`", "ghi báo cáo `<tệp>`" | 33 | 0% / 0% | 0% / 0% | 0% / 0% |
| **Thư mục trong `/app/output/`** | | | | |
| "lưu, xuất … vào `<thư mục>/`" | 7 | 100% / 0% | 57% / 0% | 0% / 0% |
| "… vào `<thư mục>/<mẫu tên>`" | 9 | 100% / 0% | 67% / 0% | 0% / 0% |
| **Đề không cần file** | | | | |
| "không cần ghi file nào vào `/app/output/`" | 6 | không đọc | nhầm 0% | nhầm 0% |
| "ghi ra đĩa (kể cả vào `/app/output/`) không được chấm" | 2 | không đọc | nhầm 100% | nhầm 0% |
| **Nguồn chỉ đọc (`read_only_dirs`)** | | | | |
| "không sửa, xóa tệp trong `<A>`" | 18 | 100% / 0% | 0% / 0% | 0% / 0% |
| "… trong `<A>` hoặc `<B>`" | 18 | 100% / 0% | 33% / 0% | 0% / 0% |
| "(không sửa … trong `<A>`)" nằm giữa câu dài | 12 | 100% / 0% | 33% / 50% | 0% / 0% |
| "không sửa `<tệp>`" | 3 | 100% / 0% | 0% / 0% | 0% / 0% |
| "`<tệp>` (không chỉnh sửa tệp này …)" | 3 | 100% / 0% | 100% / 0% | 0% / 0% |
| "không sửa file gốc", không kèm đường dẫn | 5 | 100% / 0% | 100% / 0% | 0% / 0% |
| Đề không cấm sửa nguồn | 54 | không đọc | nhầm 0% | nhầm 0% |
| **Yêu cầu dùng công thức** | | | | |
| Đề có nhắc "công thức" nhưng không bắt buộc | 11 | không đọc | nhầm 100% | nhầm 0% |

Wave 1 sót toàn bộ câu cấm sửa vì chờ vòng lặp truyền `read_only_dirs`, mà `agent.py` không truyền. Bản đó vẫn bắt được 255/294 lần đổi file nguồn nhờ so ba thư mục cố định. Wave 2 bỏ danh sách cố định: mọi thư mục có sẵn trong `/app` đều được sao lưu và so sánh.

## 2. Bài nộp giả lập cho 100 đề

Với mỗi đề, thư mục `/app` được dựng lại như container của BTC (cùng image nền). Bài đúng làm theo mẫu trong đề. Bài sai là bài đúng bị làm hỏng đúng một điểm.

| Nhóm lỗi | Wave 1 | Wave 2 |
| :--- | :---: | :---: |
| Thiếu file, sai tên file | 86/102 | 102/102 |
| JSON hỏng, rỗng, có BOM, không phải UTF-8 | 286/286 | 286/286 |
| JSON thiếu khóa, sai tên khóa, sai cấu trúc | 22/388 | 388/388 |
| JSON sai kiểu giá trị (số tiền thành chữ, ngày sai dạng, mã sai) | 3/64 | 64/64 |
| CSV sai cột, dấu phân cách, bảng mã, dạng số và ngày | 15/66 | 66/66 |
| Excel đổi ô ngoài yêu cầu, thêm hoặc mất sheet, công thức lỗi, số thành chữ | 28/84 | 84/84 |
| TXT sai khuôn, thiếu file cấu hình | 2/9 | 9/9 |

- Sáu đề ví dụ: bắt 75/76 bài sai, giữ nhầm 0/10 bài đúng. Bài lọt là mã trả lời bị mất tiền tố.
- Lấy 170 file nguồn có sẵn trong đề nộp lại làm kết quả: chỉ có cảnh báo đúng (file bảng mã cũ, file Excel chép y nguyên), không có cảnh báo nhầm.
- Đề ví dụ d5 từng được 0 điểm ở lượt chạy thử `draft_v1_examples` của nhóm (báo cáo lượt này đã gỡ khỏi `main`, còn trong commit `de6ea30`) vì `lich_phong_van.json` thiếu hoặc hỏng. Thử 7 kiểu file thiếu hoặc hỏng cho đúng đề đó, cả 7 đều bị giữ lại.

## 3. Đề lạ

Mười lăm bộ, tổng cộng 307 đề tự viết theo phong cách của BTC nhưng khác nội dung và cách diễn đạt. Mười một bộ đầu trải đều các nhóm đề. Bốn bộ cuối cố ý chọn câu dễ gây nhầm: ba bộ về ô, cột, sheet Excel, một bộ về yêu cầu khác thường cho CSV, JSON, TXT (bảng mã khác UTF-8, `[]` khi không có gì, dòng tên báo cáo nằm trên tiêu đề). Lần chạy đầu của mỗi bộ là số khách quan; sau đó mã được sửa theo chỗ sai rồi mới viết bộ tiếp theo.

| | Bài sai bị giữ lại | Bài đúng bị giữ nhầm |
| :--- | :---: | :---: |
| Lần chạy đầu, mười một bộ chung (217 đề) | 304/371 (82%) | 27/255 (11%) |
| Lần chạy đầu, bốn bộ câu khó (90 đề) | 38/45 (84%) | 29/99 (29%) |
| Sau khi sửa, cả mười lăm bộ | 397/416 (95%) | 8/354 (2%) |

Tám bài đúng còn bị giữ là cố ý: bảy file có công thức chưa lưu kết quả trong khi đề không nói bộ chấm tự tính lại, và một file JSON rỗng.

Khi đề yêu cầu điều bình thường bị coi là lỗi ("đổi công thức thành giá trị", "thiếu thì ghi 0"), kiểm tra tương ứng được tắt. Câu cấm ("không được đổi công thức thành giá trị") thì không được phép tắt. Điểm này thử riêng trên 180 câu ngắn: 59 câu đầu sai 23, sau khi sửa cả 180 câu còn sai 3, đều là bỏ sót chứ không báo nhầm.

## 4. Excel và LibreOffice (d2)

41 ca kế toán tự tạo, chạy trong container có LibreOffice 7.4:

| Lỗi | Số ca | Wave 1 | Wave 2 | Mã báo |
| :--- | :---: | :---: | :---: | :--- |
| Công thức bị ghi cứng, lặp y nguyên, sót ô, vùng cộng thiếu dòng, thiếu kết quả lưu | 10 | 4 | 10 | `FORMULAS_LOST` `NO_NEW_FORMULAS` `TYPED_NUMBERS` `SAME_FORMULA` `EMPTY_FORMULA_CELLS` `RANGE_TOO_SHORT` `NO_RESULTS` `OLD_RESULTS` |
| Mất sheet | 3 | 1 | 3 | `SHEETS_LOST` `SHEETS_DIFFER` |
| Số tiền thành chữ | 2 | 1 | 2 | `NUMBERS_AS_TEXT` |
| Ngày thành chữ hoặc số thô | 2 | 0 | 2 | `DATES_AS_TEXT` `DATES_AS_NUMBERS` |
| Mất số 0 đầu mã NV, MST (Excel, CSV, JSON) | 5 | 1 | 5 | `ZEROS_LOST` |
| CSV thiếu hoặc thừa BOM so với đề, JSON có BOM | 3 | 1 | 3 | `NO_BOM` `HAS_BOM` `INVALID_JSON` |
| CSV do pandas ghi: `nan`, số nguyên thành `1.0` | 2 | 0 | 2 | `EMPTY_MARKS` `DECIMAL_INTEGERS` |
| Bài đúng bị giữ nhầm | 14 | 1 | 0 | |

- Mỗi nhóm có test trong `tests/test_shell_verifier.py`. Một lần kiểm có tính lại bằng LibreOffice mất khoảng 0,6 giây; file 5,5 MB mất 17 giây.
- LibreOffice viết lại ô khi lưu: `TRUE` thành `=TRUE()`, `VLOOKUP(…,FALSE)` thành `VLOOKUP(…,FALSE())`, công thức dùng chung được bung ra. Bản đầu của Wave 2 coi đó là "ô bị đổi" và báo nhầm. Giờ công thức được so theo nghĩa: 27 file Excel của BTC, lưu lại bằng LibreOffice hoặc `openpyxl` mà không sửa gì, đều được nhận ra là không đổi ô nào.

## 5. A/B `always_confirm`

Đo không có model, trên 100 đề public. Số lần gọi `finish_task` cho tới khi được chấp nhận:

| Bài nộp | `False` | `True` |
| :--- | :---: | :---: |
| Đúng ngay (169 bài) | 1 | 2 |
| Sai, model sửa đúng ở lần báo đầu (999 bài) | 2 | 3 |
| Sai, model không sửa gì (999 bài) | 2 | 2 |
| Đề không cần file (8 đề) | 1 | 1 |

Riêng d2 (34 bài đúng, 157 bài sai) cho cùng số lượt.

- Tính riêng bộ kiểm tra, chưa kể Gate 2 của vòng lặp, `True` thêm ít nhất một lượt cho mỗi bài có file. Theo mức trung bình của `draft_v1_examples` (9.865 token và 5,1 giây mỗi bước), đó là khoảng 10 nghìn token và 5 giây, tức thêm khoảng 4,5% token mỗi đề.
- Lợi ích có thể có của `True` là model xem lại nội dung và tự thấy lỗi mà bộ kiểm tra không nhìn ra. Cách đo này không trả lời được câu đó.
- Trọng số vòng 2 là chính xác 70, token 10. Nếu điểm token giảm tỷ lệ thuận với token dùng, `True` chỉ cần cứu thêm khoảng 1 trong 150 đề là hòa vốn. Vì vậy đáng đo bằng model thật, và nên đếm số bài model sửa sau lượt xem lại: sai thành đúng, đúng thành sai.
- `main` đã có Gate 2 (từ PR #9): verifier cho qua thì vòng lặp giữ thêm một lượt để `v-pro` soát lại. Bật thêm `True` thì số lượt bằng hoặc nhiều hơn: nếu `v-pro` nộp lại ngay thì vẫn thêm một lượt như `False`, còn nếu nó mở file xem lại rồi mới nộp thì bài bị soát hai lần, thêm bốn lượt thay vì hai. Vì vậy nên để `False`. Số lượt này đo bằng vòng lặp trong `main` với model giả, trên 92 đề cần nộp file.

Cách bật cho một lượt chạy mà không sửa `agent.py`: tạo tệp tạm `ab_confirm.py` ở thư mục gốc (không commit), rồi chạy từ `data/kit`:

```python
from track2_harness.agent import VNPTAgent
from track2_harness.tools.verifier import OutputVerifier


class ConfirmAgent(VNPTAgent):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, verifier=OutputVerifier(always_confirm=True), **kwargs)
```

```powershell
$env:PYTHONPATH = (Resolve-Path ..\..).Path
.\.venv-win\Scripts\track2.exe run -p tasks/examples --agent-import-path track2_harness.agent:VNPTAgent -n 2 --job-name ab_false
.\.venv-win\Scripts\track2.exe run -p tasks/examples --agent-import-path ab_confirm:ConfirmAgent -n 2 --job-name ab_true
```

Hai lệnh `track2` này chưa chạy thử; phần đã thử là tạo được `ConfirmAgent` với `always_confirm=True`.

## 6. So với bộ chấm mẫu của BTC

92 bài nộp cho ba đề ví dụ (d2, d3, d4), chấm bằng chính bộ chấm đi kèm:

| Điểm từ bộ chấm mẫu | Số bài | Bị giữ lại |
| :--- | :---: | :---: |
| Mất điểm | 54 | 51 |
| Điểm tối đa | 38 | 14 |

- Ba bài mất điểm bị lọt đều sai nội dung: quên một ô, sai dấu ngăn trong ô, thiếu một dòng.
- 14 bài điểm tối đa bị giữ một lượt đều làm khác đề ở chỗ bộ chấm bỏ qua: 9 bài đụng vào file nguồn, 5 bài sai khuôn (đảo cột, thêm cột STT, tiền có dấu chấm, ngày dạng ISO, dấu tiếng Việt tách rời).

## 7. Đồng bộ với các nhánh khác

- Nhánh đã cập nhật theo `main` ở commit `61c3203` (gồm PR #2, #4, #5, #8, #9): không xung đột, 415 test qua, 14 bỏ qua trên Windows.
- Hai lỗi nhỏ từ `draft/integration-v1` đã có sẵn trong nhánh: xét `locked` trước `covered` cho thư mục chỉ đọc nằm trong thư mục mới, và `ids=` tường minh để tên test không quá dài trên Windows. Test đi kèm được giữ lại.
- PR #10 (`feat/gate2-sticky-v1.2`, commit `5828c33`) chưa merge. Ghép thử: không xung đột, 418 test qua, 14 bỏ qua.

## 8. Giới hạn

- Bộ kiểm tra không biết đáp án. Tính sai số, chọn nhầm dòng hay thiếu một mục thì không bị phát hiện, trừ khi đề hoặc file nguồn cho thấy.
- Quy tắc đọc đề dựa trên câu chữ. Gặp câu lạ, mã bỏ qua chứ không đoán, nên sót nhiều hơn nhầm.
- File nguồn bị sửa mà giữ nguyên cả kích thước lẫn thời gian chỉ bị phát hiện trong thư mục đề cấm sửa (57/98).
- Script kiểm định và nhãn đề nằm ngoài repo, vì có dữ liệu từ đề.

## 9. Test

```
python -m pytest tests/test_shell_verifier.py -v
python -m pytest tests/ -v
```
