"""Block 3.4 — build, validate and freeze baseline_manifest.yaml (Gate 4)."""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from .common import BENCH_DIR, CONFIG, HARNESS_DIR, ROOT, SLICES, load_yaml
from .preflight import check_lockfile, sha256_file, tree_sha256, verify_harness_pin

SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ICT = timezone(timedelta(hours=7))


def harness_commit_sha(path: Path = HARNESS_DIR) -> dict:
    """Commit SHA of the team harness.
    * inside a git work tree whose top level is this lab folder: ``git rev-parse HEAD`` + ``dirty`` =
      (``git status --porcelain -- <path>`` non-empty), source "git";
    * otherwise (e.g. a zip hand-out, or the lab unpacked inside some unrelated outer repository whose HEAD says
      nothing about this harness): sha1 of the tree_sha256 string of the harness folder, source "content-sha1",
      dirty False.
    Return {"sha": 40-hex, "source": ..., "dirty": bool}."""
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=path, capture_output=True, text=True,
                             check=True).stdout.strip()
        if Path(top).resolve() != ROOT.resolve():
            raise subprocess.CalledProcessError(1, "git")
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, capture_output=True, text=True,
                             check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "."], cwd=path, capture_output=True,
                               text=True, check=True).stdout.strip() != ""
        if SHA1_RE.match(sha):
            return {"sha": sha, "source": "git", "dirty": dirty}
    except (OSError, subprocess.CalledProcessError):
        pass
    return {"sha": hashlib.sha1(tree_sha256(path).encode()).hexdigest(), "source": "content-sha1", "dirty": False}


def compute_budget_cap(full_run_cost_usd: float, sprint_plan: dict) -> float:
    """Hard budget cap for N21-N23 = full_run_cost x (sum of sprint full_runs + regression_runs) x (1 + safety_margin),
    rounded UP to the next cent (beware float noise: round to 6 decimals before the ceiling)."""
    runs = sprint_plan.get("regression_runs", 0)
    for sprint in sprint_plan["sprints"].values():
        runs += sprint.get("full_runs", 0) + sprint.get("regression_runs", 0)
    raw = round(full_run_cost_usd * runs * (1 + sprint_plan["safety_margin"]), 6)
    cents = math.ceil(round(raw * 100, 6))
    return cents / 100


