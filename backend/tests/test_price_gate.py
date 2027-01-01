"""The manifest names a price; with a hub pinned, the invoke door asks for it.

Audit of 2026-12-25: a call the hub sells for $0.001-$0.02 was answered at this service's own
address without payment, and there was no setting that could change it.
"""

from __future__ import annotations

import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx import ASGITransport, AsyncClient

import platon.main as main

price_gate = pytest.importorskip("oracle_core.price_gate", reason="needs the [gate] extra")

HUB, HERE = "https://hub.example", "https://platon.example"
DRAW = {"capability_id": "platon.random@v1", "input": {"num_bytes": 8}}


@pytest.fixture
def hub(monkeypatch):
    key = Ed25519PrivateKey.generate()
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setenv("ORACLE_TRUSTED_HUBS", f"{HUB}={base64.b64encode(raw).decode()}")
    monkeypatch.delenv("ORACLE_PRICE_GATE", raising=False)
    monkeypatch.setattr(main, "_price_gate", main._load_price_gate(HERE))
    return lambda canonical: base64.b64encode(key.sign(canonical.encode())).decode()


async def _call(method, path, **kw):
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://test") as client:
        return await client.request(method, path, **kw)


@pytest.mark.asyncio
async def test_a_priced_call_around_the_hub_is_refused_and_told_where_to_buy(hub):
    r = await _call("POST", "/ai-market/v2/invoke", json=DRAW)
    assert r.status_code == 402
    body = r.json()
    assert body["error"] == "payment_required" and body["price_usd"] == main.price_of("platon.random@v1") > 0
    assert body["payment_ways"][0]["hub_url"] == HUB
    assert "output" not in body


@pytest.mark.asyncio
async def test_a_call_the_hub_admitted_is_served_once(hub):
    headers = price_gate.sign_request(hub, hub_url=HUB, audience=f"{HERE}/ai-market/v2/invoke",
                                      capability_id=DRAW["capability_id"], input_payload=DRAW["input"])
    first = await _call("POST", "/ai-market/v2/invoke", json=DRAW, headers=headers)
    assert first.status_code == 200 and first.json()["output"]["random_hex"]
    assert (await _call("POST", "/ai-market/v2/invoke", json=DRAW, headers=headers)).status_code == 401


@pytest.mark.asyncio
async def test_the_well_known_says_the_calls_are_gated(hub):
    assert (await _call("GET", "/.well-known/ai-market.json")).json()["price_gate"]["hubs"] == [HUB]


@pytest.mark.asyncio
async def test_an_unknown_capability_is_still_an_error_not_a_bill(hub):
    r = await _call("POST", "/ai-market/v2/invoke", json={"capability_id": "platon.none@v1", "input": {}})
    assert r.status_code == 200 and r.json()["ok"] is False


@pytest.mark.asyncio
async def test_without_the_setting_the_demo_serves_everyone(monkeypatch):
    for name in ("ORACLE_TRUSTED_HUBS", "ORACLE_PRICE_GATE"):
        monkeypatch.delenv(name, raising=False)
    assert main._load_price_gate(HERE) is None
    monkeypatch.setattr(main, "_price_gate", None)
    r = await _call("POST", "/ai-market/v2/invoke", json=DRAW)
    assert r.status_code == 200 and r.json()["ok"] is True
    assert "price_gate" not in (await _call("GET", "/.well-known/ai-market.json")).json()


def test_a_gate_that_cannot_be_loaded_stops_the_start(monkeypatch):
    import sys

    monkeypatch.setenv("ORACLE_PRICE_GATE", "enforce")
    monkeypatch.setitem(sys.modules, "oracle_core.price_gate", None)
    with pytest.raises(RuntimeError, match="aimarket-oracle-core"):
        main._load_price_gate(HERE)
