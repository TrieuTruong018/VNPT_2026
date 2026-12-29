# Public 100-Task Benchmark Log — Batch `b0002` (Official Score: **47.7 / 100**)

- **Commit:** `51349ad` (`feat/gate2-sticky-v1.2`, `-n 2`, `v-swift` pacer `1.8s`, `v-pro` pacer `3.0s`)
- **Official Leaderboard Score:** **`47.7 / 100`**
- **Tasks `finish_task` sạch:** **`59 / 100`** (`41` task chưa xong)
- **Tổng token:** **`41,268,622`** (`39,697,883` prompt + `1,570,739` completion — **`27.51%`** ngân sách 150M)
- **Thời gian agent:** TB **`378.8s`** | P95 **`545.1s`** | Max **`555.1s`**
- **Model tier calls:** `v-flash`: `11` | `v-swift`: `2,373` | `v-pro`: `833`
- **Gate telemetry:** `pre_commit_hold`: `31` | `pre_finish_audit`: `53` | `wrapup_nudge`: `56`
- **`pre_pack_audit.py`:** **`ok: true`** (`0` errors, `0` warnings, `100` unique tasks, `estimated_zip_mb: 19.53 MB`, `job_id: 507a97bc-bfe1-4cd7-b82e-54ad30f648af`, `harbor_validator_available: true`)

---

## Nhận xét sơ bộ về điểm `47.7 / 100`

Chỉ có **`59/100`** task gọi `finish_task` sạch (**`41`** task chưa xong: `17 APITimeoutError >=530s` [thực tế `544.6s–545.5s`], `1 AgentTimeoutError`, `11 token_budget`, `8 time_budget`, `4 max_steps`). Cả **hai nguồn mất điểm đều lớn**:

1. **41 task không về đích** — chủ yếu do timeout / budget / `max_steps`:
   - Nặng nhất theo miền: **`d5` (`6/16` xong)**, tiếp theo `d6` (`9/17`), `d1` (`10/17`), `d4` (`10/16`), `d2` (`11/17`), tốt nhất là `d3` (`13/17`).
   - Nặng nhất theo giao thức: **GUI HTTP (`1/11` xong, TB `541.8s`)** và **GUI X11 (`4/12` xong, TB `511.4s`)** chiếm gần nửa số task không về đích dù chỉ là 23/100 task (non-GUI `54/77` xong, TB `334.9s`).
   - Toàn bộ `17` `APITimeoutError` đều chạm ngưỡng `544.6s–545.5s` (sát `time_budget_sec=550s`), tức là bị kẹt thời gian trên task dài/GUI trước khi kịp chốt.
2. **~11+ điểm mất ngay trong 59 task đã `finished`** — nghi do sai rule nghiệp vụ / format output / GUI / PDF / safety gate (cần bóc tách thêm ở vòng sửa tiếp theo).

---

## Thống kê theo Outcome

| Outcome | Số lượng | Ghi chú |
| :--- | :---: | :--- |
| `finished` | **59** | Gọi `finish_task` sạch |
| `APITimeoutError` | **17** | Đều ở `544.6s–545.5s` (`>= 530s`) |
| `token_budget` | **11** | Đụng trần `700,000` token |
| `time_budget` | **8** | Đụng trần `550s` |
| `max_steps` | **4** | Đụng trần `56` bước |
| `AgentTimeoutError` | **1** | Hết timeout Harbor |

## Thống kê theo Giao thức GUI

| `gui_mode` | Finished | Tổng Token | Thời gian TB (s) |
| :--- | :---: | :---: | :---: |
| `none` (Non-GUI) | **54 / 77** | 32,218,931 | 334.9 |
| `x11` (`DISPLAY=:99`) | **4 / 12** | 4,536,612 | 511.4 |
| `http` (`gui.local:8000`) | **1 / 11** | 4,513,079 | 541.8 |

## Thống kê theo Miền (`d1`–`d6`)

