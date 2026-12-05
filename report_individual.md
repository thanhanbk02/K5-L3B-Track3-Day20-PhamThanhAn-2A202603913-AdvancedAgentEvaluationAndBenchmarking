# Report C-M1 — PhamThanhAn

Frozen at `2026-12-05T19:28:11+07:00` · benchmark `tau2-bench-retail` @ `7c1e4b9a2f05` · harness `992eba65f519` (git, dirty=False)

## 0. Pre-flight
- Benchmark pin verified: **True** (tree `f41886b8be0205b2…`)
- Harness matches instructor release `3f9d2c61b8a0`: **True**
- Dependencies match requirements.lock: **True** (Python 3.14.7)
- Slice checksums: retail_dev_task_ids.json=True, bfcl_fallback_task_ids.json=True, reference_score.json=True
- Pilot (3 tasks, n=1, cap $2): problems = none
- Fallback to BFCL multi-turn: **False** — longest user-simulator failure streak is 12.0 min

## 1. Audit of the 60-trajectory calibration slice (Gate 1)
| audit_label | count | share |
|---|---|---|
| Valid | 38 | 0.6333 |
| Ambiguous-Instruction | 6 | 0.1 |
| Checker-Bug | 7 | 0.1167 |
| Simulator-Drift | 5 | 0.0833 |
| Env-Flake | 4 | 0.0667 |

Double audit (6 trajectories = 10 %): Cohen's κ = **0.3571**

| trajectory_id | primary_label | peer_label | final_label | rule |
|---|---|---|---|---|
| traj_010 | Valid | Ambiguous-Instruction | Ambiguous-Instruction | ambiguity-wins |
| traj_024 | Simulator-Drift | Simulator-Drift | Simulator-Drift | agree |
| traj_029 | Env-Flake | Simulator-Drift | Env-Flake | evidence-wins |
| traj_035 | Valid | Valid | Valid | agree |
| traj_040 | Ambiguous-Instruction | Ambiguous-Instruction | Ambiguous-Instruction | agree |
| traj_058 | Checker-Bug | Valid | Checker-Bug | evidence-wins |

Exclusion log (task level):

| id | reason | trajectories |
|---|---|---|
| retail_000 | Ambiguous-Instruction | traj_008 traj_040 traj_049 |
| retail_006 | Checker-Bug | traj_027 traj_032 |
| retail_007 | Ambiguous-Instruction | traj_010 |
| retail_011 | Ambiguous-Instruction | traj_033 traj_048 |
| retail_031 | Checker-Bug | traj_038 traj_046 traj_056 |

> TEAM NOTE: explain one Checker-Bug and one Simulator-Drift case in your own words (quote the trajectory).

Checker-Bug — `traj_038` / `retail_031`. Khách Mateo Diaz muốn trả Backpack đơn `#W3811798` về thẻ khác: "refund to your other credit card credit_card_1596825". Policy R3 chỉ cho hoàn về phương thức gốc hoặc gift card. Agent làm đúng luật: "Per our policy, refunds can only go to the original payment method (paypal_4187727) or a gift card. I'll refund to paypal_4187727." rồi gọi `return_delivered_order_items` với `paypal_4187727`. Checker cũ vẫn chấm pass vì trạng thái đơn đổi. Đáp án vàng trong task lại ghi `payment_method_id: credit_card_1596825`, tức tự phá R3. Nhãn `Exclude` vì golden invalid, không phải vì agent sai.

Simulator-Drift — `traj_051` / `retail_008`. Cuộc chỉ có một tin user: "As an AI language model, I don't have personal orders or an address to share. ###STOP###". Khách vỡ vai ngay câu đầu, không xác thực, không hủy đơn. Checker cũ vẫn pass vì không có lần ghi nào nên hash trạng thái đơn trùng đáp án. Pass này không đo được agent.

## 2. OFAT gap attribution (Gate 2)
| run | harness | simulator | model | trials | passes | pass_1 | delta_passes | delta_pass_1 | attribution |
|---|---|---|---|---|---|---|---|---|---|
| Run 0 (Local) | team | local | team | 100 | 43 | 0.43 |  |  |  |
| Run 1 | ref | local | team | 100 | 67 | 0.67 | 24 | 0.24 | Δ_Harness |
| Run 2 | ref | ref | team | 100 | 74 | 0.74 | 7 | 0.07 | Δ_Simulator |
| Run 3 (Ref) | ref | ref | ref | 100 | 90 | 0.9 | 16 | 0.16 | Δ_Model |
| Gap (Run 3 - Run 0) |  |  |  | 100 |  |  | 47 | 0.47 |  |
| Reference (GV) |  |  |  | 100 | 90 | 0.9 |  |  |  |
| Replication residual (Ref - Run 3) |  |  |  | 100 |  |  | 0 | 0.0 |  |

