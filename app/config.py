"""运行配置：全部来自环境变量（前缀 LLM_LENS_）或 .env 文件。"""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """代理配置。字段名会自动映射为 LLM_LENS_<大写字段名>。"""

    model_config = SettingsConfigDict(
        env_prefix="LLM_LENS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # OpenAI 协议上游，默认官方；可指向任意兼容 OpenAI 协议的网关
    upstream: str = "https://api.openai.com"
    # Anthropic 协议上游；/v1/messages 会转发到这里
    anthropic_upstream: str = "https://api.anthropic.com"
    # SQLite 文件路径；容器内建议挂载卷
    db_path: str = "llm-lens.db"

    host: str = "127.0.0.1"
    port: int = 8787

    # 保留天数，<=0 表示不清理
    retention_days: int = 0
    # preview 截断字符数
    preview_chars: int = 80

    # 异步写库参数
    queue_size: int = 10000
    batch_size: int = 100
    flush_interval_ms: int = 500

    # 上游请求超时（秒）
    request_timeout: float = 600.0


def get_settings() -> Settings:
    """返回一份新的配置实例（读取当前进程环境）。"""
    return Settings()
