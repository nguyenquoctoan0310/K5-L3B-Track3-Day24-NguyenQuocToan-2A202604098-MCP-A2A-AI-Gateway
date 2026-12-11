# Bonus · Day 24 Track 3

Hai bài nâng cao, chạy trên `solve_case` của bài chính (không sửa `workflow.py`):

| Bài | Thư mục | Đề |
|---|---|---|
| 1 · MCP Apps: duyệt case có người kiểm tra | [case_review/](case_review/) | [docs/advanced/01-mcp-apps.md](../docs/advanced/01-mcp-apps.md) |
| 2 · AG-UI: timeline điều tra + chat | [agui/](agui/) | [docs/advanced/02-ag-ui.md](../docs/advanced/02-ag-ui.md) |

Ảnh demo và phân tích: [report mục 6](../report/individual/2A202604098_NguyenQuocToan.md#6-bonus-nếu-làm).

## Cài đặt

```sh
python -m pip install -e ".[dev,advanced]"
python -m pip install playwright     # chỉ cần để chạy script chụp ảnh demo (dùng Edge có sẵn)
```

Mọi lệnh chạy từ thư mục gốc repo.

## Test

```sh
pytest -q advanced/tests      # 16 test: 10 cho MCP Apps (client in-process), 6 cho AG-UI
```

Test không cần mock-server: MCP Apps dùng `outputs/`/`traces/` giả trong `tmp_path`; AG-UI chạy
`solve_case` thật trên một nguồn evidence giả (có thể tiêm lỗi 503 ở lần thử đầu).

## Bài 1 · MCP Apps (`case-review`)

```sh
python -m advanced.case_review              # stdio, cho host hỗ trợ MCP Apps
python -m advanced.case_review --http       # streamable HTTP: http://127.0.0.1:8002/mcp
python -m advanced.case_review.dev_host     # host tối giản để demo: http://127.0.0.1:8020/
python -m advanced.demo.capture_mcp_apps    # (host đang chạy) duyệt 3 case, flag 1, chụp ảnh
```

- Tool `review_case(case_id)` gắn `ui://case-review/review.html` (`text/html;profile=mcp-app`),
  trả `structuredContent` (kết luận, refund lines, bên chịu trách nhiệm, `data_conflicts`, timeline
  trace, ref → agent đã `tool_result_consumed`, hoặc `unlinked`) và `content` dạng text.
- Tool `flag_case(case_id, reason_code)` chỉ cho UI (`visibility=["app"]`), idempotent, ghi
  `review/flags.jsonl`, không sửa `outputs/`.
- `list_cases()`, `list_flagged()` cho model.
- `case_id` kiểm bằng `CASE_ID_PATTERN` (chặn `../secrets`); `reason_code` theo `^[A-Z][A-Z0-9_]{2,79}$`.
- Server chỉ đọc `outputs/` và `traces/trace.jsonl`, không gọi Evidence Gateway.
- `dev_host` là host tự viết (thay cho `examples/basic-host` của ext-apps): iframe
  `sandbox="allow-scripts"`, trả lời `ui/initialize`, gửi `tool-input`/`tool-result`, proxy
  `tools/call` của view, đổi chiều cao theo `size-changed`, và chặn model gọi tool `app`-only.

## Bài 2 · AG-UI

```sh
day24 mock-server --fault-rate 0.05         # terminal 1
python -m advanced.agui                     # terminal 2: http://127.0.0.1:8010/
python -m advanced.demo.capture_agui        # terminal 3 (tuỳ chọn): chạy case tới khi thấy retry, hỏi 4 câu, chụp ảnh
```

- `POST /agent` nhận `RunAgentInput`, trả SSE (`ag_ui.encoder.EventEncoder`).
  `forwardedProps.caseId` → điều tra case đó; không có → trả lời tin nhắn user cuối từ output đã có
  trong cùng `threadId` (luật, không LLM).
- `ObservingSource` (dưới `ResilientGateway`) thấy từng lần thử lỗi → `CUSTOM tool_attempt_failed`
  và `STATE_DELTA /failed_attempts`; `ObservingGateway` (trên) → `TOOL_CALL_START/ARGS/END/RESULT`,
  `RESULT` chỉ có `{evidence_ref, domain, found}`; `ObservingTrace` → `STEP_STARTED/FINISHED` và
  `STATE_DELTA add /timeline/-`, ghi trace demo ra `traces/agui-trace.jsonl` (không trộn vào trace nộp bài).
- Solver lỗi → `RUN_ERROR`; client ngắt kết nối → task điều tra bị huỷ.
- Frontend `agui/index.html`: HTML thuần, tự parse SSE từ `fetch`, tự áp JSON Patch, render bằng `textContent`.
