# Báo cáo Day 24 · Track 3 · Nguyễn Quốc Toàn · 2A202604098

Fork: https://github.com/nguyenquoctoan0310/K5-L3B-Track3-Day24-NguyenQuocToan-2A202604098-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `2772748` ("Du doan thi nghiem", commit trước lần chạy `fault=0` đầu tiên lúc
2026-12-11T07:19:17Z trong `results/runs.csv`)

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

| Điều kiện | Dự đoán `retries` | Đo được | Dự đoán `fallback_cases` | Đo được |
|---|---|---|---|---|
| `fault=0` | 0 | 0 | 0 | 0 |
| `fault=0.05` | ≈ 21 (12–32) | 32 | 0 | 0 |
| `fault=0.2` | ≈ 98 (80–115) | 95 | ≈ 3 (1–6) | 4 |

- `fault=0`: khớp hoàn toàn (`requests = server_calls = 407`, 0 retry).
- `fault=0.2`: khớp trong khoảng dự đoán.
  - 95 retry so với kỳ vọng 97,7.
  - 4 fallback so với kỳ vọng 3,3.
  - `requests` giảm từ 407 xuống 402, `server_calls` = 497 (dự đoán ≈ 500), đúng như dự đoán.
- `fault=0.05`: lệch nhiều nhất. Đo được 32 retry, nằm ở mép trên khoảng dự đoán, cao hơn kỳ vọng
  21,4 khoảng 50%.
  - Cơ chế không sai: số lỗi tiêm theo phân phối nhị thức, nên với chỉ ≈ 428 lời gọi, độ lệch
    chuẩn của số lỗi là √(428·0,05·0,95) ≈ 4,5. 32 retry tương ứng 32 lời gọi bị 503 (không request
    nào hỏng hẳn), cao hơn kỳ vọng ≈ 2,3 độ lệch chuẩn.
  - Nói cách khác, dự đoán trung bình đúng cơ chế nhưng khoảng 12–32 hơi hẹp cho một lần chạy duy
    nhất: server không cố định seed nên mỗi lần chạy ra số khác.
  - Lẽ ra nên dự đoán khoảng theo ±3 độ lệch chuẩn (≈ 8–35).

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `ebd03f289f19` | 407 | 407 | 0 | 0 | 0 |
| `fault=0.05` | `ebd03f289f19` | 407 | 439 | 32 | 0 | 0 |
| `fault=0.2` | `ebd03f289f19` | 402 | 497 | 95 | 4 | 4 |

Cả 3 lần chạy dùng cùng một code (`workflow_sha = ebd03f289f19`), cùng 100 case. Sau thí nghiệm,
lần chạy `final` (server fault-rate 0, cùng `workflow_sha`) cho 407 / 407 / 0 retry / 0 fallback;
`outputs/` được chấm là của lần chạy này.

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?**
  - Ở `fault=0.05`: 32 lời gọi bị 503, cả 32 đều được retry cứu, nên `failures = 0` và
    `fallback_cases = 0`. Retry che 100% lỗi.
  - Ở `fault=0.2`: 95 retry cứu được hầu hết các lời gọi lỗi, nhưng 4 request bị 503 cả 3 lần
    (`failures = {"transient": 4}`) và thành 4 case fallback.
  - Vậy fallback bắt đầu xuất hiện ở khoảng `fault=0.2`. Với `max_attempts = 3`, xác suất một request
    hỏng hẳn là `F³`: 1,25·10⁻⁴ ở F = 0,05 (kỳ vọng 0,05 case trên ≈ 407 request), nhưng 0,008 ở
    F = 0,2 (kỳ vọng 3,3 case).
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?**
  - `requests` đếm lời gọi logic của agent; `server_calls` đếm mọi lần thử thực sự tới server, kể cả
    lần retry. Vì thế `server_calls = requests + retries`.
  - Ở `fault=0.05`: 439 = 407 + 32, lớn hơn 7,9%.
  - Ở `fault=0.2`: 497 = 402 + 95, lớn hơn 23,6%, gần với kỳ vọng `F + F²` = 24%.
  - Ở `fault=0`: hai số bằng nhau (407 = 407).
  - `cache_hits = 0` ở mọi điều kiện, vì workflow không gọi lặp cùng `(case_id, tool, args)` trong
    một case. Idempotency không làm giảm `requests` ở đây, nhưng nó bảo đảm retry không tạo
    evidence trùng.
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?**

  | Case | Request hỏng hẳn | Kết luận lúc fallback | Kết luận ở lần chạy `final` |
  |---|---|---|---|
  | `L3A_MOCK_041` | `get_shipment` | `insufficient_evidence` | `unsupported_claim` |
  | `L3A_MOCK_044` | `get_policy` | `insufficient_evidence` | `payment_mismatch`, hoàn 6,29 BRL |
  | `L3A_MOCK_056` | `get_order_items` | `insufficient_evidence` | `refund_pending` |
  | `L3A_MOCK_071` | `get_order_items` | `insufficient_evidence` | `late_delivery_seller`, hoàn 8,32 BRL |

  - Lúc fallback, CLI ghi cho cả 4 case: `insufficient_evidence`, `needs_investigation`,
    confidence 0,2, hoàn 0 BRL, `ESCALATE_TO_MANUAL_REVIEW`.
  - Hệ thống không đoán, nhưng cả 4 kết luận đều sai so với kết luận khi đủ evidence.
  - Hai case khách đáng được hoàn tiền (044 và 071, tổng 14,61 BRL) bị chuyển sang người duyệt thay
    vì được xử lý.
  - Chi phí của độ bền ở đây là độ đầy đủ, không phải độ đúng: không có kết luận sai nào có tiền đi
    kèm.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Trên 11 kịch bản: hệ naive crash ở 8 kịch bản. Hệ resilient không crash kịch bản nào: 7 kịch bản
