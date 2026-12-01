"""基线指标报告:把 run 结果聚合成可读表格 + JSON。"""

import json
from typing import Any

from src.eval.metrics import aggregate

# W4 验收目标(README §4.3.2 + 计划书 W4)
TARGETS: dict[str, Any] = {
    "pass_rate": 0.9,
    "success_rate": 0.9,
    "avg_key_finding_coverage": 0.95,
    "max_hallucination_rate": 0.01,
    "avg_mtta_seconds": 60.0,
    "total_tokens": 100_000,
}


def format_per_case(results: list[dict[str, Any]]) -> str:
    lines = [
        f"{'case':<34}{'verdict':<8}{'cov':>6}{'hallu':>7}{'mtta(s)':>9}{'tokens':>8}",
        "-" * 76,
    ]
    for r in results:
        m = r.get("metrics", {})
        lines.append(
            f"{r['case_slug']:<34}{m.get('verdict', ''):<8}"
            f"{m.get('key_finding_coverage', 0):>6.2f}"
            f"{m.get('hallucination_rate', 0):>7.2f}"
            f"{m.get('mtta_seconds', 0):>9.2f}"
            f"{m.get('token_total', 0):>8}"
        )
    return "\n".join(lines)


# 指标方向:GE 表示越大越好,LE 表示越小越好
_GE_PCT = ("pass_rate", "success_rate", "avg_key_finding_coverage")
_LE_PCT = ("max_hallucination_rate",)
_LE_RAW = ("avg_mtta_seconds", "max_mtta_seconds", "total_tokens")


def format_summary(agg: dict[str, Any]) -> str:
    lines = ["", "== 基线汇总 ==", "-" * 48]
    for key, target in TARGETS.items():
        actual = agg.get(key)
        if actual is None:
            continue
        if key in _GE_PCT:
            ok = actual >= target
            lines.append(
                f"{key:<30}{actual:>8.2%}  (target ≥{target:.0%}) {'OK' if ok else '未达标'}"
            )
        elif key in _LE_PCT:
            ok = actual <= target
            lines.append(
                f"{key:<30}{actual:>8.2%}  (target ≤{target:.0%}) {'OK' if ok else '未达标'}"
            )
        elif key in _LE_RAW:
            ok = actual <= target
            lines.append(f"{key:<30}{actual:>8}  (target ≤{target}) {'OK' if ok else '未达标'}")
        else:
            lines.append(f"{key:<30}{actual:>8}")
    return "\n".join(lines)


def build_report(results: list[dict[str, Any]]) -> dict[str, Any]:
    agg = aggregate([r["metrics"] for r in results])
    return {"per_case": results, "summary": agg, "targets": TARGETS}


def render_text(results: list[dict[str, Any]]) -> str:
    agg = aggregate([r["metrics"] for r in results])
    return "\n".join([format_per_case(results), format_summary(agg)])


def render_json(results: list[dict[str, Any]]) -> str:
    return json.dumps(build_report(results), ensure_ascii=False, indent=2)
