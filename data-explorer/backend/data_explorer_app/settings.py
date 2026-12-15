from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

CALLBACK_PATH = "/auth/callback"
MIB = 1024 * 1024


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DATA_EXPLORER_", hide_input_in_errors=True
    )

    oidc_issuer: str = "https://keycloak.localtest.me:9443/realms/scout"
    jwks_url: str = (
        "https://keycloak.localtest.me:9443/realms/scout/protocol/openid-connect/certs"
    )
    client_id: str = "data-explorer"
    client_secret: SecretStr | None = None
    session_secret: SecretStr | None = None
    # legacy-xnat brings that realm role to its holders, who see links to XNAT's own pages.
    scopes: str = "openid profile email legacy-xnat"
    session_max_age: int = Field(default=28800, ge=300, le=7 * 86400)
    xnat_url: str = "https://xnat.localtest.me:9443"
    xnat_api_url: str | None = None
    timeout_seconds: float = Field(default=60, gt=0)
    max_json_bytes: int = Field(default=24 * MIB, gt=0)
    max_image_bytes: int = Field(default=8 * MIB, gt=0)
    static_dir: Path = Path(__file__).parent / "static"
    app_url: str = "https://data-explorer.localtest.me:9443"
    frame_ancestors: str = "'none'"
    launchpad_url: str = ""
    download_read_timeout: float = Field(default=600, gt=0)
    download_buffer_bytes: int = Field(default=1024 * MIB, gt=0)
    # Below the chart's tmpSizeLimit, leaving room for each download's segment in use.
    download_spool_bytes: int = Field(default=3 * 1024 * MIB, gt=0)
    allow_launch: bool = False
    # Container Service commands Data Explorer offers, by wrapper or command name; empty offers all.
    processing_commands: list[str] = Field(default_factory=list, max_length=200)
    show_downloads: bool = True
    merge_inactive_subjects: bool = False
    llm_url: str = ""
    llm_model: str = ""
    llm_api: Literal["ollama", "openai"] = "ollama"
    llm_api_key: SecretStr | None = None
    llm_timeout_seconds: float = Field(default=45, gt=0)
    # Worklists, the download log, access requests and notices' records.
    database_url: SecretStr
    # The launchpad's in-cluster address, for its notices. Empty sends none.
    notifications_url: str = ""

    @model_validator(mode="after")
    def validate(self):
        if (
            "?" in self.app_url
            or "#" in self.app_url
            or not self.app_url.startswith(
                ("https://", "http://127.0.0.1:", "http://localhost:")
            )
        ):
            raise ValueError(
                "The public app URL must use HTTPS without a query or fragment."
            )
        if (
            self.session_secret
            and len(self.session_secret.get_secret_value().encode()) < 32
        ):
            raise ValueError("The session secret must be at least 32 bytes.")
        if any(ch in self.frame_ancestors for ch in ";,\r\n"):
            raise ValueError("frame_ancestors is a space-separated source list.")
        return self

    @property
    def redirect_uri(self) -> str:
        return self.app_url.rstrip("/") + CALLBACK_PATH

    @property
    def cookies_secure(self) -> bool:
        return self.app_url.startswith("https://")