`OK`, 4 kịch bản `FALLBACK` về `insufficient_evidence` hoặc rule.

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- **`server_503_twice` (crash).** Hệ naive gọi `get_order` 1 lần, nhận 503 và crash cả case
  (`RuntimeError`). Hệ resilient sửa như sau:
  - `classify()` thấy marker `"503"` / `"try again"` nên xếp lỗi là `ErrorKind.TRANSIENT`.
  - `_call_with_retry()` thử lại tối đa `max_attempts = 3` lần, có backoff mũ và jitter
    (`RetryPolicy.delay`: 0,5 s rồi 1 s, ±25%).
  - Kết quả: 4 lời gọi, 2 retry, case `OK`.
  - Đây chính là đường đi đã thấy ở `fault=0.2`: 503 → `TRANSIENT` → retry. Nếu cả 3 lần đều lỗi,
    `GatewayError` lên tới CLI → `insufficient_evidence_output` (fallback).
- **`duplicate_calls` (gọi trùng).** Hệ naive gửi 5 lời gọi tới server cho cùng một request logic;
  hệ resilient chỉ gửi 2 (`dedup = 3`). Cơ chế:
  - `idempotency_key(case_id, tool, args)`.
  - Cache `_results`: gọi lại thì `cache_hits`, không gọi server.
  - `_inflight`: các lời gọi trùng đang chạy song song cùng chờ một future (`inflight_joins`).
  - Nhờ đó evidence không bị nhân bản, `evidence_ref` ổn định.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

Ref dưới đây là của lần chạy `final` (cũng là ref trong `submission.zip`).

### 3.1 Một case `insufficient_evidence`

**`L3A_MOCK_007`.** Khách nói: "I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard
back. What happened?". Case không có `customer_id`.

- **Agent và tool:** coordinator giao `LOOKUP_ORDER` (claim topic `unknown`) cho order-agent.
  order-agent gọi `get_order` và nhận `ev_MOCK_VtIDGFPRuIKDR54A7ykTfbi6JHVsK62v` với `data.found=false`,
  warning "entity not found in source system".
- **Handoff:** `ORDER_NOT_FOUND`. Coordinator dừng ở đây, không gọi payment hay shipment, vì không
  có đơn thì không có id hợp lệ nào để tra tiếp.
- **Kết luận:**
  - `primary_issue = insufficient_evidence`, `case_status = needs_investigation`, confidence 0,3.
  - Hoàn 0 BRL; bên chịu `unknown`.
  - Hành động: `REQUEST_ORDER_DETAILS_FROM_CUSTOMER`, `ESCALATE_TO_MANUAL_REVIEW`.
  - Output trích duy nhất ref `found=false` ở trên. Verifier: `PASS`.
