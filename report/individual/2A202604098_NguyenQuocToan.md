# Báo cáo Day 24 · Track 3 · Nguyễn Quốc Toàn · 2A202604098

Fork: https://github.com/nguyenquoctoan0310/K5-L3B-Track3-Day24-NguyenQuocToan-2A202604098-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: commit "Du doan thi nghiem" (xem `git log -- report/individual/2A202604098_NguyenQuocToan.md`)

Cơ sở dự đoán:

- Hai lần chạy `dev` (fault 0) cho `requests = 407` trên 100 case, tức khoảng 4 lời gọi mỗi case.
- Server tiêm lỗi `503 ... try again` độc lập cho mỗi lời gọi, với xác suất `F` (`server.py`,
  `random() < fault_rate`, không cố định seed).
- `ResilientGateway` coi 503 là `transient` và thử tối đa `max_attempts = 3` lần, nghĩa là retry
  tối đa 2 lần mỗi request, có backoff 0,5 s rồi 1 s.
- Với một request: kỳ vọng số retry = `F + F²`; xác suất hỏng hẳn (cả 3 lần đều lỗi) = `F³`.
- `solve_case` dùng `gateway.call`, nên một request hỏng hẳn sẽ raise `GatewayError` và CLI ghi
  fallback cho **cả case**.
- Kỳ vọng `server_calls ≈ requests × (1 + F + F²)`.

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Không có lỗi tiêm, nên mọi request thành công ngay lần đầu; `server_calls = requests = 407`, như 2 lần chạy `dev`. |
| `fault=0.05` | ≈ 21 (khoảng 12–32) | 0 | 407 × (0,05 + 0,0025) ≈ 21,4 retry. Xác suất một request hỏng hẳn là 0,05³ = 1,25·10⁻⁴, nên kỳ vọng chỉ 0,05 request hỏng trên 407: retry che được hết. `server_calls ≈ 428`. |
| `fault=0.2` | ≈ 98 (khoảng 80–115) | ≈ 3 (khoảng 1–6) | 407 × (0,2 + 0,04) ≈ 97,7 retry. Xác suất hỏng hẳn là 0,2³ = 0,008, nên kỳ vọng ≈ 3,3 request hỏng, mỗi request hỏng làm 1 case fallback. `requests` giảm nhẹ (≈ 400) vì case fallback dừng sớm, còn `server_calls ≈ 500`. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
