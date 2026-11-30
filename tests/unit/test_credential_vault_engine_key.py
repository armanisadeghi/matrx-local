"""Matrx Local's engine reads the person's Vault API keys again (aidream DECISIONS 71).

Since the Vault opened ``revealable`` fields (every API key) only for a PIN grant, the engine's
``/vault/resolve`` came back refused: it has nobody to type a PIN. The door: the person types the PIN
here once, the engine registers its own key with that grant, and every later resolve carries a grant
the engine mints by signing a server challenge, with nobody there.

The fake server below checks exactly what aidream checks: the PIN grant on registration, the P1363
signature over ``prefix / challenge / person / session`` (``aidream step_up.step_up_message``), and the
grant header on the resolve of a revealable field.
"""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from app.services.aidream.client import AIDreamError
from app.services.credential_vault import client as vault_client
from app.services.credential_vault import engine_key
from app.services.credential_vault.client import VaultRef, VaultUnavailable

USER = "0000a9e7-0000-0000-4000-00000000000a"
SESSION = "0000a9e7-0000-0000-4000-0000000000aa"
PIN = "482913"
REF = VaultRef(item_id="item-1", field_key="api_key")


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


JWT = "h." + _b64(json.dumps({"sub": USER, "session_id": SESSION}).encode()) + ".s"


class FakeVault:
    """aidream's step-up and resolve rules, as the engine meets them."""

    def __init__(self) -> None:
        self.jwk: dict[str, str] | None = None
        self.grants: set[str] = set()
        self.step_ups = 0
        self.removed = False

    def _refuse(self, status: int, code: str) -> AIDreamError:
        return AIDreamError(status, code, body={"detail": {"code": code, "user_message": code}})

    async def post(self, path: str, payload: dict[str, Any], *, jwt: str | None = None, timeout: float = 0, headers: dict[str, str] | None = None) -> Any:
        headers = headers or {}
        grant = headers.get("X-Matrx-Step-Up")
        if path == "/vault/step-up/pin/confirm":
            if payload["pin"] != PIN:
                raise self._refuse(403, "That PIN is not right.")
            return {"grant": "pin-grant", "expires_in": 1800}
        if path == "/vault/step-up/devices":
            if grant != "pin-grant":
                raise self._refuse(403, "pin_required")
            self.jwk = payload["public_key_jwk"]
            return {"device_id": "dev-1", "key_thumbprint": "thumb-1"}
        if path == "/vault/step-up/challenge":
            if self.jwk is None or self.removed or payload["key_thumbprint"] != "thumb-1":
                raise self._refuse(404, "unknown_key")
            return {"challenge": "challenge-1", "expires_in": 120}
        if path == "/vault/step-up":
            assert self.jwk is not None
            sig = _unb64(payload["signature"])
            pub = ec.EllipticCurvePublicNumbers(int.from_bytes(_unb64(self.jwk["x"]), "big"), int.from_bytes(_unb64(self.jwk["y"]), "big"), ec.SECP256R1()).public_key()
            message = "\n".join(("matrx-desktop-step-up/v1", payload["challenge"], USER, SESSION)).encode()
            try:
                pub.verify(encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")), message, ec.ECDSA(hashes.SHA256()))
            except InvalidSignature:
                raise self._refuse(403, "bad_signature") from None
            self.step_ups += 1
            self.grants.add(f"engine-grant-{self.step_ups}")
            return {"grant": f"engine-grant-{self.step_ups}", "expires_in": 1800}
        if path == "/vault/resolve":
            if grant not in self.grants:
                raise self._refuse(403, "recent_auth_required")
            return {"values": {REF.resolve_key: "sk-test-made-up"}}
        raise AssertionError(path)


@pytest.fixture
def vault(monkeypatch, tmp_path):
    fake = FakeVault()
    monkeypatch.setattr("app.config.DATA_DIR", tmp_path)
    monkeypatch.setattr("app.services.local_db.secret_store.protect", lambda v: v)
    monkeypatch.setattr("app.services.local_db.secret_store.unprotect", lambda v: v)

    async def jwt() -> str:
        return JWT

    async def org(_jwt: str) -> dict[str, str]:
        return {"X-Organization-Id": "org-1"}

    monkeypatch.setattr(vault_client, "_session_jwt", jwt)
    monkeypatch.setattr(vault_client, "_org_headers", org)
    monkeypatch.setattr(vault_client, "_client", lambda: fake)
    engine_key._grant_cache.clear()
    return fake


def test_before_the_pin_an_api_key_does_not_resolve_and_the_panel_asks_for_it(vault):
    assert engine_key.status() == "needs_pin"
    with pytest.raises(VaultUnavailable):
        asyncio.run(vault_client.resolve([REF]))


def test_after_one_pin_the_engine_resolves_api_keys_with_nobody_there(vault, tmp_path):
    asyncio.run(engine_key.enroll(PIN))
    assert engine_key.status() == "ready"
    stored = (tmp_path / "vault_engine_key.json").read_text()
    assert PIN not in stored  # the PIN is never kept
    assert (tmp_path / "vault_engine_key.json").stat().st_mode & 0o077 == 0
    assert asyncio.run(vault_client.resolve([REF])) == {REF.resolve_key: "sk-test-made-up"}
    # A later resolve reuses the live grant; a fresh process (no cache) signs a new challenge itself.
    asyncio.run(vault_client.resolve([REF]))
    assert vault.step_ups == 1
    engine_key._grant_cache.clear()
    assert asyncio.run(vault_client.resolve([REF])) == {REF.resolve_key: "sk-test-made-up"}
    assert vault.step_ups == 2


def test_a_wrong_pin_is_the_servers_words_and_registers_nothing(vault):
    with pytest.raises(VaultUnavailable) as e:
        asyncio.run(engine_key.enroll("000000"))
    assert e.value.state == "needs_pin" and "not right" in e.value.message
    assert engine_key.status() == "needs_pin"


def test_a_key_removed_in_the_vault_asks_for_the_pin_again(vault):
    asyncio.run(engine_key.enroll(PIN))
    vault.removed = True
    with pytest.raises(VaultUnavailable):
        asyncio.run(vault_client.resolve([REF]))
    assert engine_key.status() == "needs_pin"
