"""Every tuning value in one place.

Hidden settings may override the intervals so integration tests run in
seconds; the chart never sets them.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Tuning:
    check_interval: float = 60.0
    # Also the time between background reads of a login: a local holder, or a
    # failed auth-link read of a login that holds no mapped role.
    pending_read_interval: float = 900.0
    daily_refresh_interval: float = 86400.0
    # Fraction of XNAT time that background work takes while check work waits.
    background_share: float = 0.25
    xnat_request_delay: float = 0.1
    credentials_stop: float = 21600.0
    list_retry: float = 900.0
    xnat_account_timeout: float = 5.0
    xnat_list_timeout: float = 30.0
    keycloak_timeout: float = 10.0
    # One Keycloak check's reads stop starting after this; the worker loop runs
    # nothing else meanwhile.
    keycloak_check_limit: float = 30.0
    group_page_size: int = 100
    member_page_size: int = 500
    max_pages: int = 1000
    token_refresh_fraction: float = 0.2
    default_token_lifetime: float = 60.0
    # ADR 0049: a create call or an enable that fails this often within the
    # window makes a blocked user.
    account_failures_before_block: int = 3
    account_failure_window: float = 1800.0


HIDDEN = (
    "check_interval",
    "pending_read_interval",
    "daily_refresh_interval",
    "xnat_request_delay",
    "credentials_stop",
    "list_retry",
)
