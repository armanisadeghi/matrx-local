"""This engine's own key for the Vault: how Matrx Local reads the person's API keys with nobody at a keyboard.

The Vault opens a ``revealable`` field (every API key) only for a step-up grant (aidream DECISIONS 52).
This engine runs in the background with nobody at a keyboard. Its standing door (aidream DECISIONS 71,
``aidream/services/user_secrets/step_up.py``):

1. **On its own**, the first time a resolve needs it, the engine registers this computer's P-256 public
   key at ``POST /vault/step-up/devices`` on Matrx Local's live sign-in (:func:`enroll`). No PIN: the
   PIN is only for showing a secret to a person (owner ruling 2026-12-04, aidream DECISIONS 100).
2. **Every resolve**, the engine signs a fresh server challenge with the key and gets a grant
   (``/vault/step-up/challenge`` → ``/vault/step-up``) that opens ``/vault/resolve`` and nothing else
   (:func:`step_up_grant`). Nobody is asked anything.

The private key never leaves this computer: it is stored encrypted at rest (``secret_store.protect``,
keychain-held data key) in ``DATA_DIR/vault_engine_key.json`` (0600). The person removes it in the
Vault's device list ("Matrx Local"); a new sign-in here re-binds the same key, and a removed key is
replaced by a new one, on their own.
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
#: The Vault's last refusal of this engine's key on a sign-in: {"session_id", "state", "message"}. Kept so the
#: Settings card says why Vault keys are not used instead of "ready" (nothing fails silently); cleared on success.
_last_refusal: dict[str, Any] = {}

#: What the person does next, by refusal state.
_NEXT_STEP = {
    "offline": "Check your internet connection; Matrx Local tries again on its own.",
    "unconfigured": "Restart Matrx Local; if it keeps happening, reinstall it.",
    "organization_required": "Choose an organization at the top of Matrx Local.",
}
_DEFAULT_NEXT_STEP = "Sign out of Matrx Local and sign in again."


def _remember_refusal(jwt_value: str, state: str, words: str) -> None:
    words = words.strip().rstrip(".")
    lead = "Matrx Local could not use your Vault keys" + (f": {words}." if words else ".")
    _last_refusal.clear()
    _last_refusal.update(
        session_id=_claims(jwt_value).get("session_id"),
        state=state,
        message=f"{lead} {_NEXT_STEP.get(state, _DEFAULT_NEXT_STEP)}",
    )


def refusal_for(jwt_value: str) -> Any:
    """The Vault's last refusal of this engine on THIS sign-in, as a ``VaultUnavailable``; None when it was not refused."""
    from app.services.credential_vault.client import VaultUnavailable

    if not _last_refusal or _last_refusal.get("session_id") != _claims(jwt_value).get("session_id"):
        return None
    return VaultUnavailable(_last_refusal["state"], _last_refusal["message"])


def _server_words(exc: BaseException) -> str:
    """The server's own sentence for a refusal (``user_message`` / ``message``), else ''."""
    from app.services.aidream.client import AIDreamError

    cause = exc if isinstance(exc, AIDreamError) else exc.__cause__
    body = getattr(cause, "body", None)
    if not isinstance(body, dict):
        return ""
    detail = body.get("detail") if isinstance(body.get("detail"), dict) else body
    for key in ("user_message", "message"):
        words = detail.get(key) if isinstance(detail, dict) else None
        if isinstance(words, str) and words.strip() and words.strip() != _error_code(cause):
            return words
    return ""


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
    except Exception as exc:  # noqa: BLE001 — an unreadable key is a missing key: a new one registers
        logger.warning("[vault-engine-key] key file unreadable (%s); a new key will register", type(exc).__name__)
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
    """``ready`` when this engine holds a registered key, else ``not_set_up`` (it sets itself up at the next resolve)."""
    return "ready" if _load() is not None else "not_set_up"


