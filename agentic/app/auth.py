"""Identity via Keycloak (OIDC).

- login(): Resource-Owner-Password grant against Keycloak (demo convenience; a real app would use the
  browser Authorization Code + PKCE flow). Returns Keycloak's signed access token.
- verify(): validates the JWT signature against Keycloak's JWKS, plus issuer, audience and expiry.
"""
from __future__ import annotations

from dataclasses import dataclass

import httpx
import jwt

from . import config

ISSUER = f"{config.KEYCLOAK_URL}/realms/{config.KEYCLOAK_REALM}"
TOKEN_URL = f"{ISSUER}/protocol/openid-connect/token"
_jwks = jwt.PyJWKClient(f"{ISSUER}/protocol/openid-connect/certs", cache_keys=True)

APP_ROLES = {"data_admin", "finance_analyst", "crm_analyst", "support_agent", "marketing_intern"}


class AuthError(Exception):
    pass


@dataclass
class User:
    username: str
    name: str
    email: str
    roles: list[str]

    def as_policy_input(self) -> dict:
        return {"username": self.username, "roles": self.roles}


def login(username: str, password: str) -> dict:
    r = httpx.post(TOKEN_URL, data={"grant_type": "password", "client_id": config.KEYCLOAK_CLIENT_ID,
                                    "username": username, "password": password, "scope": "openid"}, timeout=15)
    if r.status_code != 200:
        raise AuthError(r.json().get("error_description", "Login failed"))
    return r.json()


def verify(token: str) -> User:
    try:
        key = _jwks.get_signing_key_from_jwt(token).key
        # leeway absorbs clock skew between the Docker VM (Keycloak) and the host
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=config.KEYCLOAK_CLIENT_ID,
                            issuer=ISSUER, leeway=30)
    except jwt.PyJWTError as e:
        raise AuthError(f"Invalid token: {e}") from e
    roles = [r for r in claims.get("realm_access", {}).get("roles", []) if r in APP_ROLES]
    return User(username=claims.get("preferred_username", claims["sub"]),
                name=claims.get("name", ""), email=claims.get("email", ""), roles=roles)