- **Vì sao không phải `unsupported_claim`:** `unsupported_claim` cần evidence **có** dữ liệu nói
  ngược lời khách, ví dụ có đơn và đơn giao đúng hạn. Ở đây evidence chỉ chứng minh hệ thống không
  có bản ghi đơn đó.
  - Khách có thể gõ sai mã đơn, hoặc đơn nằm ở hệ thống khác, nên không đủ cơ sở để bác lời khách.
  - Cũng không đủ cơ sở để hoàn tiền: không có capture nào để hoàn.
  - Ref `found=false` là bằng chứng của sự vắng mặt, có trong audit, nên kết luận "thiếu evidence"
    vẫn có provenance.

### 3.2 Một case có `data_conflicts`

**`L3A_MOCK_021`.** Khách nói: "Order be8e82214fcaada34c6b645f54e20737 arrived 22 days late. I want
compensation." (claim topic `late`).

- **order-agent:**
  - `get_order` (`ev_MOCK_y9jHcVR684X3eSQDMf60aR7VFAva0-FH`): `delivered`,
    `order_estimated_delivery_date = 2017-12-18`, `order_delivered_customer_date = 2018-01-08 17:35:24`.
  - `get_order_items` (`ev_MOCK_Vyv0GIJPwvWMLy2osu3D8ytZDDhd99qR`): 1 item,
    `shipping_limit_date = 2017-12-04 03:31:44`, `freight_value = 14.10`.
- **shipment-agent:** `get_shipment` (`ev_MOCK_fWQUAbvylBrNFmClvYWSOwdAinqwHokN`):
  `delivered_at = 2018-01-09 19:35:24`, `handed_to_carrier_at = 2017-11-29 18:59:01`, carrier
  `carrier_loggi`.
  - Hai nguồn lệch nhau về ngày giao (01-08 so với 01-09), nên handoff `SOURCE_CONFLICT_FOUND`.
- **policy-agent:**
  - `get_policy(data_sources)` (`ev_MOCK_jY_x31ZBOpyDPOKEVrnZ8q8N6saF-OzW`): "Carrier tracking
    (shipment) is authoritative over the order record" → chọn `shipment.delivered_at`.
  - `data_conflicts`: `field = delivered_at`, sources `order.order_delivered_customer_date` và
    `shipment.delivered_at`, `resolution_code = CARRIER_TRACKING_AUTHORITATIVE`.
- **Suy luận:**
  - Theo ngày lịch, giao 2018-01-09 sau hạn 2017-12-18 là trễ 22 ngày, khớp đúng lời khách. Nếu
    dùng nguồn order sẽ ra 21 ngày.
  - Bàn giao 2017-11-29 18:59, trước hạn bàn giao 2017-12-04 03:31, nên seller đúng hạn và lỗi thuộc
    hãng vận chuyển.
  - `get_policy(late_delivery)` (`ev_MOCK_hZyA94sMsOQV2tnxMc0Tu0DI73DqTJtl`): hoàn toàn bộ
    `freight_value`.
- **Kết luận:**
  - `late_delivery_logistics`, `action_required`, confidence 0,87 (0,92 trừ 0,05 vì có xung đột).
  - Hoàn 14,10 BRL (`LATE_DELIVERY_FREIGHT_REFUND`, entity là order_id).
  - Bên chịu `logistics_provider / carrier_loggi`. Verifier: `PASS`.
- **Nhận xét:** ở case này, và ở cả 6 case có xung đột (021, 022, 046, 063, 092, 094; tất cả đều
  lệch `delivered_at`, nguồn shipment muộn hơn order 1–2 ngày), chọn nguồn nào thì đơn vẫn trễ, nên xung đột không đổi `primary_issue`. Nó chỉ đổi số ngày
  trễ. Dù vậy, xung đột vẫn được ghi lại và vẫn hạ confidence, vì một kết luận dựa trên hai nguồn
  lệch nhau thì kém chắc chắn hơn.

### 3.3 Một case bạn làm sai hoặc không chắc