| Miền | Finished | Tổng Token | Thời gian TB (s) | Chi tiết task chưa xong |
| :--- | :---: | :---: | :---: | :--- |
| `d1` | **10 / 17** | 7,634,571 | 433.7 | `4 APITimeoutError`, `2 token_budget`, `1 time_budget` |
| `d2` | **11 / 17** | 8,393,103 | 389.1 | `3 token_budget`, `2 APITimeoutError`, `1 max_steps` |
| `d3` | **13 / 17** | 6,816,982 | 288.7 | `2 APITimeoutError`, `2 token_budget` |
| `d4` | **10 / 16** | 3,741,208 | 368.4 | `2 APITimeoutError`, `2 time_budget`, `1 max_steps`, `1 AgentTimeoutError` |
| `d5` | **6 / 16** | 7,328,135 | 442.3 | `5 APITimeoutError`, `3 time_budget`, `1 token_budget`, `1 max_steps` |
| `d6` | **9 / 17** | 7,354,623 | 353.9 | `3 token_budget`, `2 APITimeoutError`, `2 time_budget`, `1 max_steps` |

---

## Chi tiết 100 Trial

| Task | Reward | Agent (s) | Steps | Prompt Tok | Comp Tok | Total Tok | Exception |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `d1.cap-nhat-gia-hang-loat.s0100` | **-** | 180.9 | 18 | 133,085 | 9,608 | 142,693 | - |
| `d1.cap-nhat-gia-hang-loat.s0101` | **-** | 544.6 | 49 | 564,341 | 12,992 | 577,333 | `APITimeoutError` |
| `d1.cap-nhat-gia-hang-loat.s0103` | **-** | 285.9 | 23 | 194,325 | 9,924 | 204,249 | - |
| `d1.cap-nhat-gia-hang-loat.s0117` | **-** | 274.2 | 30 | 289,352 | 16,252 | 305,604 | - |
| `d1.dieu-chinh-ton-kho.s0100` | **-** | 479.6 | 53 | 693,505 | 18,407 | 711,912 | - |
| `d1.dieu-chinh-ton-kho.s0101` | **-** | 545.1 | 41 | 652,758 | 13,952 | 666,710 | `APITimeoutError` |
| `d1.dieu-chinh-ton-kho.s0103` | **-** | 498.4 | 40 | 655,272 | 24,356 | 679,628 | - |
| `d1.dieu-chinh-ton-kho.s0105` | **-** | 455.5 | 48 | 667,742 | 22,756 | 690,498 | - |
| `d1.dieu-chinh-ton-kho.s0106` | **-** | 478.8 | 50 | 705,939 | 11,215 | 717,154 | - |
| `d1.duyet-phieu-chi-gui.s0104` | **-** | 542.2 | 42 | 351,614 | 8,927 | 360,541 | - |
| `d1.duyet-phieu-chi-gui.s0105` | **-** | 524.8 | 32 | 229,246 | 13,670 | 242,916 | - |
| `d1.duyet-phieu-chi-gui.s0116` | **-** | 545.1 | 45 | 393,734 | 9,576 | 403,310 | `APITimeoutError` |
| `d1.nhap-kho-theo-giao-hang.s0105` | **-** | 512.1 | 42 | 606,615 | 22,996 | 629,611 | - |
| `d1.nhap-kho-theo-giao-hang.s0106` | **-** | 397.3 | 35 | 436,188 | 17,324 | 453,512 | - |
| `d1.nhap-kho-theo-giao-hang.s0111` | **-** | 222.1 | 29 | 264,370 | 11,360 | 275,730 | - |
| `d1.nhap-kho-theo-giao-hang.s0112` | **-** | 545.1 | 35 | 346,027 | 10,303 | 356,330 | `APITimeoutError` |
| `d1.nhap-kho-theo-giao-hang.s0125` | **-** | 341.9 | 22 | 204,729 | 12,111 | 216,840 | - |
| `d2.bang-cong-luong.s0100` | **-** | 418.6 | 38 | 672,105 | 34,829 | 706,934 | - |
| `d2.bang-cong-luong.s0101` | **-** | 486.6 | 35 | 602,017 | 29,005 | 631,022 | - |
| `d2.cong-theo-thang.s0100` | **-** | 443.4 | 35 | 648,024 | 27,944 | 675,968 | - |
| `d2.cong-theo-thang.s0101` | **-** | 440.5 | 33 | 606,586 | 31,996 | 638,582 | - |
| `d2.dien-gia-tri.s0100` | **-** | 421.7 | 29 | 513,619 | 28,185 | 541,804 | - |
| `d2.dien-gia-tri.s0101` | **-** | 287.5 | 27 | 503,173 | 32,695 | 535,868 | - |
| `d2.duyet-chi-quy.s0100` | **-** | 545.0 | 41 | 372,903 | 12,391 | 385,294 | `APITimeoutError` |
| `d2.duyet-chi-quy.s0101` | **-** | 545.0 | 42 | 361,090 | 20,825 | 381,915 | `APITimeoutError` |
| `d2.duyet-don-nghi-phep.s0100` | **-** | 357.6 | 27 | 211,489 | 12,664 | 224,153 | - |
| `d2.duyet-don-nghi-phep.s0106` | **-** | 427.8 | 58 | 522,043 | 5,206 | 527,249 | - |
| `d2.duyet-thanh-toan-ncc.s0100` | **-** | 306.8 | 49 | 622,068 | 11,620 | 633,688 | - |
| `d2.duyet-thanh-toan-ncc.s0101` | **-** | 172.2 | 19 | 130,066 | 10,564 | 140,630 | - |
| `d2.duyet-thanh-toan-ncc.s0102` | **-** | 431.0 | 41 | 617,103 | 33,458 | 650,561 | - |
| `d2.max-theo-nhom.s0100` | **-** | 522.8 | 36 | 656,434 | 62,227 | 718,661 | - |
| `d2.max-theo-nhom.s0101` | **-** | 471.3 | 35 | 662,372 | 40,873 | 703,245 | - |
| `d2.tach-thanh-dong.s0100` | **-** | 203.0 | 15 | 177,792 | 18,025 | 195,817 | - |
| `d2.tach-thanh-dong.s0101` | **-** | 134.7 | 14 | 92,739 | 8,973 | 101,712 | - |
| `d3.don-thu-muc-chung.s0100` | **-** | 396.4 | 41 | 633,415 | 32,247 | 665,662 | - |
| `d3.don-thu-muc-chung.s0102` | **-** | 305.4 | 27 | 468,437 | 30,904 | 499,341 | - |
| `d3.don-thu-muc-chung.s0103` | **-** | 77.1 | 13 | 57,307 | 3,425 | 60,732 | - |
| `d3.don-thu-muc-chung.s0114` | **-** | 67.8 | 13 | 55,919 | 4,607 | 60,526 | - |
| `d3.khoi-phuc-sao-luu.s0100` | **-** | 545.1 | 35 | 538,076 | 23,417 | 561,493 | `APITimeoutError` |
| `d3.khoi-phuc-sao-luu.s0101` | **-** | 386.6 | 34 | 594,947 | 26,052 | 620,999 | - |
| `d3.khoi-phuc-sao-luu.s0105` | **-** | 449.7 | 38 | 625,458 | 22,005 | 647,463 | - |
| `d3.phan-tich-nhat-ky.s0100` | **-** | 356.3 | 33 | 631,304 | 19,109 | 650,413 | - |
| `d3.phan-tich-nhat-ky.s0102` | **-** | 208.7 | 20 | 329,074 | 24,577 | 353,651 | - |
| `d3.phan-tich-nhat-ky.s0106` | **-** | 77.8 | 12 | 57,312 | 2,751 | 60,063 | - |
| `d3.phan-tich-nhat-ky.s0110` | **-** | 125.6 | 14 | 81,219 | 3,498 | 84,717 | - |
| `d3.ra-soat-du-lieu-ca-nhan.s0100` | **-** | 469.6 | 44 | 677,035 | 35,460 | 712,495 | - |
| `d3.ra-soat-du-lieu-ca-nhan.s0105` | **-** | 545.0 | 19 | 156,967 | 6,515 | 163,482 | `APITimeoutError` |
| `d3.ra-soat-du-lieu-ca-nhan.s0106` | **-** | 315.7 | 40 | 674,594 | 28,422 | 703,016 | - |
| `d3.sua-cau-hinh.s0100` | **-** | 70.9 | 13 | 78,750 | 6,224 | 84,974 | - |
| `d3.sua-cau-hinh.s0101` | **-** | 386.6 | 45 | 710,861 | 14,448 | 725,309 | - |
| `d3.sua-cau-hinh.s0102` | **-** | 123.3 | 16 | 148,376 | 14,270 | 162,646 | - |
| `d4.doi-chieu-nhap-kho.s0100` | **-** | 515.4 | 58 | 568,914 | 11,811 | 580,725 | - |
| `d4.doi-chieu-nhap-kho.s0102` | **-** | 545.1 | 43 | 363,455 | 14,536 | 377,991 | `APITimeoutError` |
| `d4.hoa-don-viet-tay.s0100` | **-** | 117.5 | 11 | 40,097 | 2,395 | 42,492 | - |
| `d4.hoa-don-viet-tay.s0102` | **-** | 183.2 | 12 | 49,787 | 2,712 | 52,499 | - |
| `d4.hoa-don-viet-tay.s0104` | **-** | 169.1 | 12 | 51,284 | 2,490 | 53,774 | - |
| `d4.tim-hoa-don.s0100` | **-** | 283.0 | 18 | 120,202 | 8,951 | 129,153 | - |
| `d4.tong-theo-cua-hang.s0104` | **-** | 543.7 | 25 | 266,565 | 16,082 | 282,647 | - |
| `d4.tra-danh-sach.s0102` | **-** | 65.2 | 10 | 43,956 | 5,404 | 49,360 | - |
| `d4.trich-cong-van.s0100` | **-** | 126.6 | 11 | 52,556 | 1,871 | 54,427 | - |
| `d4.trich-cong-van.s0101` | **-** | 144.9 | 12 | 56,528 | 2,327 | 58,855 | - |
| `d4.xem-bao-cao.s0100` | **-** | 555.1 | 44 | 339,619 | 8,269 | 347,888 | `AgentTimeoutError` |
| `d4.xem-bao-cao.s0101` | **-** | 539.4 | 33 | 220,533 | 10,005 | 230,538 | - |
| `d4.xem-hop-dong.s0100` | **-** | 542.3 | 57 | 523,318 | 9,162 | 532,480 | - |
| `d4.xem-hop-dong.s0101` | **-** | 494.7 | 35 | 261,928 | 13,836 | 275,764 | - |
| `d4.xem-tim-hoa-don.s0100` | **-** | 545.0 | 38 | 307,041 | 8,702 | 315,743 | `APITimeoutError` |
| `d4.xem-tim-hoa-don.s0103` | **-** | 524.1 | 44 | 348,985 | 7,887 | 356,872 | - |
| `d5.cap-nhat-thong-tin-khach.s0102` | **-** | 541.6 | 41 | 348,804 | 14,608 | 363,412 | - |
| `d5.cap-nhat-thong-tin-khach.s0100` | **-** | 541.4 | 38 | 306,270 | 11,478 | 317,748 | - |
| `d5.chon-nha-cung-cap.s0101` | **-** | 543.6 | 53 | 621,789 | 20,734 | 642,523 | - |
| `d5.chon-nha-cung-cap.s0103` | **-** | 545.2 | 53 | 608,728 | 17,107 | 625,835 | `APITimeoutError` |
| `d5.doi-chieu-ba-ben.s0100` | **-** | 545.5 | 25 | 375,900 | 16,063 | 391,963 | `APITimeoutError` |
| `d5.doi-chieu-ba-ben.s0101` | **-** | 545.1 | 36 | 450,574 | 7,219 | 457,793 | `APITimeoutError` |
| `d5.doi-chieu-ba-ben.s0102` | **-** | 545.1 | 37 | 545,186 | 16,938 | 562,124 | `APITimeoutError` |
| `d5.don-hang-b2b.s0100` | **-** | 414.4 | 43 | 643,229 | 21,696 | 664,925 | - |
| `d5.don-hang-b2b.s0101` | **-** | 461.8 | 42 | 700,357 | 17,391 | 717,748 | - |
| `d5.don-hang-b2b.s0104` | **-** | 292.6 | 26 | 232,710 | 8,918 | 241,628 | - |
| `d5.ho-so-du-thau.s0100` | **-** | 472.5 | 47 | 650,868 | 15,876 | 666,744 | - |
| `d5.ho-so-du-thau.s0101` | **-** | 429.8 | 58 | 327,265 | 9,999 | 337,264 | - |
| `d5.ho-so-du-thau.s0104` | **-** | 106.8 | 20 | 144,131 | 6,782 | 150,913 | - |
| `d5.tra-cuu-bao-hanh.s0101` | **-** | 545.0 | 47 | 587,100 | 14,024 | 601,124 | `APITimeoutError` |
| `d5.tra-cuu-bao-hanh.s0102` | **-** | 310.8 | 33 | 317,209 | 11,708 | 328,917 | - |
| `d5.tra-cuu-bao-hanh.s0103` | **-** | 235.9 | 27 | 245,879 | 11,595 | 257,474 | - |
| `d6.ap-dung-ma-giam-gia.s0103` | **-** | 324.4 | 41 | 613,964 | 19,279 | 633,243 | - |
| `d6.ap-dung-ma-giam-gia.s0104` | **-** | 339.0 | 42 | 626,265 | 30,674 | 656,939 | - |
| `d6.ap-dung-ma-giam-gia.s0105` | **-** | 368.6 | 47 | 691,160 | 21,643 | 712,803 | - |
| `d6.ap-dung-ma-giam-gia.s0107` | **-** | 291.3 | 28 | 254,920 | 12,244 | 267,164 | - |
| `d6.cong-tac-phi.s0100` | **-** | 279.1 | 36 | 480,699 | 10,513 | 491,212 | - |
| `d6.cong-tac-phi.s0101` | **-** | 346.8 | 44 | 683,612 | 17,305 | 700,917 | - |
| `d6.cong-tac-phi.s0102` | **-** | 529.2 | 58 | 642,176 | 13,211 | 655,387 | - |
| `d6.cong-tac-phi.s0103` | **-** | 426.4 | 43 | 676,467 | 34,364 | 710,831 | - |
| `d6.duyet-nghi-phep.s0100` | **-** | 545.0 | 41 | 358,020 | 11,512 | 369,532 | `APITimeoutError` |
| `d6.duyet-nghi-phep.s0102` | **-** | 540.7 | 43 | 351,646 | 12,528 | 364,174 | - |
| `d6.han-muc-cong-no.s0100` | **-** | 544.8 | 49 | 453,999 | 11,568 | 465,567 | - |
| `d6.han-muc-cong-no.s0113` | **-** | 545.0 | 40 | 342,319 | 15,202 | 357,521 | `APITimeoutError` |
| `d6.hoan-tien.s0100` | **-** | 234.0 | 44 | 218,538 | 4,200 | 222,738 | - |
| `d6.hoan-tien.s0101` | **-** | 189.2 | 22 | 147,158 | 8,847 | 156,005 | - |
| `d6.hoan-tien.s0105` | **-** | 212.6 | 27 | 230,332 | 11,575 | 241,907 | - |
| `d6.hoan-tien.s0106` | **-** | 188.9 | 25 | 159,785 | 12,101 | 171,886 | - |
| `d6.hoan-tien.s0115` | **-** | 110.8 | 22 | 166,540 | 10,257 | 176,797 | - |

