"""Sales, supply, planning and lookup queries, with SAP faked from real samples."""

import asyncio
from datetime import date

import httpx
import pytest

from pydantic import TypeAdapter, ValidationError

from sap_inventory import inventory, params, planning, purchasing, sales, sap
from test_sap import make, reply, run, sample

SPECS = [
    ("A_SalesOrder", sales.ORDER_FIELDS), ("A_SalesOrderItem", sales.ITEM_FIELDS),
    ("A_SalesOrderScheduleLine", sales.SCHEDULE_FIELDS),
    ("A_OutbDeliveryItem", sales.DELIVERY_ITEM_FIELDS),
    ("A_InbDeliveryItem", sales.DELIVERY_ITEM_FIELDS),
    ("A_OutbDeliveryHeader", sales.DELIVERY_HEADER_FIELDS),
    ("A_InbDeliveryHeader", sales.DELIVERY_HEADER_FIELDS),
    ("A_BillingDocument", sales.BILL_FIELDS),
    ("A_BillingDocumentItem", sales.BILL_ITEM_FIELDS),
    ("A_PurchaseOrder", purchasing.PO_FIELDS),
    ("A_PurchaseOrderItem", purchasing.PO_ITEM_FIELDS),
    ("A_PurchaseOrderScheduleLine", purchasing.PO_SCHEDULE_FIELDS),
    ("A_PurchaseRequisitionItem", purchasing.REQUISITION_FIELDS),
    ("A_ProductionOrder_2", purchasing.PRODUCTION_FIELDS),
    ("A_PlannedOrder", purchasing.PLANNED_FIELDS),
    ("A_ReservationDocumentItem", purchasing.RESERVATION_FIELDS),
    ("Batch", inventory.BATCH_FIELDS),
    ("A_MaterialSerialNumber", inventory.SERIAL_FIELDS),
    ("A_PhysInventoryDocItem", inventory.COUNT_FIELDS),
    ("A_ProductPlant", inventory.PLANT_FIELDS),
    ("A_ProductSupplyPlanning", inventory.PLANNING_FIELDS),
    ("A_ProductValuation", inventory.VALUE_FIELDS),
    ("A_ProductUnitsOfMeasure", inventory.UNIT_FIELDS),
    ("SupplyDemandItems", planning.ELEMENT_FIELDS),
    ("MaterialCoverages", planning.SHORTAGE_FIELDS),
]


@pytest.mark.parametrize("name,spec", SPECS, ids=[n for n, _ in SPECS])
def test_fields_exist_in_sap(name, spec):
    wanted = {f[0] if isinstance(f, tuple) else f for f in spec.values()}
    assert not wanted - sample(name)[0].keys()


def recorder(answers=None):
    """A fake SAP that logs requests; answers maps a path ending to rows."""
    seen = []

    def handler(request):
        seen.append(request)
        for ending, rows in (answers or {}).items():
            if request.url.path.endswith(ending):
                return reply(rows)
        return reply([])

    return make(handler), seen


def test_pick_drops_empty_and_maps_codes():
    row = {"a": "", "b": "A", "c": "10.500", "d": "/Date(1474416000000)/", "e": False}
    spec = {"a": "a", "b": ("b", {"A": None}), "c": "c", "d": "d", "e": "e"}
    assert sap.pick(row, spec) == {"c": "10.5", "d": "2016-09-21", "e": False}


def test_open_orders_of_a_customer():
    data, seen = recorder({"A_SalesOrder": sample("A_SalesOrder")})
    order = sample("A_SalesOrder")[0]
    result = run(sales.list_orders(data, order["SoldToParty"], None, None, True, 5))
    query = seen[0].url.params
    assert "OverallDeliveryStatus eq 'A' or OverallDeliveryStatus eq 'B'" in query["$filter"]
    assert query["$orderby"].startswith("CreationDate desc")
    assert result.records[0]["sales_order"] == order["SalesOrder"]


def test_orders_by_material_read_items():
    data, seen = recorder({"A_SalesOrderItem": sample("A_SalesOrderItem")})
    run(sales.list_orders(data, None, "tg11", None, True, 5))
    assert seen[0].url.path.endswith("A_SalesOrderItem")
    assert "SalesDocumentRjcnReason eq ''" in seen[0].url.params["$filter"]


def test_list_is_capped():
    rows = sample("A_SalesOrder") * 3
    data, _ = recorder({"A_SalesOrder": rows})
    result = run(sales.list_orders(data, None, None, None, False, 2))
    assert len(result.records) == 2 and result.truncated


def test_sales_order_links_deliveries_and_invoices():
    order = dict(sample("A_SalesOrder")[0],
                 to_Item={"results": sample("A_SalesOrderItem")})
    data, seen = recorder({"A_SalesOrder": [order],
                           "A_OutbDeliveryItem": sample("A_OutbDeliveryItem"),
                           "A_BillingDocumentItem": sample("A_BillingDocumentItem")})
    result = run(sales.get_order(data, "0000000001"))
    assert result.related["deliveries"] and result.related["billing_documents"]
    filters = " ".join(r.url.params.get("$filter", "") for r in seen)
    assert "ReferenceSDDocument eq '1'" in filters and "SalesDocument eq '1'" in filters