**`L3A_MOCK_004`.** Khách nói: "My order cdcdab9c657011a188471120c6c6accf was canceled and I still
haven't received my refund."

- **Evidence:**
  - `get_order` (`ev_MOCK_bS9ep990Bndl1tDCNO2v1CG7TebYyqL7`): `canceled`.
  - `get_refunds` (`ev_MOCK_iWu93Td8XPZnmYCUL0kcj5KxKIqFCIiJ`): một refund 276,48 BRL, `pending`,
    `expected_by = 2017-10-02 20:50:12`. Case nhận ngày 2017-09-24, nên còn trong hạn.
  - `get_policy(refund_sla)` (`ev_MOCK_tfML1sV4_L9d8QSPX_Kp2F91k6TCcRXd`): "No new refund; inform
    the customer of the expected date."
- **Kết luận của tôi:** `refund_pending`, `case_status = no_action`, confidence 0,9, hoàn 0, bên
  chịu `platform`, hành động `INFORM_CUSTOMER_EXPECTED_REFUND_DATE`.
- **Không chắc ở đâu:**
  1. **`primary_issue`.** Đơn bị huỷ và tiền đã capture: nếu chỉ nhìn order + payment thì đây là
     `canceled_order_paid`, hoàn 276,48. Tôi ưu tiên `refund_pending` vì refund đã được tạo; hoàn
     thêm lần nữa sẽ thành hoàn đôi. Nhưng đây là lựa chọn thứ tự luật của tôi, đề không nói rõ.
  2. **`case_status`.** Policy yêu cầu "inform the customer", tức vẫn có một hành động. Có thể
     scorer mong `action_required` dù không hoàn tiền. Tôi chọn `no_action` vì không có thao tác tài
     chính nào, và để thoả bất biến "no_action ⇒ không có tiền hoàn".
  3. **Bên chịu trách nhiệm.** Tôi để `platform`, nhưng thật ra chưa ai có lỗi, vì refund còn trong
     hạn. Một danh sách rỗng hoặc `payment_provider` cũng có lý.
- **Sẽ sửa thế nào:**
  - So với đáp án/scorer, chọn một quy ước rồi áp thống nhất cho cả 9 case `refund_pending`.
  - Thêm bất biến cho verifier: `refund_pending` không được có tiền hoàn mới.
  - Nếu một refund `pending` đã quá `expected_by`, code hiện để `needs_investigation` với confidence
    0,5. Không case nào rơi vào nhánh này, nên nhánh này chưa được kiểm chứng.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Mỗi tình huống bổ sung khá "sạch". Trong 100 case: mọi refund `pending` đều còn trong hạn SLA; 6 xung đột nguồn đều chỉ lệch `delivered_at` 1–2 ngày và không đổi kết luận; trùng capture luôn cùng `authorization_id` và cùng số tiền. Vì vậy nhánh "pending quá hạn", xung đột làm đổi kết luận và trùng một phần chưa từng được chạy. Việc phân bố kết quả đều (9–10 case mỗi loại) chỉ chứng tỏ bộ luật khớp với cách bộ case được sinh, chưa chứng tỏ nó đúng trên dữ liệu vận hành thật. |
| Lời khiếu nại sinh từ mẫu câu | Chỉ có 18 mẫu câu tiếng Anh, nên 4 regex trong `read_claim()` phân loại đúng hướng điều tra cho cả 100 case. Với tin nhắn thật (tiếng Bồ Đào Nha, nhiều vấn đề trong một tin, không nêu mã đơn), regex sẽ chọn sai nhánh: ví dụ "chưa nhận được tiền hoàn của đơn giao trễ" khớp `late` trước `refund`. Hệ thống dựa vào evidence để quyết định nên sai claim ít khi sinh kết luận sai, nhưng có thể bỏ sót vấn đề thứ hai trong cùng tin nhắn. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi tiêm độc lập cho từng lời gọi, không có độ trễ mạng, nên retry 3 lần che hết lỗi ở `fault=0.05` (32 retry, 0 fallback) và chỉ để lọt 4/100 case ở `fault=0.2`. Lỗi thật thường đến theo cụm (một dịch vụ sập vài phút). Khi đó cả 3 lần thử, chỉ cách nhau 0,5 s rồi 1 s, đều rơi vào lúc sập, và tỉ lệ fallback sẽ cao hơn nhiều so với `F³`. Con số "retry che được tới 5%" không chuyển thẳng sang hệ thật. |
| Chấm bằng scorer so với đáp án có sẵn | Các lựa chọn không được đề nêu rõ (bên chịu trách nhiệm cho đơn huỷ là `platform`, `refund_pending` là `no_action`, `cause_code` và mã hành động tự đặt; xem 3.3) có thể bị chấm lệch dù logic nghiệp vụ hợp lý. Ngược lại, điểm scorer cao không có nghĩa nhân viên CSKH sẽ đồng ý với cách xử lý, ví dụ trả lời khách thế nào khi lời khách là `unsupported_claim`. |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