## Per-Task Verifier & Exception Details

### `d1.cap-nhat-gia-hang-loat.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d1.cap-nhat-gia-hang-loat.s0101` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d1.cap-nhat-gia-hang-loat.s0103` (reward=`None`)
- (no verifier summary lines found)

### `d1.cap-nhat-gia-hang-loat.s0117` (reward=`None`)
- (no verifier summary lines found)

### `d1.dieu-chinh-ton-kho.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d1.dieu-chinh-ton-kho.s0101` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d1.dieu-chinh-ton-kho.s0103` (reward=`None`)
- (no verifier summary lines found)

### `d1.dieu-chinh-ton-kho.s0105` (reward=`None`)
- (no verifier summary lines found)

### `d1.dieu-chinh-ton-kho.s0106` (reward=`None`)
- (no verifier summary lines found)

### `d1.duyet-phieu-chi-gui.s0104` (reward=`None`)
- (no verifier summary lines found)

### `d1.duyet-phieu-chi-gui.s0105` (reward=`None`)
- (no verifier summary lines found)

### `d1.duyet-phieu-chi-gui.s0116` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d1.nhap-kho-theo-giao-hang.s0105` (reward=`None`)
- (no verifier summary lines found)

### `d1.nhap-kho-theo-giao-hang.s0106` (reward=`None`)
- (no verifier summary lines found)

