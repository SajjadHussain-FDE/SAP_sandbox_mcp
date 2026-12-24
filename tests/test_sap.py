import asyncio
import json
from pathlib import Path

import httpx
import pytest

from sap_inventory import config, sap

SAMPLES = Path(__file__).parent / "samples"


def sample(name):
    return json.loads((SAMPLES / f"{name}.json").read_text("utf-8"))["d"]["results"]


def make(handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://sap/")
    return sap.Sap(client)


def reply(rows, **extra):
    return httpx.Response(200, json={"d": {"results": rows, **extra}})


def run(coro):
    return asyncio.run(coro)


def test_conversions():
    assert sap.iso_date("/Date(1474416000000)/") == "2016-09-21"
    assert sap.iso_date(None) is None
    assert sap.number(sap.Decimal("100.000")) == "100"
    assert sap.number(sap.Decimal("100")) == "100"
    assert sap.equals({"Material": "A'B"}) == "Material eq 'A''B'"


def test_stock_sums_batches_and_keeps_types_apart():
    base = sample("A_MatlStkInAcctMod")[0]
    rows = [{**base, "InventoryStockType": t, sap.QTY: q}
            for t, q in [("01", "1.500"), ("01", "2.500"), ("07", "3"), ("02", "0")]]
    result = run(make(lambda r: reply(rows)).stock("tg11", "1010"))
    assert [(line.stock_type, line.quantity) for line in result.stock] == [("01", "4"), ("07", "3")]
    assert result.stock[0].stock_type_name == "unrestricted use"


def test_stock_pages_past_server_cap(monkeypatch):
    base = sample("A_MatlStkInAcctMod")[0]
    rows = [{**base, "Batch": str(i), sap.QTY: "1"} for i in range(250)]

    def handler(request):
        skip = int(request.url.params["$skip"])
        more = {"__next": "x"} if skip + 100 < len(rows) else {}
        return reply(rows[skip:skip + 100], **more)

    result = run(make(handler).stock("TG11"))
    assert result.stock[0].quantity == "250" and result.note is None


def test_stock_row_cap(monkeypatch):
    base = sample("A_MatlStkInAcctMod")[0]
    rows = [{**base, "StorageLocation": str(i), sap.QTY: "1"} for i in range(60)]
    result = run(make(lambda r: reply(rows if r.url.params["$skip"] == "0" else [])).stock("TG11"))
    assert result.truncated and len(result.stock) == sap.MAX_STOCK_ROWS


def test_missing_material_differs_from_no_stock():
    with pytest.raises(sap.SapError, match="does not exist"):
        run(make(lambda r: reply([])).stock("NOPE"))
    product = sample("A_Product")

    def handler(request):
        return reply(product if request.url.path.endswith("A_Product") else [])

    assert "no stock" in run(make(handler).stock("TG11")).note


def test_movements_from_sample():
    items = [{**r, "to_MaterialDocumentHeader": sample("A_MaterialDocumentHeader")[0]}
             for r in sample("A_MaterialDocumentItem")]
    result = run(make(lambda r: reply(items)).movements("TG11", "1010", 2))
    assert len(result.movements) == 2 and result.truncated
    first = result.movements[0]
    assert (first.posting_date, first.quantity, first.direction) == ("2016-09-21", "100", "in")


def test_search_and_details_from_samples():
    descriptions = [r for r in sample("A_ProductDescription")][:1]

    def handler(request):
        return reply(sample("A_Product") if request.url.path.endswith("A_Product") else descriptions)

    assert run(make(handler).search("TG11", 5)).materials[0].material == "TG11"
    assert run(make(handler).material("tg11")).base_unit


@pytest.mark.parametrize("status", [401, 429, 500])
def test_errors_hide_upstream_body(status):
    with pytest.raises(sap.SapError) as error:
        run(make(lambda r: httpx.Response(status, text="secret-body")).material("TG11"))
    assert "secret-body" not in str(error.value)


@pytest.mark.parametrize("raw", ["", "a:short", "a:replace-with-random-token",
                                 "a:" + "x" * 20 + ",b:" + "x" * 20, "x" * 30])
def test_bad_tokens_rejected(raw):
    with pytest.raises(config.ConfigError) as error:
        config.parse_tokens(raw)
    assert "x" * 20 not in str(error.value)


def test_unsupported_auth_mode():
    with pytest.raises(config.ConfigError):
        sap.auth_headers("basic", "k")


def test_settings_are_trimmed(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "none")
    for name, value in {"SAP_BASE_URL": " http://sap/ ", "SAP_AUTH_MODE": "apikey",
                        "SAP_API_KEY": " key ", "MCP_TOKENS": "a:" + "x" * 20}.items():
        monkeypatch.setenv(name, value)
    settings = config.load()
    assert (settings.sap_api_key, settings.sap_base_url) == ("key", "http://sap")