@pytest.mark.parametrize("call", [sales.get_order, purchasing.get_order])
def test_unknown_document(call):
    data, _ = recorder()
    with pytest.raises(sap.SapError, match="does not exist"):
        run(call(data, "99999999"))


def test_unknown_material_in_a_list():
    data, _ = recorder()
    with pytest.raises(sap.SapError, match="search_materials"):
        run(purchasing.list_reserved(data, "NOPE", None, True, 5))


def test_deleted_requisitions_are_dropped():
    row = sample("A_PurchaseRequisitionItem")[0]
    data, _ = recorder({"A_PurchaseRequisitionItem": [{**row, "IsDeleted": True}],
                        "A_Product": sample("A_Product")})
    assert not run(purchasing.list_requisitions(data, None, None, 5)).records


def test_plant_stock_sums_per_material():
    base = sample("A_MatlStkInAcctMod")[0]
    rows = [{**base, "Material": m, "InventoryStockType": "01",
             "InventorySpecialStockType": "", sap.QTY: q}
            for m, q in [("A", "1"), ("A", "2"), ("B", "0"), ("", "9")]]
    data = make(lambda r: reply(rows if r.url.params.get("$skip") == "0" else []))
    result = run(inventory.plant_stock(data, "1010", None, 10))
    assert [(r["material"], r["unrestricted use"]) for r in result.records] == [("A", "3")]


def test_quantity_that_cannot_be_confirmed():
    data = make(lambda r: httpx.Response(404, json={"error": {"code": planning.NOT_ENOUGH}}))
    result = run(planning.availability(data, "tg11", "1010", 5, None))
    assert result.enough is False and result.note


def test_availability_on_a_date():
    record = {"AvailableQuantityInBaseUnit": "386", "BaseUnit": "PC",
              "PeriodStartUTCDateTime": "/Date(1798066800000)/",
              "PeriodEndUTCDateTime": "/Date(1798153199000)/"}
    data = make(lambda r: httpx.Response(
        200, json={"d": {"DetermineAvailabilityAt": record}}))
    result = run(planning.availability(data, "TG11", "1010", 400, date(2026, 12, 24)))
    assert (result.enough, result.on_date) == (False, "2026-12-24")
    later = run(planning.availability(data, "TG11", "1010", 10, date(2027, 2, 1)))
    assert later.enough is None and "not for 2027-02-01" in later.note


def element(category, ms, quantity, projected):
    return {**sample("SupplyDemandItems")[0], "MRPElementCategory": category,
            "MRPElementAvailyOrRqmtDate": f"/Date({ms})/",
            "MRPElementOpenQuantity": quantity, "MRPAvailableQuantity": projected}


def test_supply_demand_shows_future_first_and_summarises_everything():
    old, new = 1500000000000, 1800000000000
    rows = [element("WB", 1798070400000, "10", "10"),
            *[element("VJ", old, "-1", str(9 - i)) for i in range(40)],
            element("BE", new, "5", "-26")]
    data = make(lambda r: reply(rows if r.url.params.get("$skip") == "0" else []))
    result = run(planning.supply_demand(data, "TG11", "1010", 3, date(2026, 12, 24)))
    assert [r["quantity"] for r in result.records] == ["10", "5", "-1"]
    assert result.truncated and result.records[2]["overdue"]
    assert "40 of them overdue" in result.note and "below zero" in result.note
    assert "after all entries: -26" in result.note


def test_no_mrp_data_is_not_an_error_message_from_sap():
    def handler(request):
        if request.url.path.endswith("A_Product"):
            return reply(sample("A_Product"))
        return httpx.Response(400, json={"error": {"code": planning.NO_MRP_DATA}})

    result = run(planning.supply_demand(make(handler), "TG11", "1010", 5))
    assert not result.records and "No MRP data" in result.note


def test_other_sap_errors_are_still_errors():
    data = make(lambda r: httpx.Response(400, json={"error": {"code": "other"}}))
    with pytest.raises(sap.SapError, match="HTTP 400"):
        run(planning.supply_demand(data, "TG11", "1010", 5))


def test_shortages_only_positive_quantities():
    data, seen = recorder()
    run(planning.shortages(data, "1010", 5))
    assert "MaterialShortageQuantity gt 0M" in seen[0].url.params["$filter"]


def test_blank_material_and_plant_are_rejected():
    for kind in (params.MaterialNumber, params.PlantCode):
        adapter = TypeAdapter(kind)
        assert adapter.validate_python(" 1010 ") == "1010"
        with pytest.raises(ValidationError):
            adapter.validate_python("   ")