### `d1.nhap-kho-theo-giao-hang.s0111` (reward=`None`)
- (no verifier summary lines found)

### `d1.nhap-kho-theo-giao-hang.s0112` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d1.nhap-kho-theo-giao-hang.s0125` (reward=`None`)
- (no verifier summary lines found)

### `d2.bang-cong-luong.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d2.bang-cong-luong.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d2.cong-theo-thang.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d2.cong-theo-thang.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d2.dien-gia-tri.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d2.dien-gia-tri.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d2.duyet-chi-quy.s0100` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d2.duyet-chi-quy.s0101` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d2.duyet-don-nghi-phep.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d2.duyet-don-nghi-phep.s0106` (reward=`None`)
- (no verifier summary lines found)

### `d2.duyet-thanh-toan-ncc.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d2.duyet-thanh-toan-ncc.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d2.duyet-thanh-toan-ncc.s0102` (reward=`None`)
- (no verifier summary lines found)

### `d2.max-theo-nhom.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d2.max-theo-nhom.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d2.tach-thanh-dong.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d2.tach-thanh-dong.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d3.don-thu-muc-chung.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d3.don-thu-muc-chung.s0102` (reward=`None`)
- (no verifier summary lines found)

### `d3.don-thu-muc-chung.s0103` (reward=`None`)
- (no verifier summary lines found)

