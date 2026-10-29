# -*- coding: utf-8 -*-
"""离线评测入口：读取 evidence/cases.json，写出基线报告。

可在任意 cwd 运行；默认路径都相对仓库根解析。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

KERNEL_ROOT = Path(__file__).resolve().parent
REPO_ROOT = KERNEL_ROOT.parent
sys.path.insert(0, str(KERNEL_ROOT))

from aiops.eval import evaluate_manifest, write_report  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    # Windows 管道默认 locale 编码会吞中文，显式统一 UTF-8。
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="离线评测 harness（只读 trace，不连服务器）")
    parser.add_argument("--manifest", default=str(REPO_ROOT / "evidence" / "cases.json"))
    parser.add_argument(
        "--out-md", default=str(REPO_ROOT / "docs" / "reports" / "eval-baseline.md")
    )
    parser.add_argument(
        "--out-json", default=str(REPO_ROOT / "docs" / "reports" / "eval-baseline.json")
    )
    args = parser.parse_args(argv)

    try:
        summary = evaluate_manifest(args.manifest)
    except (FileNotFoundError, ValueError) as e:
        print(f"评测失败：{e}", file=sys.stderr)
        return 2

    md_path, json_path = write_report(summary, markdown_path=args.out_md, json_path=args.out_json)
    print(f"有效运行 N={summary['eligible_runs']}"
          f"（成功加载 {summary['valid_loaded_runs']} / 加载失败 {summary['failed_loaded_runs']}）"
          f"，已排除 {len(summary['excluded_runs'])} 条")
    print(f"成功率：{summary['success_rate']}")
    print(f"根因准确率 Avg@1：{summary['root_cause_accuracy_avg_at_1']}"
          f"（{summary['labeled_runs']} 条有标准答案）")
    print(f"stop_reason：{summary['stop_reasons']}")
    print(f"报告：{md_path}")
    print(f"JSON：{json_path}")
    print("注意：N 很小时不能据此做统计显著性结论。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
