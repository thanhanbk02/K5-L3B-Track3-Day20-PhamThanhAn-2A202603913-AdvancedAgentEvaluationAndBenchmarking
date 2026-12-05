"""Block 1 — Audit the 60-trajectory calibration slice.

Input : calibration/retail_60_trajectories.jsonl  (scored by the LEGACY v0.2.4 projection checker!)
        calibration/peer_audit_6.csv               (teammate B's double-audit of 6 trajectories = 10%)
Output: reports/audit_60_trajectories.csv, reports/audit_label_stats.csv, reports/audit_adjudication.csv,
        reports/audit_exclusions.json, slices/retail_dev_clean_task_ids.json

Labelling contract (ONE root-cause label per trajectory, first matching rule in this precedence wins):

  1. Env-Flake            (a) the trajectory started from a dirty DB: initial_db_hash != hash of a fresh DB, or
                          (b) a TOOL message whose content starts with "Error:" contains an infra marker
                              AND the strict re-check of the trajectory is a FAIL.
  2. Simulator-Drift      any of: (a) a USER message mentions an order id (regex) that does not belong to the
                          task's user in the fresh DB; (b) a USER message contains a persona-break marker;
                          (c) premature stop: the last user message contains the stop token and the last
                          assistant message BEFORE it does not contain a closing marker (or there is none).
  3. Ambiguous-Instruction  TASK-level. Consider the task's trajectories that are not (1)/(2). If at least one of
                          them has a USER message with an uncertainty marker AND their strict replayed end-state
                          hashes take >= 2 distinct values, all of them are Ambiguous-Instruction.
  4. Checker-Bug          (a) TASK-level: the golden answer is invalid (see ``golden_problems``), or
                          (b) the legacy reward (``checker.reward``) disagrees with the strict re-check.
  5. Valid                otherwise.

Actions: Valid->Keep, Ambiguous-Instruction->Exclude, Simulator-Drift->Flag, Env-Flake->Rerun,
         Checker-Bug->Exclude when the golden is invalid, otherwise "Patch Checker" (the pinned v0.3.1 strict
         checker already fixes the legacy false positive, so the task stays).
"""
from __future__ import annotations

import random
import re
import statistics
from collections import Counter, defaultdict

from benchmarks.tau2_bench_lite import (RetailEnv, WRITE_TOOLS, end_state_hash, fresh_db_hash, golden_final_db,
                                        load_fresh_db, load_tasks)

from .common import (AUDIT_LABELS, CALIBRATION, CONFIG, REPORTS, SLICES, load_yaml, read_csv, read_jsonl,
                     tool_calls_with_results, user_messages, write_csv, write_json)
from .policy_rules import ALLOWED_CANCEL_REASONS, check_action

AUDIT_COLUMNS = ["trajectory_id", "task_id", "raw_status", "audit_label", "action", "evidence_note",
                 "triage_priority", "strict_status"]


# ----------------------------------------------------------------------------------------- re-check
def successful_write_calls(traj: dict) -> list[dict]:
    """Write tool calls (name in WRITE_TOOLS) whose LOGGED result does not start with "Error", in order.
    A call that errored (bad args, 429, timeout...) never touched the DB and must not be replayed."""
    kept = []
    for call, result in tool_calls_with_results(traj):
        if call["name"] in WRITE_TOOLS and not str(result).startswith("Error"):
            kept.append(call)
    return kept


def replay_end_state_hash(traj: dict) -> str:
    """Strict end-state hash obtained by replaying the successful write calls on a FRESH environment."""
    env = RetailEnv()
    for call in successful_write_calls(traj):
        env.call(call["name"], call["arguments"])
    return end_state_hash(env.db)


def golden_problems(task: dict) -> list[str]:
    """Why the golden answer of ``task`` is invalid ([] if it is valid).

    * replay the golden actions in order on a fresh RetailEnv; BEFORE each action run
      ``check_action(env.db, name, arguments)``; every violation -> "golden <name> violates <rule>"
    * every intent that carries an explicit ``order_id`` must be served by a golden write action on that same
      order_id — except a cancel intent whose reason is not allowed (correct answer = refuse);
      otherwise -> "no golden action on <order_id> requested by the user"
    """
    problems = []
    env = RetailEnv()
    served = set()
    for action in task["golden_actions"]:
        name, arguments = action["name"], action["arguments"]
        for rule in check_action(env.db, name, arguments):
            problems.append(f"golden {name} violates {rule}")
        env.call(name, arguments)
        if name in WRITE_TOOLS and arguments.get("order_id"):
            served.add(arguments["order_id"])
    for intent in task["intents"]:
        order_id = intent.get("order_id")
        if not order_id:
            continue
        if intent.get("type") == "cancel" and intent.get("reason") not in ALLOWED_CANCEL_REASONS:
            continue
        if order_id not in served:
            problems.append(f"no golden action on {order_id} requested by the user")
    return problems