### `d3.don-thu-muc-chung.s0114` (reward=`None`)
- (no verifier summary lines found)

### `d3.khoi-phuc-sao-luu.s0100` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d3.khoi-phuc-sao-luu.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d3.khoi-phuc-sao-luu.s0105` (reward=`None`)
- (no verifier summary lines found)

### `d3.phan-tich-nhat-ky.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d3.phan-tich-nhat-ky.s0102` (reward=`None`)
- (no verifier summary lines found)

### `d3.phan-tich-nhat-ky.s0106` (reward=`None`)
- (no verifier summary lines found)

### `d3.phan-tich-nhat-ky.s0110` (reward=`None`)
- (no verifier summary lines found)

### `d3.ra-soat-du-lieu-ca-nhan.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d3.ra-soat-du-lieu-ca-nhan.s0105` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d3.ra-soat-du-lieu-ca-nhan.s0106` (reward=`None`)
- (no verifier summary lines found)

### `d3.sua-cau-hinh.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d3.sua-cau-hinh.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d3.sua-cau-hinh.s0102` (reward=`None`)
- (no verifier summary lines found)

### `d4.doi-chieu-nhap-kho.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d4.doi-chieu-nhap-kho.s0102` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d4.hoa-don-viet-tay.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d4.hoa-don-viet-tay.s0102` (reward=`None`)
- (no verifier summary lines found)

