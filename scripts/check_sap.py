"""Step 1: check which SAP APIs work, their real field names, and find stock.

Saves successful responses to tests/samples/. Never prints or saves headers.
"""

import json
import os
import sys
import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path

import httpx
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "tests" / "samples"

STOCK = ("API_MATERIAL_STOCK_SRV", "A_MatlStkInAcctMod")
PRODUCT = ("API_PRODUCT_SRV", "A_Product")
DESCRIPTION = ("API_PRODUCT_SRV", "A_ProductDescription")
ITEM = ("API_MATERIAL_DOCUMENT_SRV", "A_MaterialDocumentItem")
HEADER = ("API_MATERIAL_DOCUMENT_SRV", "A_MaterialDocumentHeader")

QTY = "MatlWrhsStkQtyInMatlBaseUnit"
UNIT = "MaterialBaseUnit"
GROUP = ["Material", "Plant", "StorageLocation", "InventoryStockType",
         "InventorySpecialStockType", UNIT]

PAGE, MAX_PAGES = 1000, 20

# One sample per further entity set the server reads: (service, entity, filters).
EXTRA = [
    ("API_SALES_ORDER_SRV", "A_SalesOrder", {"SalesOrder": "1"}),
    ("API_SALES_ORDER_SRV", "A_SalesOrderItem", {"SalesOrder": "1"}),
    ("API_SALES_ORDER_SRV", "A_SalesOrderScheduleLine", {"SalesOrder": "1"}),
    ("API_OUTBOUND_DELIVERY_SRV;v=0002", "A_OutbDeliveryHeader", {"DeliveryDocument": "80000000"}),
    ("API_OUTBOUND_DELIVERY_SRV;v=0002", "A_OutbDeliveryItem", {"DeliveryDocument": "80000000"}),
    ("API_INBOUND_DELIVERY_SRV;v=0002", "A_InbDeliveryHeader", {"DeliveryDocument": "180000005"}),
    ("API_INBOUND_DELIVERY_SRV;v=0002", "A_InbDeliveryItem", {"DeliveryDocument": "180000005"}),
    ("API_BILLING_DOCUMENT_SRV", "A_BillingDocument", {"BillingDocument": "90000000"}),
    ("API_BILLING_DOCUMENT_SRV", "A_BillingDocumentItem", {"BillingDocument": "90000000"}),
    ("API_PURCHASEORDER_PROCESS_SRV", "A_PurchaseOrder", {"PurchaseOrder": "4500015258"}),
    ("API_PURCHASEORDER_PROCESS_SRV", "A_PurchaseOrderItem", {"PurchaseOrder": "4500015258"}),
    ("API_PURCHASEORDER_PROCESS_SRV", "A_PurchaseOrderScheduleLine", {"PurchasingDocument": "4500015258"}),
    ("API_PURCHASEREQ_PROCESS_SRV", "A_PurchaseRequisitionItem", {"Material": "TG13"}),
    ("API_PRODUCTION_ORDER_2_SRV", "A_ProductionOrder_2", {"Material": "FG126"}),
    ("API_PLANNED_ORDERS", "A_PlannedOrder", {"Material": "FG126"}),
    ("API_RESERVATION_DOCUMENT_SRV", "A_ReservationDocumentItem", {"Product": "MZ-RM-R10-01"}),
    ("API_BATCH_SRV", "Batch", {"Material": "CH_C_104"}),
    ("API_MATERIAL_STOCK_SRV", "A_MaterialSerialNumber", {"Material": "D2O_XY33174197"}),
    ("API_PHYSICAL_INVENTORY_DOC_SRV", "A_PhysInventoryDocItem", {"Material": "TG11"}),
    ("API_MRP_MATERIALS_SRV_01", "SupplyDemandItems",
     {"Material": "TG11", "MRPPlant": "1010", "MRPArea": "1010"}),
    ("API_MRP_MATERIALS_SRV_01", "MaterialCoverages",
     {"MRPPlant": "1010", "MRPArea": "1010", "MaterialShortageProfile": "SAP000000001",
      "MaterialShortageProfileCount": "001"}),
    ("API_BUSINESS_PARTNER", "A_Customer", {"Customer": "17100001"}),
    ("API_BUSINESS_PARTNER", "A_Supplier", {"Supplier": "10300001"}),
    ("API_PLANT_SRV", "A_Plant", {"Plant": "1010"}),
    ("API_PRODUCT_SRV", "A_ProductPlant", {"Product": "TG11", "Plant": "1010"}),
    ("API_PRODUCT_SRV", "A_ProductSupplyPlanning", {"Product": "TG11", "Plant": "1010"}),
    ("API_PRODUCT_SRV", "A_ProductValuation", {"Product": "TG11", "ValuationArea": "1010"}),
    ("API_PRODUCT_SRV", "A_ProductUnitsOfMeasure", {"Product": "TG11"}),
    ("API_PRODUCT_SRV", "A_ProductStorageLocation", {"Product": "TG11", "Plant": "1010"}),
]

