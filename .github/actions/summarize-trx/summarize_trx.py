#!/usr/bin/env python3
"""Parse a VSTest/xUnit .trx file and emit:
1. End-of-log console summary (failed tests + GitHub ::error:: annotations + every test's duration, slowest first)
2. Rich GitHub Actions Job Summary ($GITHUB_STEP_SUMMARY) with failed details and individual timings
3. Machine-readable test-results.json and test-summary.md alongside results.trx for artifact upload.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def find_child(elem: ET.Element | None, name: str) -> ET.Element | None:
    if elem is None:
        return None
    for child in elem:
        if strip_ns(child.tag) == name:
            return child
    return None


def iter_children(elem: ET.Element | None, name: str):
    if elem is None:
        return
    for child in elem:
        if strip_ns(child.tag) == name:
            yield child


def parse_duration_ms(raw: str | None) -> float:
    if not raw:
        return 0.0
    text = raw.strip()
    days = 0
    if "." in text:
        head, _, tail = text.partition(":")
        if "." in head:
            d_str, _, h_str = head.partition(".")
            try:
                days = int(d_str)
            except ValueError:
                days = 0
            text = f"{h_str}:{tail}"
    parts = text.split(":")
    if len(parts) != 3:
        return 0.0
    try:
        hours = int(parts[0])
        minutes = int(parts[1])
        seconds = float(parts[2])
        return ((days * 86400) + (hours * 3600) + (minutes * 60) + seconds) * 1000.0
    except ValueError:
        return 0.0


def parse_iso_utc(raw: str | None) -> dt.datetime | None:
    if not raw:
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    # Truncate fractional seconds > 6 digits (Python fromisoformat supports up to microseconds)
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)
    try:
        return dt.datetime.fromisoformat(s)
    except ValueError:
        return None


def format_duration(ms: float) -> str:
    if ms < 1000.0:
        return f"{int(round(ms))}ms"
    total_s = ms / 1000.0
    if total_s < 60.0:
        return f"{total_s:.2f}s"
    mins = int(total_s // 60)
    rem_s = total_s - mins * 60
    return f"{mins}m {rem_s:05.2f}s"


def escape_gha_property(value: str) -> str:
    return (
        value.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def escape_gha_message(value: str) -> str:
    return (
        value.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
    )


def escape_md_cell(value: str, max_len: int = 240) -> str:
    single = " ".join((value or "").split())
    if len(single) > max_len:
        single = single[: max_len - 1] + "…"
    return single.replace("|", "\\|").replace("`", "\\`")


def short_test_name(full_name: str) -> str:
    # Keep ClassName.MethodName(...) while trimming long namespace prefixes for readability
    base, sep, args = full_name.partition("(")
    parts = base.split(".")
    short = ".".join(parts[-2:]) if len(parts) >= 2 else base
    return f"{short}{sep}{args}"


def truncate_block(text: str, limit: int = 8000) -> str:
    if not text or len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated {len(text) - limit} chars; see uploaded results.trx / test-results.json for complete output]"


def write_step_summary(markdown: str) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    try:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(markdown)
            if not markdown.endswith("\n"):
                fh.write("\n")
    except OSError as exc:
        print(f"::warning::Could not write GITHUB_STEP_SUMMARY: {exc}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description="Summarize a VSTest TRX file for GitHub Actions.")
    parser.add_argument("--trx", required=True, help="Path to results.trx")
    parser.add_argument("--out-dir", required=True, help="Directory for test-summary.md and test-results.json")
    parser.add_argument("--title", default="Test Results", help="Section heading title")
    parser.add_argument("--top-summary", type=int, default=30, help="Visible slowest tests in Job Summary")
    parser.add_argument("--max-failed-details", type=int, default=25, help="Max failed tests with expanded details in Job Summary")
    args = parser.parse_args()

    trx_path = Path(args.trx)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if not trx_path.is_file():
        msg = f"## {args.title}\n\n> ⚠️ TRX file `{trx_path}` was not produced (the test runner may have exited before writing results).\n"
        print(f"::warning::{args.title}: TRX file not found at {trx_path}")
        write_step_summary(msg)
        return 0

    try:
        tree = ET.parse(trx_path)
    except ET.ParseError as exc:
        msg = f"## {args.title}\n\n> ⚠️ Could not parse TRX file `{trx_path}`: `{exc}`\n"
        print(f"::warning::{args.title}: Failed to parse TRX file: {exc}")
        write_step_summary(msg)
        return 0

    root = tree.getroot()

    # Wall-clock run duration
    times_el = find_child(root, "Times")
    wall_ms = 0.0
    if times_el is not None:
        t_start = parse_iso_utc(times_el.attrib.get("start"))
        t_finish = parse_iso_utc(times_el.attrib.get("finish"))
        if t_start and t_finish:
            wall_ms = max(0.0, (t_finish - t_start).total_seconds() * 1000.0)

    # Counters
    summary_el = find_child(root, "ResultSummary")
    counters_el = find_child(summary_el, "Counters")
    counters = {
        "total": int(counters_el.attrib.get("total", "0")) if counters_el is not None else 0,
        "executed": int(counters_el.attrib.get("executed", "0")) if counters_el is not None else 0,
        "passed": int(counters_el.attrib.get("passed", "0")) if counters_el is not None else 0,
        "failed": int(counters_el.attrib.get("failed", "0")) if counters_el is not None else 0,
        "error": int(counters_el.attrib.get("error", "0")) if counters_el is not None else 0,
        "timeout": int(counters_el.attrib.get("timeout", "0")) if counters_el is not None else 0,
        "aborted": int(counters_el.attrib.get("aborted", "0")) if counters_el is not None else 0,
        "notExecuted": int(counters_el.attrib.get("notExecuted", "0")) if counters_el is not None else 0,
    }

    # Map testId -> (className, methodName)
    definitions: dict[str, tuple[str, str]] = {}
    defs_el = find_child(root, "TestDefinitions")
    for unit_test in iter_children(defs_el, "UnitTest"):
        tid = unit_test.attrib.get("id", "")
        tm = find_child(unit_test, "TestMethod")
        if tid and tm is not None:
            cls = (tm.attrib.get("className", "") or "").split(",")[0].strip()
            meth = (tm.attrib.get("name", "") or "").strip()
            definitions[tid] = (cls, meth)

    tests: list[dict] = []
    results_el = find_child(root, "Results")
    for res in iter_children(results_el, "UnitTestResult"):
        tid = res.attrib.get("testId", "")
        cls, meth = definitions.get(tid, ("", ""))
        raw_name = (res.attrib.get("testName", "") or "").strip()
        if raw_name:
            full_name = raw_name if ("." in raw_name or not cls) else f"{cls}.{raw_name}"
        elif cls and meth:
            full_name = f"{cls}.{meth}"
        else:
            full_name = tid or "(unknown test)"

        outcome = res.attrib.get("outcome", "Unknown")
        dur_ms = parse_duration_ms(res.attrib.get("duration"))
        if dur_ms == 0.0:
            s_dt = parse_iso_utc(res.attrib.get("startTime"))
            e_dt = parse_iso_utc(res.attrib.get("endTime"))
            if s_dt and e_dt:
                dur_ms = max(0.0, (e_dt - s_dt).total_seconds() * 1000.0)

        out_el = find_child(res, "Output")
        err_el = find_child(out_el, "ErrorInfo")
        err_msg_el = find_child(err_el, "Message")
        err_trace_el = find_child(err_el, "StackTrace")
        stdout_el = find_child(out_el, "StdOut")
        stderr_el = find_child(out_el, "StdErr")

        error_message = (err_msg_el.text or "").strip() if err_msg_el is not None else ""
        stack_trace = (err_trace_el.text or "").strip() if err_trace_el is not None else ""
        stdout = (stdout_el.text or "").strip() if stdout_el is not None else ""
        stderr = (stderr_el.text or "").strip() if stderr_el is not None else ""

        tests.append(
            {
                "name": full_name,
                "shortName": short_test_name(full_name),
                "className": cls,
                "outcome": outcome,
                "durationMs": round(dur_ms, 2),
                "durationFormatted": format_duration(dur_ms),
                "errorMessage": error_message,
                "stackTrace": stack_trace,
                "stdout": stdout,
                "stderr": stderr,
            }
        )

    # Sort slowest-first (tie-break alphabetically)
    tests_by_dur = sorted(tests, key=lambda t: (-t["durationMs"], t["name"]))
    failed_tests = [t for t in tests_by_dur if t["outcome"].lower() not in ("passed", "notexecuted", "notrunnable")]
    skipped_tests = [t for t in tests_by_dur if t["outcome"].lower() in ("notexecuted", "notrunnable")]

    passed_count = counters["passed"] or sum(1 for t in tests if t["outcome"].lower() == "passed")
    failed_count = max(counters["failed"] + counters["error"] + counters["timeout"] + counters["aborted"], len(failed_tests))
    skipped_count = counters["notExecuted"] or len(skipped_tests)
    total_count = counters["total"] or len(tests)
    sum_test_ms = sum(t["durationMs"] for t in tests)
    wall_display = format_duration(wall_ms) if wall_ms > 0 else format_duration(sum_test_ms)

    # 1. Write machine-readable JSON (full details for failed tests + compact timing table for all tests)
    json_payload = {
        "title": args.title,
        "total": total_count,
        "executed": counters["executed"] or len(tests),
        "passed": passed_count,
        "failed": failed_count,
        "skipped": skipped_count,
        "wallTimeMs": round(wall_ms, 2),
        "sumTestDurationMs": round(sum_test_ms, 2),
        "failedTests": failed_tests,
        "tests": [
            {
                "name": t["name"],
                "shortName": t["shortName"],
                "className": t["className"],
                "outcome": t["outcome"],
                "durationMs": t["durationMs"],
                "durationFormatted": t["durationFormatted"],
                "errorMessage": t["errorMessage"],
            }
            for t in tests_by_dur
        ],
    }
    (out_dir / "test-results.json").write_text(json.dumps(json_payload, indent=2), encoding="utf-8")

    # 2. Print crisp end-of-log console summary
    bar = "=" * 88
    print(bar)
    print(
        f"{args.title}: {passed_count} passed, {failed_count} failed, {skipped_count} skipped "
        f"(Total: {total_count} | Wall: {wall_display} | Sum of tests: {format_duration(sum_test_ms)})"
    )
    print(bar)

    if failed_tests:
        print(f"\nFAILED TESTS ({len(failed_tests)}):")
        for idx, t in enumerate(failed_tests, start=1):
            first_line = " ".join((t["errorMessage"] or "Test failed").splitlines()[:2]).strip()
            if len(first_line) > 300:
                first_line = first_line[:299] + "…"
            print(f"  {idx:>2}. [{t['durationFormatted']:>9}] {t['name']}")
            print(f"      Error: {first_line}")
            print(f"::error title={escape_gha_property(t['shortName'])}::{escape_gha_message(first_line)}")
    else:
        print("\nAll executed tests passed.")

    print(f"\nALL TEST TIMINGS ({len(tests_by_dur)} tests, slowest first):")
    for t in tests_by_dur:
        tag = "PASS" if t["outcome"].lower() == "passed" else ("SKIP" if t["outcome"].lower() in ("notexecuted", "notrunnable") else "FAIL")
        print(f"  {tag}  {t['durationFormatted']:>10}  {t['name']}")
    print(bar)

    # 3. Build rich Markdown Job Summary
    badge = "❌" if failed_count > 0 else "✅"
    md: list[str] = []
    md.append(f"## {badge} {args.title}")
    md.append("")
    md.append(
        f"**Passed:** {passed_count} · **Failed:** {failed_count} · **Skipped:** {skipped_count} · "
        f"**Total:** {total_count} · **Wall time:** `{wall_display}` · **Sum of test durations:** `{format_duration(sum_test_ms)}`"
    )
    md.append("")

    if failed_tests:
        md.append(f"### ❌ Failed Tests ({len(failed_tests)})")
        md.append("")
        md.append("| # | Duration | Test | Error |")
        md.append("| ---: | ---: | :--- | :--- |")
        for idx, t in enumerate(failed_tests, start=1):
            md.append(
                f"| {idx} | `{t['durationFormatted']}` | `{escape_md_cell(t['shortName'], 160)}` | {escape_md_cell(t['errorMessage'] or 'Failed', 220)} |"
            )
        md.append("")

        for idx, t in enumerate(failed_tests[: args.max_failed_details], start=1):
            md.append(f"<details>")
            md.append(f"<summary><strong>{idx}. {t['shortName']}</strong> ({t['durationFormatted']})</summary>")
            md.append("")
            md.append(f"**Full Name:** `{t['name']}`")
            md.append("")
            if t["errorMessage"]:
                md.append("**Error Message:**")
                md.append("```text")
                md.append(truncate_block(t["errorMessage"], 4000))
                md.append("```")
            if t["stackTrace"]:
                md.append("**Stack Trace:**")
                md.append("```text")
                md.append(truncate_block(t["stackTrace"], 4000))
                md.append("```")
            if t["stdout"]:
                md.append("**Standard Output:**")
                md.append("```text")
                md.append(truncate_block(t["stdout"], 8000))
                md.append("```")
            if t["stderr"]:
                md.append("**Standard Error:**")
                md.append("```text")
                md.append(truncate_block(t["stderr"], 4000))
                md.append("```")
            md.append("</details>")
            md.append("")

        if len(failed_tests) > args.max_failed_details:
            md.append(
                f"_Showing detailed output for the first {args.max_failed_details} failed tests; "
                f"download the uploaded test results artifact (`results.trx` / `test-results.json`) for all {len(failed_tests)}._"
            )
            md.append("")

    top_n = min(args.top_summary, len(tests_by_dur))
    if top_n > 0:
        md.append(f"### ⏱️ Slowest Tests (Top {top_n} of {len(tests_by_dur)})")
        md.append("")
        md.append("| # | Status | Duration | Test |")
        md.append("| ---: | :---: | ---: | :--- |")
        for idx, t in enumerate(tests_by_dur[:top_n], start=1):
            icon = "✅" if t["outcome"].lower() == "passed" else ("⏭️" if t["outcome"].lower() in ("notexecuted", "notrunnable") else "❌")
            md.append(f"| {idx} | {icon} | `{t['durationFormatted']}` | `{escape_md_cell(t['shortName'], 180)}` |")
        md.append("")

    if len(tests_by_dur) > top_n:
        md.append("<details>")
        md.append(f"<summary>All {len(tests_by_dur)} individual test timings (sorted slowest first)</summary>")
        md.append("")
        md.append("| # | Status | Duration | Test |")
        md.append("| ---: | :---: | ---: | :--- |")
        for idx, t in enumerate(tests_by_dur, start=1):
            icon = "✅" if t["outcome"].lower() == "passed" else ("⏭️" if t["outcome"].lower() in ("notexecuted", "notrunnable") else "❌")
            md.append(f"| {idx} | {icon} | `{t['durationFormatted']}` | `{escape_md_cell(t['name'], 220)}` |")
        md.append("")
        md.append("</details>")
        md.append("")

    summary_md = "\n".join(md)
    (out_dir / "test-summary.md").write_text(summary_md, encoding="utf-8")

    # Guard against GitHub's 1 MiB step summary cap
    if len(summary_md.encode("utf-8")) > 900_000:
        summary_md = (
            summary_md[:850_000]
            + "\n\n_Summary truncated to stay under GitHub Actions' 1 MiB limit. See uploaded `test-summary.md`, `test-results.json`, and `results.trx` artifact._\n"
        )
    write_step_summary(summary_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