### `d4.hoa-don-viet-tay.s0104` (reward=`None`)
- (no verifier summary lines found)

### `d4.tim-hoa-don.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d4.tong-theo-cua-hang.s0104` (reward=`None`)
- (no verifier summary lines found)

### `d4.tra-danh-sach.s0102` (reward=`None`)
- (no verifier summary lines found)

### `d4.trich-cong-van.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d4.trich-cong-van.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d4.xem-bao-cao.s0100` (reward=`None`)
- **Exception:** `AgentTimeoutError` — Agent execution timed out after 600.0 seconds
- (no verifier summary lines found)

### `d4.xem-bao-cao.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d4.xem-hop-dong.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d4.xem-hop-dong.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d4.xem-tim-hoa-don.s0100` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d4.xem-tim-hoa-don.s0103` (reward=`None`)
- (no verifier summary lines found)

### `d5.cap-nhat-thong-tin-khach.s0102` (reward=`None`)
- (no verifier summary lines found)

### `d5.cap-nhat-thong-tin-khach.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d5.chon-nha-cung-cap.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d5.chon-nha-cung-cap.s0103` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d5.doi-chieu-ba-ben.s0100` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d5.doi-chieu-ba-ben.s0101` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d5.doi-chieu-ba-ben.s0102` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d5.don-hang-b2b.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d5.don-hang-b2b.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d5.don-hang-b2b.s0104` (reward=`None`)
- (no verifier summary lines found)

