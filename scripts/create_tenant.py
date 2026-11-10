#!/usr/bin/env python3
"""创建租户与一次性访问令牌。

用法：
  python scripts/create_tenant.py --tenant acme --name "Acme 客户" --user owner

令牌只打印一次；数据库只保存 SHA-256 摘要。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.identity import IdentityStore  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="创建 AIOps 租户")
    parser.add_argument("--tenant", required=True, help="租户 ID，仅字母数字 -_")
    parser.add_argument("--name", required=True, help="租户显示名")
    parser.add_argument("--user", default="owner", help="初始用户 ID")
    parser.add_argument("--role", default="owner", choices=["owner", "admin", "viewer"])
    parser.add_argument("--token", default=None, help="可选：指定 token；默认随机生成")
    args = parser.parse_args()

    settings = get_settings()
    store = IdentityStore(settings.tenant_db_path)
    token = store.create_tenant(
        args.tenant,
        args.name,
        user_id=args.user,
        role=args.role,
        token=args.token,
    )
    print("租户创建成功。请立即保存下面的 token（只显示一次）：")
    print(token)
    print("前端请求头：X-Access-Token=" + token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
