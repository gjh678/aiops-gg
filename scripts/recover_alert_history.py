#!/usr/bin/env python3
"""把备份里的历史告警合并回当前 alerts.jsonl。

安全策略：
- 先备份当前文件；
- 按 id / (fingerprint, received_at, alertname) 去重；
- 恢复记录标记为 historical_recovered，state=resolved，避免旧 firing 重新计入未处理；
- 保留 original_state/original_status，审计可追溯。
"""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def load(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


def key(item: dict[str, Any]) -> tuple[str, ...]:
    if item.get("id"):
        return ("id", str(item["id"]))
    return (
        "fp",
        str(item.get("fingerprint") or ""),
        str(item.get("received_at") or ""),
        str(item.get("alertname") or ""),
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--current", required=True)
    parser.add_argument("--backup", required=True)
    parser.add_argument("--archive", default="")
    args = parser.parse_args()

    current_path = Path(args.current)
    backup_path = Path(args.backup)
    current = load(current_path)
    backup = load(backup_path)
    if not backup:
        raise SystemExit(f"备份没有可恢复记录：{backup_path}")

    existing = {key(x) for x in current}
    restored = skipped = 0
    restored_at = now()
    for source in backup:
        k = key(source)
        if k in existing:
            skipped += 1
            continue
        item = dict(source)
        original_state = item.get("state") or ("resolved" if item.get("status") == "resolved" else "open")
        original_status = item.get("status") or "firing"
        item["original_state"] = original_state
        item["original_status"] = original_status
        item["data_class"] = "historical_recovered"
        item["restored_from"] = str(backup_path)
        item["restored_at"] = restored_at
        item["state"] = "resolved"
        item["status"] = "resolved"
        item["resolved_at"] = item.get("resolved_at") or restored_at
        item["resolved_by"] = "历史恢复"
        item["resolution"] = (
            "从备份恢复的历史告警；原始状态 "
            f"{original_state}/{original_status}；仅用于展示，不再触发"
        )
        current.append(item)
        existing.add(k)
        restored += 1

    # 现有 4 条是演示种子，标记出来，避免以后被误当成真实告警。
    for item in current:
        if not item.get("data_class"):
            item["data_class"] = "demo_fixture"

    # 按接收时间升序落盘；recent() 会反转成最新在前。
    current.sort(key=lambda x: str(x.get("received_at") or ""))
    archive = Path(args.archive) if args.archive else current_path.with_name(
        current_path.name + ".bak-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    )
    if current_path.exists():
        shutil.copy2(current_path, archive)
        archive.chmod(0o600)
    tmp = current_path.with_suffix(current_path.suffix + ".tmp")
    tmp.write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in current) + "\n",
        encoding="utf-8",
    )
    tmp.chmod(0o600)
    tmp.replace(current_path)
    print(json.dumps({
        "before": len(load(archive)) if archive.exists() else 0,
        "after": len(current),
        "restored": restored,
        "skipped_duplicates": skipped,
        "archive": str(archive),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