- **AI:** Claude Code (model Claude Opus 5.5) trong VS Code, cho các phần:
  - cài đặt môi trường và tải dữ liệu (Bước 0);
  - viết script khảo sát evidence của 100 case **qua MCP** (không đọc `world.json`) để rút ra luật;
  - viết `solve_case` trong `workflow.py` và `ARCHITECTURE.md`;
  - chạy thí nghiệm, soạn báo cáo này;
  - viết hai bài bonus trong `advanced/` (server MCP Apps, host demo, backend và frontend AG-UI,
    16 test), chạy demo và chụp ảnh bằng Playwright + Edge.

  Tôi đã đọc lại và kiểm tra:
  - các con số đối chiếu với `results/runs.csv` và `outputs/`;
  - phép tính trong 3 case ở mục 3;
  - các dự đoán ở mục 0, được commit trước lần chạy `fault=...` đầu tiên.
- **Tài liệu:** README, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md`,
  `RUBRIC.md`, `CHECKPOINTS.md`, `contracts/schemas/l3a-output-v2.schema.json`, nội dung 5
  `get_policy`, và mã `resilience.py`, `evidence_mock/server.py` (để hiểu cơ chế tiêm lỗi).
- **Người đã trao đổi:** không có.

## 6. Bonus (nếu làm)

Làm cả hai bài. Code trong [`advanced/`](../../advanced/README.md) (README có cách chạy). Không sửa
`workflow.py`.

```sh
pytest -q advanced/tests    # 16 passed: 10 MCP Apps (client in-process), 6 AG-UI
```

### 6.1 Bài 1 · MCP Apps: `advanced/case_review/`

- **Server `case-review`:** `MCPServer` cùng extension `Apps` của `mcp` 2.3. Server chỉ đọc
  `outputs/` và `traces/trace.jsonl`; chỗ ghi duy nhất là `review/flags.jsonl`.
- **Các tool:**
  - `review_case(case_id)` gắn `ui://case-review/review.html` (MIME `text/html;profile=mcp-app`),
    trả `structuredContent` kèm `content` text cho host không hỗ trợ Apps.
  - `flag_case(case_id, reason_code)` có `visibility=["app"]`, idempotent.
  - `list_cases()` và `list_flagged()` cho model.
- **Tiêu chí, đối chiếu với test (`advanced/tests/test_case_review.py`):**

  | Tiêu chí | Test |
  |---|---|
  | `_meta.ui.resourceUri` / `visibility=["app"]` | `test_tools_carry_ui_meta` |
  | `read_resource` trả HTML đúng MIME, tự chứa, không `innerHTML` | `test_ui_resource_is_mcp_app_html` |
  | Phát hiện ref không có `tool_result_consumed` (ref chỉ được dùng ở trace của case **khác** vẫn tính là `unlinked`) | `test_review_case_detects_unlinked_ref` |
  | Từ chối `../secrets`, `..\secrets`, chữ thường… | `test_path_traversal_rejected` (5 tham số) |
  | Flag hai lần cùng `(case_id, reason_code)` chỉ ra 1 dòng; `outputs/` không đổi | `test_flag_case_is_idempotent_and_leaves_outputs` |

- **Kết quả trên dữ liệu thật:** chạy `review_case` cho cả 100 output, số ref `unlinked` = 0, vì
  `fetch()` trong workflow luôn ghi `tool_result_consumed` cho mỗi ref nó nhận.
