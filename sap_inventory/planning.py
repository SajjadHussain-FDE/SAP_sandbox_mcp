"""Availability (ATP), MRP supply and demand, and shortages."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, Field

from . import params
from .sap import Records, Sap, SapError, code, equals, iso_date, number, pick, quote

ATP = "API_PRODUCT_AVAILY_INFO_BASIC/"
SUPPLY_DEMAND = "API_MRP_MATERIALS_SRV_01/SupplyDemandItems"
COVERAGE = "API_MRP_MATERIALS_SRV_01/MaterialCoverages"
# Standard SAP values; a customised system may need others.
CHECKING_RULE = "A"
SHORTAGE_PROFILE, SHORTAGE_COUNTER = "SAP000000001", "001"
NO_MRP_DATA = "PP_MRP_RSC/010"
NOT_ENOUGH, NOT_IN_PLANT, PAST_DATE = "AG/150", "CO/010", "AG/153"

ELEMENT_FIELDS = {
    "date": "MRPElementAvailyOrRqmtDate", "type": "MRPElementCategoryName",
    "document": "MRPElement", "item": "MRPElementItem",
    "quantity": "MRPElementOpenQuantity", "projected_stock": "MRPAvailableQuantity",
    "unit": "MaterialBaseUnit", "partner": "MRPElementBusinessPartnerName",
    "warning": "ExceptionMessageText"}
SHORTAGE_FIELDS = {
    "material": "Material", "name": "MaterialName",
    "shortage_quantity": "MaterialShortageQuantity", "unit": "MaterialBaseUnit",
    "from": "MaterialShortageStartDate", "until": "MaterialShortageEndDate",
    "unrestricted_stock": "VltdUnrestrictedUseStkQty",
    "mrp_controller": "MRPControllerName"}


class Availability(BaseModel):
    material: str
    plant: str
    on_date: str | None = Field(description="Date the available quantity applies to.")
    available_quantity: str | None = None
    unit: str | None = None
    requested_quantity: str | None = None
    enough: bool | None = Field(None, description="Whether the request can be met.")
    note: str | None = None


def local_day(value: str | None, shift: int = 12) -> str | None:
    """SAP sends local midnight as UTC, e.g. 23:00 the day before in CET. Use
    shift=-12 for the end of a period (23:59 local)."""
    day = iso_date(value)
    if day is None:
        return None
    ms = int(value[6:].split(")")[0].split("+")[0])
    moment = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=ms)
    return (moment + timedelta(hours=shift)).date().isoformat()


async def availability(data: Sap, material: str, plant: str, quantity: float | None,
                       on: date | None) -> Availability:
    material, plant = code(material), code(plant)
    wanted = None if quantity is None else number(Decimal(str(quantity)))
    common = {"Material": quote(material), "SupplyingPlant": quote(plant),
              "ATPCheckingRule": quote(CHECKING_RULE)}
    errors = {NOT_IN_PLANT: f"Material '{material}' was not found in plant {plant}. "
                            "Check with search_materials and list_plants.",
              PAST_DATE: "That date is in the past. Give today or a later date."}
    result = {"material": material, "plant": plant, "requested_quantity": wanted}
    if wanted is not None and on is None:
        errors[NOT_ENOUGH] = NOT_ENOUGH
        try:
            found = await data.function(
                ATP + "DetermineAvailabilityOf",
                {"RequestedQuantityInBaseUnit": wanted + "M", **common}, errors)
        except SapError as e:
            if str(e) != NOT_ENOUGH:
                raise
            return Availability(**result, on_date=None, enough=False,
                                note="SAP cannot confirm this quantity.")
        result["enough"] = True
    else:
        day = on or date.today()
        found = await data.function(
            ATP + "DetermineAvailabilityAt",
            {"RequestedUTCDateTime": f"datetimeoffset'{day.isoformat()}T00:00:00Z'",
             **common}, errors)
    available = found.get("AvailableQuantityInBaseUnit")
    start = local_day(found.get("PeriodStartUTCDateTime"))
    if on is not None:
        end = local_day(found.get("PeriodEndUTCDateTime"), -12)
        if not (start and end and start <= on.isoformat() <= end):
            # SAP can answer for another day than the one asked about.
            result["enough"] = None
            result["note"] = (
                f"SAP only answered for {start}, not for {on.isoformat()}, so it is "
                "unknown whether this can be met on that date. get_supply_demand "
                "shows what is expected to come in and go out.")
        elif wanted is not None:
            result["enough"] = Decimal(available or "0") >= Decimal(wanted)
    return Availability(
        **result, on_date=start,
        available_quantity=None if available is None else number(Decimal(available)),
        unit=found.get("BaseUnit"))


def summary(rows: list[dict], overdue: int, today: str) -> str:
    """What the whole list says, so it holds even when only part is shown."""
    parts = []
    stock = next((r for r in rows if r.get("MRPElementCategory") == "WB"), None)
    if stock:
        now = number(Decimal(stock.get("MRPElementOpenQuantity") or "0"))
        parts.append(f"Stock now: {now} {stock.get('MaterialBaseUnit')}.")
    parts.append(f"{len(rows)} entries, {overdue} of them overdue (dated before today).")
    short = next((r for r in rows
                  if Decimal(r.get("MRPAvailableQuantity") or "0") < 0), None)
    if short:
        day = iso_date(short.get("MRPElementAvailyOrRqmtDate"))
        late = ", already past" if day and day < today else ""
        parts.append(f"Projected stock first goes below zero on {day}{late}.")
    else:
        parts.append("Projected stock never goes below zero.")
    last = number(Decimal(rows[-1].get("MRPAvailableQuantity") or "0"))
    parts.append(f"Projected stock after all entries: {last}.")
    return " ".join(parts)


async def supply_demand(data: Sap, material: str, plant: str, limit: int,
                        today: date | None = None) -> Records:
    material, plant = code(material), code(plant)
    equal = {"Material": material, "MRPPlant": plant, "MRPArea": plant}
    found, complete = await data.all_rows(SUPPLY_DEMAND, filter=equals(equal),
                                          empty=NO_MRP_DATA)
    rows = [r for r in found if all(r.get(k) == v for k, v in equal.items())]
    if not rows:
        await data._require(material)
        return Records(records=[], note="No MRP data for this material in this plant.")
    now = (today or date.today()).isoformat()
    day = lambda r: iso_date(r.get("MRPElementAvailyOrRqmtDate")) or ""
    stock = [r for r in rows if r.get("MRPElementCategory") == "WB"]
    others = [r for r in rows if r.get("MRPElementCategory") != "WB"]
    ahead = [r for r in others if day(r) >= now]
    overdue = [r for r in others if day(r) < now]
    # Stock, then what is still to come, then the most recent overdue entries.
    shown = [*stock, *ahead, *reversed(overdue)][:limit]
    records = [{**pick(r, ELEMENT_FIELDS), **({"overdue": True} if r in overdue else {})}
               for r in shown]
    note = summary(rows, len(overdue), now)
    if not complete:
        note = "Too much data to read it all, so this is incomplete. " + note
    return Records(records=records, truncated=len(rows) > limit, note=note)


async def shortages(data: Sap, plant: str, limit: int) -> Records:
    plant = code(plant)
    rows, more = await data.find(
        COVERAGE,
        {"MRPPlant": plant, "MRPArea": plant,
         "MaterialShortageProfile": SHORTAGE_PROFILE,
         "MaterialShortageProfileCount": SHORTAGE_COUNTER},
        limit, ["MaterialShortageQuantity gt 0M"], empty=NO_MRP_DATA,
        orderby="MaterialShortageQuantity desc")
    records = [pick(r, SHORTAGE_FIELDS) for r in rows]
    note = None if records else "No shortages found. Check the plant with list_plants."
    return Records(records=records, truncated=more, note=note)


def register(tool, data: Sap) -> None:
    @tool
    async def check_availability(
        material: params.MaterialNumber, plant: params.PlantCode,
        quantity: Annotated[float | None, Field(
            gt=0, description="Quantity needed, in the base unit.")] = None,
        date: Annotated[date | None, Field(
            description="Date needed, YYYY-MM-DD.")] = None,
    ) -> Availability:
        """Can we PROMISE or deliver a quantity, and when (ATP check). Takes
        existing orders into account, so it differs from stock on hand. Use for
        'can we ship 100 by Friday', 'how much is available to sell'. For physical
        stock use get_stock."""
        return await availability(data, material, plant, quantity, date)

    @tool
    async def get_supply_demand(
        material: params.MaterialNumber, plant: params.PlantCode,
        limit: params.Limit = 30) -> Records:
        """FUTURE ins and outs of one material in one plant (MRP list): stock,
        expected receipts, requirements and projected stock after each. Use for
        'what is coming in', 'why is it short', 'when will we run out'."""
        return await supply_demand(data, material, plant, limit)

    @tool
    async def list_shortages(plant: params.PlantCode,
                             limit: params.Limit = 20) -> Records:
        """WHICH materials in a plant are short (MRP shortages), largest quantity
        first. No material needed.
        To explain one material's shortage use get_supply_demand."""
        return await shortages(data, plant, limit)
