"""Lookups, plant stock, batches, serial numbers, counts and plant master data."""

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field

from . import params
from .sap import (QTY, STOCK, STOCK_ORDER, STOCK_TYPES, Records, Sap, SapError, code,
                  equals, number, pick, quote)

PARTNER = {"customer": ("API_BUSINESS_PARTNER/A_Customer", "Customer", "CustomerName"),
           "supplier": ("API_BUSINESS_PARTNER/A_Supplier", "Supplier", "SupplierName")}
PLANT = "API_PLANT_SRV/A_Plant"
BATCH = "API_BATCH_SRV/Batch"
SERIAL = "API_MATERIAL_STOCK_SRV/A_MaterialSerialNumber"
COUNT = "API_PHYSICAL_INVENTORY_DOC_SRV/A_PhysInventoryDocItem"
PRODUCT_PLANT = "API_PRODUCT_SRV/A_ProductPlant"
SUPPLY_PLANNING = "API_PRODUCT_SRV/A_ProductSupplyPlanning"
VALUATION = "API_PRODUCT_SRV/A_ProductValuation"
UNITS = "API_PRODUCT_SRV/A_ProductUnitsOfMeasure"
LOCATION = "API_PRODUCT_SRV/A_ProductStorageLocation"

PROCUREMENT = {"E": "in-house production", "F": "external purchase", "X": "both"}
PLANT_FIELDS = {
    "mrp_type": "MRPType", "mrp_controller": "MRPResponsible",
    "purchasing_group": "PurchasingGroup",
    "procurement": ("ProcurementType", PROCUREMENT),
    "batch_managed": "IsBatchManagementRequired",
    "availability_check": "AvailabilityCheckType",
    "marked_for_deletion": "IsMarkedForDeletion"}
PLANNING_FIELDS = {
    "safety_stock": "SafetyStockQuantity", "reorder_point": "ReorderThresholdQuantity",
    "maximum_stock": "MaximumStockQuantity",
    "minimum_lot_size": "MinimumLotSizeQuantity",
    "planned_delivery_days": "PlannedDeliveryDurationInDays", "unit": "BaseUnit"}
VALUE_FIELDS = {
    "valuation_method": ("InventoryValuationProcedure",
                         {"S": "standard price", "V": "moving average price"}),
    "standard_price": "StandardPrice", "moving_average_price": "MovingAveragePrice",
    "price_per": "PriceUnitQty", "currency": "Currency"}
UNIT_FIELDS = {"unit": "AlternativeUnit", "equals": "QuantityNumerator",
               "per": "QuantityDenominator", "base_unit": "BaseUnit"}
BATCH_FIELDS = {
    "batch": "Batch", "plant": "BatchIdentifyingPlant", "manufactured": "ManufactureDate",
    "expires": "ShelfLifeExpirationDate", "supplier": "Supplier",
    "supplier_batch": "BatchBySupplier",
    "restricted": "MatlBatchIsInRstrcdUseStock", "deleted": "BatchIsMarkedForDeletion"}
SERIAL_FIELDS = {
    "serial_number": "SerialNumber", "material": "Material", "plant": "Plant",
    "storage_location": "StorageLocation", "batch": "Batch",
    "stock_type": ("InventoryStockType", STOCK_TYPES), "customer": "Customer"}
COUNT_FIELDS = {
    "document": "PhysicalInventoryDocument", "year": "FiscalYear",
    "item": "PhysicalInventoryDocumentItem", "plant": "Plant",
    "storage_location": "StorageLocation", "material": "Material",
    "counted": "PhysicalInventoryItemIsCounted",
    "count_date": "PhysicalInventoryLastCountDate",
    "book_quantity": "BookQtyBfrCountInMatlBaseUnit", "counted_quantity": "Quantity",
    "unit": "MaterialBaseUnit", "difference_posted": "PhysInvtryDifferenceIsPosted",
    "difference_amount": "DifferenceAmountInCoCodeCrcy", "currency": "Currency",
    "deleted": "PhysInvtryItemIsDeleted"}


async def partner_matches(data: Sap, query: str, role: str, limit: int) -> Records:
    words = query.split()[:5]
    if not words:
        raise SapError("Give a word from the name, or a number.")
    path, key, name = PARTNER[role]
    where = [f"substringof({quote(w)},{name}) eq true" for w in words]
    rows, more = await data.find(path, {}, limit, where, orderby=key)
    if len(words) == 1:
        exact, _ = await data.find(path, {key: code(query)}, 1)
        rows = [*exact, *(r for r in rows if r not in exact)][:limit]
    records = [{role: r[key], "name": r.get(name)} for r in rows]
    return Records(records=records, truncated=more,
                   note=None if records else f"No {role} matches. Try a shorter word.")


async def all_plants(data: Sap) -> Records:
    rows, complete = await data.all_rows(PLANT, orderby="Plant")
    fields = {"plant": "Plant", "name": "PlantName", "company_code": "CompanyCode"}
    return Records(records=[pick(r, fields) for r in rows], truncated=not complete)


