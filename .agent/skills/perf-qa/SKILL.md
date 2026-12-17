---
name: perf-qa
description: >-
  Use this skill when the user asks for a performance QA check, lag audit,
  slow-PC simulation, or Training Mode benchmark in Opening Fenix to detect
  UI freezes, SQLite/SQLAlchemy bottlenecks, memory growth, scaling issues,
  or performance regressions.
---

# Performance QA & Slow-PC Simulation (Training Mode)

This skill benchmarks **Opening Fenix**'s Training Mode on deterministic synthetic repertoires (`PerfSmall` ~160 positions and `PerfLarge` ~4,500 positions) inside an isolated sandbox, and evaluates how the app behaves on slower laptops using three complementary layers:

1. **Baseline + Calibrated Slow-PC Projections**: Runs uncapped on the host PC, calibrates single-core Python speed, and projects CPU-bound stalls onto `midrange_laptop`, `budget_laptop`, and `worst_case_throttled` tiers.
2. **Simulated Slow Disk (SQLite Latency Injection)**: Injects realistic query (`+1.5 ms`) and commit (`+8 ms`) latency into SQLAlchemy/SQLite to expose N+1 queries and unbatched writes that an NVMe SSD hides.
3. **Real OS Throttling (Windows Job Object + Core Pinning)**: Launches the PyQt6 Training Mode worker pinned to **2 cores** with a **core-normalized CPU hard cap** (~25% of 1 core), exposing thread/UI contention and real event-loop freezes.

---

## Execution Workflow

### Step 1: Run the Performance Benchmark

Run the runner from the workspace root (`Opening-Fenix`):

```powershell
py .agent/skills/perf-qa/scripts/run_perf_qa.py
```

Available flags:
* `--mode quick` — Baseline + Slow-Disk pass only (~30–45 s).
* `--mode standard` *(default)* — Baseline + Slow-Disk + 2-core Windows Job Object throttled pass (~1–2 min).
* `--mode deep` — Extended move count (50/repo) + extra 1-core severe throttle pass (~3–5 min).
* `--save-baseline` — Save this run's summary metrics as `Opening-Fenix/Output/perf_qa/baseline.json` for future regression tracking.
* `--rebuild-datasets` — Force regenerate the synthetic `PerfSmall` and `PerfLarge` SQLite databases.

All outputs are written to `Opening-Fenix/Output/perf_qa/`:
* `report.json` — Full metrics, slow-PC UX projections, `cProfile` hotspots, top SQL queries, regression diff, and automated findings.
* `baseline.json` — Saved reference metrics (when `--save-baseline` has been run).

### Step 2: Inspect `report.json`

Read `Opening-Fenix/Output/perf_qa/report.json` and review:
1. **`passes.*.error`**: Verify all passes succeeded cleanly with no worker errors.
2. **`findings`**: Review every `CRITICAL` and `WARNING` finding.
3. **`slow_pc_projections`**: Check the estimated UX feel (`SMOOTH <50ms`, `NOTICEABLE 50-150ms`, `LAGGY 150-400ms`, `FROZEN >=400ms`) across `host`, `midrange_laptop`, `budget_laptop`, and `worst_case_throttled`.
4. **`animation_smoothness_large`**: Check real piece-sliding **FPS**, **max frame gap (ms)**, **paint time (ms)**, and **dropped frames (>33 ms)** on both Host and 2-Core Throttled passes.
5. **`regression_diff`**: If `baseline.json` exists, note any regressions (`>= +20%`) or improvements.
6. **`passes.baseline.hotspots` & `passes.*.scenarios.*.sql.top_queries`**: For any `CRITICAL` or `WARNING` item, map the bottleneck to the exact Python function, file/line, or SQL statement.

### Step 3: Present Findings

Summarize the audit in a structured report grouped by severity:
* **CRITICAL**: Projected or observed UI freezes on budget laptops, N+1 SQLite spikes, unbatched commits, severe scaling cliffs, or major regressions (`>= +40%`).
* **WARNING**: Borderline stutters, elevated SQL query density, elevated RAM (`>= 450 MB`), or moderate regressions (`+20–39%`).
* **PASSED / CLEAN**: Note which metrics passed cleanly across hardware tiers.

Always include:
* A compact **Slow-PC Feel Matrix** (`Host` vs. `Midrange Laptop` vs. `Budget Laptop` vs. `Slow Disk` vs. `2-Core Throttled`).
* Exact **file & function links** (`file:///...`) from `cProfile` hotspots or SQL queries for every bottleneck found, plus concrete optimization recommendations.
* If no `baseline.json` exists yet, remind the user they can lock in the current results with `--save-baseline` for future regression tracking.