- **Demo:**
  - Host dùng là [`dev_host`](../../advanced/case_review/dev_host.py), một host tối giản tôi tự
    viết theo đúng giao thức trong đề, **không phải** `basic-host` của ext-apps. Nó dùng iframe
    `sandbox="allow-scripts"`, trả lời `ui/initialize`, gửi `tool-input`/`tool-result`, proxy
    `tools/call`, đổi kích thước theo `size-changed`, và chặn phía model gọi `flag_case`.
  - Đã duyệt 3 case (021 có xung đột, 007 `insufficient_evidence`, 004 `refund_pending`) và đánh
    dấu 004 là `NEEDS_HUMAN_APPROVAL` (đúng case tôi không chắc ở mục 3.3).
  - Ảnh chụp bằng Edge qua Playwright (`advanced/demo/capture_mcp_apps.py`).

![MCP Apps: L3A_MOCK_021, có data_conflicts](img/mcp-apps-1-L3A_MOCK_021.png)
![MCP Apps: L3A_MOCK_007, insufficient_evidence](img/mcp-apps-2-L3A_MOCK_007.png)
![MCP Apps: L3A_MOCK_004, đã flag NEEDS_HUMAN_APPROVAL; log postMessage ở cuối](img/mcp-apps-3-L3A_MOCK_004.png)

- **Một lỗi gặp khi demo:** lúc đầu view báo `size-changed` theo
  `documentElement.scrollHeight`. Con số này lớn lên theo chính iframe, nên mỗi lần host nới
  iframe lại sinh ra một `size-changed` lớn hơn (vòng lặp). Tôi sửa bằng cách đo `<main>`.

Câu hỏi thảo luận:

1. **Vì sao tách server duyệt khỏi Evidence Gateway?**
   - Hai server có quyền khác nhau. Gateway cấp `evidence_ref` và ghi audit cho key của agent.
     Server duyệt chỉ đọc kết quả, và con người chỉ ghi flag.
   - Nếu gộp lại, UI duyệt sẽ có đường tạo evidence mới, hoặc sửa thứ đã được audit, và audit sẽ lẫn
     thao tác của người với của agent.
   - Tách riêng còn cho phép server duyệt chạy offline trên `outputs/` đã nộp.
2. **Khi nào nên để người duyệt trước khi hoàn tiền?** Theo dữ liệu của bài, nên cần người duyệt khi
   có ít nhất một trong các điều kiện sau:
   - `confidence` < 0,9 (ở đây là các case có `data_conflicts` với 0,87, và mọi
     `needs_investigation`);
   - số tiền hoàn lớn, ví dụ trên 300 BRL (047 hoàn 517,64; 083 hoàn 516,10);
   - có `data_conflicts`;
   - verifier đã hạ cấp kết luận;
   - case là fallback.
   - Các case `refund_failed` cũng nên có người duyệt, vì lệnh hoàn lại đi ra hệ thống thanh toán bên
     ngoài.
3. **Dữ liệu nào không được đi qua `postMessage`?**
   - `MCP_API_KEY` hay bất kỳ token, `.env` nào.
   - Prompt và chain-of-thought.
   - Toàn bộ `data` của evidence (dữ liệu khách: `customer_id`, lời khiếu nại).
   - View chỉ nhận `structuredContent` đã tóm tắt; mọi lời gọi tool đều qua host, nên host có thể
     chặn.

### 6.2 Bài 2 · AG-UI: `advanced/agui/`

- **Ba lớp quan sát bọc quanh `solve_case`, không sửa code workflow:**
  - `ObservingSource` nằm **dưới** `ResilientGateway`, nên thấy từng lần thử lỗi:
    `CUSTOM tool_attempt_failed` và `STATE_DELTA /failed_attempts`.
  - `ObservingGateway` nằm **trên**, biến mỗi lời gọi logic thành `TOOL_CALL_START → ARGS → END →
    RESULT`. `RESULT` chỉ mang `{evidence_ref, domain, found}`.
  - `ObservingTrace` vẫn ghi trace (vào file riêng `traces/agui-trace.jsonl`), đồng thời phát
    `STEP_STARTED/FINISHED` và `STATE_DELTA add /timeline/-`.
- **Backend:** Starlette + SSE. **Frontend:** HTML thuần, tự parse SSE và tự áp JSON Patch. Chat trả
  lời bằng luật, chỉ từ output đã lưu theo `threadId`.
