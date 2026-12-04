"""Process configuration, read from the environment as Settings is built."""

from pydantic import Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .tuning import HIDDEN, Tuning

ENV_PREFIX = "XNAT_ROLE_RECONCILER_"

_DEFAULTS = Tuning()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX, extra="ignore")

    keycloak_url: str = "http://keycloak-service:8080"
    realm: str = "scout"
    client_id: str = "xnat_role_reconciler_svc"
    client_secret_file: str = ""
    xnat_url: str = "http://xnat"
    xnat_username: str = "xnat-role-reconciler"
    xnat_password_file: str = ""
    mappings: str = "[]"
    dry_run: bool = False
    port: int = Field(default=8080, ge=1024, le=65535)

    check_interval_seconds: float = Field(default=_DEFAULTS.check_interval, gt=0)
    pending_read_interval_seconds: float = Field(
        default=_DEFAULTS.pending_read_interval, gt=0
    )
    daily_refresh_interval_seconds: float = Field(
        default=_DEFAULTS.daily_refresh_interval, gt=0
    )
    xnat_request_delay_seconds: float = Field(
        default=_DEFAULTS.xnat_request_delay, gt=0
    )
    backoff_first_seconds: float = Field(default=_DEFAULTS.backoff_first, gt=0)
    backoff_cap_seconds: float = Field(default=_DEFAULTS.backoff_cap, gt=0)
    list_retry_seconds: float = Field(default=_DEFAULTS.list_retry, gt=0)
    credentials_stop_seconds: float = Field(default=_DEFAULTS.credentials_stop, gt=0)

    @field_validator("dry_run", mode="before")
    @classmethod
    def _strict_bool(cls, value: object) -> object:
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered not in ("true", "false"):
                raise ValueError("must be true or false")
            return lowered == "true"
        return value

    def tuning(self) -> Tuning:
        return Tuning(**{name: getattr(self, f"{name}_seconds") for name in HIDDEN})

    def changed_tuning(self) -> list[str]:
        return [
            f"{ENV_PREFIX}{name.upper()}_SECONDS"
            for name in HIDDEN
            if getattr(self, f"{name}_seconds") != getattr(_DEFAULTS, name)
        ]

    def __init__(self, **values: object) -> None:
        try:
            super().__init__(**values)
        except ValidationError as exc:
            raise SystemExit("; ".join(_problems(exc))) from None


class RequiredSettings(Settings):
    """Settings plus the fields that have no safe default; `main` uses this one."""

    client_secret_file: str = Field(min_length=1)
    xnat_password_file: str = Field(min_length=1)


def _problems(exc: ValidationError) -> list[str]:
    return [
        f"{ENV_PREFIX}{str(error['loc'][0]).upper()}: {error['msg']}"
        for error in exc.errors()
    ]
