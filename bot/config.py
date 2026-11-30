import os
from pathlib import Path

from dotenv import load_dotenv
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    Field,
    PositiveInt,
    SecretStr,
    model_validator,
)


class Settings(BaseModel):
    database_path: Path = Path("runtime/assistant.sqlite3")
    catalog_path: Path = Path("data/portfolio.json")
    ollama_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:11434")
    ollama_model: str = "qwen3.5:2b"
    ollama_api_key: SecretStr | None = None
    model_timeout: float = Field(68, ge=1, le=180)
    context_tokens: int = Field(4096, ge=4096, le=32768)
    site_url: AnyHttpUrl = AnyHttpUrl("https://kenaiservice.ru/")
    contact_url: AnyHttpUrl = AnyHttpUrl("https://kenaiservice.ru/#contact")
    github_profile_url: AnyHttpUrl = AnyHttpUrl("https://github.com/pasha-tsaran")
    vk_token: SecretStr | None = None
    vk_leads_token: SecretStr | None = None
    vk_owner_id: PositiveInt | None = None
    model_relay_url: AnyHttpUrl | None = None
    model_relay_secret: SecretStr | None = Field(None, min_length=32)

    @model_validator(mode="after")
    def validate_relay(self):
        if self.model_relay_url and (
            self.model_relay_url.scheme != "https" or not self.model_relay_secret
        ):
            raise ValueError("Для шлюза нужны HTTPS и MODEL_RELAY_SECRET")
        return self

    @classmethod
    def load(cls):
        load_dotenv(Path(".env"))
        return cls.model_validate(
            {
                k: os.environ[k.upper()]
                for k in cls.model_fields
                if os.environ.get(k.upper())
            }
        )