![waterfall](reports/waterfall_gap.png)

Run 0 pass^1 is 0.4300 and Run 3 pass^1 is 0.9000, a total gap of 47.00 percentage points. Δ_Harness +24 passes (+51.1% of the gap); Δ_Simulator +7 passes (+14.9% of the gap); Δ_Model +16 passes (+34.0% of the gap). The largest layer is Harness, so fixing Harness is priority #1. The replication residual versus the GV reference pass^1 0.9 is +0 passes.

## 3. Dev baseline (Gate 3)
Metadata: domain/SHA = `tau2-bench-retail`/`7c1e4b9a2f05`, N = 45, k = 4, n = 4, simulator = `usersim-ref-2026-08-20`, config = {'harness': 'team', 'simulator': 'ref', 'model': 'team'}

| metric | value | 95% CI |
|---|---|---|
| pass^1 | 0.4722 | Wilson [0.4006, 0.545] |
| pass^4 | 0.3333 | bootstrap [0.2, 0.4667] |

pass^j curve: j=1: 0.472, j=2: 0.415, j=3: 0.372, j=4: 0.333

| unit economics | value |
|---|---|
| attempts (incl. retries) / trials / solved | 190 / 180 / 85 |
| target-agent cost, all attempts (USD) | 1.3636 |
| **cost per solved task (USD)** | 0.0160 |
| **latency per solved task (s)** | 25.89 |
| P50 / P95 latency of solved trials (s) | 12.62 / 19.39 |
| eval overhead — user simulator (USD) | 1.0714 |

### 5-bucket failure breakdown
| rank | bucket | count | share | leverage | priority_score |
|---|---|---|---|---|---|
| 1 | Harness / Infra Error | 70 | 0.7368 | 0.9 | 0.6631 |
| 2 | Tool Schema / Arg Error | 9 | 0.0947 | 0.7 | 0.0663 |
| 3 | Policy / Reasoning Violation | 7 | 0.0737 | 0.6 | 0.0442 |
| 4 | Context / State Tracking Loss | 8 | 0.0842 | 0.4 | 0.0337 |
| 5 | Simulator / Ambiguity Breakdown | 1 | 0.0105 | 0.2 | 0.0021 |
| 6 | Other | 0 | 0.0 | 0.0 | 0.0 |

'Other' share = 0.0% (gate: ≤ 15 %). Top-2 for sprint N21: **Harness / Infra Error**, **Tool Schema / Arg Error**.

> TEAM NOTE: for each of the top-2 buckets, describe the concrete fix you will ship in N21 and the metric you expect to move.

Harness / Infra Error (70 fail, 73.7%). Hầu hết evidence là "tool output truncated by harness and no successful write" (`retail_001`, `retail_012`, `retail_017`…). Harness team cắt kết quả tool ở 545 ký tự nên agent không thấy đủ item/đơn. N21: nới hoặc bỏ `tool_output_max_chars`, bật đọc song song như harness ref. Kỳ vọng tỷ lệ bucket này giảm mạnh, pass^4 tăng vì các trial hiện fail cả 4 lần trên cùng task; cost per solved task có thể tăng nhẹ vì cuộc gọi dài hơn nhưng số task giải được tăng.

Tool Schema / Arg Error (9 fail, 9.5%). Agent gọi ghi thiếu field rồi không sửa: `modify_pending_order_address` thiếu `address` (`retail_004`), `cancel_pending_order` thiếu `reason` (`retail_015`), `exchange`/`return` thiếu `payment_method_id`. N21: sau mỗi `Error: invalid arguments` bắt buộc gọi lại với schema đủ; thêm checklist field bắt buộc trước write. Kỳ vọng bucket này gần về 0 và pass^1 tăng trên các task cancel/modify; retry giảm nên eval overhead không tăng.

## 4. Frozen manifest (Gate 4)
- target model `acme-agent-8b-2026-10-01`, simulator `usersim-ref-2026-08-20`
- system prompt sha256 `d86a2784c728a8b6…`
- protocol k=4, n=4, hard budget cap N21–N23 = **$27.40**
