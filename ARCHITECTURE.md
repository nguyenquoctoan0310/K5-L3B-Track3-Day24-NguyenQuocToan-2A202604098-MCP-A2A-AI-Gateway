# Architecture Record · Day 24 · Track 3

Thiết kế của `solve_case` trong [src/student_agent/workflow.py](src/student_agent/workflow.py).
Tài liệu chỉ mô tả các quyết định kiểm chứng được qua code, output và trace; không có prompt hay
chain-of-thought (hệ thống không dùng LLM).

## 1. System overview

```text
inputs/<case_id>.json
   │  (CLI ghi case_received)
   ▼
Coordinator ── read_claim(): regex → claim_topic ∈ {refund, payment, late, not_received, unknown}
   │            (chỉ dùng để CHỌN miền điều tra, không dùng làm sự thật)
   │
   ├─ task_assigned ─► order-agent ── get_order, get_order_items
   │                     └─ found=false ─► insufficient_evidence (trích ref found=false) ─► Verifier
   │
   ├─ order canceled/unavailable hoặc claim=refund
   │     ├─ task_assigned ─► refund-agent ── get_refunds
   │     │     └─ có refund ─► policy-agent(refund_sla) ─► refund_failed | refund_pending
   │     └─ không có refund ─► payment-agent ── get_payments
   │                               └─ policy-agent(refund) ─► canceled_order_paid | unavailable_order_paid
   │
   ├─ claim=late | not_received
   │     └─ task_assigned ─► shipment-agent ── get_shipment
   │           ├─ order vs shipment lệch ─► policy-agent(data_sources) ─► data_conflicts
   │           └─ policy-agent(late_delivery) ─► late_delivery_seller | late_delivery_logistics
   │                                              | unsupported_claim | insufficient_evidence
   │
   └─ còn lại (claim=payment/unknown)
         └─ task_assigned ─► payment-agent ── get_payments
               └─ policy-agent(payments) ─► duplicate_charge | payment_mismatch
                                             | valid_split_payment | unsupported_claim
   ▼
Verifier (không gọi tool) ── PASS hoặc hạ cấp ─► verification_completed
   ▼
outputs/<case_id>.json, traces/trace.jsonl  (CLI ghi case_finalized)

Mọi lời gọi tool: agent → ResilientGateway (idempotency, retry, timeout) → MCP server → audit.jsonl
```

Thứ tự ưu tiên nhánh có chủ đích: **trạng thái đơn/refund trong evidence đi trước lời khách**.
Ví dụ đơn `canceled` luôn được xét theo nhánh refund dù lời khách nói gì; đơn `delivered` mà khách
kêu "never received" được kiểm bằng shipment và có thể ra `unsupported_claim`.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | `case` (`case_id`, `referenced_order_ids`, `customer_message`, `received_at`) | Đọc claim bằng regex; giao việc; chọn nhánh theo evidence mà agent trả về; ghép output. **Không gọi tool.** | `task_assigned` (target, decision_code, attribute `claim_topic`); dict output theo `l3a-output-v2` |
| Order/item | `order_id` | `get_order`, `get_order_items`. Kiểm đơn có tồn tại; trả trạng thái, item, seller, `shipping_limit_date`, giá + phí ship | `handoff`: `ORDER_NOT_FOUND` / `ORDER_<STATUS>` |
| Payment | `order_id`, item đã lấy | `get_payments`. Lọc capture `status=captured`; tổng capture; so với Σ(price + freight); phát hiện trùng (cùng `authorization_id` **và** cùng số tiền, capture sau là bản trùng) | `handoff`: `DUPLICATE_CAPTURE` / `CAPTURED_ABOVE_ORDER_TOTAL` / `SPLIT_CAPTURES_RECONCILED` / `SINGLE_CAPTURE` / `NO_CAPTURE` |
| Shipment | `order_id`, order + item đã lấy | `get_shipment`. So nguồn order vs shipment; ngày giao (ngày lịch) so với ngày hẹn; `handed_to_carrier_at` so với `shipping_limit_date` muộn nhất (ngày **và** giờ) | `handoff`: `SOURCE_CONFLICT_FOUND` (nếu có), rồi `SHIPMENT_NOT_FOUND` / `NOT_DELIVERED` / `DELIVERED_ON_TIME` / `LATE_SELLER_HANDOVER` / `LATE_IN_TRANSIT` |
| Refund | `order_id` | `get_refunds`. Lấy yêu cầu hoàn mới nhất; trạng thái, `expected_by`, `failure_reason` | `handoff`: `NO_REFUND_RECORD` / `REFUND_<STATUS>` |
| Policy | `topic` | `get_policy(topic)` với `topic ∈ {refund, late_delivery, refund_sla, payments, data_sources}`; áp luật vào kết luận | `policy_decided` (decision_code + ref policy), `handoff` |
| Verifier | output nháp + tập ref đã nhận trong case | Kiểm bất biến (mục 6). **Không gọi tool.** | `verification_completed`: `PASS` hoặc `DOWNGRADED_<LÝ_DO>` |