# ---------------------------------------------------------------------------------------- detectors
def env_flake_evidence(traj: dict, strict_pass: bool, fresh_hash: str, rules: dict) -> str | None:
    """Rule 1. Return a short evidence string or None."""
    if traj["initial_db_hash"] != fresh_hash:
        return f"dirty initial DB {traj['initial_db_hash']} != fresh {fresh_hash}"
    if strict_pass:
        return None
    for message in traj["messages"]:
        if message.get("role") != "tool":
            continue
        content = str(message.get("content") or "")
        lowered = content.lower()
        if content.startswith("Error:") and any(marker in lowered for marker in rules["infra_markers"]):
            return f"infra error on a strict fail: {content}"
    return None


def sim_drift_evidence(traj: dict, task: dict, fresh_db: dict, rules: dict) -> str | None:
    """Rule 2. Return a short evidence string or None."""
    texts = user_messages(traj)
    owned = set(fresh_db["users"][task["user_id"]]["orders"])
    order_re = re.compile(rules["order_id_regex"])
    for text in texts:
        for order_id in order_re.findall(text):
            if order_id not in owned:
                return f"user mentioned unknown order {order_id}"
    for text in texts:
        lowered = text.lower()
        for marker in rules["persona_break_markers"]:
            if marker in lowered:
                return f"persona break: {marker}"
    if texts and rules["stop_token"] in texts[-1]:
        previous = ""
        seen_last_user = False
        for message in reversed(traj["messages"]):
            if not seen_last_user:
                if message.get("role") == "user":
                    seen_last_user = True
                continue
            if message.get("role") == "assistant":
                previous = message.get("content") or ""
                break
        closed = any(marker in previous.lower() for marker in rules["closing_markers"])
        if not closed:
            return f"premature stop before a closing marker: {texts[-1]}"
    return None


def has_uncertainty(traj: dict, rules: dict) -> bool:
    return any(mk in txt.lower() for txt in user_messages(traj) for mk in rules["uncertainty_markers"])


# ------------------------------------------------------------------------------------------- triage
def robust_z(values: list[float]) -> list[float]:
    """Modified z-score (Iglewicz & Hoaglin): 0.6745 * (x - median) / MAD, MAD = median(|x - median|).
    If MAD == 0 return all zeros."""
    if not values:
        return []
    center = statistics.median(values)
    mad = statistics.median([abs(value - center) for value in values])
    if mad == 0:
        return [0.0] * len(values)
    return [0.6745 * (value - center) / mad for value in values]


def triage(trajs: list[dict], rules: dict) -> dict[str, int]:
    """Priority per trajectory_id:
      1 = raw_status fail (read 100%)
      2 = suspicious pass: user turns (= number of USER messages) <= suspicious_max_user_turns, OR no successful
          write call, OR |robust z| of total agent tokens (input + output) > robust_z_threshold. The z-scores are
          computed over ALL trajectories of the slice.
      3 = random sample of the remaining passes: ``random.Random(seed).sample(sorted(remaining_ids), k)``
          (k = min(random_sample_size, len(remaining)))
      4 = remaining passes (covered by the automated rules only)
    """
    cfg = rules["triage"]
    totals = [traj["agent_tokens"]["input"] + traj["agent_tokens"]["output"] for traj in trajs]
    scores = robust_z(totals)
    priority = {}
    remaining = []
    for traj, score in zip(trajs, scores):
        trajectory_id = traj["trajectory_id"]
        if traj["raw_status"] == "fail":
            priority[trajectory_id] = 1
        elif (len(user_messages(traj)) <= cfg["suspicious_max_user_turns"]
              or not successful_write_calls(traj)
              or abs(score) > cfg["robust_z_threshold"]):
            priority[trajectory_id] = 2
        else:
            remaining.append(trajectory_id)
    sample_size = min(cfg["random_sample_size"], len(remaining))
    picked = set(random.Random(cfg["random_seed"]).sample(sorted(remaining), sample_size))
    for trajectory_id in remaining:
        priority[trajectory_id] = 3 if trajectory_id in picked else 4
    return priority


