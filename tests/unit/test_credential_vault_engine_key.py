"""Matrx Local's engine reads the person's Vault API keys with no PIN (aidream DECISIONS 71, 100).

The Vault opens ``revealable`` fields (every API key) only for a step-up grant. The engine registers its
own key on Matrx Local's live sign-in, with nobody asked anything (owner ruling 2026-12-04: the PIN is
only for showing a secret), and every resolve carries a grant it mints by signing a server challenge.

The fake server below checks what aidream checks: a live sign-in on registration (no PIN grant), a removed
key never taken back, the P1363 signature over ``prefix / challenge / person / session``
(``aidream step_up.step_up_message``), the session the key is bound to, and the grant header on the
resolve of a revealable field.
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
        self.session_ended = False
        self.bound_session = SESSION
        self.registrations: list[dict[str, str]] = []
        self.pin_confirms = 0

    def _refuse(self, status: int, code: str) -> AIDreamError:
        return AIDreamError(status, code, body={"detail": {"code": code, "user_message": code}})

    async def get(self, path: str, *, jwt: str | None = None, headers: dict[str, str] | None = None) -> Any:
        assert path.startswith("/vault/items")
        field = {"field_key": REF.field_key, "handling": "revealable", "env_key": "ANTHROPIC_API_KEY", "is_active": True}
        item = {"id": REF.item_id, "display_name": "Anthropic", "provider_key": "anthropic", "fields": [field], "capabilities": {"can_reveal": True}}
        return {"items": [item]}

    async def post(self, path: str, payload: dict[str, Any], *, jwt: str | None = None, timeout: float = 0, headers: dict[str, str] | None = None) -> Any:
        headers = headers or {}
        grant = headers.get("X-Matrx-Step-Up")
        if path == "/vault/step-up/pin/confirm":
            self.pin_confirms += 1
            raise AssertionError("the engine never sends a PIN")
        if path == "/vault/step-up/devices":
            assert grant is None  # no PIN grant: the live sign-in is the whole proof (DECISIONS 100)
            if self.session_ended:
                raise self._refuse(401, "session_ended")
            if self.removed and payload["public_key_jwk"] == self.jwk:
                raise AIDreamError(403, "key_taken", body={"detail": {"error": "key_taken", "message": "This key cannot be used here."}})
            self.registrations.append(payload["public_key_jwk"])
            self.jwk, self.removed, self.bound_session = payload["public_key_jwk"], False, SESSION
            return {"device_id": f"dev-{len(self.registrations)}", "key_thumbprint": "thumb-1"}
        if path == "/vault/step-up/challenge":
            if self.jwk is None or self.removed or payload["key_thumbprint"] != "thumb-1":
                raise self._refuse(404, "unknown_key")
            if self.bound_session != SESSION:
                raise self._refuse(403, "session_changed")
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
    engine_key._last_refusal.clear()
    return fake


def test_the_first_resolve_registers_the_engine_with_no_pin_and_reads_the_api_key(vault, tmp_path):
    """The regression (DECISIONS 100): Matrx Local used to stop at "Enter your Vault PIN"; now it just works."""
    assert engine_key.status() == "not_set_up"
    assert asyncio.run(vault_client.resolve([REF])) == {REF.resolve_key: "sk-test-made-up"}
    assert engine_key.status() == "ready"
    assert vault.pin_confirms == 0 and len(vault.registrations) == 1
    assert (tmp_path / "vault_engine_key.json").stat().st_mode & 0o077 == 0
    # A later resolve reuses the live grant; a fresh process (no cache) signs a new challenge itself.
    asyncio.run(vault_client.resolve([REF]))
    assert vault.step_ups == 1
    engine_key._grant_cache.clear()
    assert asyncio.run(vault_client.resolve([REF])) == {REF.resolve_key: "sk-test-made-up"}
    assert vault.step_ups == 2
    assert len(vault.registrations) == 1


def test_an_ended_sign_in_registers_nothing_and_resolves_no_api_key(vault):
    vault.session_ended = True
    with pytest.raises(VaultUnavailable):
        asyncio.run(vault_client.resolve([REF]))
    assert engine_key.status() == "not_set_up"


def test_a_new_sign_in_here_re_binds_the_same_key_on_its_own(vault):
    asyncio.run(vault_client.resolve([REF]))
    first = vault.registrations[0]
    engine_key._grant_cache.clear()
    vault.bound_session = "0000a9e7-0000-0000-4000-0000000000bb"  # the key was bound to an earlier sign-in
    assert asyncio.run(vault_client.resolve([REF])) == {REF.resolve_key: "sk-test-made-up"}
    assert vault.registrations == [first, first]  # re-bound, not replaced


def test_a_key_removed_in_the_vault_is_replaced_by_a_new_one_on_its_own(vault):
    asyncio.run(vault_client.resolve([REF]))
    first = vault.registrations[0]
    engine_key._grant_cache.clear()
    vault.removed = True
    assert asyncio.run(vault_client.resolve([REF])) == {REF.resolve_key: "sk-test-made-up"}
    assert len(vault.registrations) == 2 and vault.registrations[1] != first


def test_an_ended_sign_in_never_leaves_the_settings_card_at_ready(vault):
    """F2: a refused key registration used to leave the card "ready" while every Vault API key went unused."""
    from app.services.credential_vault.provider_keys import fetch_provider_snapshot

    vault.session_ended = True
    snap = asyncio.run(fetch_provider_snapshot())
    assert snap.state != "ready" and snap.values == {}
    assert "Matrx Local could not use your Vault keys" in snap.message and "sign in again" in snap.message
    # The card's cheap listing (no resolve) still shows the refusal, not "ready".
    listed = asyncio.run(fetch_provider_snapshot(resolve_providers=set()))
    assert listed.state == snap.state and listed.message == snap.message
    # Once the Vault takes the key, the card is ready again with the value.
    vault.session_ended = False
    snap = asyncio.run(fetch_provider_snapshot())
    assert snap.state == "ready" and snap.values == {"anthropic": "sk-test-made-up"}
    assert asyncio.run(fetch_provider_snapshot(resolve_providers=set())).state == "ready"