Quyền gọi tool được cố định trong code: mỗi agent chỉ gọi tool của miền mình qua
`CaseContext.fetch(agent, tool, ...)`; actor ghi trong `tool_result_consumed` chính là agent gọi.
Coordinator và verifier không gọi tool nào. `get_seller`, `get_customer`, `get_product` không được
dùng vì không luật nào cần tới (seller_id đã có trong item).

## 3. Giao tiếp giữa các agent

- **Message envelope.** Các agent là hàm async cùng tiến trình, nhận chung một `CaseContext`
  (`case`, `gateway`, `trace`, `evidence: tool/topic → envelope`, `received_refs`). Coordinator
  truyền `order_id`; agent trả về một findings có kiểu (`PaymentFindings`, `ShipmentFindings`,
  bản ghi refund, `bool` order found). Không agent nào đọc lời khách ngoài coordinator.
- **Correlation.** Mọi lời gọi tool và mọi trace event mang `case_id` của case đang xử lý;
  `CaseContext` được tạo mới cho mỗi case nên evidence không đi xuyên case. CLI gọi
  `gateway.forget_case(case_id)` sau mỗi case.
- **Điều kiện handoff.**
  - order → coordinator: luôn, sau `get_order` (và `get_order_items` nếu đơn tồn tại).
  - Coordinator gọi refund-agent khi `order_status ∈ {canceled, unavailable}` hoặc claim là
    `refund`; gọi payment-agent khi chưa có refund cho đơn huỷ/hết hàng, hoặc khi claim là
    `payment`/`unknown`; gọi shipment-agent khi claim là `late`/`not_received`.
  - policy-agent được gọi đúng một lần cho topic quyết định kết luận, thêm `data_sources` khi có
    xung đột nguồn.
- **Timeout và vòng lặp.** Luồng là một DAG cố định, mỗi agent chạy tối đa một lần mỗi case, không
  có vòng lặp hay hỏi lại. Timeout mỗi lời gọi tool là `call_timeout = 60 s`, tối đa 3 lần thử
  (`resilience.py`).
- **Trace.** Chỉ ghi sự kiện và decision code quan sát được: `task_assigned`,
  `tool_result_consumed`, `handoff`, `policy_decided`, `verification_completed`. Không ghi lời
  khách, số tiền hay dữ liệu cá nhân.

## 4. Evidence lifecycle

1. Agent gọi `ctx.fetch(...)` → `ResilientGateway.call(tool, case_id=…, **args)`.
2. MCP client (`mcp_gateway.py`) validate envelope theo `contracts/` (`day24-mcp-evidence-v1`);
   vi phạm contract → `ErrorKind.INVALID_RESPONSE`, không dùng dữ liệu.
3. `fetch` lưu envelope vào `ctx.evidence[tool | "policy:<topic>"]`, thêm `evidence_ref` vào
   `ctx.received_refs`, và ghi `tool_result_consumed` (actor = agent, `tool_name`, ref) ngay khi
   agent dùng evidence đó.
4. Khi ghép output, mỗi nhánh chỉ trích các ref **hỗ trợ kết luận** của nhánh đó, ví dụ:
   - `duplicate_charge`: payments, items, policy `payments`.
   - `late_delivery_*`: order, shipment, items, policy `late_delivery` (+ `data_sources` nếu có
     xung đột).
   - `insufficient_evidence` do đơn không tồn tại: chỉ ref `get_order` có `found=false` (bằng chứng
     của sự vắng mặt).