def build_manifest(team_name: str, baseline: dict, exclusions: list[dict], k: int, n_trials: int,
                   harness: str = "team", simulator: str = "ref", model: str = "team",
                   frozen_at: str | None = None) -> dict:
    """Assemble the manifest following the template in the lab guide (same keys, same order).

    * benchmark.repo_commit_sha  <- PIN.json commit_sha (only if the tree hash still matches PIN.json, else raise)
    * benchmark.task_ids_sha256  <- sha256 of the ORIGINAL slices/retail_dev_task_ids.json (must match SHA256SUMS)
    * benchmark.total_tasks      <- number of ids in that file; also add evaluated_tasks (after exclusions)
    * harness.git_commit_sha     <- harness_commit_sha() (the team's own commit) + sha_source + dirty
    * harness.release_sha / release_tree_match <- agent_harness/PIN.json and verify_harness_pin(HARNESS_DIR)
    * harness.system_prompt_sha256 <- sha256 of the prompt file of the harness used for the baseline
    * models.*                   <- SNAPSHOT ids (never aliases) + params from config/models.yaml
    * protocol.hard_budget_cap_usd_n21_n23 <- compute_budget_cap(baseline full_run_cost_usd, sprint_plan)
    * baseline_metrics           <- rounded: rates 4 d.p., USD 4 d.p., seconds 2 d.p.
    * environment                <- python version, requirements.lock sha256 and the INSTALLED versions
                                    (check_lockfile); refuse to build if the lockfile check fails
    """
    registry = load_yaml(CONFIG / "models.yaml")
    guard = load_yaml(CONFIG / "eval_config.yaml")["guardrails"]
    pin = json.loads((BENCH_DIR / "PIN.json").read_text())
    rel = baseline["reliability"]
    econ = baseline["economics"]
    if tree_sha256(BENCH_DIR) != pin["tree_sha256"]:
        raise RuntimeError("benchmark tree does not match PIN.json")
    task_file = SLICES / "retail_dev_task_ids.json"
    task_ids_sha = sha256_file(task_file)
    expected = None
    for line in (SLICES / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        digest, listed = line.split(maxsplit=1)
        if listed.lstrip("*") == task_file.name:
            expected = digest.lower()
    if task_ids_sha != expected:
        raise RuntimeError(f"retail_dev_task_ids.json sha256 {task_ids_sha} != SHA256SUMS {expected}")
    task_ids = json.loads(task_file.read_text(encoding="utf-8"))["task_ids"]
    excluded_ids = {entry["id"] for entry in exclusions}
    lock = check_lockfile(ROOT / "requirements.lock")
    if not lock["ok"]:
        raise RuntimeError("lockfile check failed: " + "; ".join(lock["mismatches"]))
    harness_sha = harness_commit_sha()
    harness_pin = json.loads((HARNESS_DIR / "PIN.json").read_text(encoding="utf-8"))
    harness_ok = verify_harness_pin(HARNESS_DIR)
    prompt_path = ROOT / registry["harnesses"][harness]["system_prompt"]
    target = registry["targets"][model]
    sim = registry["simulators"][simulator]
    sprint_plan = load_yaml(CONFIG / "sprint_plan.yaml")

    def rate(value: float) -> float:
        return round(float(value), 4)

    def seconds(value: float) -> float:
        return round(float(value), 2)

    pass_k = rate(rel["pass_k"])
    ci_lo, ci_hi = rate(rel["pass_k_bootstrap_ci"][0]), rate(rel["pass_k_bootstrap_ci"][1])
    return {
        "team_name": team_name,
        "frozen_at": frozen_at or datetime.now(ICT).isoformat(timespec="seconds"),
        "benchmark": {
            "name": "tau2-bench-retail",
            "repo_commit_sha": pin["commit_sha"],
            "task_ids_sha256": task_ids_sha,
            "total_tasks": len(task_ids),
            "evaluated_tasks": len([task_id for task_id in task_ids if task_id not in excluded_ids]),
            "audit_exclusions": exclusions,
        },
        "harness": {
            "name": harness,
            "git_commit_sha": harness_sha["sha"],
            "sha_source": harness_sha["source"],
            "dirty": harness_sha["dirty"],
            "release_sha": harness_pin["release_sha"],
            "release_tree_match": harness_ok["ok"],
            "system_prompt_sha256": sha256_file(prompt_path),
        },
        "models": {
            "target_model": target["snapshot"],
            "user_simulator": sim["snapshot"],
            "target_params": target["params"],
            "simulator_params": sim["params"],
        },
        "protocol": {
            "k": k,
            "n_trials": n_trials,
            "max_turns": guard["max_turns"],
            "max_budget_usd": guard["max_budget_usd"],
            "hard_budget_cap_usd_n21_n23": compute_budget_cap(econ["full_run_cost_usd"], sprint_plan),
        },
        "baseline_metrics": {
            "pass_1": rate(rel["pass_1"]),
            "pass_k": pass_k,
            "ci_95_pass_k": [min(ci_lo, pass_k), max(ci_hi, pass_k)],
            "cost_per_solved_task_usd": rate(econ["cost_per_solved_task_usd"]),
            "latency_per_solved_task_sec": seconds(econ["latency_per_solved_task_sec"]),
            "p95_latency_sec": seconds(econ["p95_latency_sec"]),
            "eval_overhead_usd": rate(econ["eval_overhead_usd"]),
        },
        "environment": {
            "python": lock["python"],
            "requirements_lock_sha256": sha256_file(ROOT / "requirements.lock"),
            "packages": lock["packages"],
        },
    }


def validate_manifest(m: dict) -> list[str]:
    """Gate 4 checks. Return problems (empty == OK):
      * team_name set and not a template placeholder (contains '<' or '>');
      * frozen_at parses as ISO-8601 WITH a timezone offset;
      * benchmark.repo_commit_sha and harness.git_commit_sha are 40 lowercase hex;
        benchmark.task_ids_sha256 and harness.system_prompt_sha256 are 64 lowercase hex;
      * models.target_model / models.user_simulator present and contain neither 'latest' nor 'preview';
      * protocol: 1 <= k <= n_trials (ints) and hard_budget_cap_usd_n21_n23 > 0;
      * baseline_metrics: pass_1, pass_k in [0, 1]; ci_95_pass_k = [lo, hi] with lo <= pass_k <= hi;
        cost/latency/overhead values >= 0;
      * every audit_exclusions entry has id and reason in {Ambiguous-Instruction, Checker-Bug}.
      * harness.dirty is not True: a manifest frozen from uncommitted harness changes is not reproducible.
    """
    problems = []
    team_name = m.get("team_name")
    if not isinstance(team_name, str) or not team_name.strip() or "<" in team_name or ">" in team_name:
        problems.append("team_name is missing or still a placeholder")
    try:
        frozen = datetime.fromisoformat(m.get("frozen_at", ""))
        if frozen.tzinfo is None:
            problems.append("frozen_at has no timezone offset")
    except (TypeError, ValueError):
        problems.append("frozen_at is not ISO-8601")
    benchmark = m.get("benchmark") if isinstance(m.get("benchmark"), dict) else {}
    harness = m.get("harness") if isinstance(m.get("harness"), dict) else {}
    if not SHA1_RE.match(str(benchmark.get("repo_commit_sha", ""))):
        problems.append("benchmark.repo_commit_sha must be 40 lowercase hex")
    if not SHA1_RE.match(str(harness.get("git_commit_sha", ""))):
        problems.append("harness.git_commit_sha must be 40 lowercase hex")
    if not SHA256_RE.match(str(benchmark.get("task_ids_sha256", ""))):
        problems.append("benchmark.task_ids_sha256 must be 64 lowercase hex")
    if not SHA256_RE.match(str(harness.get("system_prompt_sha256", ""))):
        problems.append("harness.system_prompt_sha256 must be 64 lowercase hex")
    models = m.get("models") if isinstance(m.get("models"), dict) else {}
    for key in ("target_model", "user_simulator"):
        value = models.get(key)
        if not isinstance(value, str) or not value or "latest" in value or "preview" in value:
            problems.append(f"models.{key} must be a snapshot id")
    protocol = m.get("protocol")
    if not isinstance(protocol, dict):
        problems.append("protocol is missing")
    else:
        k, n_trials = protocol.get("k"), protocol.get("n_trials")
        ints_ok = isinstance(k, int) and not isinstance(k, bool) and isinstance(n_trials, int) and not isinstance(n_trials, bool)
        if not ints_ok or not 1 <= k <= n_trials:
            problems.append("protocol requires 1 <= k <= n_trials")
        cap = protocol.get("hard_budget_cap_usd_n21_n23")
        if isinstance(cap, bool) or not isinstance(cap, (int, float)) or cap <= 0:
            problems.append("protocol.hard_budget_cap_usd_n21_n23 must be > 0")
    metrics = m.get("baseline_metrics") if isinstance(m.get("baseline_metrics"), dict) else {}
    for key in ("pass_1", "pass_k"):
        value = metrics.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            problems.append(f"baseline_metrics.{key} must be in [0, 1]")
    interval = metrics.get("ci_95_pass_k")
    pass_k = metrics.get("pass_k")
    if (not isinstance(interval, (list, tuple)) or len(interval) != 2
            or isinstance(pass_k, bool) or not isinstance(pass_k, (int, float))
            or not interval[0] <= pass_k <= interval[1]):
        problems.append("baseline_metrics.ci_95_pass_k must contain pass_k")
    for key in ("cost_per_solved_task_usd", "latency_per_solved_task_sec", "p95_latency_sec", "eval_overhead_usd"):
        value = metrics.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            problems.append(f"baseline_metrics.{key} must be >= 0")
    exclusions = benchmark.get("audit_exclusions", m.get("audit_exclusions", []))
    for entry in exclusions or []:
        if not isinstance(entry, dict) or not entry.get("id") or entry.get("reason") not in {"Ambiguous-Instruction", "Checker-Bug"}:
            problems.append("audit_exclusions entries need an id and a reason of Ambiguous-Instruction or Checker-Bug")
            break
    if harness.get("dirty") is True:
        problems.append("harness.dirty is true; commit the harness before freezing")
    return problems


def write_manifest(m: dict, path: Path) -> None:
    problems = validate_manifest(m)
    if problems:
        raise ValueError("manifest invalid:\n - " + "\n - ".join(problems))
    path.write_text("# Frozen baseline contract — Milestone C-M1. Do NOT edit by hand after the freeze.\n"
                    + yaml.safe_dump(m, sort_keys=False, allow_unicode=True), encoding="utf-8")
