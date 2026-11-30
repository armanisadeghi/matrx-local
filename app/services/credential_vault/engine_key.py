"""This engine's own key for the Vault: how Matrx Local reads the person's API keys with nobody at a keyboard.

Since 2026-11-29 the Vault opens a ``revealable`` field (every API key) only for a PIN confirmation
(aidream DECISIONS 52). This engine runs in the background, so it has no PIN to type. Its standing
door (aidream DECISIONS 71, ``aidream/services/user_secrets/step_up.py``):

1. **Once**, the person types their Vault PIN in Matrx Local (Settings → API keys → Vault). The
   engine confirms it at ``POST /vault/step-up/pin/confirm`` with ITS OWN session and registers this
   computer's P-256 public key at ``POST /vault/step-up/devices`` carrying that grant
   (:func:`enroll`). The server registers an engine key only with a PIN grant from Matrx Local's own
   OAuth client; a sign-in alone never counts.
2. **Every resolve after that**, the engine signs a fresh server challenge with the key and gets a
   grant (``/vault/step-up/challenge`` → ``/vault/step-up``) that opens ``/vault/resolve`` and
   nothing else (:func:`step_up_grant`). Nobody is asked anything.

The private key never leaves this computer: it is stored encrypted at rest (``secret_store.protect``,
keychain-held data key) in ``DATA_DIR/vault_engine_key.json`` (0600). The person removes it in the
Vault's device list ("Matrx Local"); a new sign-in on this computer asks the PIN once more.
"""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from typing import Any

from app.common.system_logger import get_logger

logger = get_logger()

HEADER_GRANT = "X-Matrx-Step-Up"
STEP_UP_MESSAGE_PREFIX = "matrx-desktop-step-up/v1"
_KEY_FILE = "vault_engine_key.json"
#: A grant is reused until this many seconds before it ends.
_GRANT_SKEW_SECONDS = 60

_grant_cache: dict[str, Any] = {}


def _key_path() -> Path:
    from app.config import DATA_DIR

    return Path(DATA_DIR) / _KEY_FILE


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _claims(jwt_value: str) -> dict[str, Any]:
    try:
        part = jwt_value.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _load() -> dict[str, Any] | None:
    from app.services.local_db.secret_store import unprotect

    path = _key_path()
    if not path.exists():
        return None
    try:
        stored = json.loads(path.read_text())
        pem = unprotect(stored.get("pem"))
    except Exception as exc:  # noqa: BLE001 — an unreadable key is a missing key: the PIN is asked again
        logger.warning("[vault-engine-key] key file unreadable (%s); the PIN will be asked again", type(exc).__name__)
        return None
    if not pem:
        return None
    return {**stored, "pem": pem}


def _save(record: dict[str, Any]) -> None:
    from app.services.local_db.secret_store import protect

    path = _key_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({**record, "pem": protect(record["pem"])})
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(body)


def forget() -> None:
    """Drop the key and any grant (the server refused it: removed, another person, or a new sign-in)."""
    _grant_cache.clear()
    try:
        _key_path().unlink()
    except FileNotFoundError:
        pass


def _new_key() -> tuple[str, dict[str, str]]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    priv = ec.generate_private_key(ec.SECP256R1())
    nums = priv.public_key().public_numbers()
    jwk = {"kty": "EC", "crv": "P-256", "x": _b64url(nums.x.to_bytes(32, "big")), "y": _b64url(nums.y.to_bytes(32, "big"))}
    pem = priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode("ascii")
    return pem, jwk


