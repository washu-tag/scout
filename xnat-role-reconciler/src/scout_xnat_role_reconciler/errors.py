"""Failure classes. The worker reacts to each differently, so they never merge.

Messages carry the service, the call and the status only: a response body can
hold profile data or a credential, so none is kept.
"""


class ReconcilerError(Exception):
    def __init__(self, service: str, call: str, status: int = 0) -> None:
        self.service = service
        self.call = call
        self.status = status
        super().__init__(f"{service} {call} status={status}")


class Unavailable(ReconcilerError):
    """Transport error, timeout, 502/503/504, or a refused Keycloak token."""


class SigninRejected(ReconcilerError):
    """XNAT refused the reconciler's credentials."""


class AccessRefused(SigninRejected):
    """XNAT answered 403 to a list or settings read with a valid session: the
    reconciler's account lost the access it needs."""


class SigninFailed(ReconcilerError):
    """Sign-in could not be completed: an answer other than 2xx, 401 or 403,
    no session ID, or an unreadable password."""


class RequestFailed(ReconcilerError):
    """Any other non-2xx answer; affects only the request's account or mapping."""


class BadResponse(ReconcilerError):
    """A 2xx answer whose body does not have the expected shape."""


class UnusableSetting(BadResponse):
    """A site setting whose value is not one login: `reason` is `empty`,
    `not_text` or `not_a_login`; the value itself is not kept."""

    def __init__(self, service: str, call: str, status: int, reason: str) -> None:
        self.reason = reason
        super().__init__(service, call, status)
