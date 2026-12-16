"""Resolve the caller's identity from their ``sk-<jwt>`` LiteLLM key.

The key is minted by the backend (keys.py:_generate_sk_jwt) as ``sk-`` + a
HS256 JWT whose ``sub`` claim is a JSON string:
``{"keyId", "prjId"(=team_id), "keyType", "regUserId"(=user_id), "iat"}``.
We hold the same signing secret, so we decode it locally — no LiteLLM call.
"""

import json

from jose import JWTError, jwt
from pydantic import BaseModel


class Identity(BaseModel):
    user_id: str  # regUserId (사번)
    key_team_id: str  # prjId — the team the key was minted for


def identity_from_key(token: str, secret: str) -> Identity:
    """Decode a portal key into an Identity. Raises ValueError on any failure
    (empty token, a token of another kind, bad signature, malformed payload).
    The message is shown to the caller, so it says what was wrong with the token.

    The portal issues keys with the ``sk-`` prefix **stripped** (keys.py returns
    ``sk_key.removeprefix("sk-")``), so the token a caller actually holds has no
    ``sk-``. We therefore accept the JWT with or without a leading ``sk-`` —
    strip it if present, otherwise decode the token as-is.
    """
    if not isinstance(token, str) or not token.strip():
        raise ValueError("empty token")
    raw = token.strip().removeprefix("sk-")
    try:
        algorithm = jwt.get_unverified_header(raw).get("alg")
    except JWTError as e:
        raise ValueError(f"invalid portal key: {e}") from e
    if algorithm != "HS256":
        # A well-formed JWT of another kind, most often a Keycloak login (SSO) token (RS256).
        named = algorithm if isinstance(algorithm, str) and algorithm.isalnum() else "another algorithm"
        raise ValueError(
            f"not a portal key: it is signed with {named}, and portal keys are signed with HS256. "
            "A login (SSO) token is not accepted here"
        )
    try:
        # The key JWT has no exp/aud claims; disable audience verification.
        payload = jwt.decode(raw, secret, algorithms=["HS256"], options={"verify_aud": False})
        inner = json.loads(payload["sub"])
        return Identity(user_id=str(inner["regUserId"]), key_team_id=str(inner["prjId"]))
    except (JWTError, KeyError, ValueError, TypeError) as e:
        raise ValueError(f"invalid portal key: {e}") from e


def _shown(value: object) -> str:
    """A value read from an unverified key, short and on one line."""
    text = repr(value)
    return text if len(text) <= 60 else f"{text[:57]}..."


def key_facts(token: str) -> str:
    """What a log may say about a key that was refused: its shape, never its content.

    ``claimed_user`` is the user id in the payload, read without checking the signature. It does not
    prove who called; it tells an operator whose key to look at when the signature does not match.
    """
    raw = token.strip()
    facts = [
        f"key_sk_prefix={'yes' if raw.startswith('sk-') else 'no'}",
        f"key_len={len(raw)}",
        f"key_segments={raw.count('.') + 1}",
    ]
    raw = raw.removeprefix("sk-")
    try:
        header = jwt.get_unverified_header(raw)
        facts += [f"key_alg={_shown(header.get('alg'))}", f"key_typ={_shown(header.get('typ'))}"]
        claimed = json.loads(jwt.get_unverified_claims(raw)["sub"])["regUserId"]
        facts.append(f"claimed_user={_shown(claimed)}")
    except (JWTError, KeyError, ValueError, TypeError):
        pass  # not a JWT, or not a portal key's payload: there is nothing more to say
    return " ".join(facts)
