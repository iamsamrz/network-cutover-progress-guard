"""Project a running cutover's finish from timestamped task progress."""

import argparse
from datetime import datetime, timedelta, timezone
from graphlib import CycleError, TopologicalSorter
from html import escape
import json
from pathlib import Path
import sys


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("timestamps must include a UTC offset")
    result = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if result.utcoffset() is None:
        raise ValueError("timestamps must include a UTC offset")
    utc = result.astimezone(timezone.utc)
    if utc.microsecond:
        raise ValueError("timestamps must use whole seconds")
    return utc


def unique_keys(pairs):
    document = {}
    for key, value in pairs:
        if key in document:
            raise ValueError(f"duplicate JSON key: {key}")
        document[key] = value
    return document


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)


def minutes(value):
    if type(value) is not int or value <= 0:
        raise ValueError("durations must be positive whole minutes")
    return timedelta(minutes=value)


def task_graph(tasks):
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("plan must contain a nonempty task list")
    graph, durations = {}, {}
    for task in tasks:
        name, dependencies = task["id"], task["depends_on"]
        if not isinstance(name, str) or not name.strip() or name in graph:
            raise ValueError("task IDs must be unique nonblank strings")
        if not isinstance(dependencies, list) or any(not isinstance(dep, str) for dep in dependencies):
            raise ValueError(f"{name}: dependencies must be a list of task IDs")
        graph[name] = dependencies
        durations[name] = minutes(task["minutes"])
    if {dep for dependencies in graph.values() for dep in dependencies} - graph.keys():
        raise ValueError("plan contains unknown dependencies")
    order = list(TopologicalSorter(graph).static_order())
    return graph, durations, order


def baseline(plan, gate, graph, durations, order, started):
    if gate["status"] != "start" or gate["blockers"] != []:
        raise ValueError("progress requires a START decision with no blockers")
    rows = gate["projected_timeline"]
    if not isinstance(rows, list) or len(rows) != len(graph):
        raise ValueError("start timeline does not match the task list")
    scheduled = {row["id"]: (timestamp(row["start"]), timestamp(row["finish"])) for row in rows}
    if scheduled.keys() != graph.keys():
        raise ValueError("start timeline does not match the task IDs")
    for name in order:
        begin = max((scheduled[dep][1] for dep in graph[name]), default=started)
        if scheduled[name] != (begin, begin + durations[name]):
            raise ValueError(f"{name}: start timeline conflicts with plan dependencies or duration")
    deadline = timestamp(gate["rollback_deadline"])
    nominal_finish = max(end for _, end in scheduled.values())
    slack = int((deadline - nominal_finish).total_seconds())
    if (deadline != timestamp(plan["window_end"]) - minutes(plan["rollback_minutes"])
            - minutes(plan["verification_minutes"])
            or started < timestamp(plan["window_start"])
            or nominal_finish != timestamp(gate["projected_finish"]) or slack < 0
            or type(gate["rollback_slack_seconds"]) is not int or gate["rollback_slack_seconds"] != slack):
        raise ValueError("start timeline conflicts with the rollback cutoff or reported slack")
    return scheduled, deadline


def update_schedule(graph, durations, order, updates, now, started, scheduled):
    results = {}
    for name in order:
        dependencies = [results[dep] for dep in graph[name]]
        if name not in updates:
            start = max([now, *(row[2] for row in dependencies)])
            finish, state = start + durations[name], "queued"
        else:
            update = updates[name]
            state = update["status"]
            if state not in ("completed", "running"):
                raise ValueError(f"{name}: status must be completed or running")
            start = timestamp(update["started_at"])
            finish = timestamp(update["finished_at" if state == "completed" else "expected_finish"])
            if not started <= start <= now or finish <= start:
                raise ValueError(f"{name}: invalid task start or finish")
            if (state == "completed" and finish > now) or (state == "running" and finish < now):
                raise ValueError(f"{name}: finish time conflicts with the task status")
            if any(parent[0] != "completed" or parent[2] > start for parent in dependencies):
                raise ValueError(f"{name}: started before a dependency completed")
        results[name] = (state, start, finish)

    return [
        {"id": name, "status": state, "start": start.isoformat(), "finish": finish.isoformat(),
         "finish_change_seconds": int((finish - scheduled[name][1]).total_seconds()),
         "depends_on": graph[name]}
        for name, (state, start, finish) in results.items()
    ]


def assess(plan, gate, progress):
    now, started = timestamp(progress["at"]), timestamp(gate["projected_start"])
    if now < started:
        raise ValueError("progress snapshot predates the approved start")
    graph, durations, order = task_graph(plan["tasks"])
    scheduled, deadline = baseline(plan, gate, graph, durations, order, started)
    updates = progress["tasks"]
    if not isinstance(updates, dict) or updates.keys() - graph.keys():
        raise ValueError("progress contains invalid or unknown task IDs")
    timeline = update_schedule(graph, durations, order, updates, now, started, scheduled)
    finish = max(timestamp(row["finish"]) for row in timeline)
    slack = int((deadline - finish).total_seconds())
    status = "at_risk" if slack < 0 else "zero_slack" if slack == 0 else "on_track"
    return {
        "status": status, "observed_at": now.isoformat(), "projected_finish": finish.isoformat(),
        "rollback_deadline": deadline.isoformat(), "rollback_slack_seconds": slack,
        "timeline": timeline,
    }


def markdown_text(value):
    return "".join("\\" + char if char in "\\`*_{}[]~|" else char
                   for char in escape(" ".join(value.split()), quote=False))


def markdown(report):
    label = report["status"].replace("_", " ").upper()
    lines = [
        "# Cutover progress", "", f"**{label}**", "",
        f"- Observed at: {report['observed_at']}",
        f"- Projected finish: {report['projected_finish']}",
        f"- Rollback cutoff: {report['rollback_deadline']}",
        f"- Rollback slack in seconds: {report['rollback_slack_seconds']}",
        "", "## Projected tasks", "",
        "| Task | Status | Start (UTC) | Finish (UTC) | Finish change (seconds) |",
        "| --- | --- | --- | --- | --- |",
    ]
    for task in report["timeline"]:
        lines.append(f"| {markdown_text(task['id'])} | {task['status']} | {task['start']} | "
                     f"{task['finish']} | {task['finish_change_seconds']:+d} |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("plan", "start-gate", "progress"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--format", choices=("json", "markdown"), default="markdown")
    args = parser.parse_args(argv)
    try:
        report = assess(read_json(args.plan), read_json(args.start_gate), read_json(args.progress))
    except CycleError:
        print("Invalid progress input: task dependencies contain a cycle", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
        print(f"Invalid progress input: {exc}", file=sys.stderr)
        return 2
    print(markdown(report) if args.format == "markdown" else json.dumps(report, indent=2))
    return int(report["status"] == "at_risk")


if __name__ == "__main__":
    sys.exit(main())
