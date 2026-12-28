# Kiểm định Module 2 cho Vòng 2: chỉ đọc, uid 65534, không mạng (Wave 4)

Đo ngày 25/12/2026 trên nhánh `feat/shell-verifier-v3`. "Wave 3" là commit `6e6267a` (PR #21), "Wave 4" là mã hiện tại của nhánh. Chỉ mục 7 có gọi model thật.

## Kết luận

| Điều kiện của máy task (mỗi hàng 13 phép thử) | Wave 3 | Wave 4 |
| :--- | :---: | :---: |
| Như BTC công bố: `exec` chạy bằng root, không mạng | 13/13 | **13/13** |
| `exec` chạy bằng uid 65534, `/app/files` không ghi được | 13/13 | **13/13** |
| Hệ thống file chỉ đọc, trừ `/tmp` và `/app/output` | 13/13 | **13/13** |
| `HOME` không tồn tại | 13/13 | **13/13** |
| `/tmp/.vnpt_harness` bị khóa | 11/13 | 12/13 |
| `/tmp` đầy | 7/13 | 10/13 |
| `/tmp` chỉ đọc | 8/13 | 9/13 |

- Bốn hàng đầu gồm đúng cấu hình BTC công bố: Bootstrapper, `run_shell` và `OutputVerifier` chạy được ở Vòng 2.
- Ba hàng cuối khó xảy ra. Các phép thử còn hỏng đều do không có chỗ ghi, và output luôn nói rõ điều đó.
- **Cần Lead quyết:** image task không có `openpyxl`, Vòng 2 lại không tải được (mục 4). 23/100 đề public có nhắc tới file `.xlsx`.
- **Docker thật:** đạt 13/13 ở cả 4 cấu hình đã thử, gồm cả `--read-only --user 65534:65534 --network none` (mục 1).
- **Model thật, 1 đề d2:** verifier chặn một file sai ngay trước khi nộp, model sửa lại và file cuối đúng hết. Lượt chạy này cũng cho thấy bước audit sau `VERIFY_OK` khá tốn (mục 7).

## 1. Cách thử

Harness và task nằm ở hai sandbox `bubblewrap` tách nhau, đều không có mạng, dùng hệ thống file của image BTC `track2-env-base`. Lệnh của `env.exec` đi qua một unix socket.

- **Harness:** uid 65534, chỉ `/tmp` và `/work` ghi được (mỗi chỗ 1 GB), `HOME=/work`.
- **Task:** `/app/files` có một file Excel có công thức và một file CSV; đề cấm sửa thư mục này.
- **13 phép thử:** khảo sát Turn 0, mã thoát, heredoc, output dài, mở lại file output đầy đủ, lệnh 6 KB, lệnh 91 KB, timeout, curl, giữ lại bài có JSON hỏng, đối chiếu nguồn chỉ đọc, LibreOffice tính lại công thức, nộp lại sau khi sửa.

Sau đó chạy lại 13 phép thử trên Docker Desktop. Container harness dùng `--read-only --user 65534:65534 --network none`, 2 vCPU, 4 GB, chỉ `/tmp` và `/work` ghi được. Container task có 4 cấu hình, đều không có mạng: chạy bằng root, chạy bằng uid 65534, `--read-only`, và `--read-only` cùng uid 65534. Cả 4 đều đạt 13/13.

## 2. Phía harness

`sys.addaudithook` ghi lại mọi lần mở file để ghi, tạo tiến trình và kết nối mạng trong lúc cả ba module chạy: **0 lần ghi file, 0 tiến trình con, 0 kết nối mạng**, không để lại file nào, RAM cao nhất 47 MB. Mọi thao tác đều đi qua `env.exec`, nên `--read-only` và uid 65534 không ảnh hưởng tới Module 2.

## 3. Phía task: ghi ở đâu, không ghi được thì sao

| Đường dẫn | Dùng để | Khi không ghi được |
| :--- | :--- | :--- |
| `/tmp/run_shell_<n>_<mã>.txt` | Giữ bản đầy đủ của output | In thẳng kết quả, dòng đầu báo output không được lưu |
| `/tmp/.curlrc` (`CURL_HOME=/tmp`) | Tắt thanh tiến độ của curl | curl in thêm vài dòng |
| `/tmp/.vnpt_harness/` | Ảnh chụp và bản sao nguồn ở Turn 0, số lần đã giữ bài | Báo `SOURCES_NOT_COMPARED`; số lần giữ và thời gian được đếm trong bộ nhớ harness |
| `/tmp/vnpt_verify_*` | File tạm và profile LibreOffice, xóa sau mỗi lần kiểm | Báo `NOT_RECALCULATED`, chỉ kiểm cú pháp công thức và giá trị đã lưu |

Module 2 không ghi vào `/app` (không dùng `/app/.vnpt_state`) và chỉ đọc `/app/output`.

Lỗi tìm thấy khi thử, đã sửa ở Wave 4:

| Tình huống | Wave 3 | Wave 4 |
| :--- | :--- | :--- |
| AI dọn `/tmp`, ví dụ `rm -f /tmp/*.txt` | Mất kết quả của lệnh, hiện `stat: cannot statx …` | Còn đủ kết quả |
| `/tmp` đầy, lệnh dài hơn 4 KB | Lệnh **không chạy** mà vẫn báo `exit_code=0` | Lệnh được chạy, lỗi nếu có là lỗi thật |
| `/tmp` đầy giữa lúc lệnh đang in | Lệnh bị ngắt giữa chừng (mã 141) | Lệnh chạy hết, báo phần output bị mất |
| Không ghi được trạng thái | Bài có lỗi được nhận luôn | Giữ lại để sửa, tối đa 2 lần |
| Hết chỗ khi đang sao lưu nguồn | Để lại bản sao cụt, có thể bị đem ra khôi phục | Xóa bản sao cụt |

Hàng đầu tiên có thể gặp ngay ở Vòng 1.

## 4. Không có mạng

Cả 100 đề public đều cho task vào `pypi.org`, `files.pythonhosted.org` và `deb.debian.org`. Vòng 2 thì không, nên thói quen `pip install` sẽ hỏng:

| `pip install` khi không có mạng | Wave 3 | Wave 4 (`PIP_RETRIES=1`) |
| :--- | :---: | :---: |
| Không có đường ra | 8,0 giây | 0,3 giây |
| Tường lửa nuốt gói, không trả lời | 68 giây | 20 giây |

Vòng 1 vẫn cài gói được như cũ. Khảo sát Turn 0 mất tối đa 3,2 giây khi DNS không trả lời.

**`openpyxl` cho bài Excel.** Image task không có `openpyxl`, `requests`, `pandas`, `lxml`; có LibreOffice, `pdftotext`, `jq`.

- `skills/excel_libreoffice.md` trên `main` vẫn gọi `pip install openpyxl`, và ở lượt chạy thật (mục 7) model cài gói này ngay ở lệnh thứ hai. Nhánh `feat/prompts-skills-v2` đã bỏ, nên merge trước Vòng 2.
- BTC cho đóng sẵn công cụ trong image harness rồi `upload_file` vào task. Đã thử trong sandbox không mạng: hai file wheel `openpyxl` 3.1.5 và `et_xmlfile` 2.0.0 (269 KB) đặt trong `/tmp`, khai báo qua `PYTHONPATH`, không cần cài. Mở, sửa và lưu một file Excel mất 0,33 giây.
- Nếu Lead đồng ý và thêm hai file này vào image, Module 2 sẽ thêm bước `upload_file` ở Turn 0 và `PYTHONPATH` cho `run_shell`.

## 5. `F_hard` cho Fresh-Context Critic

`verify_outputs` trả thêm `metadata["f_hard"]`. Dữ liệu này không nằm trong output nên không tốn token của model chính. Kiểm hai lần trên cùng dữ liệu cho kết quả giống hệt nhau (398/398 lần).

```python
res = await verifier.verify_outputs(env, summary, instruction=instruction)
facts = json.dumps(res.metadata["f_hard"], ensure_ascii=False)
```

| Trường | Nội dung |
| :--- | :--- |
| `accepted`, `check_completed` | Bài có được nhận không; bộ kiểm có chạy xong không |
| `errors`, `warnings` | Mã lỗi kèm mô tả, giống trong báo cáo |
| `files`, `file_count` | Đường dẫn, số byte; `edited_source` là file nguồn bị sửa tại chỗ |
| `schema` | Kiểu từng trường JSON; cột và dấu phân cách CSV; cột và số công thức từng sheet |
| `row_counts` | Số dòng CSV, số phần tử JSON, số dòng dữ liệu từng sheet |
| `excel_diff` | So với file nguồn: số ô thêm và đổi, công thức mất, sheet thêm và mất, ví dụ từng ô |
| `read_only_diff` | Thay đổi trong nguồn chỉ đọc và trong nguồn khác; thư mục chưa đối chiếu được |
| `preview` | Vài dòng đầu và cuối của từng file |

- **Độ dài** trên 1.992 lần kiểm bài mẫu: một nửa dưới 840 ký tự, 99% dưới 2.510, dài nhất 3.140. Trần cứng 8.000 ký tự, ước chừng 2–3 nghìn token.
- Khi `check_completed` là `False` chỉ có bốn trường `accepted`, `check_completed`, `errors`, `warnings`. Critic không nên coi đó là bài sạch.
- `F_hard` chỉ nói về hình thức. Số liệu đúng hay sai vẫn cần Critic đối chiếu với đề.

## 6. Rút gọn output của `run_shell`

Đo trên dữ liệu thật của 177 bảng trong 40 đề, in theo những cách AI hay dùng (mô phỏng, chưa phải output của model thật). Số trong bảng là ký tự trung bình gửi cho model.

| Cách in | Số dòng | Wave 3 | Wave 4 | Model thấy đủ dữ liệu |
| :--- | :---: | :---: | :---: | :---: |
| `json.dumps(indent=2)` | 20 | 3.291 | 2.107 (−36%) | 177/177 → 177/177 |
| | 50 | 7.617 | 3.434 (−55%) | 129/144 → 144/144 |
| | 100 | 10.795 | 5.936 (−45%) | 38/121 → 116/121 |
| | 300 | 11.940 | 2.604 (−78%) | 0/95 → 19/95 |
| In từng `dict` | 100 | 10.017 | 5.936 (−41%) | 57/121 → 116/121 |
| CSV | 100 | 5.297 | 4.876 (−8%) | 116/121 → 116/121 |

- **JSON** từ 3.000 ký tự được in gọn, không mất dữ liệu: 14.108 mẫu ngẫu nhiên đều khôi phục lại đúng bản gốc. JSON có khóa trùng, hoặc có số sẽ bị đổi cách viết (`1.50`), được giữ nguyên.
- Chỉ khi vẫn dài hơn 12.000 ký tự, JSON và CSV mới chuyển thành cấu trúc, số lượng và mẫu, kèm dòng "KHÔNG đầy đủ".
- **Dòng lặp** được gom thành `×N`. Log dài được gom theo mẫu dòng, ưu tiên giữ dòng lỗi.
- Bản gốc luôn còn ở `/tmp/run_shell_*.txt`.

## 7. Chạy 1 đề với model thật

Đề `d2.tach-thanh-dong.s0100`, `-n 1`, trên Windows. Harness là `main` (`3fc260e`) cộng Module 2 của nhánh này. Đề public không có bộ chấm nên file cuối được so với đáp án làm tay: **đúng cả 38 dòng**, sheet nguồn giữ nguyên.

| Giai đoạn | Thời gian | Token | Kết quả |
| :--- | :---: | :---: | :--- |
| Từ đầu tới lần `finish_task` thứ nhất (bước 15) | 135 giây | 137.517 | File sai: mất sheet `Dữ liệu`, 29 số ghi dạng chữ |
| Verifier giữ lại, model sửa và nộp lần 2 (bước 22) | 54 giây | 133.502 | `VERIFY_OK`, file đã đúng |
| Audit bằng v-pro sau `VERIFY_OK` (bước 29) | 186 giây | 132.650 | Dữ liệu không thay đổi |
| **Cả lượt**, gồm một lần tóm tắt ngữ cảnh | **378 giây** | **410.159** | Đúng |

Cùng đề này ở b0002 (trước Wave 2): 15 bước, 203 giây, 195.817 token. Mỗi bên chỉ có một lượt nên chưa kết luận được về tốc độ.

- **Verifier có ích:** nếu không bị giữ lại, file nộp ở giây 135 vi phạm hai yêu cầu ghi rõ trong đề.
- **Cần Lead xem:** bước audit trong `agent.py` chiếm nửa thời gian và một phần ba token mà không đổi dữ liệu. Có lúc v-pro dẫn một ghi chú không hề có trong file nguồn rồi dựng lại cả file. Có thể thử bỏ hoặc rút ngắn audit khi `f_hard` có `accepted` và không còn `errors`, `warnings`; nên đo trên nhiều đề trước khi đổi.
- **Rút gọn output chưa được thử ở đây:** mọi output của `run_shell` trong lượt này đều dưới 2.200 ký tự.

Hai chỗ đã sửa sau lượt chạy:

- Model gọi `libreoffice --convert-to csv` ba lần để soát lại. Lệnh này chỉ xuất sheet đầu tiên và làm hỏng chữ tiếng Việt, khiến model mất thêm 2 bước. `run_shell` giờ kèm một dòng chỉ cách xuất mọi sheet bằng UTF-8.
- Khi bài nộp mất cả một sheet, báo cáo liệt kê từng ô bị mất và che các thay đổi khác. Giờ báo cáo ghi `sheets missing: <tên sheet>`.

Phát lại đúng các lệnh đó trên mã đã sửa, không gọi model: các output khác giữ nguyên, báo cáo giữ bài ngắn hơn (1.289 → 975 ký tự).

**Lưu ý khi chạy trên Windows**

- `pip install .` lấy `litellm` 1.115.1 (ra ngày 25/12). Trên máy bật Smart App Control, DLL của bản này bị chặn, `agent.py` âm thầm dùng lớp `BaseAgent` dự phòng và Harbor báo `has no attribute 'preflight'`. Cài `litellm==1.108.1` thì chạy được.
- Mỗi lệnh của model thành một dòng lệnh Windows và Microsoft Defender có quét. Một phép thử gồm hai lệnh `curl` ra trang ngoài bị coi là hành vi đáng ngờ: Defender tắt cả `docker.exe` lẫn Harbor. Harbor thoát với mã 0, không báo lỗi, không có `result.json` của lượt. Nếu batch tự dừng như vậy, xem Protection history của Windows Security. Runbook cũng khuyên chạy batch trong WSL2.

## 8. Chưa kiểm

- Model thật mới chạy 1 đề, 1 lượt. Chưa thử d3, d5 và chưa có điểm.
- Các module khác của harness trong điều kiện chỉ đọc.

Chạy lại test của module: `python -m pytest tests/test_shell_verifier.py -v`. Có 17 bài chỉ chạy trên Linux (trên Windows thì dùng WSL).
