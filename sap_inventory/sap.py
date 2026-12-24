"""Read-only SAP OData v2 access. Only GET requests are ever sent."""

import logging
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from .config import ConfigError, Settings

log = logging.getLogger("sap_inventory")

STOCK = "API_MATERIAL_STOCK_SRV/A_MatlStkInAcctMod"
PRODUCT = "API_PRODUCT_SRV/A_Product"
DESCRIPTION = "API_PRODUCT_SRV/A_ProductDescription"
ITEM = "API_MATERIAL_DOCUMENT_SRV/A_MaterialDocumentItem"

QTY = "MatlWrhsStkQtyInMatlBaseUnit"
GROUP = ["Plant", "StorageLocation", "InventoryStockType",
         "InventorySpecialStockType", "MaterialBaseUnit"]
# Every key field of the stock entity: paging needs an order without ties.
STOCK_ORDER = ",".join([
    "Material",
    "Plant",
    "StorageLocation",
    "Batch",
    "Supplier",
    "Customer",
    "WBSElementInternalID",
    "SDDocument",
    "SDDocumentItem",
    "InventorySpecialStockType",
    "InventoryStockType"])
STOCK_TYPES = {
    "01": "unrestricted use", "02": "quality inspection", "03": "returns",
    "04": "stock transfer", "05": "stock transfer",
    "06": "in transit", "07": "blocked", "08": "restricted use",
    "09": "tied empties", "10": "valuated goods receipt blocked",
}
PAGE, MAX_PAGES, MAX_STOCK_ROWS = 1000, 20, 50


class SapError(ToolError):
    """A short message that is safe to show to the MCP client."""


class Material(BaseModel):
    material: str
    description: str | None = None


class SearchResult(BaseModel):
    materials: list[Material]
    truncated: bool = Field(description="True if more materials match than shown.")


class MaterialDetails(Material):
    type: str | None = None
    group: str | None = None
    base_unit: str | None = None
    marked_for_deletion: bool = False
    other_units: list[dict] = Field(default_factory=list)
    plant_data: dict | None = None


class StockLine(BaseModel):
    plant: str
    storage_location: str | None
    stock_type: str | None
    stock_type_name: str | None
    special_stock_type: str | None = Field(
        description="Set when the stock is special stock, e.g. E = sales order stock.")
    quantity: str
    unit: str


class StockResult(BaseModel):
    material: str
    plant: str | None
    stock: list[StockLine]
    truncated: bool
    note: str | None = None


class Movement(BaseModel):
    posting_date: str | None
    document: str
    year: str
    item: str
    plant: str
    storage_location: str | None
    movement_type: str
    direction: str | None = Field(description="'in' adds stock, 'out' removes it.")
    quantity: str
    unit: str


class MovementResult(BaseModel):
    material: str
    plant: str | None
    movements: list[Movement] = Field(description="Newest posting date first.")
    truncated: bool


def auth_headers(mode: str, api_key: str) -> dict[str, str]:
    if mode != "apikey":
        raise ConfigError("SAP_AUTH_MODE: only 'apikey' is supported so far")
    return {"apikey": api_key}


def http_client(settings: Settings) -> httpx.AsyncClient:
    # Redirects stay off (httpx default) so the key never reaches another host.
    return httpx.AsyncClient(
        base_url=settings.sap_base_url + "/", timeout=60,
        headers=auth_headers(settings.sap_auth_mode, settings.sap_api_key))


def quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def equals(filters: dict[str, str]) -> str:
    return " and ".join(f"{k} eq {quote(v)}" for k, v in filters.items())


def iso_date(value: str | None) -> str | None:
    """'/Date(1474416000000)/' -> '2016-09-21'."""
    match = re.match(r"/Date\((-?\d+)", value or "")
    if not match:
        return None
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (epoch + timedelta(milliseconds=int(match[1]))).date().isoformat()


def number(value: Decimal) -> str:
    text = f"{value:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def value(raw):
    """A SAP JSON value as shown to the client; None when there is nothing to show."""
    if raw is None or raw == "" or isinstance(raw, dict):
        return None
    if isinstance(raw, str):
        if raw.startswith("/Date("):
            return iso_date(raw)
        if re.fullmatch(r"-?\d+\.\d+", raw):
            return number(Decimal(raw))
    return raw


def pick(row: dict | None, spec: dict) -> dict:
    """{name: SAP field, or (SAP field, {code: words})} -> {name: value}."""
    out = {}
    for name, field in spec.items():
        field, words = field if isinstance(field, tuple) else (field, {})
        found = value((row or {}).get(field))
        if words and found is not None:
            found = words.get(found, found)
        if found is not None:
            out[name] = found
    return out


