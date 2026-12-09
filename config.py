from pydantic_settings import BaseSettings, SettingsConfigDict
from app.dashboard_workspace import load_shared_environment

class Settings(BaseSettings):
    webull_app_key: str = ""
    webull_app_secret: str = ""
    webull_region_id: str = "th"
    
    database_url: str = ""
    gemini_api_key: str = ""

    # ดึงค่าจากไฟล์ .env อัตโนมัติ
    model_config = SettingsConfigDict(env_file=".env" if load_shared_environment() else None, env_file_encoding="utf-8", extra="ignore")

settings = Settings()
