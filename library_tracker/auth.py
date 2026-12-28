"""Authentication user loading from OCI Vault."""

from __future__ import annotations

import base64
import json
from typing import Any

from .config import WebUserConfig

_ALLOWED_AREAS = {"library", "errors"}


def parse_users_secret(payload: str) -> tuple[WebUserConfig, ...]:
    """Validate the JSON document stored in the OCI Vault secret."""
    try:
        document: Any = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ValueError("OCI Vault user secret must contain valid JSON.") from exc

    raw_users = document.get("users") if isinstance(document, dict) else None
    if not isinstance(raw_users, list) or not raw_users:
        raise ValueError("OCI Vault user secret must contain a non-empty 'users' list.")

    users: list[WebUserConfig] = []
    seen_usernames: set[str] = set()
    for index, raw_user in enumerate(raw_users):
        if not isinstance(raw_user, dict):
            raise ValueError(f"User entry {index + 1} must be a JSON object.")

        username = raw_user.get("username")
        password = raw_user.get("password")
        is_admin = raw_user.get("is_admin", False)
        areas = raw_user.get("areas", [])
        if not isinstance(username, str) or not username.strip():
            raise ValueError(f"User entry {index + 1} must have a non-empty username.")
        if not isinstance(password, str) or not password:
            raise ValueError(f"User entry {index + 1} must have a non-empty password.")
        if not isinstance(is_admin, bool):
            raise ValueError(f"User entry {index + 1} 'is_admin' must be true or false.")
        if not isinstance(areas, list) or any(
            not isinstance(area, str) or area not in _ALLOWED_AREAS for area in areas
        ):
            raise ValueError(
                f"User entry {index + 1} 'areas' must contain only "
                "'library' and/or 'errors'."
            )

        username = username.strip()
        if username.casefold() in seen_usernames:
            raise ValueError(f"Duplicate username {username!r} in OCI Vault user secret.")
        seen_usernames.add(username.casefold())
        users.append(
            WebUserConfig(
                username=username,
                password=password,
                is_admin=is_admin,
                areas=tuple(dict.fromkeys(areas)),
            )
        )
    return tuple(users)


def load_users_from_oci(secret_ocid: str) -> tuple[WebUserConfig, ...]:
    """Read and decode the current user list from OCI Vault using instance principals."""
    if not secret_ocid.strip():
        raise ValueError("LIBRARY_TRACKER_WEB_USERS_SECRET_OCID must not be empty.")

    import oci

    signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
    client = oci.secrets.SecretsClient(config={}, signer=signer)
    try:
        response = client.get_secret_bundle(secret_id=secret_ocid, stage="CURRENT")
    except oci.exceptions.ServiceError as exc:
        raise RuntimeError(
            f"Unable to read OCI Vault user secret (HTTP {exc.status}, {exc.code})."
        ) from exc

    content = response.data.secret_bundle_content.content
    try:
        payload = base64.b64decode(content, validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("OCI Vault user secret must be base64-encoded UTF-8 JSON.") from exc
    return parse_users_secret(payload)