# Entity set -> [last HTTP status, rows in saved sample], for the summary.
RESULTS = {}


def settings():
    env = {**dotenv_values(ROOT / ".env", encoding="utf-8-sig"), **os.environ}
    names = ["SAP_BASE_URL", "SAP_AUTH_MODE", "SAP_API_KEY"]
    missing = [n for n in names if not env.get(n)]
    if missing:
        sys.exit(f"Missing in .env: {', '.join(missing)}")
    if env["SAP_AUTH_MODE"] != "apikey":
        sys.exit("SAP_AUTH_MODE: only 'apikey' is supported so far")
    return env["SAP_BASE_URL"].rstrip("/"), env["SAP_API_KEY"]


def get(client, path, params=None):
    """Return the response on HTTP 200, else print why and return None."""
    result = RESULTS.setdefault(path.split("/")[-1], ["not called", 0])
    try:
        r = client.get(path, params=params)
    except httpx.HTTPError as e:
        result[0] = type(e).__name__
        print(f"  {path}: request failed ({type(e).__name__})")
        return None
    result[0] = r.status_code
    if r.status_code == 200:
        return r
    reason = {401: "key rejected", 403: "not allowed", 404: "not found",
              429: "rate limited"}.get(r.status_code, "error")
    print(f"  {path}: HTTP {r.status_code} {reason}: {r.text[:200]!r}")
    return None


def fields(client, service):
    """Entity set name -> property names, taken from $metadata."""
    r = get(client, f"{service}/$metadata")
    if r is None:
        return {}
    (SAMPLES / f"{service}.metadata.xml").write_bytes(r.content)
    types, sets = {}, {}
    for el in ET.fromstring(r.content).iter():
        tag = el.tag.split("}")[-1]
        if tag == "EntityType":
            types[el.get("Name")] = [c.get("Name") for c in el
                                     if c.tag.endswith("}Property")]
        elif tag == "EntitySet":
            sets[el.get("Name")] = el.get("EntityType").split(".")[-1]
    return {name: types.get(t, []) for name, t in sets.items()}


def fetch(client, api, filters=None, top=5, skip=0):
    """(rows, has_more) for one request, or None if the call failed."""
    params = {"$format": "json", "$top": top, "$skip": skip}
    if filters:
        params["$filter"] = " and ".join(
            f"{k} eq '{str(v).replace(chr(39), chr(39) * 2)}'"
            for k, v in filters.items())
    r = get(client, "/".join(api), params)
    if r is None:
        return None
    try:
        data = r.json()["d"]
        return data["results"], "__next" in data
    except (ValueError, KeyError, TypeError):
        print(f"  {'/'.join(api)}: HTTP 200 but not OData v2 JSON")
        return None


def all_rows(client, api):
    """(rows, state): state is 'complete', 'partial' or 'failed'."""
    found, firsts = [], []
    for _ in range(MAX_PAGES):
        page = fetch(client, api, top=PAGE, skip=len(found))
        if page is None:
            return found, "partial" if found else "failed"
        batch, more = page
        if not batch:
            return found, "complete"
        if batch[0] in firsts:
            print(f"  {api[1]}: $skip ignored, same page came back")
            return found, "partial"
        firsts.append(batch[0])
        found += batch
        if not more and len(batch) < PAGE:
            return found, "complete"
    return found, "partial"


def matches(row, filters):
    return all(row.get(k) == v for k, v in filters.items())


def cross_check(name, row, schema):
    keys = [k for k in row if k != "__metadata" and not k.startswith("to_")]
    if name not in schema:
        print(f"    no metadata; JSON fields: {', '.join(keys)}")
        return
    extra = sorted(set(keys) - set(schema[name]))
    unsent = sorted(set(schema[name]) - set(keys))
    if extra or unsent:
        print(f"    differs from metadata: only in JSON {extra}, only in metadata {unsent}")


