# -*- coding: utf-8 -*-
"""把资产目录渲染成 Prometheus file_sd 目标文件。

用法：python scripts/gen_file_sd.py [--assets ops/assets/assets.json] [--out ops/assets/targets]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.assets import AssetError, Registry  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--assets", default="ops/assets/assets.json")
    ap.add_argument("--out", default="ops/assets/targets")
    args = ap.parse_args()
    try:
        reg = Registry.load(args.assets)
    except AssetError as exc:
        print(f"资产目录不合法：{exc}", file=sys.stderr)
        return 2
    paths = reg.write_file_sd(args.out)
    print(f"已生成 {len(paths)} 个文件：")
    for p in paths:
        print(" -", p)
    print("摘要：", reg.summary())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