def _sign(pem: str, message: bytes) -> str:
    """ECDSA P-256 / SHA-256 in the IEEE P1363 form (r || s) the server verifies."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    priv = serialization.load_pem_private_key(pem.encode("ascii"), password=None)
    assert isinstance(priv, ec.EllipticCurvePrivateKey)
    r, s = decode_dss_signature(priv.sign(message, ec.ECDSA(hashes.SHA256())))
    return _b64url(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def status() -> str:
    """``ready`` when this engine holds a registered key, else ``needs_pin``."""
    return "ready" if _load() is not None else "needs_pin"


async def enroll(pin: str) -> dict[str, Any]:
    """The person's PIN, typed once in Matrx Local, lets this engine use their Vault keys from now on."""
    from app.services.credential_vault.client import _client, _org_headers, _session_jwt, _translate, VaultUnavailable

    jwt_value = await _session_jwt()
    client = _client()
    headers = await _org_headers(jwt_value)
    try:
        confirmed = await client.post("/vault/step-up/pin/confirm", {"pin": pin}, jwt=jwt_value, timeout=30.0, headers=headers)
    except Exception as exc:  # noqa: BLE001
        raise _pin_refusal(exc) or _translate(exc) from exc
    grant = confirmed.get("grant") if isinstance(confirmed, dict) else None
    if not isinstance(grant, str):
        raise VaultUnavailable("error", "The Vault did not confirm the PIN.")
    record = _load()
    if record is None:
        pem, jwk = _new_key()
    else:
        pem, jwk = record["pem"], record["public_key_jwk"]
    try:
        reg = await client.post(
            "/vault/step-up/devices",
            {"public_key_jwk": jwk, "label": "Matrx Local"},
            jwt=jwt_value,
            timeout=30.0,
            headers={**headers, HEADER_GRANT: grant},
        )
    except Exception as exc:  # noqa: BLE001
        raise _pin_refusal(exc) or _translate(exc) from exc
    thumbprint = reg.get("key_thumbprint") if isinstance(reg, dict) else None
    if not isinstance(thumbprint, str):
        raise VaultUnavailable("error", "The Vault did not register this computer.")
    _save({"pem": pem, "public_key_jwk": jwk, "key_thumbprint": thumbprint, "user_id": _claims(jwt_value).get("sub")})
    _grant_cache.clear()
    return {"state": "ready", "key_thumbprint": thumbprint}


def _pin_refusal(exc: Exception) -> Exception | None:
    """The server's own words for a wrong PIN or a wait, as a renderable state."""
    from app.services.aidream.client import AIDreamError
    from app.services.credential_vault.client import VaultUnavailable

    if isinstance(exc, AIDreamError) and exc.status in (403, 409, 429) and isinstance(exc.body, dict):
        detail = exc.body.get("detail") if isinstance(exc.body.get("detail"), dict) else exc.body
        words = detail.get("user_message") or detail.get("message") if isinstance(detail, dict) else None
        if isinstance(words, str) and words:
            return VaultUnavailable("needs_pin", words)
    return None


async def step_up_grant(jwt_value: str, headers: dict[str, str]) -> str | None:
    """A grant that opens ``/vault/resolve`` for this session, minted by this engine's key; None when this
    computer has no usable key (the caller's resolve then gets only ``visible`` fields, and the panel asks
    for the PIN)."""
    from app.services.credential_vault.client import _client

    record = _load()
    if record is None:
        return None
    claims = _claims(jwt_value)
    user_id, session_id = claims.get("sub"), claims.get("session_id")
    if not user_id or not session_id or record.get("user_id") not in (None, user_id):
        return None
    cached = _grant_cache.get(session_id)
    if cached and cached["until"] > time.time():
        return cached["grant"]
    client = _client()
    thumbprint = record["key_thumbprint"]
    try:
        ch = await client.post("/vault/step-up/challenge", {"key_thumbprint": thumbprint}, jwt=jwt_value, timeout=30.0, headers=headers)
        challenge = ch["challenge"]
        message = "\n".join((STEP_UP_MESSAGE_PREFIX, challenge, user_id, session_id)).encode("utf-8")
        out = await client.post(
            "/vault/step-up",
            {"key_thumbprint": thumbprint, "challenge": challenge, "signature": _sign(record["pem"], message)},
            jwt=jwt_value,
            timeout=30.0,
            headers=headers,
        )
    except Exception as exc:  # noqa: BLE001 — recorded; the resolve goes on without a grant
        from app.services.aidream.client import AIDreamError

        if isinstance(exc, AIDreamError) and exc.status in (401, 403, 404):
            # Removed in the Vault, or this computer signed in again: the PIN is asked once more.
            logger.warning("[vault-engine-key] the Vault refused this computer's key (HTTP %s); asking for the PIN again", exc.status)
            forget()
        else:
            logger.warning("[vault-engine-key] could not step up: %s", type(exc).__name__)
        return None
    grant, expires_in = out.get("grant"), out.get("expires_in")
    if not isinstance(grant, str):
        return None
    _grant_cache[session_id] = {"grant": grant, "until": time.time() + max(0, int(expires_in or 0) - _GRANT_SKEW_SECONDS)}
    return grant