async def enroll(jwt_value: str | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
    """Register (or re-bind to this sign-in) this computer's key on Matrx Local's live sign-in. No PIN
    (aidream DECISIONS 100). Raises ``VaultUnavailable`` with the server's state when it refuses; a key the
    Vault will never take back (removed there) is forgotten, so the next try registers a new one."""
    from app.services.credential_vault.client import _client, _org_headers, _session_jwt, _translate, VaultUnavailable

    jwt_value = jwt_value or await _session_jwt()
    client = _client()
    headers = headers if headers is not None else await _org_headers(jwt_value)
    record = _load()
    if record is None:
        pem, jwk = _new_key()
    else:
        pem, jwk = record["pem"], record["public_key_jwk"]
    try:
        reg = await client.post("/vault/step-up/devices", {"public_key_jwk": jwk, "label": "Matrx Local"}, jwt=jwt_value, timeout=30.0, headers=headers)
    except Exception as exc:  # noqa: BLE001
        if record is not None and _error_code(exc) == "key_taken":
            forget()
        raise _translate(exc) from exc
    thumbprint = reg.get("key_thumbprint") if isinstance(reg, dict) else None
    if not isinstance(thumbprint, str):
        raise VaultUnavailable("error", "The Vault did not register this computer.")
    _save({"pem": pem, "public_key_jwk": jwk, "key_thumbprint": thumbprint, "user_id": _claims(jwt_value).get("sub")})
    _grant_cache.clear()
    _last_refusal.clear()
    logger.info("[vault-engine-key] this computer's key is registered (%s)", thumbprint[:12])
    return {"state": "ready", "key_thumbprint": thumbprint}


def _error_code(exc: Exception) -> str | None:
    from app.services.aidream.client import AIDreamError

    if not isinstance(exc, AIDreamError) or not isinstance(exc.body, dict):
        return None
    detail = exc.body.get("detail") if isinstance(exc.body.get("detail"), dict) else exc.body
    code = (detail.get("error") or detail.get("code")) if isinstance(detail, dict) else None
    return code if isinstance(code, str) else None


async def step_up_grant(jwt_value: str, headers: dict[str, str]) -> str | None:
    """A grant that opens ``/vault/resolve`` for this session, minted by this engine's key. With no key yet,
    or one the Vault refused (removed, or a new sign-in here), the key registers first with nobody asked
    anything (:func:`enroll`). None only when the Vault refuses even that (recorded; the caller's resolve
    then gets only ``visible`` fields)."""
    claims = _claims(jwt_value)
    user_id, session_id = claims.get("sub"), claims.get("session_id")
    if not user_id or not session_id:
        _remember_refusal(jwt_value, "denied", "this sign-in is older than the Vault's sign-in check")
        return None
    record = _load()
    if record is not None and record.get("user_id") not in (None, user_id):
        forget()  # another person's key on this computer is never used
    if _load() is None and not await _enroll_quietly(jwt_value, headers):
        return None
    grant, refused = await _signed_grant(jwt_value, headers)
    if refused and await _enroll_quietly(jwt_value, headers):
        grant, _refused = await _signed_grant(jwt_value, headers)
    return grant


async def _enroll_quietly(jwt_value: str, headers: dict[str, str]) -> bool:
    """:func:`enroll`, once more with a new key when the Vault would not take the kept one back."""
    from app.services.credential_vault.client import VaultUnavailable

    for _attempt in range(2):
        had_key = _load() is not None
        try:
            await enroll(jwt_value, headers)
            return True
        except VaultUnavailable as exc:
            logger.warning("[vault-engine-key] could not register this computer's key: %s (%s)", exc.state, exc)
            if not had_key or _load() is not None:
                _remember_refusal(jwt_value, exc.state, _server_words(exc))
                return False
    return False


async def _signed_grant(jwt_value: str, headers: dict[str, str]) -> tuple[str | None, bool]:
    """(grant, refused): the kept key's grant; ``refused`` when the Vault no longer takes this key for this sign-in."""
    from app.services.credential_vault.client import _client

    record = _load()
    if record is None:
        return None, False
    claims = _claims(jwt_value)
    user_id, session_id = claims.get("sub"), claims.get("session_id")
    cached = _grant_cache.get(session_id)
    if cached and cached["until"] > time.time():
        return cached["grant"], False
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
            # Removed in the Vault, or this computer signed in again: the key registers again on its own.
            logger.warning("[vault-engine-key] the Vault refused this computer's key (HTTP %s); registering it again", exc.status)
            _grant_cache.clear()
            return None, True
        logger.warning("[vault-engine-key] could not step up: %s", type(exc).__name__)
        return None, False
    grant, expires_in = out.get("grant"), out.get("expires_in")
    if not isinstance(grant, str):
        return None, False
    _last_refusal.clear()
    _grant_cache[session_id] = {"grant": grant, "until": time.time() + max(0, int(expires_in or 0) - _GRANT_SKEW_SECONDS)}
    return grant, False
