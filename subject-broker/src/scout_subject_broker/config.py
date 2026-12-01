from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SUBJECT_BROKER_", case_sensitive=False
    )

    port: int = 8080

    api_token: str = Field(min_length=1)
    label_prefix: str = Field(default="M", pattern=r"^[A-Za-z0-9]+$")

    database_url: str = Field(min_length=1)

    # "fixture" reads linked-ID groups from fixture_path instead of querying Trino.
    resolver: Literal["trino", "fixture"] = "trino"
    fixture_path: str = "/app/fixture/patients.json"

    trino_host: str = "trino"
    trino_port: int = 8443
    trino_ca_cert: str | None = None
    trino_auth_token_url: str = ""
    trino_auth_client_id: str = ""
    trino_auth_client_secret: str = ""


settings = Settings()
