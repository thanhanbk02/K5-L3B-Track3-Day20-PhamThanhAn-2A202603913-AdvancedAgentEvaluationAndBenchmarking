"""Block 2 — Replicate & OFAT gap attribution.

Run 0 (Local) team harness / local sim / team model
Run 1         REF harness  / local sim / team model     Δ_Harness   = Run1 - Run0
Run 2         ref harness  / REF sim   / team model     Δ_Simulator = Run2 - Run1
Run 3 (Ref)   ref harness  / ref sim   / REF model      Δ_Model     = Run3 - Run2

All four runs MUST use the same task-id file, the same n_trials and finish without hitting the budget cap,
otherwise the attribution is not causal. Scores are computed on integer PASS COUNTS (final attempt of every
(task, trial)), so that Δs add up EXACTLY to the gap — never on rounded floats.
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from eval_runner import run as run_eval  # noqa: E402

from .common import REPORTS, RUNS, SLICES, read_jsonl, write_csv  # noqa: E402

FACTORS = ("harness", "simulator", "model")
DELTA_NAMES = {"harness": "Δ_Harness", "simulator": "Δ_Simulator", "model": "Δ_Model"}
OFAT_COLUMNS = ["run", "harness", "simulator", "model", "changed_factor", "task_set_sha256", "trials", "passes",
                "pass_1", "delta_passes", "delta_pass_1", "attribution"]


def build_ofat_plan(local: dict | None = None, ref: dict | None = None) -> list[dict]:
    """Return the 4 run configs. Each item: {"run": str, "harness", "simulator", "model", "changed_factor"}.
    Run names: "Run 0 (Local)", "Run 1", "Run 2", "Run 3 (Ref)". ``changed_factor`` is None for Run 0, then the
    factor switched from local to ref, in FACTORS order."""
    local = local or {"harness": "team", "simulator": "local", "model": "team"}
    ref = ref or {"harness": "ref", "simulator": "ref", "model": "ref"}
    names = ("Run 0 (Local)", "Run 1", "Run 2", "Run 3 (Ref)")
    current = {factor: local[factor] for factor in FACTORS}
    plan = [{"run": names[0], **current, "changed_factor": None}]
    for index, factor in enumerate(FACTORS, start=1):
        current = dict(current)
        current[factor] = ref[factor]
        plan.append({"run": names[index], **current, "changed_factor": factor})
    return plan


def validate_ofat_plan(plan: list[dict]) -> list[str]:
    """Return problems (empty == valid OFAT). A valid plan:
      * has len(FACTORS) + 1 runs and Run 0 has changed_factor None;
      * between run i-1 and run i EXACTLY one of FACTORS differs, and it equals plan[i]["changed_factor"];
      * every factor is changed exactly once (so the last run differs from Run 0 in every factor)."""
    problems = []
    if len(plan) != len(FACTORS) + 1:
        problems.append(f"expected {len(FACTORS) + 1} runs, found {len(plan)}")
    if not plan or plan[0].get("changed_factor") is not None:
        problems.append("Run 0 changed_factor must be None")
    changed = []
    for index in range(1, len(plan)):
        previous, current = plan[index - 1], plan[index]
        diffs = [factor for factor in FACTORS if previous.get(factor) != current.get(factor)]
        if len(diffs) != 1:
            problems.append(f"run {index} changes {diffs or 'nothing'}, expected exactly one factor")
            continue
        if diffs[0] != current.get("changed_factor"):
            problems.append(f"run {index} changed {diffs[0]} but changed_factor is {current.get('changed_factor')}")
            continue
        changed.append(diffs[0])
    if sorted(changed) != sorted(FACTORS):
        problems.append(f"each factor must change exactly once, got {changed}")
    if len(plan) == len(FACTORS) + 1 and any(plan[0].get(factor) == plan[-1].get(factor) for factor in FACTORS):
        problems.append("the last run must differ from Run 0 in every factor")
    return problems


def final_attempts(records: list[dict]) -> dict[tuple[str, int], dict]:
    """{(task_id, trial): record of the LAST attempt (highest attempt index)} — earlier attempts are retries."""
    chosen = {}
    for record in records:
        key = (record["task_id"], record["trial"])
        previous = chosen.get(key)
        if previous is None or record["attempt"] > previous["attempt"]:
            chosen[key] = record
    return chosen


def score(records: list[dict]) -> tuple[int, int]:
    """(passes, trials) over final attempts; a trial whose final attempt is 'error' counts as a failure."""
    fin = final_attempts(records)
    return sum(r["status"] == "pass" for r in fin.values()), len(fin)


def run_ofat(task_ids_file: Path, n_trials: int, budget_per_run: float, out_root: Path,
             plan: list[dict] | None = None) -> list[dict]:
    """Execute the plan with eval_runner.run (benchmark tau2-bench-retail) — one sub-directory per run named
    ``run{i}_h-<harness>_s-<sim>_m-<model>`` — and return
    [{**plan_item, "summary": summary_dict, "records": records}, ...].

    Raise ValueError if the plan is invalid, if any run stopped early (budget), or if the runs do not cover the
    IDENTICAL set of (task_id, trial) pairs (compare the sets from the logs, not only the summaries)."""
    plan = plan or build_ofat_plan()
    problems = validate_ofat_plan(plan)
    if problems:
        raise ValueError("invalid OFAT plan: " + "; ".join(problems))
    results = []
    covered = []
    for index, item in enumerate(plan):
        out_dir = Path(out_root) / f"run{index}_h-{item['harness']}_s-{item['simulator']}_m-{item['model']}"
        summary = run_eval("tau2-bench-retail", task_ids_file, n_trials, budget_per_run, out_dir,
                           harness=item["harness"], simulator=item["simulator"], model=item["model"])
        records = read_jsonl(out_dir / "results.jsonl")
        if summary.get("stopped_early"):
            raise ValueError(f"{item['run']} stopped early because it hit the budget cap")
        covered.append({(record["task_id"], record["trial"]) for record in records})
        results.append({**item, "summary": summary, "records": records})
    if any(pairs != covered[0] for pairs in covered[1:]):
        raise ValueError("OFAT runs do not cover the identical set of (task_id, trial) pairs")
    return results


def attribution_table(results: list[dict], reference: dict) -> list[dict]:
    """Rows (keys = OFAT_COLUMNS) for the 4 runs, then 3 summary rows whose ``run`` is
    "Gap (Run 3 - Run 0)", "Reference (GV)" and "Replication residual (Ref - Run 3)".

    Per run: trials, passes, pass_1 = passes / trials (round 4); for Run i>0 delta_passes = passes_i - passes_{i-1},
    delta_pass_1 = delta_passes / trials (round 4) and attribution = DELTA_NAMES[changed_factor]; Run 0 leaves the
    delta columns empty. The Gap row carries delta_passes = passes_3 - passes_0 (+ delta_pass_1).
    The Reference row carries reference["passes"], reference["trials"], reference["pass_1"].
    The residual row carries delta_passes = reference passes - passes_3 (+ delta_pass_1).
    Raise AssertionError if sum(run deltas) != gap (integers!) or if the trials/task_set differ from the reference.
    """
    scored = [score(item["records"]) for item in results]
    rows = []
    for item, (passes, trials) in zip(results, scored):
        rows.append({
            "run": item["run"],
            "harness": item["harness"],
            "simulator": item["simulator"],
            "model": item["model"],
            "changed_factor": item["changed_factor"] or "",
            "task_set_sha256": item["summary"]["task_set_sha256"],
            "trials": trials,
            "passes": passes,
            "pass_1": round(passes / trials, 4) if trials else 0.0,
            "delta_passes": "",
            "delta_pass_1": "",
            "attribution": "",
        })
    for index in range(1, len(rows)):
        delta = scored[index][0] - scored[index - 1][0]
        trials = scored[index][1]
        rows[index]["delta_passes"] = delta
        rows[index]["delta_pass_1"] = round(delta / trials, 4) if trials else 0.0
        rows[index]["attribution"] = DELTA_NAMES[results[index]["changed_factor"]]
    gap_passes = scored[-1][0] - scored[0][0]
    deltas = [row["delta_passes"] for row in rows[1:]]
    if sum(deltas) != gap_passes:
        raise AssertionError(f"sum of deltas {sum(deltas)} != gap {gap_passes}")
    for row in rows:
        if row["trials"] != reference["trials"] or row["task_set_sha256"] != reference["task_set_sha256"]:
            raise AssertionError("trials or task set differ from the reference")
    trials = scored[0][1]

    def blank(run: str) -> dict:
        return {column: "" for column in OFAT_COLUMNS} | {"run": run}

    gap_row = blank("Gap (Run 3 - Run 0)")
    gap_row["trials"] = trials
    gap_row["delta_passes"] = gap_passes
    gap_row["delta_pass_1"] = round(gap_passes / trials, 4) if trials else 0.0
    reference_row = blank("Reference (GV)")
    reference_row["passes"] = reference["passes"]
    reference_row["trials"] = reference["trials"]
    reference_row["pass_1"] = reference["pass_1"]
    reference_row["task_set_sha256"] = reference["task_set_sha256"]
    residual_passes = reference["passes"] - scored[-1][0]
    residual_row = blank("Replication residual (Ref - Run 3)")
    residual_row["trials"] = scored[-1][1]
    residual_row["delta_passes"] = residual_passes
    residual_row["delta_pass_1"] = round(residual_passes / scored[-1][1], 4) if scored[-1][1] else 0.0
    return rows + [gap_row, reference_row, residual_row]


def plot_waterfall(rows: list[dict], path: Path) -> None:
    """Waterfall: Run 0 total bar, one floating bar per Δ (blue = gain, red = loss), Run 3 total bar,
    dashed line at the reference score. Values are pass^1 in [0, 1]."""
    runs = [r for r in rows if r["run"].startswith("Run")]
    ref = next(r for r in rows if r["run"] == "Reference (GV)")
    ink, ink2, grid, gain, loss, total = "#191919", "#666666", "#e6e6e6", "#257de0", "#ec4647", "#8a8a8a"
    labels, bottoms, heights, colors, texts = [], [], [], [], []
    labels.append("Run 0\n(Local)")
    bottoms.append(0)
    heights.append(runs[0]["pass_1"])
    colors.append(total)
    texts.append(f"{runs[0]['pass_1']:.2f}")
    level = runs[0]["passes"]
    trials = runs[0]["trials"]
    for r in runs[1:]:
        d = r["delta_passes"]
        start = level / trials
        level += d
        labels.append(r["attribution"].replace("Δ_", "Δ "))
        bottoms.append(min(start, level / trials))
        heights.append(abs(d) / trials)
        colors.append(gain if d >= 0 else loss)
        texts.append(f"{d / trials:+.2f}")
    labels.append("Run 3\n(Ref)")
    bottoms.append(0)
    heights.append(runs[-1]["pass_1"])
    colors.append(total)
    texts.append(f"{runs[-1]['pass_1']:.2f}")

    fig, ax = plt.subplots(figsize=(7.5, 4.2), dpi=150)
    x = range(len(labels))
    ax.bar(x, heights, bottom=bottoms, color=colors, width=0.55, edgecolor="white", linewidth=2)
    for i, (b, h, t) in enumerate(zip(bottoms, heights, texts)):
        ax.text(i, b + h + 0.015, t, ha="center", va="bottom", fontsize=9, color=ink)
    lv = runs[0]["pass_1"]
    for i, r in enumerate(runs[1:], start=1):
        ax.plot([i - 1 + 0.275, i - 0.275], [lv, lv], color=ink2, linewidth=0.8)
        lv = r["pass_1"]
    ax.plot([len(runs) - 1 + 0.275, len(runs) - 0.275], [lv, lv], color=ink2, linewidth=0.8)
    ax.axhline(ref["pass_1"], color=ink2, linestyle="--", linewidth=1)
    ax.text(-0.4, ref["pass_1"] + 0.012, f"GV reference {ref['pass_1']:.2f}", ha="left", va="bottom",
            fontsize=8, color=ink2)
    ax.set_xticks(list(x), labels, fontsize=9, color=ink)
    ax.set_ylim(0, 1.08)
    ax.set_ylabel("pass^1 (same task ids, final attempts)", fontsize=9, color=ink2)
    ax.set_title("OFAT gap attribution — tau2-bench-lite retail", fontsize=11, color=ink, loc="left")
    ax.yaxis.grid(True, color=grid, linewidth=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(grid)
    from matplotlib.patches import Patch
    handles = [Patch(color=total, label="absolute score"), Patch(color=gain, label="gain (Δ > 0)")]
    if any(r["delta_passes"] < 0 for r in runs[1:]):
        handles.append(Patch(color=loss, label="loss (Δ < 0)"))
    ax.legend(handles=handles, frameon=False, fontsize=8, loc="upper center", bbox_to_anchor=(0.5, -0.14),
              ncol=len(handles))
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path)
    plt.close(fig)


def commentary(rows: list[dict]) -> str:
    """One technical paragraph (English or Vietnamese) that MUST state:
      * Run 0 and Run 3 pass^1 and the total gap in percentage points;
      * every Δ with its sign and its share of the gap (in %);
      * the LARGEST layer (by |Δ|) and that fixing it is priority #1;
      * the replication residual vs the GV reference.
    The grader checks that the largest layer's name (Harness / Simulator / Model) appears in the sentence that
    contains "priority #1"."""
    runs = [row for row in rows if str(row["run"]).startswith("Run")]
    gap = next(row for row in rows if str(row["run"]).startswith("Gap"))
    reference = next(row for row in rows if row["run"] == "Reference (GV)")
    residual = next(row for row in rows if str(row["run"]).startswith("Replication"))
    run0, run3 = runs[0], runs[-1]
    gap_points = (run3["pass_1"] - run0["pass_1"]) * 100
    gap_passes = gap["delta_passes"]
    pieces = []
    for row in runs[1:]:
        share = (row["delta_passes"] / gap_passes * 100) if gap_passes else 0.0
        pieces.append(f"{row['attribution']} {row['delta_passes']:+d} passes ({share:+.1f}% of the gap)")
    layer = max(runs[1:], key=lambda row: abs(row["delta_passes"]))["attribution"].replace("Δ_", "")
    return (
        f"Run 0 pass^1 is {run0['pass_1']:.4f} and Run 3 pass^1 is {run3['pass_1']:.4f}, "
        f"a total gap of {gap_points:.2f} percentage points. "
        + "; ".join(pieces) + ". "
        f"The largest layer is {layer}, so fixing {layer} is priority #1. "
        f"The replication residual versus the GV reference pass^1 {reference['pass_1']} "
        f"is {residual['delta_passes']:+d} passes."
    )


def run_block2(n_trials: int = 2, budget_per_run: float = 15.0) -> dict:
    task_file = SLICES / "retail_dev_task_ids.json"
    reference = json.loads((SLICES / "reference_score.json").read_text())
    results = run_ofat(task_file, n_trials, budget_per_run, RUNS / "ofat")
    rows = attribution_table(results, reference)
    write_csv(REPORTS / "ofat_attribution.csv", rows, OFAT_COLUMNS)
    plot_waterfall(rows, REPORTS / "waterfall_gap.png")
    text = commentary(rows)
    (REPORTS / "ofat_commentary.md").write_text(text + "\n", encoding="utf-8")
    return {"rows": rows, "commentary": text}
