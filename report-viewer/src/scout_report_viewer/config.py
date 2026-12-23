from pydantic import PositiveInt, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


ALLOWED_JWT_ALGS: tuple[str, ...] = ("RS256",)


class Settings(BaseSettings):
    """Service-wide config, populated from the environment.

    All defaults are dev-friendly; production values come from the Helm
    chart's env block (rendered by `ansible/roles/report_viewer`).
    """

    model_config = SettingsConfigDict(env_prefix="REPORT_VIEWER_", case_sensitive=False)

    # HTTP
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "info"
    # Idle keep-alive seconds; keep above the fronting proxy's idle timeout (Traefik
    # 90s, AWS ALB 60s by default) so the proxy closes idle connections first.
    timeout_keep_alive: PositiveInt = 120

    external_url: str

    # Postgres
    database_url: str = (
        "postgresql://report_viewer:report_viewer@localhost:5432/report_viewer"
    )

    # Trino connection
    trino_host: str = "trino"
    trino_port: int = 8080
    trino_scheme: str = "http"
    trino_catalog: str = "delta"
    trino_schema: str = "default"
    trino_zone: str = "clinical"
    trino_auth_token_url: str = ""
    trino_auth_client_id: str = "report_viewer_svc"
    trino_auth_client_secret: str = ""

    # OIDC settings for inbound JWT validation.
    oidc_jwks_url: str = ""
    oidc_audience: str = "report-viewer"
    oidc_issuer: str = ""
    # Client id whose resource_access.<id>.roles claim populates User.roles
    # for role-gated action buttons. Must match the bearer-only
    # "report-viewer" Keycloak client provisioned in scout-realm.json.
    oidc_roles_client_id: str = "report-viewer"

    # Path to the action-catalog YAML the Helm chart renders into a
    # ConfigMap and mounts here. Missing file (e.g. local dev without the
    # chart) falls back to actions.py's built-in defaults.
    action_catalog_path: str = "/app/action-catalog/catalog.yaml"

    # Directory of per-action invoke-token files, one per backend-call
    # action id, mounted from a Secret (actions-secret.yaml) - kept out of
    # the action catalog itself, which lives in a ConfigMap with no
    # access-control distinction from other config. A missing file just
    # means that action has no token to forward.
    action_tokens_path: str = "/app/action-tokens"

    # Actions other charts publish as labeled ConfigMaps (actions.py). The
    # namespace is "ALL" or a comma-separated list.
    action_discovery_enabled: bool = False
    action_discovery_namespace: str = "ALL"
    action_discovery_ttl_seconds: PositiveInt = 30

    # Header an authenticating proxy forwards the user's access token in (an AWS
    # ALB sends X-Amzn-Oidc-Accesstoken); validated like a Bearer. Empty disables.
    forwarded_token_header: str = ""

    # Chat origin the SPA postMessages to (iframe height + Discuss/Refine).
    # Rendered into GET /api/config; empty disables cross-frame messaging.
    chat_origin: str = ""

    # The platform's name in the SPA's title and text.
    product_name: str = "XNAT"

    # Max rows returned by the full-cohort fetch (GET /rows). The SPA holds
    # these in memory and does sort/filter/paginate client-side. A larger cohort
    # is truncated and the SPA shows a "showing first N" banner.
    max_cohort_rows: int = 50000

    # Query-result cache (cache.py). An empty valkey_url or opa_url, or a TTL of
    # 0, turns it off.
    cache_ttl_seconds: int = 4 * 3600
    valkey_url: str = ""
    valkey_username: str = ""
    valkey_password: str = ""
    valkey_timeout_seconds: float = 0.5
    opa_url: str = ""
    # A name resolving to every OPA replica (its headless Service), each asked for
    # the fingerprint; empty asks only opa_url.
    opa_replicas_host: str = ""
    opa_timeout_seconds: float = 2.0
    # How old the user bundle must be before results are stored: longer than
    # OPA's bundle polling max delay, so every replica has it.
    cache_bundle_age_seconds: float = 15.0
    # How often the Delta versions of a cached query's input tables are re-read.
    cache_version_refresh_seconds: float = 60.0
    # How long readiness waits for the startup read of every table's version.
    cache_warm_up_seconds: float = 30.0

    @model_validator(mode="after")
    def _issuer_required_with_jwks(self) -> "Settings":
        if self.oidc_jwks_url and not self.oidc_issuer:
            raise ValueError(
                "REPORT_VIEWER_OIDC_ISSUER must be set when "
                "REPORT_VIEWER_OIDC_JWKS_URL is configured"
            )
        return self


settings = Settings()
