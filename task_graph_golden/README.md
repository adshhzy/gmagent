# GM Agent Task Graph Golden Set

This suite evaluates task decomposition after an Agent task has already been
confirmed. It deliberately bypasses group-chat intent recognition so planning
quality is not mixed with upstream task-formation quality.

Each case contains a normalized task, a concise executable Agent roster, and a
constraint-based expectation. Autonomous plans are scored by semantic work-unit
coverage, reachability and parallelism, capability-based assignment, MAOS graph
validity, constraint propagation, and plan economy. Node IDs are not required to
match a single reference plan. `user_defined` cases are the exception: protected
node order, dependencies, and hard Agent assignments must be preserved exactly.

The suite has 40 cases, ten per difficulty, split into regression, dev, and
held-out partitions. Run every real model at least three times and compare mean,
worst-case score, variance, structural consistency, repair reliance, latency,
tokens, cache telemetry, retries, and provider failures.

Evaluation schema 1.1 reports two separate scores. `planner_quality_score`
weights task coverage and topology most heavily and excludes deterministic MAOS
contract compilation. `published_graph_score` measures the final graph emitted
by the complete system. Failed attempts score zero and remain in every primary
average and pass-rate denominator; successful-only averages are secondary
diagnostics. Structural consistency is unavailable until a case has at least
two repeats.

Dataset schema 1.1 also strengthens model discrimination without increasing
the suite size. Selected autonomous cases now include explicit business
constraints and dependency gates that are available to the planner at run
time, while the expected graph accepts semantically equivalent valid
variants. Historical reports retain their original suite hash; the Web panel
marks them as historical-input results when that hash differs from the current
suite.

Validate the data after editing:

```powershell
.\.venv\Scripts\python.exe task_graph_golden\validate.py
```
