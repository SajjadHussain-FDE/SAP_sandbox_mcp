"""Sales orders, billing documents and deliveries."""

from typing import Annotated, Literal

from pydantic import Field

from . import params
from .sap import Document, Records, Sap, SapError, any_of, code, document_number, pick

ORDER = "API_SALES_ORDER_SRV/A_SalesOrder"
ORDER_ITEM = "API_SALES_ORDER_SRV/A_SalesOrderItem"
BILL = "API_BILLING_DOCUMENT_SRV/A_BillingDocument"
BILL_ITEM = "API_BILLING_DOCUMENT_SRV/A_BillingDocumentItem"
CUSTOMER = "API_BUSINESS_PARTNER/A_Customer"
DELIVERY = {"outbound": "API_OUTBOUND_DELIVERY_SRV;v=0002/A_OutbDelivery",
            "inbound": "API_INBOUND_DELIVERY_SRV;v=0002/A_InbDelivery"}
MAX_ITEMS = 50

DELIVERED = {"A": "not delivered", "B": "partly delivered", "C": "fully delivered"}
PROGRESS = {"A": "not started", "B": "partly", "C": "complete"}
MOVED = {"A": "not posted", "B": "partly posted", "C": "posted"}

ORDER_FIELDS = {
    "sales_order": "SalesOrder", "order_type": "SalesOrderType",
    "customer": "SoldToParty", "created": "CreationDate",
    "requested_delivery": "RequestedDeliveryDate",
    "customer_reference": "PurchaseOrderByCustomer",
    "net_amount": "TotalNetAmount", "currency": "TransactionCurrency",
    "delivery_status": ("OverallDeliveryStatus", DELIVERED),
    "process_status": ("OverallSDProcessStatus", PROGRESS),
    "rejection": ("OverallSDDocumentRejectionSts",
                  {"A": None, "B": "partly rejected", "C": "rejected"}),
    "delivery_block": "DeliveryBlockReason", "billing_block": "HeaderBillingBlockReason"}
ITEM_FIELDS = {
    "item": "SalesOrderItem", "material": "Material", "text": "SalesOrderItemText",
    "quantity": "RequestedQuantity", "unit": "RequestedQuantityUnit",
    "confirmed_quantity": "ConfdDelivQtyInOrderQtyUnit",
    "plant": "ProductionPlant", "net_amount": "NetAmount",
    "currency": "TransactionCurrency",
    "delivery_status": ("DeliveryStatus", DELIVERED),
    "rejection_reason": "SalesDocumentRjcnReason"}
SCHEDULE_FIELDS = {
    "requested_date": "RequestedDeliveryDate", "confirmed_date": "ConfirmedDeliveryDate",
    "quantity": "ScheduleLineOrderQuantity",
    "confirmed_quantity": "ConfdOrderQtyByMatlAvailCheck",
    "delivered_quantity": "DeliveredQtyInOrderQtyUnit"}
DELIVERY_ITEM_FIELDS = {
    "delivery": "DeliveryDocument", "item": "DeliveryDocumentItem",
    "material": "Material", "quantity": "ActualDeliveryQuantity",
    "unit": "DeliveryQuantityUnit", "plant": "Plant",
    "storage_location": "StorageLocation", "reference_document": "ReferenceSDDocument",
    "created": "CreationDate",
    "goods_movement": ("GoodsMovementStatus", MOVED)}
DELIVERY_HEADER_FIELDS = {
    "planned_date": "DeliveryDate", "goods_movement_date": "ActualGoodsMovementDate",
    "ship_to": "ShipToParty", "supplier": "Supplier"}
BILL_FIELDS = {
    "billing_document": "BillingDocument", "type": "BillingDocumentType",
    "date": "BillingDocumentDate", "customer": "SoldToParty",
    "net_amount": "TotalNetAmount", "tax": "TaxAmount",
    "currency": "TransactionCurrency", "cancelled": "BillingDocumentIsCancelled"}