def code(text: str | None) -> str | None:
    """A material, plant or partner number as SAP stores it."""
    return (text or "").strip().upper() or None


def document_number(text: str | None) -> str | None:
    return (code(text) or "").lstrip("0") or None


def any_of(field: str, values) -> str:
    return "(" + " or ".join(f"{field} eq {quote(v)}" for v in values) + ")"


def error_code(response: httpx.Response) -> str | None:
    try:
        return response.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return None


class Records(BaseModel):
    records: list[dict]
    truncated: bool = Field(False, description="True if more exist than shown.")
    note: str | None = None


class Document(BaseModel):
    header: dict
    items: list[dict]
    related: dict[str, list[dict]] = Field(
        default_factory=dict, description="Documents that follow from this one.")
    truncated: bool = False


class Sap:
    def __init__(self, client: httpx.AsyncClient, language: str = "EN"):
        self.client, self.language = client, language

    async def _get(self, path: str, params: dict) -> httpx.Response:
        try:
            return await self.client.get(path, params={"$format": "json", **params})
        except httpx.HTTPError as e:
            log.warning("SAP %s: %s", path, type(e).__name__)
            raise SapError("Could not reach SAP. Try again later.") from None

    def _data(self, path: str, r: httpx.Response):
        """The "d" part of a response, or a safe error."""
        if r.status_code != 200:
            log.warning("SAP %s: HTTP %s", path, r.status_code)
            reason = {401: "SAP rejected the server's credentials.",
                      403: "The server is not allowed to read this from SAP.",
                      429: "SAP is rate limiting. Try again shortly."}
            raise SapError(reason.get(r.status_code,
                                      f"SAP request failed (HTTP {r.status_code})."))
        try:
            return r.json()["d"]
        except (ValueError, KeyError, TypeError):
            raise SapError("SAP sent an unexpected response.") from None

    async def rows(self, path: str, empty: str | None = None,
                   **options) -> tuple[list[dict], bool]:
        """(rows, has_more) for one request. options are OData $ options.
        empty is a SAP error code that only means "no data"."""
        r = await self._get(path, {f"${k}": v for k, v in options.items()})
        if empty and r.status_code != 200 and error_code(r) == empty:
            return [], False
        data = self._data(path, r)
        try:
            return data["results"], "__next" in data
        except (KeyError, TypeError):
            raise SapError("SAP sent an unexpected response.") from None

    async def function(self, path: str, params: dict,
                       errors: dict[str, str]) -> dict:
        """Result of a GET function import. errors maps SAP codes to messages."""
        r = await self._get(path, params)
        if r.status_code != 200 and error_code(r) in errors:
            raise SapError(errors[error_code(r)])
        data = self._data(path, r)
        try:
            return data[path.rsplit("/", 1)[-1]]
        except (KeyError, TypeError):
            raise SapError("SAP sent an unexpected response.") from None

    async def find(self, path: str, equal: dict, limit: int, where: list[str] = (),
                   **options) -> tuple[list[dict], bool]:
        """(rows, truncated). equal holds field: value filters; None is skipped."""
        equal = {k: v for k, v in equal.items() if v is not None}
        conditions = [*([equals(equal)] if equal else []), *where]
        if conditions:
            options["filter"] = " and ".join(conditions)
        rows, more = await self.rows(path, top=limit + 1, **options)
        # Recheck: never show rows SAP returned despite the filter.
        kept = [r for r in rows
                if all(r.get(k) == v for k, v in equal.items() if "/" not in k)]
        return kept[:limit], more or len(kept) > limit

    async def nothing(self, material: str | None = None) -> str:
        """Note for an empty result; raises if the material does not exist."""
        if material:
            await self._require(material)
        return "Nothing found for these filters."

    async def all_rows(self, path: str, **options) -> tuple[list[dict], bool]:
        """(rows, complete), following pages up to PAGE * MAX_PAGES rows."""
        found: list[dict] = []
        firsts: list[dict] = []
        for _ in range(MAX_PAGES):
            batch, more = await self.rows(path, top=PAGE, skip=len(found), **options)
            if not batch:
                return found, True
            if batch[0] in firsts:  # $skip ignored
                return found, False
            firsts.append(batch[0])
            found += batch
            if not more and len(batch) < PAGE:
                return found, True
        return found, False

    async def _descriptions(self, products: list[str]) -> dict[str, str]:
        if not products:
            return {}
        either = " or ".join(f"Product eq {quote(p)}" for p in products)
        rows, _ = await self.rows(
            DESCRIPTION, top=len(products),
            filter=f"({either}) and Language eq {quote(self.language)}")
        return {r["Product"]: r["ProductDescription"] for r in rows}

    async def _product(self, material: str) -> dict | None:
        rows, _ = await self.rows(PRODUCT, top=1, filter=equals({"Product": material}))
        return next((r for r in rows if r["Product"] == material), None)

    async def _require(self, material: str) -> dict:
        product = await self._product(material)
        if product is None:
            raise SapError(f"Material '{material}' does not exist. "
                           "Use search_materials to find the material number.")
        return product

    async def search(self, query: str, limit: int) -> SearchResult:
        query = query.strip()
        if not query:
            raise SapError("Give a word from the description or a material number.")
        words = " and ".join(f"substringof({quote(w)},ProductDescription) eq true"
                             for w in query.split()[:5])
        rows, more = await self.rows(
            DESCRIPTION, top=limit + 1, orderby="Product",
            filter=f"{words} and Language eq {quote(self.language)}")
        found = [Material(material=r["Product"], description=r["ProductDescription"])
                 for r in rows]
        exact = query.upper()
        if " " not in exact and await self._product(exact):
            text = (await self._descriptions([exact])).get(exact)
            found = [Material(material=exact, description=text),
                     *(m for m in found if m.material != exact)]
        return SearchResult(materials=found[:limit],
                            truncated=more or len(found) > limit)

    async def material(self, material: str) -> MaterialDetails:
        material = material.strip().upper()
        p = await self._require(material)
        return MaterialDetails(
            material=material,
            description=(await self._descriptions([material])).get(material),
            type=p.get("ProductType") or None,
            group=p.get("ProductGroup") or None,
            base_unit=p.get("BaseUnit") or None,
            marked_for_deletion=bool(p.get("IsMarkedForDeletion")))

    def _filters(self, material: str, plant: str | None) -> dict[str, str]:
        filters = {"Material": material.strip().upper()}
        if plant and plant.strip():
            filters["Plant"] = plant.strip().upper()
        return filters

    async def stock(self, material: str, plant: str | None = None) -> StockResult:
        filters = self._filters(material, plant)
        rows, complete = await self.all_rows(
            STOCK, filter=equals(filters),
            orderby=STOCK_ORDER)
        totals: dict[tuple, Decimal] = {}
        for r in rows:
            if any(r.get(k) != v for k, v in filters.items()):
                continue
            key = tuple(r.get(f) or "" for f in GROUP)
            totals[key] = totals.get(key, Decimal(0)) + Decimal(r.get(QTY) or "0")
        lines = [StockLine(plant=p, storage_location=loc or None, stock_type=t or None,
                           stock_type_name=STOCK_TYPES.get(t),
                           special_stock_type=special or None,
                           quantity=number(qty), unit=unit)
                 for (p, loc, t, special, unit), qty in sorted(totals.items()) if qty]
        note = None
        if not complete:
            note = "Too much data to read it all: quantities may be incomplete."
        elif not lines:
            await self._require(filters["Material"])
            note = "The material exists but has no stock here."
        elif len(lines) > MAX_STOCK_ROWS:
            note = "Only some lines are shown. Ask for one plant to see all of its lines."
        return StockResult(material=filters["Material"], plant=filters.get("Plant"),
                           stock=lines[:MAX_STOCK_ROWS],
                           truncated=len(lines) > MAX_STOCK_ROWS, note=note)

    async def movements(self, material: str, plant: str | None,
                        limit: int) -> MovementResult:
        filters = self._filters(material, plant)
        rows, more = await self.rows(
            ITEM, top=limit + 1, filter=equals(filters),
            expand="to_MaterialDocumentHeader",
            orderby="to_MaterialDocumentHeader/PostingDate desc,"
                    "MaterialDocumentYear desc,MaterialDocument desc,"
                    "MaterialDocumentItem desc")
        if not rows:
            await self._require(filters["Material"])
        movements = [
            Movement(
                posting_date=iso_date(
                    (r.get("to_MaterialDocumentHeader") or {}).get("PostingDate")),
                document=r["MaterialDocument"], year=r["MaterialDocumentYear"],
                item=r["MaterialDocumentItem"], plant=r["Plant"],
                storage_location=r.get("StorageLocation") or None,
                movement_type=r["GoodsMovementType"],
                direction={"S": "in", "H": "out"}.get(r.get("DebitCreditCode")),
                quantity=number(Decimal(r["QuantityInBaseUnit"])),
                unit=r["MaterialBaseUnit"])
            for r in rows if all(r.get(k) == v for k, v in filters.items())]
        return MovementResult(material=filters["Material"], plant=filters.get("Plant"),
                              movements=movements[:limit],
                              truncated=more or len(movements) > limit)
