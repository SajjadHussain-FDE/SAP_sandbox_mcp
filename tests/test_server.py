"""Auth and protocol over real HTTP, with SAP faked."""

import json
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from sap_inventory import config, server

TOKEN = "test-token-0123456789"
TOOLS = {
    "search_materials", "search_partners", "list_plants",
    "get_material", "get_stock", "list_plant_stock", "check_availability",
    "get_material_movements", "list_batches", "list_serial_numbers",
    "list_inventory_counts", "get_supply_demand", "list_shortages",
    "list_sales_orders", "get_sales_order", "list_deliveries",
    "list_billing_documents", "list_purchase_orders", "get_purchase_order",
    "list_purchase_requisitions", "list_production_orders", "list_reservations",
}


@pytest.fixture(scope="module")
def url():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    settings = config.Settings(
        sap_base_url="http://sap", sap_auth_mode="apikey", sap_api_key="k",
        tokens={TOKEN: "tester"}, host="127.0.0.1", port=port,
        public_url=f"http://127.0.0.1:{port}/mcp",
        allowed_hosts=[f"127.0.0.1:{port}"], language="EN")
    fake = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"d": {"results": []}})),
        base_url="http://sap/")
    web = uvicorn.Server(uvicorn.Config(server.build_app(settings, fake), port=port,
                                        log_level="warning"))
    thread = threading.Thread(target=web.run, daemon=True)
    thread.start()
    while not web.started:
        time.sleep(0.05)
    yield settings.public_url
    web.should_exit = True
    thread.join(5)


def post(url, method, params, token=TOKEN, session=None, **headers):
    headers["Accept"] = "application/json, text/event-stream"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if session:
        headers["Mcp-Session-Id"] = session
    body = {"jsonrpc": "2.0", "method": method, "params": params}
    if not method.startswith("notifications/"):
        body["id"] = 1
    return httpx.post(url, json=body, headers=headers, timeout=10)


INIT = {"protocolVersion": "2025-03-26", "capabilities": {},
        "clientInfo": {"name": "old-client", "version": "1"}}


@pytest.mark.parametrize("token", [None, "wrong-token-0123456789"])
def test_rejects_without_valid_token(url, token):
    assert post(url, "initialize", INIT, token=token).status_code == 401


def test_rejects_foreign_host(url):
    assert post(url, "initialize", INIT, Host="evil.example").status_code == 421


def test_older_client_lists_and_calls_tools(url):
    started = post(url, "initialize", INIT)
    assert started.status_code == 200 and "2025-03-26" in started.text
    session = started.headers.get("mcp-session-id")
    post(url, "notifications/initialized", {}, session=session)
    listed = post(url, "tools/list", {}, session=session).text
    names = [tool["name"] for tool in json.loads(listed.split("data: ", 1)[-1])["result"]["tools"]]
    assert set(names) == TOOLS and len(names) == 22
    assert '"readOnlyHint":true' in listed
    called = post(url, "tools/call", {"name": "get_material", "arguments": {"material": "NOPE"}},
                  session=session).text
    assert "does not exist" in called and '"isError":true' in called