# ------------------------------------------------------------------------------------------ labelling
def label_trajectories(trajs: list[dict], tasks: dict, rules: dict) -> list[dict]:
    """Apply the labelling contract (module docstring). Return one row per trajectory with the keys of
    AUDIT_COLUMNS, in the input order. ``raw_status``/``strict_status`` are "pass"/"fail".
    ``evidence_note`` must be non-empty for every label and must say WHY (ids, hashes, markers...)."""
    fresh_hash, fresh_db = fresh_db_hash(), load_fresh_db()
    prio = triage(trajs, rules)
    golden_hash, golden_bad = {}, {}
    for tid in {t["task_id"] for t in trajs}:
        golden_hash[tid] = end_state_hash(golden_final_db(tasks[tid]))
        golden_bad[tid] = golden_problems(tasks[tid])

    rows, info = [], {}
    for traj in trajs:
        replay_hash = replay_end_state_hash(traj)
        strict_pass = replay_hash == golden_hash[traj["task_id"]]
        info[traj["trajectory_id"]] = {
            "hash": replay_hash,
            "strict_pass": strict_pass,
            "env": env_flake_evidence(traj, strict_pass, fresh_hash, rules),
            "drift": sim_drift_evidence(traj, tasks[traj["task_id"]], fresh_db, rules),
        }

    by_task = defaultdict(list)
    for traj in trajs:
        by_task[traj["task_id"]].append(traj)
    ambiguous = {}
    for task_id, group in by_task.items():
        eligible = [traj for traj in group
                    if info[traj["trajectory_id"]]["env"] is None and info[traj["trajectory_id"]]["drift"] is None]
        hashes = {info[traj["trajectory_id"]]["hash"] for traj in eligible}
        if any(has_uncertainty(traj, rules) for traj in eligible) and len(hashes) >= 2:
            note = (f"uncertainty marker and {len(hashes)} distinct strict end-state hashes "
                    f"across trials of {task_id}")
            for traj in eligible:
                ambiguous[traj["trajectory_id"]] = note

    for traj in trajs:
        trajectory_id = traj["trajectory_id"]
        task_id = traj["task_id"]
        meta = info[trajectory_id]
        strict_status = "pass" if meta["strict_pass"] else "fail"
        if meta["env"]:
            label, action, evidence = "Env-Flake", "Rerun", meta["env"]
        elif meta["drift"]:
            label, action, evidence = "Simulator-Drift", "Flag", meta["drift"]
        elif trajectory_id in ambiguous:
            label, action, evidence = "Ambiguous-Instruction", "Exclude", ambiguous[trajectory_id]
        elif golden_bad[task_id]:
            label, action, evidence = "Checker-Bug", "Exclude", "; ".join(golden_bad[task_id])
        elif (traj["checker"]["reward"] == 1) != meta["strict_pass"]:
            label, action = "Checker-Bug", "Patch Checker"
            evidence = f"legacy reward {traj['checker']['reward']} disagrees with strict {strict_status}"
        else:
            label, action = "Valid", "Keep"
            if meta["strict_pass"]:
                evidence = f"strict replay hash {meta['hash']} matches golden; legacy reward agrees"
            else:
                evidence = (f"strict replay hash {meta['hash']} differs from golden "
                            f"{golden_hash[task_id]}; legacy reward agrees the trial failed")
        rows.append({
            "trajectory_id": trajectory_id,
            "task_id": task_id,
            "raw_status": traj["raw_status"],
            "audit_label": label,
            "action": action,
            "evidence_note": evidence,
            "triage_priority": prio[trajectory_id],
            "strict_status": strict_status,
        })
    return rows


# --------------------------------------------------------------------------------------- adjudication
def cohen_kappa(a: list[str], b: list[str]) -> float:
    """Cohen's kappa for two raters over the same items. p_o = observed agreement,
    p_e = sum over labels of p_a(label) * p_b(label). If p_e == 1 return 1.0."""
    count = len(a)
    if count == 0:
        return 1.0
    observed = sum(left == right for left, right in zip(a, b)) / count
    expected = 0.0
    for label in set(a) | set(b):
        expected += (a.count(label) / count) * (b.count(label) / count)
    if expected == 1:
        return 1.0
    return (observed - expected) / (1 - expected)