5. `ref` không bao giờ được tạo, sửa, hay lấy từ case khác; verifier kiểm mọi ref trong output đều
   nằm trong `received_refs` của chính case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần retry thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | `try_call` để agent hạ cấp kết luận, hoặc fallback của CLI | `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Rule fallback bắt buộc | Không trace prompt; ghi `provider` vào attributes nếu cần |
| Source conflict (order vs shipment lệch `delivered_at`, `handed_to_carrier_at`, `estimated_delivery_date`) | Không (dữ liệu nhất quán trong mỗi nguồn, không phải lỗi tạm) | Hỏi `get_policy(data_sources)`; dùng carrier tracking (shipment) làm nguồn kết luận; ghi `data_conflicts` (`field`, 2 `sources`, `selected_source = shipment.<field>`, `resolution_code = CARRIER_TRACKING_AUTHORITATIVE`); confidence giảm 0,05 | `handoff SOURCE_CONFLICT_FOUND`, `policy_decided CARRIER_TRACKING_AUTHORITATIVE` |
| Invalid specialist result (tổng refund lệch, status/tiền mâu thuẫn, ref lạ, entity không có trong evidence, confidence ngoài [0,1]) | Không | Verifier hạ cấp: `case_status = needs_investigation`, confidence ≤ 0,3, thêm `ESCALATE_TO_MANUAL_REVIEW`; không "sửa" số liệu | `verification_completed DOWNGRADED_<LÝ_DO>` |

Thêm: đơn không tồn tại (`found=false`) không phải lỗi gateway mà là evidence; coordinator kết luận
`insufficient_evidence`, `needs_investigation`, confidence 0,3, hoàn 0, trích ref `found=false`.
Lời gọi tool dùng `gateway.call` (không `try_call`), nên một nguồn hỏng hẳn chuyển cả case sang
fallback của CLI thay vì trả kết luận dựa trên evidence thiếu.

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

## 6. Verification invariants

Verifier (`verifier()` trong `workflow.py`) kiểm trước khi chốt; một lỗi bất kỳ → hạ cấp (mục 5):

| Invariant | Mã khi vi phạm |
| --- | --- |
| Σ `refund_lines[].amount_brl` = `recommended_refund_brl` (làm tròn 2 chữ số) | `REFUND_SUM_MISMATCH` |
| `case_status = no_action` ⇒ tiền hoàn = 0 | `NO_ACTION_WITH_REFUND` |
| `case_status = action_required` ⇒ có ít nhất một `resolution_actions` | `ACTION_REQUIRED_WITHOUT_ACTION` |
| Output trích ít nhất một ref | `NO_EVIDENCE_CITED` |
| Evidence ownership: mọi ref trong output đã nhận từ gateway **trong case này** | `REF_NOT_RECEIVED_IN_CASE` |
| `insufficient_evidence` ⇒ confidence ≤ 0,5 và tiền hoàn = 0 | `INSUFFICIENT_EVIDENCE_TOO_CONFIDENT` |
| Confidence trong [0, 1] | `CONFIDENCE_OUT_OF_RANGE` |
| Entity scope: `order_ids` chứa đúng `order_id` của evidence `get_order` | `ORDER_NOT_IN_EVIDENCE` |
| Entity scope: mọi `payment_references` có trong evidence payments/refunds | `PAYMENT_NOT_IN_EVIDENCE` |

Schema được CLI kiểm thêm (`contracts.validate_output`) trước khi ghi file. Nhất quán
responsibility/action được bảo đảm bởi cấu trúc: mỗi nhánh quyết định cùng lúc `primary_issue`,
`case_status`, bên chịu trách nhiệm, `refund_lines` và hành động theo đúng câu chữ của
`get_policy` (ví dụ late delivery → hoàn đúng tổng `freight_value`, entity `order_id`; refund
failed → hoàn lại đủ `amount`, entity `refund_id`, bên chịu `payment_provider`).

Mức confidence: 0,95 khi evidence trực tiếp và một nghĩa (trùng capture, refund failed, đơn huỷ có
capture); 0,92–0,93 cho luật có phép so sánh (trễ, thu thừa, split); 0,85 cho `unsupported_claim`;
−0,05 khi có xung đột nguồn; 0,3 cho `insufficient_evidence`; fallback của CLI là 0,2.

## 7. Reproducibility

- **Môi trường:** Python 3.12.10 trong `.venv`; `pip install -e ".[dev]"` theo `pyproject.toml`
  (không cài extra `llm`).
- **Model/config:** không dùng LLM (`LLM_PROVIDER` để trống); phân loại claim bằng regex.
  `.env`: `MCP_API_KEY=sk-team-2A202604098_…` (không ghi giá trị), `MCP_ENDPOINT=http://127.0.0.1:8001/mcp`.
- **Dữ liệu:** `day26-cases-v2.zip` (SHA-256 `4cc6a307…43cd`), Olist từ Kaggle, `day24 build-world`
  báo khớp dữ liệu khoá học (91 đơn, 100 case).
- **Concurrency:** tuần tự, một case một lần, các lời gọi trong case cũng tuần tự (không có
  `asyncio.gather`), nên `inflight_joins = 0`.
- **Random seed:** không cố định. Server tiêm lỗi bằng `random.Random(None)`; jitter của retry cũng
  không seed. Vì vậy số `retries` thay đổi giữa các lần chạy cùng `--fault-rate`; số liệu thí
  nghiệm lấy từ `results/runs.csv`.
- **Lệnh chạy:**

  ```sh
  day24 mock-server                  # terminal riêng, fault-rate 0 cho lần chạy final
  day24 run --note "final"
  day24 validate
  day24 package
  day24 verify --mssv 2A202604098
  ```

- **Tài nguyên:** chạy trên CPU; 100 case khoảng 10–20 s ở fault 0, khoảng 1,5 phút ở
  `--fault-rate 0.2` do backoff.