BILL_ITEM_FIELDS = {
    "billing_document": "BillingDocument", "item": "BillingDocumentItem",
    "material": "Material", "quantity": "BillingQuantity",
    "unit": "BillingQuantityUnit", "net_amount": "NetAmount",
    "currency": "TransactionCurrency", "sales_order": "SalesDocument"}


def nested(row: dict, name: str) -> list[dict]:
    return (row.get(name) or {}).get("results", [])


async def headers(data: Sap, path: str, key: str, numbers) -> dict[str, dict]:
    """Header rows for the documents that a page of items belongs to."""
    numbers = sorted({n for n in numbers if n})
    if not numbers:
        return {}
    rows, _ = await data.rows(path, top=len(numbers), filter=any_of(key, numbers))
    return {r[key]: r for r in rows}


async def list_orders(data: Sap, customer: str | None, material: str | None,
                      plant: str | None, open_only: bool, limit: int) -> Records:
    customer, material, plant = code(customer), code(material), code(plant)
    if material or plant:
        # A blank status means "not relevant for delivery", so ask for A or B.
        where = ([any_of("DeliveryStatus", "AB"), "SalesDocumentRjcnReason eq ''"]
                 if open_only else [])
        rows, more = await data.find(
            ORDER_ITEM,
            {"Material": material, "ProductionPlant": plant,
             "to_SalesOrder/SoldToParty": customer},
            limit, where, expand="to_SalesOrder",
            orderby="to_SalesOrder/CreationDate desc,SalesOrder desc")
        head = {"customer": "SoldToParty", "created": "CreationDate"}
        records = [{"sales_order": r["SalesOrder"],
                    **pick(r.get("to_SalesOrder"), head), **pick(r, ITEM_FIELDS)}
                   for r in rows]
    else:
        where = ([any_of("OverallDeliveryStatus", "AB"),
                  "OverallSDDocumentRejectionSts ne 'C'"]
                 if open_only else [])
        rows, more = await data.find(ORDER, {"SoldToParty": customer}, limit, where,
                                     orderby="CreationDate desc,SalesOrder desc")
        records = [pick(r, ORDER_FIELDS) for r in rows]
    return Records(records=records, truncated=more,
                   note=None if records else await data.nothing(material))


async def get_order(data: Sap, sales_order: str) -> Document:
    number = document_number(sales_order)
    rows, _ = await data.find(ORDER, {"SalesOrder": number}, 1,
                              expand="to_Item,to_Item/to_ScheduleLine")
    if not number or not rows:
        raise SapError(f"Sales order '{sales_order}' does not exist. "
                       "Use list_sales_orders to find it.")
    order = rows[0]
    header = pick(order, ORDER_FIELDS)
    names, _ = await data.find(CUSTOMER, {"Customer": order.get("SoldToParty") or None}, 1)
    if names and order.get("SoldToParty"):
        header["customer_name"] = names[0].get("CustomerName")
    all_items = nested(order, "to_Item")
    items = [{**pick(i, ITEM_FIELDS),
              "schedule": [pick(s, SCHEDULE_FIELDS) for s in nested(i, "to_ScheduleLine")]}
             for i in all_items[:MAX_ITEMS]]
    delivered, more_delivered = await data.find(
        DELIVERY["outbound"] + "Item", {"ReferenceSDDocument": number}, MAX_ITEMS)
    billed, more_billed = await data.find(
        BILL_ITEM, {"SalesDocument": number}, MAX_ITEMS)
    return Document(
        header=header, items=items,
        related={"deliveries": [pick(r, DELIVERY_ITEM_FIELDS) for r in delivered],
                 "billing_documents": [pick(r, BILL_ITEM_FIELDS) for r in billed]},
        truncated=len(all_items) > MAX_ITEMS or more_delivered or more_billed)