def check(client, api, filters, schema):
    """Query with a filter, verify SAP applied it, save the sample."""
    name = api[1]
    page = fetch(client, api, filters)
    if page is None:
        return []
    found, note = page[0], ""
    if not all(matches(r, filters) for r in found):
        everything, state = all_rows(client, api)
        found = [r for r in everything if matches(r, filters)][:5]
        note = f" (SAP ignored the filter; filtered here, scan {state})"
    print(f"  {name} {filters}: {len(found)} rows{note}")
    if found:
        RESULTS[name][1] = len(found)
        cross_check(name, found[0], schema)
        (SAMPLES / f"{name}.json").write_text(
            json.dumps({"d": {"results": found}}, indent=2), encoding="utf-8")
    return found


def stock_totals(stock):
    """Sum batches etc. per material/plant/location/stock type/unit."""
    totals = {}
    for r in stock:
        key = tuple(r.get(f) or "" for f in GROUP)
        totals[key] = totals.get(key, Decimal(0)) + Decimal(r.get(QTY) or "0")
    return totals


def run(client):
    SAMPLES.mkdir(parents=True, exist_ok=True)

    print("== Metadata")
    schema = {}
    for service in dict.fromkeys(a[0] for a in (STOCK, PRODUCT, ITEM, *EXTRA)):
        schema.update(fields(client, service))
    for _, name in (STOCK, PRODUCT, DESCRIPTION, ITEM, HEADER):
        print(f"\n{name}: {', '.join(schema.get(name, [])) or 'NOT AVAILABLE'}")

    expected = {STOCK[1]: GROUP + [QTY], PRODUCT[1]: ["Product"],
                DESCRIPTION[1]: ["Product"], ITEM[1]: ["Material", "Plant"],
                HEADER[1]: ["MaterialDocumentYear", "MaterialDocument"]}
    for name, wanted in expected.items():
        absent = [f for f in wanted if name in schema and f not in schema[name]]
        if absent:
            print(f"WARNING {name}: metadata has no {absent}")

    print("\n== Stock")
    stock, state = all_rows(client, STOCK)
    print(f"  scan {state}: {len(stock)} rows")
    totals = stock_totals(stock)
    top5 = {}
    for key, qty in totals.items():
        if qty > 0 and key[0] not in top5 and len(top5) < 5:
            top5[key[0]] = (key, qty)

    print("\n== Queries")
    tg11 = {"Material": "TG11", "Plant": "1010"}
    fallback = [{"Material": k[0], "Plant": k[1]} for k, _ in top5.values()]

    stock_sample = check(client, STOCK, tg11, schema)
    if not stock_sample and fallback:
        check(client, STOCK, fallback[0], schema)

    items = []
    for filters in [tg11, *fallback]:
        items = check(client, ITEM, filters, schema)
        if items:
            break

    for api in (PRODUCT, DESCRIPTION):
        if not check(client, api, {"Product": "TG11"}, schema) and fallback:
            check(client, api, {"Product": fallback[0]["Material"]}, schema)

    if items:
        keys = ["MaterialDocumentYear", "MaterialDocument"]
        check(client, HEADER, {k: items[0].get(k) for k in keys}, schema)
    else:
        print("  A_MaterialDocumentHeader: skipped, no item to take a document from")

    print("\n== Sales, supply and planning")
    for service, name, filters in EXTRA:
        check(client, (service, name), filters, schema)

    print("\n== Materials with stock")
    if state != "complete":
        print(f"  stock scan {state}: " + ("could not look for stock" if state == "failed"
              else "quantities may be incomplete"))
    elif not top5:
        print("  none found")
    for key, qty in top5.values():
        print("  " + ", ".join(f"{f}={v or '-'}" for f, v in zip(GROUP, key))
              + f", quantity={qty}")

    print("\n== Summary (last HTTP status, rows in sample)")
    for _, name, *_ in (STOCK, PRODUCT, DESCRIPTION, ITEM, HEADER, *EXTRA):
        status, count = RESULTS.get(name, ["not called", 0])
        print(f"  {name}: HTTP {status}, {count} rows")


def main():
    base, key = settings()
    # Redirects stay off (httpx default) so the key never reaches another host.
    with httpx.Client(base_url=base + "/", headers={"apikey": key},
                      timeout=60) as client:
        run(client)


if __name__ == "__main__":
    main()
