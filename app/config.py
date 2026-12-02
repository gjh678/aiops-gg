"""集中配置：所有可变参数只在这里声明一次，其余模块一律从 get_settings() 取。"""

from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app import __version__


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---------- 应用 ----------
    app_name: str = "aiops-agent"
    app_version: str = __version__
    env: Literal["dev", "test", "prod"] = "dev"
    debug: bool = False
    host: str = "0.0.0.0"
    port: int = 8000

    # ---------- 日志 ----------
    log_level: str = "INFO"
    log_json: bool = False

    # ---------- LLM ----------
    llm_provider: str = "deepseek"
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    llm_timeout_s: float = Field(default=60.0, gt=0)
    llm_max_retries: int = Field(default=3, ge=0, le=10)
    llm_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    llm_max_tokens: int = Field(default=2048, gt=0)

    # ---------- 预算闸门（护栏层雏形） ----------
    # 单次运行 $0.20：2026-11-27 演练实测一轮三岗诊断约 $0.10，
    # 0.10 会让第二张工单直接 role_failed:diagnosis:budget；留出重试与复盘余量。
    budget_usd_per_run: float = Field(default=0.20, gt=0)
    budget_usd_per_day: float = Field(default=1.0, gt=0)

    # ---------- 访问控制 ----------
    # 留空 = 不校验（本地开发）。部署到公网时必须设置，否则任何人都能花你的 token。
    access_token: str = ""
    # 文档要求令牌不进 URL（会进访问日志/历史/截图）。页面用 localStorage + header。
    allow_query_token: bool = False

    # ---------- 工单归档 ----------
    tickets_dir: str = "tickets"

    # ---------- 动作账本（r9 赛时新增） ----------
    action_ledger_path: str = "ops/audit/action_ledger.jsonl"
    approval_ttl_s: int = Field(default=900, ge=60, le=86400)

    # ---------- 资产契约（W1） ----------
    assets_path: str = "ops/assets/assets.json"
    onboarding_db_path: str = "ops/state/onboarding.db"
    notify_log_path: str = "ops/state/notify.jsonl"
    feishu_webhook: str = ""
    feishu_secret: str = ""
    # 飞书自建应用机器人：收消息 + 主动回复
    feishu_app_id: str = ""
    feishu_app_secret: str = ""
    feishu_verification_token: str = ""
    feishu_encrypt_key: str = ""
    feishu_api_base: str = "https://open.feishu.cn"
    feishu_db_path: str = "ops/state/feishu.db"
    wecom_webhook: str = ""
    file_sd_dir: str = "ops/assets/targets"

    # ---------- 可观测数据源 ----------
    prometheus_url: str = "http://127.0.0.1:9090"
    loki_url: str = "http://127.0.0.1:3100"
    scrape_timeout_s: float = Field(default=15.0, gt=0)

    # ---------- P0 巡检（独立于三岗 Agent） ----------
    # 默认关闭，P0 试点通过 API/CLI 显式运行；需要每日自动巡检时再打开。
    inspection_enabled: bool = False
    inspection_scope_path: str = "ops/inspection/scope.json"
    inspection_db_path: str = "ops/state/inspection.db"
    inspection_report_dir: str = "ops/inspection/reports"
    inspection_daily_at: str = "08:30"
    inspection_interval_s: float = Field(default=30.0, ge=5.0)
    inspection_timeout_s: float = Field(default=10.0, gt=0, le=60.0)
    inspection_task_type: str = "daily_inspection"
    inspection_include_capacity: bool = True

    @model_validator(mode="after")
    def _prod_requires_access_token(self):
        # 生产环境不允许因为漏配 token 而静默关闭鉴权。
        if self.env == "prod" and not self.access_token.strip():
            raise ValueError("prod 环境必须配置 ACCESS_TOKEN")
        return self

    # ---------- 恢复验证（症状探针） ----------
    # 连续 N 次满足期望区间才算恢复；间隔不要小于 Prometheus 的抓取间隔。
    recovery_interval_s: float = Field(default=10.0, gt=0)
    recovery_max_wait_s: float = Field(default=120.0, gt=0)
    # 业务级恢复探针：HTTP + JSON 断言，优先级高于 PromQL 探针
    business_probes_path: str = "ops/probes/business.json"
    # 业务探针 worker：周期性探测，连续失败生成标准告警（默认关闭，部署时显式开启）
    business_probe_enabled: bool = False
    business_probe_interval_s: float = Field(default=5.0, ge=0.5)
    business_probe_fail_threshold: int = Field(default=3, ge=1)
    business_probe_recover_threshold: int = Field(default=3, ge=1)
    business_probe_state_path: str = "ops/state/business_probe_state.json"

    # ---------- 自动关单（高置信度误报） ----------
    # 只对「root_cause=none + 置信度达标 + 零处置步骤 + 证据引用完整」的工单生效。
    auto_close_false_positive: bool = True
    auto_close_min_confidence: float = Field(default=0.9, ge=0.0, le=1.0)

    # ---------- W2/W3 自动开案与只读诊断 ----------
    # off 时只保留 webhook 落库；on 才允许把合规告警排进只读三岗。
    aiops_autodiagnose: str = "off"
    aiops_execution_mode: str = "dry_run"       # dry_run | approval_required
    aiops_auto_remediate: str = "off"           # 本课题固定 off
    aiops_allow_execute: str = "0"              # 执行器底层开关
    event_db_path: str = "ops/state/events.db"
    # 逐调用成本账本（JSONL，服务重启不丢）
    cost_log_path: str = "ops/state/llm_calls.jsonl"
    # 当前模型档位选择（服务重启后保持）
    llm_state_path: str = "ops/state/llm_profile.json"
    # 聊天会话历史
    chat_db_path: str = "ops/state/chat.db"
    # 多租户知识与身份
    tenant_db_path: str = "ops/state/tenants.db"
    kb_db_path: str = "ops/state/kb.db"
    kb_upload_dir: str = "ops/state/kb_uploads"
    kb_max_upload_bytes: int = Field(default=5 * 1024 * 1024, gt=0, le=50 * 1024 * 1024)
    tool_audit_db_path: str = "ops/state/tool_audit.db"
    kb_vector_enabled: bool = False
    kb_vector_max_chunks: int = Field(default=120, ge=1, le=500)
    embedding_model: str = "text-embedding-v3"
    embedding_cache_path: str = "artifacts/embed_cache.json"
    # 系统助手只读端口探测：精确 host allowlist，默认只允许本机回环
    chat_probe_hosts: str = "127.0.0.1,localhost,::1"
    chat_probe_timeout_s: float = Field(default=1.2, gt=0, le=5)
    autodiagnose_min_severity: str = "critical"
    autodiagnose_min_age_s: int = 60
    # 赛事期间只让业务级告警自动开案；空 = 不限制（保持原有行为）
    autodiagnose_alert_allowlist: str = ""
    # 常驻故障演示靶子（demo-unreachable）不自动开案，避免持续烧预算；
    # 需要演示自动开案时把它置空。
    autodiagnose_skip_services: str = "demo-unreachable"
    autodiagnose_timeout_s: float = Field(default=300.0, gt=0)
    event_max_attempts: int = Field(default=3, ge=1, le=10)
    event_stale_s: int = Field(default=900, ge=60)
    worker_interval_s: float = Field(default=3.0, gt=0)


@lru_cache
def get_settings() -> Settings:
    """进程内单例。测试时用 get_settings.cache_clear() 重置。"""
    return Settings()
