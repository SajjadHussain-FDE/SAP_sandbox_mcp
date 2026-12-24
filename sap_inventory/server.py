"""MCP server: per-client bearer tokens in front of read-only SAP tools."""

import functools
import hmac
import logging
import sys
from typing import Annotated

import httpx
import uvicorn
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field

from . import config, inventory, params, planning, purchasing, sales, sap

log = logging.getLogger("sap_inventory")

INSTRUCTIONS = """Read-only SAP inventory, sales and purchasing data.
Numbers first: a material name -> search_materials; a company name ->
search_partners; a plant name -> list_plants.
Stock of one material -> get_stock. What a plant holds -> list_plant_stock.
Can we promise or ship it -> check_availability.
Future receipts and demand -> get_supply_demand. What is short -> list_shortages.
Customer orders -> list_sales_orders, one order -> get_sales_order.
Supplier orders -> list_purchase_orders, one order -> get_purchase_order.
Shipments -> list_deliveries. Invoices -> list_billing_documents."""


class StaticTokens(TokenVerifier):
    def __init__(self, tokens: dict[str, str], resource: str):
        self.tokens, self.resource = tokens, resource

    async def verify_token(self, token: str) -> AccessToken | None:
        name = None
        for known, client in self.tokens.items():
            if hmac.compare_digest(known.encode(), token.encode()):
                name = client
        if name is None:
            return None
        return AccessToken(token=token, client_id=name, scopes=[],
                           resource=self.resource)


def build_server(settings: config.Settings, client: httpx.AsyncClient) -> MCPServer:
    data = sap.Sap(client, settings.language)
    mcp = MCPServer(
        "sap-inventory-mcp",
        instructions=INSTRUCTIONS,
        token_verifier=StaticTokens(settings.tokens, settings.public_url),
        auth=AuthSettings(issuer_url=settings.public_url,
                          resource_server_url=settings.public_url,
                          validate_token_resource=True))
    read_only = ToolAnnotations(read_only_hint=True)

    def tool(function):
        """Register a read-only tool that logs who called it."""
        @functools.wraps(function)
        async def audited(*args, **kwargs):
            token = get_access_token()
            log.info("client=%s tool=%s", token.client_id if token else "-",
                     function.__name__)
            return await function(*args, **kwargs)
        return mcp.tool(annotations=read_only)(audited)

    @tool
    async def search_materials(
        query: Annotated[str, Field(max_length=60, description=(
            "Short word fragments from the description, or a material number. "
            "SAP descriptions are abbreviated ('Trad.Good'), so prefer 'Trad' "
            "over 'trading goods'."))],
        limit: params.Limit = 10,
    ) -> sap.SearchResult:
        """Find material NUMBERS by description. Call this first when a question
        names a product rather than a number."""
        return await data.search(query, limit)

    @tool
    async def get_material(
        material: params.MaterialNumber,
        plant: Annotated[str | None, Field(max_length=4, description=(
            "Plant code, to add MRP settings, safety stock and price."))] = None,
    ) -> sap.MaterialDetails:
        """Master data of one material: description, type, group, units. With a
        plant: safety stock, reorder point, procurement type, price and storage
        locations. For quantities on hand use get_stock."""
        details = await data.material(material)
        details.other_units = await inventory.other_units(data, details.material)
        if plant and plant.strip():
            details.plant_data = await inventory.material_at_plant(
                data, details.material, plant)
        return details

    @tool
    async def get_stock(material: params.MaterialNumber,
                        plant: params.Plant = None) -> sap.StockResult:
        """Current PHYSICAL stock of one material, one line per plant, storage
        location and stock type. Use for 'how much do we have' and for blocked,
        quality inspection or returns stock. Only 'unrestricted use' stock is freely usable; do
        not add different stock types or units together without saying so. For what
        can be promised use check_availability; for future stock use
        get_supply_demand."""
        return await data.stock(material, plant)

    @tool
    async def get_material_movements(
        material: params.MaterialNumber, plant: params.Plant = None,
        limit: params.Limit = 10) -> sap.MovementResult:
        """PAST goods movements (receipts, issues, transfers) of one material,
        newest first. For expected future movements use get_supply_demand."""
        return await data.movements(material, plant, limit)

    for module in (inventory, planning, sales, purchasing):
        module.register(tool, data)
    return mcp


def build_app(settings: config.Settings, client: httpx.AsyncClient):
    security = TransportSecuritySettings(
        allowed_hosts=settings.allowed_hosts,
        allowed_origins=[f"{s}://{h}" for h in settings.allowed_hosts
                         for s in ("http", "https")])
    return build_server(settings, client).streamable_http_app(
        host=settings.host, transport_security=security)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # httpx logs full request URLs at INFO.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        settings = config.load()
        app = build_app(settings, sap.http_client(settings))
    except (config.ConfigError, ValueError) as e:
        sys.exit(f"Cannot start: {e}")
    log.info("clients: %s", ", ".join(settings.tokens.values()))
    uvicorn.run(app, host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
