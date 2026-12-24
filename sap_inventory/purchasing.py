"""Incoming supply and reserved demand: purchasing, production, reservations."""

from typing import Annotated

from pydantic import Field

from . import params
from .sales import DELIVERY, DELIVERY_ITEM_FIELDS, MAX_ITEMS, nested
from .sap import Document, Records, Sap, SapError, code, document_number, pick

PO = "API_PURCHASEORDER_PROCESS_SRV/A_PurchaseOrder"
PO_ITEM = "API_PURCHASEORDER_PROCESS_SRV/A_PurchaseOrderItem"
REQUISITION = "API_PURCHASEREQ_PROCESS_SRV/A_PurchaseRequisitionItem"
PRODUCTION = "API_PRODUCTION_ORDER_2_SRV/A_ProductionOrder_2"
PLANNED = "API_PLANNED_ORDERS/A_PlannedOrder"
RESERVATION = "API_RESERVATION_DOCUMENT_SRV/A_ReservationDocumentItem"
SUPPLIER = "API_BUSINESS_PARTNER/A_Supplier"
YES = {"X": True}

PO_FIELDS = {
    "purchase_order": "PurchaseOrder", "type": "PurchaseOrderType",
    "supplier": "Supplier", "created": "CreationDate",
    "order_date": "PurchaseOrderDate", "currency": "DocumentCurrency",
    "purchasing_group": "PurchasingGroup",
    "deletion_code": "PurchasingDocumentDeletionCode"}
PO_ITEM_FIELDS = {
    "item": "PurchaseOrderItem", "material": "Material",
    "text": "PurchaseOrderItemText", "ordered_quantity": "OrderQuantity",
    "unit": "PurchaseOrderQuantityUnit", "plant": "Plant",
    "storage_location": "StorageLocation", "net_price": "NetPriceAmount",
    "price_per": "NetPriceQuantity", "currency": "DocumentCurrency",
    "completely_delivered": "IsCompletelyDelivered",
    "deletion_code": "PurchasingDocumentDeletionCode"}
PO_SCHEDULE_FIELDS = {
    "delivery_date": "ScheduleLineDeliveryDate",
    "quantity": "ScheduleLineOrderQuantity"}
REQUISITION_FIELDS = {
    "purchase_requisition": "PurchaseRequisition", "item": "PurchaseRequisitionItem",
    "material": "Material", "quantity": "RequestedQuantity", "unit": "BaseUnit",
    "plant": "Plant", "delivery_date": "DeliveryDate", "created": "CreationDate",
    "supplier": "Supplier", "purchase_order": "PurchasingDocument",
    "ordered_quantity": "OrderedQuantity", "closed": "IsClosed"}
PRODUCTION_FIELDS = {
    "order": "ManufacturingOrder", "material": "Material", "plant": "ProductionPlant",
    "quantity": "TotalQuantity", "unit": "ProductionUnit",
    "confirmed_quantity": "MfgOrderConfirmedYieldQty",
    "start": "MfgOrderPlannedStartDate", "end": "MfgOrderPlannedEndDate",
    "released": ("OrderIsReleased", YES), "delivered": ("OrderIsDelivered", YES),
    "closed": ("OrderIsClosed", YES), "deleted": ("OrderIsDeleted", YES),
    "sales_order": "SalesOrder"}
PLANNED_FIELDS = {
    "order": "PlannedOrder", "material": "Material", "plant": "ProductionPlant",
    "quantity": "TotalQuantity", "unit": "BaseUnit",
    "start": "PlndOrderPlannedStartDate", "end": "PlndOrderPlannedEndDate",
    "firm": "PlannedOrderIsFirm", "sales_order": "SalesOrder",
    "procurement": ("MaterialProcurementCategory",
                    {"E": "in-house production", "F": "external purchase"})}
RESERVATION_FIELDS = {
    "reservation": "Reservation", "item": "ReservationItem", "material": "Product",
    "plant": "Plant", "storage_location": "StorageLocation",
    "required_date": "MatlCompRequirementDate",
    "required_quantity": "ResvnItmRequiredQtyInBaseUnit",
    "withdrawn_quantity": "ResvnItmWithdrawnQtyInBaseUnit", "unit": "BaseUnit",
    "movement_type": "GoodsMovementType",
    "production_order_operation": "ManufacturingOrderOperation"}


async def list_orders(data: Sap, supplier: str | None, material: str | None,
                      plant: str | None, open_only: bool, limit: int) -> Records:
    supplier, material, plant = code(supplier), code(material), code(plant)
    if material or plant or open_only:
        where = (["IsCompletelyDelivered eq false",
                  "PurchasingDocumentDeletionCode eq ''"] if open_only else [])
        rows, more = await data.find(
            PO_ITEM,
            {"Material": material, "Plant": plant, "to_PurchaseOrder/Supplier": supplier},
            limit, where, expand="to_PurchaseOrder",
            orderby="to_PurchaseOrder/CreationDate desc,PurchaseOrder desc")
        head = {"supplier": "Supplier", "created": "CreationDate"}
        records = [{"purchase_order": r["PurchaseOrder"],
                    **pick(r.get("to_PurchaseOrder"), head), **pick(r, PO_ITEM_FIELDS)}
                   for r in rows]
    else:
        rows, more = await data.find(PO, {"Supplier": supplier}, limit,
                                     orderby="CreationDate desc,PurchaseOrder desc")
        records = [pick(r, PO_FIELDS) for r in rows]
    return Records(records=records, truncated=more,
                   note=None if records else await data.nothing(material))


