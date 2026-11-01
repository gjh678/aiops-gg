"""集中配置：所有可变参数只在这里声明一次，其余模块一律从 get_settings() 取。"""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---------- 应用 ----------
    app_name: str = "aiops-agent"
    app_version: str = "0.2.0"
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
    budget_usd_per_run: float = Field(default=0.05, gt=0)
    budget_usd_per_day: float = Field(default=1.0, gt=0)

    # ---------- 访问控制 ----------
    # 留空 = 不校验（本地开发）。部署到公网时必须设置，否则任何人都能花你的 token。
    access_token: str = ""

    # ---------- 工单归档 ----------
    tickets_dir: str = "tickets"

    # ---------- 可观测数据源 ----------
    prometheus_url: str = "http://127.0.0.1:9090"
    loki_url: str = "http://127.0.0.1:3100"
    scrape_timeout_s: float = Field(default=15.0, gt=0)


@lru_cache
def get_settings() -> Settings:
    """进程内单例。测试时用 get_settings.cache_clear() 重置。"""
    return Settings()