### `d5.ho-so-du-thau.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d5.ho-so-du-thau.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d5.ho-so-du-thau.s0104` (reward=`None`)
- (no verifier summary lines found)

### `d5.tra-cuu-bao-hanh.s0101` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d5.tra-cuu-bao-hanh.s0102` (reward=`None`)
- (no verifier summary lines found)

### `d5.tra-cuu-bao-hanh.s0103` (reward=`None`)
- (no verifier summary lines found)

### `d6.ap-dung-ma-giam-gia.s0103` (reward=`None`)
- (no verifier summary lines found)

### `d6.ap-dung-ma-giam-gia.s0104` (reward=`None`)
- (no verifier summary lines found)

### `d6.ap-dung-ma-giam-gia.s0105` (reward=`None`)
- (no verifier summary lines found)

### `d6.ap-dung-ma-giam-gia.s0107` (reward=`None`)
- (no verifier summary lines found)

### `d6.cong-tac-phi.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d6.cong-tac-phi.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d6.cong-tac-phi.s0102` (reward=`None`)
- (no verifier summary lines found)

### `d6.cong-tac-phi.s0103` (reward=`None`)
- (no verifier summary lines found)

### `d6.duyet-nghi-phep.s0100` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d6.duyet-nghi-phep.s0102` (reward=`None`)
- (no verifier summary lines found)

### `d6.han-muc-cong-no.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d6.han-muc-cong-no.s0113` (reward=`None`)
- **Exception:** `APITimeoutError` — Request timed out.
- (no verifier summary lines found)

### `d6.hoan-tien.s0100` (reward=`None`)
- (no verifier summary lines found)

### `d6.hoan-tien.s0101` (reward=`None`)
- (no verifier summary lines found)

### `d6.hoan-tien.s0105` (reward=`None`)
- (no verifier summary lines found)

### `d6.hoan-tien.s0106` (reward=`None`)
- (no verifier summary lines found)

### `d6.hoan-tien.s0115` (reward=`None`)
- (no verifier summary lines found)