async def get_order(data: Sap, purchase_order: str) -> Document:
    number = document_number(purchase_order)
    rows, _ = await data.find(PO, {"PurchaseOrder": number}, 1,
                              expand="to_PurchaseOrderItem,"
                                     "to_PurchaseOrderItem/to_ScheduleLine")
    if not number or not rows:
        raise SapError(f"Purchase order '{purchase_order}' does not exist. "
                       "Use list_purchase_orders to find it.")
    order = rows[0]
    header = pick(order, PO_FIELDS)
    names, _ = await data.find(SUPPLIER, {"Supplier": order.get("Supplier") or None}, 1)
    if names and order.get("Supplier"):
        header["supplier_name"] = names[0].get("SupplierName")
    all_items = nested(order, "to_PurchaseOrderItem")
    items = [{**pick(i, PO_ITEM_FIELDS),
              "schedule": [pick(s, PO_SCHEDULE_FIELDS)
                           for s in nested(i, "to_ScheduleLine")]}
             for i in all_items[:MAX_ITEMS]]
    inbound, more = await data.find(
        DELIVERY["inbound"] + "Item", {"ReferenceSDDocument": number}, MAX_ITEMS)
    return Document(
        header=header, items=items,
        related={"inbound_deliveries": [pick(r, DELIVERY_ITEM_FIELDS) for r in inbound]},
        truncated=len(all_items) > MAX_ITEMS or more)


async def list_requisitions(data: Sap, material: str | None, plant: str | None,
                            limit: int) -> Records:
    material = code(material)
    rows, more = await data.find(
        REQUISITION, {"Material": material, "Plant": code(plant)}, limit,
        orderby="CreationDate desc,PurchaseRequisition desc")
    # SAP rejects a filter on IsDeleted, so deleted items are dropped here.
    records = [pick(r, REQUISITION_FIELDS) for r in rows if not r.get("IsDeleted")]
    return Records(records=records, truncated=more,
                   note=None if records else await data.nothing(material))


async def list_production(data: Sap, material: str | None, plant: str | None,
                          limit: int) -> Records:
    material, plant = code(material), code(plant)
    equal = {"Material": material, "ProductionPlant": plant}
    made, more_made = await data.find(
        PRODUCTION, equal, limit,
        orderby="MfgOrderCreationDate desc,ManufacturingOrder desc")
    planned, more_planned = await data.find(
        PLANNED, equal, limit,
        orderby="PlndOrderPlannedStartDate desc,PlannedOrder desc")
    records = [*({"kind": "production order", **pick(r, PRODUCTION_FIELDS)} for r in made),
               *({"kind": "planned order", **pick(r, PLANNED_FIELDS)} for r in planned)]
    return Records(records=records, truncated=more_made or more_planned,
                   note=None if records else await data.nothing(material))


async def list_reserved(data: Sap, material: str, plant: str | None,
                        open_only: bool, limit: int) -> Records:
    material = code(material)
    where = (["ReservationItmIsMarkedForDeltn eq false",
              "ReservationItemIsFinallyIssued eq false"] if open_only else [])
    rows, more = await data.find(
        RESERVATION, {"Product": material, "Plant": code(plant)}, limit, where,
        orderby="MatlCompRequirementDate desc")
    records = [pick(r, RESERVATION_FIELDS) for r in rows]
    return Records(records=records, truncated=more,
                   note=None if records else await data.nothing(material))


def register(tool, data: Sap) -> None:
    @tool
    async def list_purchase_orders(
        supplier: params.Supplier = None, material: params.OptionalMaterial = None,
        plant: params.Plant = None, open_only: params.OpenOnly = False,
        limit: params.Limit = 10) -> Records:
        """Which PURCHASE orders (our orders to suppliers) exist, newest first.
        With material, plant or open_only each record is one order item; open =
        not completely delivered. For one known number use get_purchase_order.
        NOT for who ordered from us or what customers await: that is
        list_sales_orders."""
        return await list_orders(data, supplier, material, plant, open_only, limit)

    @tool
    async def get_purchase_order(
        purchase_order: Annotated[str, Field(
            min_length=1, max_length=10,
            description="Purchase order number, e.g. 4500117631.")],
    ) -> Document:
        """Everything about ONE purchase order with a known number: supplier, items,
        prices, delivery dates and the inbound deliveries received for it."""
        return await get_order(data, purchase_order)

    @tool
    async def list_purchase_requisitions(
        material: params.OptionalMaterial = None, plant: params.Plant = None,
        limit: params.Limit = 10) -> Records:
        """Purchase REQUISITIONS: internal requests to buy, which may not be
        ordered yet. For real orders sent to suppliers use list_purchase_orders."""
        return await list_requisitions(data, material, plant, limit)

    @tool
    async def list_production_orders(
        material: params.OptionalMaterial = None, plant: params.Plant = None,
        limit: params.Limit = 10) -> Records:
        """Manufacturing: production orders and planned orders making a material,
        with quantities and dates. For buying from suppliers use
        list_purchase_orders."""
        return await list_production(data, material, plant, limit)

    @tool
    async def list_reservations(
        material: params.MaterialNumber, plant: params.Plant = None,
        open_only: params.OpenOnly = True, limit: params.Limit = 10) -> Records:
        """Stock RESERVED for internal consumption (production components, cost
        centres). For customer demand use list_sales_orders with this material; for
        all future demand together use get_supply_demand."""
        return await list_reserved(data, material, plant, open_only, limit)
