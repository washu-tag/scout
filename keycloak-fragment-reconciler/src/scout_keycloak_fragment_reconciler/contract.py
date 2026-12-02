"""What every fragment document shares, whatever its kind.

A document is one YAML mapping in a labelled ConfigMap's `data`. Its
`apiVersion` says which contract it was written against and its `kind` which
model reads the rest: `fragment` for a KeycloakFragment, `principal` for an
AppPrincipal.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import yamlio

API_VERSION = "keycloak.scout.xnat.org/v1alpha1"

# Conservative on purpose: these reach admin-API URL paths and token claims.
NAME_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}$"

Name = Annotated[str, Field(pattern=NAME_PATTERN)]


class FragmentError(ValueError):
    """A document that will not be applied, with a message an author can act on."""


class SecretRef(BaseModel):
    """A pointer to a Secret in the document's own namespace, never a secret.

    Read by name under a `resourceNames`-scoped grant the app's own chart must
    supply; without it the document is rejected for an unreadable secretRef.
    """

    model_config = ConfigDict(extra="forbid")

    name: Name
    # A detail of the app's own chart rather than of the contract.
    key: str = "client-secret"


def load(text: str) -> dict:
    """One document as a mapping with a supported apiVersion."""
    try:
        raw = yamlio.safe_load(text)
    # Broad on purpose: one author's document must never abort the pass.
    except Exception as exc:
        raise FragmentError(f"not valid YAML: {exc}") from None
    if not isinstance(raw, dict):
        raise FragmentError("a fragment must be a YAML mapping")

    # Before the body: telling an author their `roles` field is wrong is
    # misleading when the real answer is an unrecognised apiVersion.
    api_version = raw.get("apiVersion")
    if api_version != API_VERSION:
        raise FragmentError(
            f"apiVersion {api_version!r} is not supported by this reconciler "
            f"(expected {API_VERSION}); skipping the whole document"
        )
    return raw


def validate[M: BaseModel](model: type[M], raw: dict, kind: str) -> M:
    if raw.get("kind") != kind:
        raise FragmentError(f"kind {raw.get('kind')!r} is not {kind}")
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        raise FragmentError("; ".join(_problems(exc))) from None


def _problems(exc: ValidationError) -> list[str]:
    out = []
    for error in exc.errors():
        where = ".".join(str(part) for part in error["loc"]) or "(document)"
        out.append(f"{where}: {error['msg']}")
    return out
