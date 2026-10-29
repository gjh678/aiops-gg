# -*- coding: utf-8 -*-
"""内核配置。

一句话：**实验的「配置对比」靠改这里**（提示词 / 模型档位 / 上下文策略 / 工具调度），
所以所有可调项都集中在本文件，不散落在各处。

配置来源只有环境变量，不读配置文件——避免密钥落盘。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# 内核项目根（kernel/）。落盘路径一律相对它解析——
# 否则「在哪个目录下跑，产物就落在哪」，实验数据会散得到处都是。
KERNEL_ROOT = Path(__file__).resolve().parents[1]


def resolve_data_dir(value: str | Path) -> Path:
    """相对路径按项目根解析；绝对路径原样。"""
    p = Path(value)
    return p if p.is_absolute() else (KERNEL_ROOT / p)


def _int(key: str, default: int) -> int:
    try:
        return int(os.environ[key])
    except (KeyError, ValueError):
        return default


def _float(key: str, default: float) -> float:
    try:
        return float(os.environ[key])
    except (KeyError, ValueError):
        return default


@dataclass
class Settings:
    """一次运行的全部可调参数。"""

    # ---- LLM ----
    model: str = "deepseek-chat"
    base_url: str = "https://api.deepseek.com/v1"
    api_key: str = ""
    temperature: float = 0.2

    # ---- 终止条件（四重）----
    max_steps: int = 12             # ① 显式 finish 之外的第二重：步数上限
    timeout_s: float = 300.0        # ② 墙钟超时
    max_tokens: int = 200_000       # ③ token 预算
    max_cost_yuan: float = 1.0      # ③ 费用预算
    repeat_window: int = 3          # ④ 重复动作检测窗口

    # ---- 上下文策略 ----
    obs_summary_chars: int = 400    # 单条观测进上下文的摘要上限
    max_obs_kept: int = 20          # 上下文里最多保留几条观测（更早的只留引用）

    # ---- 落盘 ----
    data_dir: str = "data"

    # ---- 运维环境（工具层用）----
    ssh_host: str = "ubuntu@101.34.27.38"
    ssh_timeout_s: int = 30
    prom_url: str = "http://localhost:9090"
    tool_timeout_s: float = 35.0     # 单次工具调用墙钟上限
    tool_max_retries: int = 2        # 只读幂等工具的额外重试次数
    tool_retry_backoff_s: float = 0.25

    # 运行期累计（不是配置，放这儿方便随 Settings 一起传递）
    trace_id: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            model=os.environ.get("AIOPS_MODEL", cls.model),
            base_url=os.environ.get("AIOPS_BASE_URL", cls.base_url),
            api_key=os.environ.get("DEEPSEEK_API_KEY", ""),
            max_steps=_int("AIOPS_MAX_STEPS", cls.max_steps),
            timeout_s=_float("AIOPS_TIMEOUT_S", cls.timeout_s),
            max_tokens=_int("AIOPS_MAX_TOKENS", cls.max_tokens),
            max_cost_yuan=_float("AIOPS_MAX_COST", cls.max_cost_yuan),
            repeat_window=_int("AIOPS_REPEAT_WINDOW", cls.repeat_window),
            obs_summary_chars=_int("AIOPS_OBS_SUMMARY", cls.obs_summary_chars),
            max_obs_kept=_int("AIOPS_MAX_OBS_KEPT", cls.max_obs_kept),
            data_dir=os.environ.get("AIOPS_DATA_DIR", cls.data_dir),
            ssh_host=os.environ.get("AIOPS_SSH_HOST", cls.ssh_host),
            prom_url=os.environ.get("AIOPS_PROM_URL", cls.prom_url),
            tool_timeout_s=_float("AIOPS_TOOL_TIMEOUT_S", cls.tool_timeout_s),
            tool_max_retries=_int("AIOPS_TOOL_MAX_RETRIES", cls.tool_max_retries),
            tool_retry_backoff_s=_float(
                "AIOPS_TOOL_RETRY_BACKOFF_S", cls.tool_retry_backoff_s
            ),
        )
