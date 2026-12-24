"""Who is calling the portal MCP.

Tokens are Keycloak access tokens Claude Code obtained for the MCP client
(authorization code + PKCE). They are accepted only when they carry the MCP
audience *and* were issued to the MCP client (`azp`): a portal login token can
carry the MCP audience too, and an MCP token can carry the portal audience
(Keycloak's roles scope adds it), so `aud` alone cannot tell them apart.

The token is never forwarded anywhere; tools run in-process as the caller.
"""

import dataclasses
import logging

from jose import JWTError, jwt
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.jwt import TokenPayload, verify_token
from app.config import settings
from app.db.models.custom_user import CustomUser, GlobalRole
from app.services.user_provisioning import IdentityMismatchError, canonical_user_id, upsert_portal_user

logger = logging.getLogger(__name__)

# Claims of a rejected token an operator compares with the configured issuer, audience and client.
_LOGGED_CLAIMS = {
    "claimed_user": "preferred_username",
    "sub": "sub",
    "azp": "azp",
    "aud": "aud",
    "iss": "iss",
    "exp": "exp",
}


def shown(value: object, limit: int = 100) -> str:
    """Text that came from outside the server, short and on one line for the log."""
    text = repr(value)
    return text if len(text) <= limit else f"{text[: limit - 3]}..."


def _log_rejection(reason: str, token: str) -> None:
    """One line for a rejected token: why, and what the token says about itself. Never the token.

    The claims are read without verifying them, so they say what the token claims, not who called.
    """
    facts = [f"reason={reason!r}"]
    try:
        claims, header = jwt.get_unverified_claims(token), jwt.get_unverified_header(token)
    except JWTError:
        pass  # not a JWT: the reason is all there is to say
    else:
        facts += [f"{name}={shown(claims.get(claim))}" for name, claim in _LOGGED_CLAIMS.items()]
        facts.append(f"alg={shown(header.get('alg'))}")
    logger.info("admin-mcp token rejected: %s", " ".join(facts))


class McpTokenVerifier:
    """SDK ``TokenVerifier``: ``None`` makes the SDK answer 401, which sends Claude Code to log in again."""

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            payload = await verify_token(token, audience=settings.mcp_token_audience)
        except ValueError as e:
            _log_rejection(str(e), token)
            return None
        if payload.azp != settings.mcp_client_id:
            _log_rejection("issued to another client", token)
            return None
        return AccessToken(
            token=token,
            client_id=payload.azp,
            scopes=[],
            expires_at=payload.exp,
            subject=payload.sub,
            claims=dataclasses.asdict(payload),
        )


def current_token_payload() -> TokenPayload:
    """The verified token of the MCP request being handled."""
    access_token = get_access_token()
    if access_token is None or access_token.claims is None:
        raise ToolError("unauthenticated")
    return TokenPayload(**access_token.claims)


def caller_id() -> str:
    """The portal user id of the verified token being served, for the log; ``-`` when it cannot be read."""
    try:
        return canonical_user_id(current_token_payload()) or "-"
    except Exception:  # noqa: BLE001 — a log line must not replace the error it reports
        return "-"


async def require_mcp_super_user(db: AsyncSession) -> CustomUser:
    """The caller's portal user, provisioned like a portal login; super users only."""
    try:
        user = await upsert_portal_user(db, current_token_payload())
    except IdentityMismatchError as e:
        raise ToolError("Your account needs to be verified. Contact an administrator.") from e
    if user.global_role != GlobalRole.SUPER_USER:
        raise ToolError("super user only")
    return user