async def plant_stock(data: Sap, plant: str, storage_location: str | None,
                      limit: int) -> Records:
    filters = {"Plant": code(plant)}
    if code(storage_location):
        filters["StorageLocation"] = code(storage_location)
    rows, complete = await data.all_rows(STOCK, filter=equals(filters),
                                         orderby=STOCK_ORDER)
    totals: dict[tuple, dict[str, Decimal]] = {}
    for r in rows:
        if not r.get("Material") or any(r.get(k) != v for k, v in filters.items()):
            continue
        kind = STOCK_TYPES.get(r.get("InventoryStockType"), "other")
        if r.get("InventorySpecialStockType"):
            kind += f" (special stock {r['InventorySpecialStockType']})"
        by_kind = totals.setdefault((r["Material"], r.get("MaterialBaseUnit")), {})
        by_kind[kind] = by_kind.get(kind, Decimal(0)) + Decimal(r.get(QTY) or "0")
    stocked = sorted((key, kinds) for key, kinds in totals.items() if any(kinds.values()))
    shown = stocked[:limit]
    names = await data._descriptions([material for (material, _), _ in shown])
    records = [{"material": material, "description": names.get(material), "unit": unit,
                **{kind: number(qty) for kind, qty in kinds.items() if qty}}
               for (material, unit), kinds in shown]
    note = None
    if not complete:
        note = "Too much data to read it all: quantities may be incomplete."
    elif not records:
        note = "No stock found. Check the plant code with list_plants."
    elif len(stocked) > limit:
        note = f"{len(stocked)} materials have stock here; showing the first {limit}."
    return Records(records=records, truncated=len(stocked) > limit, note=note)


async def batches(data: Sap, material: str, limit: int) -> Records:
    material = code(material)
    rows, more = await data.find(BATCH, {"Material": material}, limit, orderby="Batch")
    records = [pick(r, BATCH_FIELDS) for r in rows]
    return Records(records=records, truncated=more,
                   note=None if records else await data.nothing(material))


async def list_serials(data: Sap, material: str, plant: str | None,
                       limit: int) -> Records:
    material = code(material)
    rows, more = await data.find(SERIAL, {"Material": material, "Plant": code(plant)},
                                 limit, orderby="SerialNumber")
    records = [pick(r, SERIAL_FIELDS) for r in rows]
    return Records(records=records, truncated=more,
                   note=None if records else await data.nothing(material))


async def list_counts(data: Sap, plant: str | None, material: str | None,
                      limit: int) -> Records:
    material = code(material)
    rows, more = await data.find(
        COUNT, {"Plant": code(plant), "Material": material}, limit,
        orderby="FiscalYear desc,PhysicalInventoryDocument desc,"
                "PhysicalInventoryDocumentItem")
    records = [pick(r, COUNT_FIELDS) for r in rows]
    return Records(records=records, truncated=more,
                   note=None if records else await data.nothing(material))


async def material_at_plant(data: Sap, material: str, plant: str) -> dict:
    """MRP settings, price and storage locations; the material must exist."""
    material, plant = code(material), code(plant)
    at = {"Product": material, "Plant": plant}
    base, _ = await data.find(PRODUCT_PLANT, at, 1)
    if not base:
        return {"plant": plant, "note": "The material is not set up in this plant."}
    planning, _ = await data.find(SUPPLY_PLANNING, at, 1)
    price, _ = await data.find(VALUATION,
                               {"Product": material, "ValuationArea": plant}, 1)
    locations, _ = await data.find(LOCATION, at, 50, orderby="StorageLocation")
    return {"plant": plant, **pick(base[0], PLANT_FIELDS),
            **pick(planning[0] if planning else None, PLANNING_FIELDS),
            **pick(price[0] if price else None, VALUE_FIELDS),
            "storage_locations": [r["StorageLocation"] for r in locations]}


async def other_units(data: Sap, material: str) -> list[dict]:
    rows, _ = await data.find(UNITS, {"Product": code(material)}, 20)
    return [pick(r, UNIT_FIELDS) for r in rows
            if r.get("AlternativeUnit") != r.get("BaseUnit")]


def register(tool, data: Sap) -> None:
    @tool
    async def search_partners(
        query: Annotated[str, Field(
            max_length=60, description="Part of the name, or the number.")],
        role: Annotated[Literal["customer", "supplier"], Field(
            description="customer = buys from us; supplier = we buy from them.")],
        limit: params.Limit = 10) -> Records:
        """Find a customer or supplier NUMBER by name. Call this first when a
        question names a company. For materials use search_materials."""
        return await partner_matches(data, query, role, limit)

    @tool
    async def list_plants() -> Records:
        """All plants with their codes and names. Use when a plant is named rather
        than given as a code."""
        return await all_plants(data)

    @tool
    async def list_plant_stock(
        plant: params.PlantCode,
        storage_location: Annotated[str | None, Field(
            max_length=4, description="Storage location code, e.g. 101A.")] = None,
        limit: params.Limit = 20) -> Records:
        """WHICH materials are in stock in a plant or storage location (no material
        needed). For the stock of one known material use get_stock."""
        return await plant_stock(data, plant, storage_location, limit)

    @tool
    async def list_batches(material: params.MaterialNumber,
                           limit: params.Limit = 20) -> Records:
        """Batches (lots) of one material with manufacture and expiry dates."""
        return await batches(data, material, limit)

    @tool
    async def list_serial_numbers(
        material: params.MaterialNumber, plant: params.Plant = None,
        limit: params.Limit = 20) -> Records:
        """Serial numbers of one material and where each one is."""
        return await list_serials(data, material, plant, limit)

    @tool
    async def list_inventory_counts(
        plant: params.Plant = None, material: params.OptionalMaterial = None,
        limit: params.Limit = 20) -> Records:
        """Physical inventory (stocktaking) documents: book quantity, counted
        quantity and differences. For current stock use get_stock."""
        return await list_counts(data, plant, material, limit)
