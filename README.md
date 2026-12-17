# Network Cutover Progress Guard

[![Tests](https://github.com/iamsamrz/network-cutover-progress-guard/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/iamsamrz/network-cutover-progress-guard/actions/workflows/tests.yml)
[![Latest release](https://img.shields.io/github/v/release/iamsamrz/network-cutover-progress-guard)](https://github.com/iamsamrz/network-cutover-progress-guard/releases/latest)
[![MIT license](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.9%2B-blue)](#quick-start)
[![Coverage](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fiamsamrz%2Fnetwork-cutover-progress-guard%2Fcoverage-badge%2Fcoverage-badge.json)](https://github.com/iamsamrz/network-cutover-progress-guard/actions/workflows/tests.yml)

Update a running cutover’s projected finish without losing task dependencies or parallel work. Use the result to see how much time remains before the rollback cutoff.

## Quick start

Use Python 3.9 or later from the repository root. The offline CLI uses the standard library.

```sh
python3 progress_guard.py --plan examples/plan.json --start-gate examples/start-gate.json \
  --progress examples/shortfall.json --format markdown
```

The fictional two-site retry starts at 11:00 p.m. and has an 11:45 p.m. rollback cutoff, local time (UTC−05:00). Each snapshot is taken at 11:20 p.m. Site A keeps its 11:25 p.m. forecast. Joint validation waits for both uplinks.

| Progress snapshot | Site B forecast | Projected finish | Result | Exit |
| --- | --- | --- | --- | --- |
| `on-track.json` | 11:25 p.m. | 11:40 p.m. | ON TRACK, five minutes of slack | 0 |
| `zero-slack.json` | 11:30 p.m. | 11:45 p.m. | ZERO SLACK | 0 |
| `shortfall.json` | 11:35 p.m. | 11:50 p.m. | AT RISK, five-minute shortfall | 1 |

Use `--format json` for the status, signed rollback slack in seconds, projected task times, dependencies, and each task’s finish change compared with the start schedule. Exports use UTC.

## Inputs and projection rules

- Use the original Change Window Planner plan and its matching [Start Gate](https://github.com/iamsamrz/network-cutover-start-gate) JSON with decision `start`.
- A progress snapshot includes an evaluation time `at` and a `tasks` object keyed by task ID. A completed task supplies `started_at` and `finished_at`. A running task supplies `started_at` and its current `expected_finish`. Use whole-second timestamps with UTC offsets.
- Omitted tasks are queued. The guard retains their original durations and starts each at the later of snapshot time and the latest dependency finish. Parallel tasks stay independent. Report a fresh forecast if a running task’s expected finish has already passed.
- Invalid inputs or inconsistent dependencies exit 2 with an error on stderr.

CI regenerates the START report from the pinned v1.0.0 Start Gate and verifies all three snapshots. See the [changelog](CHANGELOG.md) and [contribution guide](CONTRIBUTING.md).
