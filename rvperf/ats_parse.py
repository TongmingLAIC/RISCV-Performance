"""Check Zhiyuan's Linux run-ats.sh summary against the selected ELF inventory."""

from __future__ import annotations

import re
from collections import Counter

from .common import Problem, checked_name

HEADER = "suite,test,verdict,rc,iterations,expect_illegal,error_lines,elapsed_s,first_error"


def _integer(value: str, *, optional=False) -> int | None:
    if optional and not value:
        return None
    if not re.fullmatch(r"[0-9]{1,19}", value) or int(value) > 2**63 - 1:
        raise Problem("智远 ATS 结果中的计数或退出码无效")
    return int(value)


def _case(text: str, runtime: int | None) -> dict:
    # The runner quotes first_error without escaping quotes in its contents.
    # Only this last field is free text. Never include it in public data or errors.
    columns = text.split(",", 8)
    if len(columns) != 9:
        raise Problem("智远 ATS 用例记录不完整")
    suite, name, status, code, it, ill, errs, elapsed, first_error = columns
    rc = _integer(code)
    iterations = _integer(it, optional=True)
    illegal = _integer(ill, optional=True)
    errors = _integer(errs)
    if rc > 255 or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,9})?", elapsed):
        raise Problem("智远 ATS 用例退出码或耗时无效")

    # Follow run-ats.sh's precedence. SIGILL deliberately requested by a case
    # is part of the stimulus; it is distinct from the number of ERROR lines.
    if rc == 124:
        allowed = ("TIMEOUT",)
    elif rc:
        allowed = ("CRASH",)
    elif errors:
        allowed = ("FAIL",)
    else:
        allowed = ("PASS", "NOFINISH")
    if status not in allowed:
        raise Problem("智远 ATS 用例状态未知或与退出码、错误数矛盾")
    if status == "PASS" and (not iterations or illegal is None or illegal > iterations
                             or (runtime is not None and iterations != runtime)):
        raise Problem("智远 ATS 通过用例缺少有效的完整迭代记录")
    case = {"suite": suite, "name": name, "status": status, "rc": rc, "iterations": iterations,
            "expected_illegal": illegal, "errors": errors, "elapsed_s": float(elapsed)}
    # Only expose fixed categories. In this pinned framework.h, line 932 is
    # the pre-instruction register dump in check_single_error's mismatch branch.
    if status == "FAIL":
        if "Unexpected illegal instruction signal" in first_error:
            case["diagnostic"] = "意外非法指令"
        elif "framework.h:932 " in first_error and " preinst value " in first_error:
            case["diagnostic"] = "寄存器自检不符"
        else:
            case["diagnostic"] = "其他错误"
    return case


def _group(cases: list[dict]) -> dict:
    counts = Counter(c["status"] for c in cases)
    if counts["NOT_RUN"] or counts["TIMEOUT"]:
        status = "ERROR"
    elif counts["PASS"] != len(cases):
        status = "FAIL"
    else:
        status = "PASS"
    return {"expected": len(cases), "counts": dict(counts), "status": status}


def parse_summary(csv_text: str, expected: dict[str, list[str]], *, runtime: int | None = None) -> dict:
    """Return every planned case in inventory order, including missing results."""
    if not isinstance(expected, dict) or not expected:
        raise Problem("智远 ATS 测试清单为空")
    planned = set()
    for suite, names in expected.items():
        checked_name(suite, "ATS 套件名")
        if not isinstance(names, list) or not names:
            raise Problem("智远 ATS 套件未包含用例")
        for name in names:
            checked_name(name, "ATS 用例名")
            if (suite, name) in planned:
                raise Problem("智远 ATS 清单有重复用例")
            planned.add((suite, name))

    rows = csv_text.splitlines()
    if not rows or rows[0] != HEADER:
        raise Problem("智远 ATS 板端结果表头不匹配")
    observed = {}
    for line in rows[1:]:
        row = _case(line, runtime)
        key = row["suite"], row["name"]
        if key not in planned or key in observed:
            raise Problem("智远 ATS 结果含清单外或重复用例")
        observed[key] = row

    cases, suites = [], []
    for suite, names in expected.items():
        group = []
        for name in names:
            row = observed.get((suite, name))
            if row is None:
                row = {"suite": suite, "name": name, "status": "NOT_RUN", "rc": None,
                       "iterations": None, "expected_illegal": None, "errors": None, "elapsed_s": None}
            group.append(row)
        suites.append({"id": suite, **_group(group)})
        cases.extend(group)
    return {"suites": suites, "cases": cases, **_group(cases)}