async def delivery_items(data: Sap, direction: str, material: str | None,
                          plant: str | None, reference: str | None,
                          delivery: str | None, limit: int) -> Records:
    material = code(material)
    base = DELIVERY[direction]
    rows, more = await data.find(
        base + "Item",
        {"Material": material, "Plant": code(plant),
         "ReferenceSDDocument": document_number(reference),
         "DeliveryDocument": document_number(delivery)},
        limit, orderby="CreationDate desc,DeliveryDocument desc")
    heads = await headers(data, base + "Header", "DeliveryDocument",
                          [r["DeliveryDocument"] for r in rows])
    records = [{**pick(r, DELIVERY_ITEM_FIELDS),
                **pick(heads.get(r["DeliveryDocument"]), DELIVERY_HEADER_FIELDS)}
               for r in rows]
    return Records(records=records, truncated=more,
                   note=None if records else await data.nothing(material))


async def list_billing(data: Sap, customer: str | None, sales_order: str | None,
                       material: str | None, limit: int) -> Records:
    customer, material = code(customer), code(material)
    order = document_number(sales_order)
    if order or material:
        rows, more = await data.find(
            BILL_ITEM,
            {"SalesDocument": order, "Material": material,
             "to_BillingDocument/SoldToParty": customer},
            limit, orderby="CreationDate desc,BillingDocument desc")
        heads = await headers(data, BILL, "BillingDocument",
                              [r["BillingDocument"] for r in rows])
        head = {k: BILL_FIELDS[k] for k in ("date", "customer", "cancelled")}
        records = [{**pick(r, BILL_ITEM_FIELDS),
                    **pick(heads.get(r["BillingDocument"]), head)} for r in rows]
    else:
        rows, more = await data.find(BILL, {"SoldToParty": customer}, limit,
                                     orderby="CreationDate desc,BillingDocument desc")
        records = [pick(r, BILL_FIELDS) for r in rows]
    return Records(records=records, truncated=more,
                   note=None if records else await data.nothing(material))


def register(tool, data: Sap) -> None:
    @tool
    async def list_sales_orders(
        customer: params.Customer = None, material: params.OptionalMaterial = None,
        plant: params.Plant = None, open_only: params.OpenOnly = False,
        limit: params.Limit = 10) -> Records:
        """Which SALES orders (orders customers placed with us) exist, newest first:
        by customer, by material or plant, or all. Use for 'who ordered this from
        us' and 'what do we still owe customers'. With material or plant each record
        is one order item. open_only = not yet fully delivered.
        For one known order number use get_sales_order. For orders we place with
        suppliers use list_purchase_orders."""
        return await list_orders(data, customer, material, plant, open_only, limit)

    @tool
    async def get_sales_order(
        sales_order: Annotated[str, Field(
            min_length=1, max_length=10, description="Sales order number, e.g. 355.")],
    ) -> Document:
        """Everything about ONE sales order with a known number: items, requested and
        confirmed dates, delivery status, its deliveries and its invoices.
        Use this for 'where is order X', 'has order X shipped or been billed'."""
        return await get_order(data, sales_order)

    @tool
    async def list_deliveries(
        direction: Annotated[Literal["outbound", "inbound"], Field(
            description="outbound = shipping to customers; inbound = arriving from "
                        "suppliers.")],
        material: params.OptionalMaterial = None, plant: params.Plant = None,
        reference: Annotated[str | None, Field(max_length=10, description=(
            "Only the digits of an order number, e.g. 355: the sales order "
            "(outbound) or purchase order (inbound)."))] = None,
        delivery: Annotated[str | None, Field(
            max_length=10, description="Delivery number.")] = None,
        limit: params.Limit = 10) -> Records:
        """Shipments (delivery documents) with quantities, dates and whether goods
        have been posted. For what was ordered rather than shipped use
        list_sales_orders or list_purchase_orders. For stock postings use
        get_material_movements."""
        return await delivery_items(data, direction, material, plant, reference,
                                      delivery, limit)

    @tool
    async def list_billing_documents(
        customer: params.Customer = None,
        sales_order: Annotated[str | None, Field(
            max_length=10, description="Sales order number.")] = None,
        material: params.OptionalMaterial = None,
        limit: params.Limit = 10) -> Records:
        """Invoices and credit memos (billing documents) sent to customers, with
        amounts, newest first. For orders not yet invoiced use list_sales_orders."""
        return await list_billing(data, customer, sales_order, material, limit)
