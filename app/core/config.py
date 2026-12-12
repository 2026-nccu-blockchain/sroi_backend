from functools import lru_cache


from pydantic import field_validator
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    """Application runtime settings.

    Attributes:
        app_name: Public application name.
        app_version: Semantic version for the API.
        environment: Runtime environment marker, e.g. local or production.
        debug: Enables debug mode when set to True.
        api_v1_prefix: Prefix for version 1 API routes.
    """

    app_name: str = "SROI Backend"
    app_version: str = "0.1.0"
    environment: str = "local"
    sroi_debug: bool = False
    api_v1_prefix: str = "/api/v1"
    secret_key: str
    jwt_algorithm: str
    database_url: str 
    jwt_expiration_minutes: int 
    max_requests: int
    window_seconds: int
    # 前後端同網域（nginx 轉發）時不需要；前端在其他網域才填，例如 ["https://app.example.com"]
    cors_origins: list[str] = []
    # 前端網址：寄給校外人士的邀請信連結用，例如 https://sroi.example.com（結尾不要加 /）
    frontend_base_url: str = "http://localhost:5173"
    admin_email: str | None = None
    admin_password: str | None = None
    admin_name: str = "管理員"
    brevo_api_key: str = ""
    brevo_sender_email: str = ""
    brevo_sender_name: str = "SROI"
    brevo_welcome_template_id: int = 0

    @field_validator("frontend_base_url")
    @classmethod
    def _require_scheme(cls, value: str) -> str:
        """前端網址必須含 http(s)://，否則信件裡的圖片與連結會變成相對路徑而失效"""
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("FRONTEND_BASE_URL 必須以 http:// 或 https:// 開頭")
        return value

    class Config:
        env_file = ".env"


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance.

    Returns:
        Settings: The singleton settings object.
    """
    return Settings()