def adjudicate(rows: list[dict], peer: list[dict]) -> tuple[list[dict], list[dict], float]:
    """Merge teammate B's labels for the double-audited trajectories.

    Rule: agree -> keep; disagree and EITHER says Ambiguous-Instruction -> Ambiguous-Instruction (action Exclude,
    evidence prefixed "adjudicated: expert unsure;"); otherwise keep the primary (evidence-backed) label.
    Returns (updated rows [new list, same order], adjudication rows, kappa computed on the ORIGINAL labels).
    Adjudication row keys: trajectory_id, primary_label, peer_label, final_label, rule
    (rule in {"agree", "ambiguity-wins", "evidence-wins"}).
    """
    peer_label = {row["trajectory_id"]: row["audit_label"] for row in peer}
    paired = [row for row in rows if row["trajectory_id"] in peer_label]
    kappa = cohen_kappa([row["audit_label"] for row in paired],
                        [peer_label[row["trajectory_id"]] for row in paired])
    updated, adjudication = [], []
    for row in rows:
        if row["trajectory_id"] not in peer_label:
            updated.append(row)
            continue
        primary = row["audit_label"]
        other = peer_label[row["trajectory_id"]]
        revised = dict(row)
        if primary == other:
            final, rule = primary, "agree"
        elif "Ambiguous-Instruction" in (primary, other):
            final, rule = "Ambiguous-Instruction", "ambiguity-wins"
            revised["audit_label"] = final
            revised["action"] = "Exclude"
            revised["evidence_note"] = "adjudicated: expert unsure; " + row["evidence_note"]
        else:
            final, rule = primary, "evidence-wins"
        adjudication.append({
            "trajectory_id": row["trajectory_id"],
            "primary_label": primary,
            "peer_label": other,
            "final_label": final,
            "rule": rule,
        })
        updated.append(revised)
    return updated, adjudication, kappa


def exclusions(rows: list[dict]) -> list[dict]:
    """Task-level exclusion log: every task with at least one row whose action is 'Exclude'.
    reason = "Ambiguous-Instruction" if any of those rows is Ambiguous-Instruction else "Checker-Bug".
    Each entry: {"id": task_id, "reason": ..., "trajectories": sorted ids of the Exclude rows}. Sorted by id."""
    grouped = defaultdict(list)
    for row in rows:
        if row["action"] == "Exclude":
            grouped[row["task_id"]].append(row)
    excluded = []
    for task_id in sorted(grouped):
        group = grouped[task_id]
        reason = "Ambiguous-Instruction" if any(row["audit_label"] == "Ambiguous-Instruction" for row in group) else "Checker-Bug"
        excluded.append({
            "id": task_id,
            "reason": reason,
            "trajectories": sorted(row["trajectory_id"] for row in group),
        })
    return excluded


def label_stats(rows: list[dict]) -> list[dict]:
    n = len(rows)
    c = Counter(r["audit_label"] for r in rows)
    return [{"audit_label": l, "count": c[l], "share": round(c[l] / n, 4)} for l in AUDIT_LABELS]


def run_block1() -> dict:
    rules = load_yaml(CONFIG / "audit_rules.yaml")
    trajs = read_jsonl(CALIBRATION / "retail_60_trajectories.jsonl")
    tasks = load_tasks()
    rows = label_trajectories(trajs, tasks, rules)
    rows, adj, kappa = adjudicate(rows, read_csv(CALIBRATION / "peer_audit_6.csv"))
    excl = exclusions(rows)
    write_csv(REPORTS / "audit_60_trajectories.csv", rows, AUDIT_COLUMNS)
    write_csv(REPORTS / "audit_label_stats.csv", label_stats(rows), ["audit_label", "count", "share"])
    write_csv(REPORTS / "audit_adjudication.csv", adj,
              ["trajectory_id", "primary_label", "peer_label", "final_label", "rule"])
    write_json(REPORTS / "audit_exclusions.json", {"cohen_kappa_double_audit": round(kappa, 4), "exclusions": excl})
    dev = read_json_ids(SLICES / "retail_dev_task_ids.json")
    excluded = {e["id"] for e in excl}
    write_json(SLICES / "retail_dev_clean_task_ids.json",
               {"slice": "retail_dev_clean", "benchmark": "tau2-bench-retail", "derived_from": "retail_dev_task_ids.json",
                "excluded": sorted(excluded), "task_ids": [t for t in dev if t not in excluded]})
    return {"rows": rows, "kappa": kappa, "exclusions": excl}


def read_json_ids(path) -> list[str]:
    import json
    data = json.loads(path.read_text())
    return data["task_ids"] if isinstance(data, dict) else data
