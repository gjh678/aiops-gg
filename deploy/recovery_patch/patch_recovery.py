# -*- coding: utf-8 -*-
"""在服务器上应用「症状探针」补丁。

设计原则：
1. **只增不改语义**：新增文件直接拷贝，已有文件只做插入式 patch；
2. **先备份**：每个被改的文件留 .bak-时间戳，可一键回滚；
3. **锚点不匹配就跳过**：服务器上可能已有演练补丁，宁可跳过让人工合并，也不整文件覆盖；
4. **默认 dry-run**：不加 --apply 只打印将要做的改动。

用法（在服务器上，从解压后的目录执行）：

    python3 deploy/recovery_patch/patch_recovery.py --root /root/aiops --dry-run
    python3 deploy/recovery_patch/patch_recovery.py --root /root/aiops --apply
    python3 deploy/recovery_patch/patch_recovery.py --root /root/aiops --rollback
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

STAMP = datetime.now().strftime("%Y%m%d-%H%M%S")

NEW_FILES = [
    ("app/recovery.py", "app/recovery.py"),
    ("app/api/recovery_routes.py", "app/api/recovery_routes.py"),
]

# (相对路径, 标识, 旧片段, 新片段)
PATCHES: list[tuple[str, str, str, str]] = [
    (
        "app/config.py",
        "recovery_interval_s",
        "    scrape_timeout_s: float = Field(default=15.0, gt=0)\n",
        "    scrape_timeout_s: float = Field(default=15.0, gt=0)\n"
        "\n"
        "    # ---------- 恢复验证（症状探针） ----------\n"
        "    # 连续 N 次满足期望区间才算恢复；间隔不要小于 Prometheus 的抓取间隔。\n"
        "    recovery_interval_s: float = Field(default=10.0, gt=0)\n"
        "    recovery_max_wait_s: float = Field(default=120.0, gt=0)\n",
    ),
    (
        "app/main.py",
        "recovery_router",
        "from app.api.alert_routes import router as alert_router\n",
        "from app.api.alert_routes import router as alert_router\n"
        "from app.api.recovery_routes import router as recovery_router\n",
    ),
    (
        "app/main.py",
        "include_router(recovery_router)",
        "    app.include_router(alert_router)\n",
        "    app.include_router(alert_router)\n"
        "    app.include_router(recovery_router)\n",
    ),
    (
        "app/api/team_routes.py",
        "auto_check: bool = Field(default=False",
        "class VerificationRequest(BaseModel):\n"
        "    actor: str = Field(min_length=1, max_length=64)\n"
        "    verification: dict[str, Any] = Field(default_factory=dict)\n"
        "    passed: bool = True\n"
        "    note: str = Field(default=\"\", max_length=2000)\n",
        "class VerificationRequest(BaseModel):\n"
        "    actor: str = Field(min_length=1, max_length=64)\n"
        "    verification: dict[str, Any] = Field(default_factory=dict)\n"
        "    passed: bool = True\n"
        "    note: str = Field(default=\"\", max_length=2000)\n"
        "    # 先用症状探针自动验证，再关单。这一步不看 alert.status，直接查指标。\n"
        "    auto_check: bool = Field(default=False, description=\"自动跑恢复探针\")\n"
        "    alertname: str = Field(default=\"\", max_length=128, description=\"auto_check 时的告警名\")\n",
    ),
]

AUTO_CHECK_BLOCK = '''    if req.passed and not req.verification and not req.auto_check:
        raise HTTPException(status_code=422, detail="verification 不能为空：没有依据的关单不算关单")

    # 自动恢复验证：查症状，不查告警状态。
    # 告警状态要等整个 rate/increase 窗口滑过去才变 resolved，
    # 拿它当恢复依据会把工单永久卡在「已批准」。
    if req.auto_check and req.passed:
        if not req.alertname:
            raise HTTPException(status_code=422, detail="auto_check 需要提供 alertname")
        from app.recovery import RecoveryChecker
        from tools.prometheus import PrometheusClient
        from app.config import get_settings

        result = await RecoveryChecker(
            PrometheusClient(),
            interval_s=get_settings().recovery_interval_s,
            max_wait_s=get_settings().recovery_max_wait_s,
        ).wait_recovered(req.alertname)
        if not result.passed:
            raise HTTPException(
                status_code=409,
                detail=f"自动恢复验证未通过：{result.reason}",
            )
        req.verification = {**(req.verification or {}), "auto_check": result.to_dict()}
'''


def patch_auto_check(root: Path, apply: bool) -> str:
    """把验证入口换成 auto_check 版本。锚点不匹配就跳过。"""
    path = root / "app/api/team_routes.py"
    if not path.is_file():
        return "SKIP（文件不存在）"
    text = path.read_text(encoding="utf-8")
    if "auto_check and req.passed" in text:
        return "ALREADY"

    # 连同原来的 raise 一起替换，避免只换 if 留下一个无条件抛出的 raise
    pattern = re.compile(
        r'    if req\.passed and not req\.verification:\n'
        r'        raise HTTPException\(status_code=422, detail="[^"]*"\)\n'
    )
    match = pattern.search(text)
    if match is None:
        return "SKIP（锚点不匹配：验证入口可能已被改动，请手工合并）"

    new_text = text[: match.start()] + AUTO_CHECK_BLOCK + text[match.end():]

    # 可选：自动验证通过时不再强制人工 note
    old_note = '    if req.passed and case.status is TeamStatus.APPROVED and not req.note.strip():\n'
    new_note = '    if req.passed and case.status is TeamStatus.APPROVED and not req.note.strip() and not req.auto_check:\n'
    if old_note in new_text:
        new_text = new_text.replace(old_note, new_note, 1)

    if apply:
        path.with_suffix(path.suffix + f".bak-{STAMP}").write_text(text, encoding="utf-8")
        path.write_text(new_text, encoding="utf-8")
        return "APPLIED"
    return "WOULD APPLY"


def patch_verify_auto(root: Path, apply: bool) -> str:
    """`/{case_id}/verify-auto` 是演练用的第三档兜底，原来也走 sample_twice。

    探针优先；只有没探针（mode=unknown）才回退到两次采样。
    探针存在但不通过时**不能**回退——否则等于把滞后指标当成了第二意见。
    """
    path = root / "app/api/team_routes.py"
    if not path.is_file():
        return "SKIP（文件不存在）"
    text = path.read_text(encoding="utf-8")
    if "# recovery-probe: verify-auto" in text:
        return "ALREADY"

    anchor = (
        "    alert_name, instance = _alert_context(case)\n"
        "    verdict = await evidence.sample_twice(alert_name, instance, gap_s=15.0)\n"
    )
    if anchor not in text:
        return "SKIP（锚点不匹配：verify-auto 可能已被改动，请手工合并）"

    replacement = '''    alert_name, instance = _alert_context(case)
    # recovery-probe: verify-auto 先查症状，没有探针才回退到两次采样
    from app.config import get_settings
    from app.recovery import RecoveryChecker
    from tools.prometheus import PrometheusClient

    check = await RecoveryChecker(
        PrometheusClient(),
        interval_s=get_settings().recovery_interval_s,
        max_wait_s=get_settings().recovery_max_wait_s,
    ).wait_recovered(alert_name)

    if check.mode == "unknown":
        # 没有同名探针（也没找到规则），退回原来的两次采样
        verdict = await evidence.sample_twice(alert_name, instance, gap_s=15.0)
        verdict.setdefault("reasons", []).insert(0, f"无探针（{check.reason}），回退两次采样")
    elif check.passed:
        verdict = {
            "passed": True, "conclusive": True, "mode": "probe",
            "reasons": [check.reason], "before": None, "after": check.to_dict(),
        }
    else:
        # 探针存在但不通过：明确判未恢复，不能回退去“再试一次”
        verdict = {
            "passed": False, "conclusive": True, "mode": "probe",
            "reasons": [check.reason], "before": None, "after": check.to_dict(),
        }
'''

    if apply:
        path.with_suffix(path.suffix + f".bak-{STAMP}").write_text(text, encoding="utf-8")
        path.write_text(text.replace(anchor, replacement, 1), encoding="utf-8")
        return "APPLIED"
    return "WOULD APPLY"


HELPER = '''async def _recovery_verdict(alert_name: str, instance: str, *, fallback_gap: float = 15.0) -> dict[str, Any]:
    """症状探针优先；只有没有探针时才回退到两次采样。

    探针存在但不通过时**不能**回退——否则等于用滞后指标做第二意见。
    """
    from app.config import get_settings
    from app.recovery import RecoveryChecker
    from tools.prometheus import PrometheusClient

    check = await RecoveryChecker(
        PrometheusClient(),
        interval_s=get_settings().recovery_interval_s,
        max_wait_s=get_settings().recovery_max_wait_s,
    ).wait_recovered(alert_name)

    if check.mode == "unknown":
        verdict = await evidence.sample_twice(alert_name, instance, gap_s=fallback_gap)
        verdict.setdefault("reasons", []).insert(0, f"无探针（{check.reason}），回退两次采样")
        return verdict
    return {
        "passed": check.passed,
        "conclusive": True,
        "mode": "probe",
        "reasons": [check.reason],
        "before": None,
        "after": check.to_dict(),
    }


'''


def patch_call_sites(root: Path, apply: bool) -> str:
    """approve-execute / run-check 里的 sample_twice 换成统一助手。

    只改 4 个空格缩进的顶层调用，verify-auto 里 8 空格缩进的回退分支不动。
    """
    path = root / "app/api/team_routes.py"
    if not path.is_file():
        return "SKIP（文件不存在）"
    text = path.read_text(encoding="utf-8")
    if "_recovery_verdict(" in text:
        return "ALREADY"

    helper_anchor = "async def _close_on_evidence(\n"
    if helper_anchor not in text:
        return "SKIP（找不到 _close_on_evidence 锚点）"

    pattern = re.compile(
        r"^    verdict = await evidence\.sample_twice\(alert_name, instance, gap_s=(15\.0|8\.0)\)$",
        re.MULTILINE,
    )
    matches = pattern.findall(text)
    if not matches:
        return "SKIP（找不到 sample_twice 调用点）"

    new_text = text.replace(helper_anchor, HELPER + helper_anchor, 1)
    new_text = pattern.sub(
        lambda m: f"    verdict = await _recovery_verdict(alert_name, instance, fallback_gap={m.group(1)})",
        new_text,
    )

    if apply:
        path.with_suffix(path.suffix + f".bak-{STAMP}").write_text(text, encoding="utf-8")
        path.write_text(new_text, encoding="utf-8")
        return f"APPLIED（{len(matches)} 处）"
    return f"WOULD APPLY（{len(matches)} 处）"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="/root/aiops", help="服务器上的项目根目录")
    ap.add_argument("--apply", action="store_true", help="真正写入（默认 dry-run）")
    ap.add_argument("--dry-run", action="store_true", help="只打印，不写入（默认行为）")
    ap.add_argument("--rollback", action="store_true", help="恢复最近一次 .bak")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    if not (root / "app").is_dir():
        print(f"× 不是项目根目录：{root}")
        return 2

    if args.rollback:
        restored = 0
        for bak in sorted(root.rglob("*.bak-*")):
            target = bak.with_suffix("")  # 去掉 .bak-xxx 的后缀段
            # .bak- 在文件名里，用字符串切更稳
            target = Path(str(bak).split(".bak-")[0])
            if target.suffix in {".py", ".yml", ".yaml", ".json", ".env"}:
                shutil.copy2(bak, target)
                print(f"↩ 恢复 {target.relative_to(root)} ← {bak.name}")
                restored += 1
        print(f"完成，恢复 {restored} 个文件。请重启服务：systemctl restart aiops-platform")
        return 0

    print(f"目标：{root}")
    print(f"模式：{'APPLY' if args.apply else 'DRY-RUN'}\n")

    skipped = 0

    # 1) 新增文件
    bundle = Path(__file__).resolve().parents[2]  # deploy/recovery_patch/../..
    for src_rel, dst_rel in NEW_FILES:
        src = bundle / src_rel
        dst = root / dst_rel
        if not src.is_file():
            print(f"× 缺少 {src_rel}（请确认在解压后的包内执行）")
            return 2
        status = "OVERWRITE" if dst.exists() else "NEW"
        print(f"[{status}] {dst_rel}")
        if args.apply:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    # 2) 插入式 patch
    for rel, marker, old, new in PATCHES:
        path = root / rel
        if not path.is_file():
            print(f"[SKIP] {rel}：文件不存在")
            skipped += 1
            continue
        text = path.read_text(encoding="utf-8")
        if marker in text:
            print(f"[ALREADY] {rel}：{marker}")
            continue
        if old not in text:
            print(f"[SKIP] {rel}：锚点不匹配（{marker}）——请手工合并")
            skipped += 1
            continue
        print(f"[PATCH] {rel}：{marker}")
        if args.apply:
            path.with_suffix(path.suffix + f".bak-{STAMP}").write_text(text, encoding="utf-8")
            path.write_text(text.replace(old, new, 1), encoding="utf-8")

    # 3) 验证入口的整块替换
    status = patch_auto_check(root, args.apply)
    print(f"[{status}] app/api/team_routes.py：auto_check")

    # 4) 第三档兜底：verify-auto 也改成探针优先
    status = patch_verify_auto(root, args.apply)
    print(f"[{status}] app/api/team_routes.py：verify-auto")

    # 5) 其余调用点（approve-execute / run-check）统一走助手
    status = patch_call_sites(root, args.apply)
    print(f"[{status}] app/api/team_routes.py：sample_twice 调用点")

    print()
    if args.apply:
        print("写入完成。下一步：")
        print("  python3 -m compileall -q app        # 语法自检")
        print("  systemctl restart aiops-platform")
        print("  bash deploy/recovery_patch/verify_recovery.sh")
    else:
        print("这是 dry-run。确认无误后加 --apply。")

    if skipped:
        print(f"\n注意：{skipped} 处被跳过，说明服务器版本与本地不同，请按 README 手工合并。")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