- **Tiêu chí, đối chiếu với test (`advanced/tests/test_agui.py`):**

  | Tiêu chí | Test |
  |---|---|
  | Thứ tự: `RUN_STARTED` đầu; đúng một `RUN_FINISHED`/`RUN_ERROR` ở cuối; `TEXT_MESSAGE` cùng `messageId`; mỗi `toolCallId` đủ START, ARGS, END, RESULT; `STEP_*` khớp `stepName` | `test_investigation_stream_respects_ordering_rules` |
  | `STATE_SNAPSHOT` + mọi `STATE_DELTA` → `status="done"`, `output.case_id` đúng, timeline đủ `task_assigned`, `tool_result_consumed`, `handoff`, `verification_completed`, `case_finalized` | `test_snapshot_plus_deltas_rebuild_final_state` |
  | Câu hỏi tiếp trong cùng `threadId` được trả lời từ output ("Hoàn bao nhiêu?" → 56.47); thread khác thì không | `test_follow_up_question_answered_from_output` |
  | Solver ném `NotImplementedError` → stream kết thúc bằng `RUN_ERROR` | `test_solver_error_ends_with_run_error` |
  | 503 ở lần thử đầu của `get_order`, `get_payments` → retry, vẫn `RUN_FINISHED` | `test_transient_fault_is_retried_and_run_completes` |

- **Một chi tiết thiết kế:** shipment-agent có thể `handoff` hai lần (`SOURCE_CONFLICT_FOUND` rồi
  `LATE_*`). Nếu mỗi handoff đều sinh `STEP_FINISHED` thì sẽ vỡ quy tắc khớp step. Vì vậy chỉ
  handoff đầu tiên đóng step; các handoff sau chỉ hiện trong timeline.
- **Demo:** mock-server chạy `--fault-rate 0.05`.
  - Script `advanced/demo/capture_agui.py` chạy lần lượt các case tới khi thấy retry. 021 và 022
    không có lần thử nào lỗi.
  - **L3A_MOCK_046 có 3 lần thử lỗi:** `get_order` retry 1 lần, `get_policy(data_sources)` retry 2
    lần. Run vẫn `done`: `late_delivery_seller`, hoàn 18,23 BRL.
  - Sau đó hỏi 4 câu trong khung chat.

![AG-UI: timeline L3A_MOCK_046 ở fault 0.05, cột retry](img/agui-1-timeline.png)
![AG-UI: chat trả lời từ output](img/agui-2-chat.png)

Câu hỏi thảo luận:

1. **Vì sao `TOOL_CALL_RESULT` chỉ mang tóm tắt?**
   - Frontend chỉ cần biết bằng chứng nào đã có (ref, domain, found) để hiển thị tiến trình.
   - `data` chứa dữ liệu khách (id khách, thanh toán, địa chỉ giao), nên đẩy lên trình duyệt là lộ
     dữ liệu không cần thiết.
   - Kích thước stream cũng nhỏ đi.
   - Ai cần chi tiết thì tra theo `evidence_ref` trong audit, nơi có kiểm soát quyền.
2. **`STATE_SNAPSHOT` so với `STATE_DELTA`:**
   - Gửi snapshot khi bắt đầu run, khi client kết nối lại hoặc mất một delta, khi cấu trúc state đổi
     lớn, hoặc khi chuỗi delta đã dài tới mức áp lại tốn hơn gửi nguyên state.
   - Ngoài các lúc đó thì gửi delta: timeline chỉ thêm phần tử, nên `add /timeline/-` rẻ và giữ đúng
     thứ tự.
3. **Người dùng đóng tab giữa chừng thì sao?**
   - Generator SSE bị huỷ. Khối `finally` trong `investigate()` gọi `task.cancel()`, nên lần điều tra
     dừng, không gọi thêm MCP.
   - Evidence đã lấy vẫn nằm trong audit; trace demo dừng ở sự kiện cuối, không có `case_finalized`.
   - Nếu muốn cho phép xem tiếp, cần lưu run theo `runId` và stream lại bằng snapshot khi client quay
     lại. Bản hiện tại chọn huỷ, để không tốn lời gọi tới gateway.
