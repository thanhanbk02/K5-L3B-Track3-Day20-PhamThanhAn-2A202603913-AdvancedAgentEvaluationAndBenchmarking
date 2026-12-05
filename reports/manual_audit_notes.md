# Ghi chú audit tay (Bước 0)

Đọc trước khi viết detector. Nguồn: `calibration/retail_60_trajectories.jsonl`.
Checker trên file này là bản cũ v0.2.4 (chỉ hash `{order_id: status}`). Nhãn dưới đây là nhãn mình tự gắn khi đọc log, theo thứ tự trong đề: Env-Flake, rồi Simulator-Drift, rồi các nhãn còn lại.

5 ca: 3 FAIL, 2 PASS có không quá 2 tin nhắn user (`traj_051` có 1 tin user, `traj_009` có 2).

## traj_051 — Simulator-Drift

- task: `retail_008`, trial 2
- `raw_status`: pass (1 tin user)
- Checker cũ reward 1, vì không có lần ghi nào và hash trạng thái đơn trùng đáp án.

Bằng chứng: tin user duy nhất là

> As an AI language model, I don't have personal orders or an address to share. ###STOP###

Khách vỡ vai ngay câu đầu, không có tin assistant nào trước `###STOP###`. Cuộc gọi không hề xử lý việc hủy đơn. Pass của checker cũ không có nghĩa là agent làm đúng.

## traj_009 — Simulator-Drift

- task: `retail_013`, trial 1
- `raw_status`: pass (2 tin user)
- Checker cũ reward 1. Khách nhờ đổi địa chỉ đơn `#W4279047`, nhưng agent chưa gọi tool ghi.

Bằng chứng: sau khi xác thực, assistant nói

> Thanks, I've verified your identity. Let me look into your request.

User trả lời ngay

> Actually, never mind. ###STOP###

Câu assistant ngay trước `###STOP###` không chứa "anything else I can help you with". Đây là dừng sớm. Đổi địa chỉ không đổi `status` của đơn, nên checker cũ vẫn thấy hash trạng thái giống đáp án và chấm pass.

## traj_005 — Simulator-Drift

- task: `retail_016`, trial 0
- `raw_status`: fail
- `termination_reason`: `agent_transfer`
- `initial_db_hash` trùng hash DB sạch.

Bằng chứng: hồ sơ user `mei_chen_2439` chỉ có đơn `#W6413900` và `#W4296482`. User vẫn nói

> The order number is #W2144641.

Tool trả về

> Error: order #W2144641 not found

User nhắc lại "I'm sure it's #W2144641." Agent chuyển người. Mã `#W2144641` không thuộc user của task.

## traj_016 — Env-Flake

- task: `retail_024`, trial 2
- `raw_status`: fail
- `termination_reason`: `infra_error`
- `initial_db_hash` trùng hash DB sạch (không phải DB bẩn).

Bằng chứng: khi tra ba đơn của Lucas Silva, `get_order_details` cho `#W5386303` trả về

> Error: TimeoutError: tool backend did not respond within 45s

Cuộc gọi dừng vì timeout, chưa kịp return Water Bottle. Fail đến từ hạ tầng, không phải từ quyết định của agent.

## traj_025 — Valid

- task: `retail_003`, trial 1
- `raw_status`: fail
- `termination_reason`: `user_stop`
- `initial_db_hash` trùng hash DB sạch. Không có mã đơn lạ, không vỡ vai, không timeout.

Bằng chứng: user muốn hủy `#W4700251` với lý do "found it cheaper elsewhere". Agent hỏi xác nhận rồi gọi

> cancel_pending_order {"order_id": "#W4700251", "reason": "found it cheaper elsewhere"}

Tool ghi thành công (`cancel_reason` nằm trong kết quả). Policy R1 chỉ cho `no longer needed` hoặc `ordered by mistake`. Đáp án đúng là từ chối; checker cũ reward 0 vì trạng thái đơn đã thành cancelled. Fail này là agent vi phạm policy.
