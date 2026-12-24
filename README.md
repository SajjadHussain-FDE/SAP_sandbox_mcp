# SAP Inventory MCP Server (Sandbox Demo)

> [!IMPORTANT]
> **This is a demo for SAP sandbox data only. It is not for production use.**
> It was built against the [SAP Business Accelerator Hub](https://api.sap.com)
> sandbox (S/4HANA Cloud APIs). It has not been tested against a real SAP system.

Ask questions about SAP inventory, sales and purchasing in plain language. This
[Model Context Protocol](https://modelcontextprotocol.io) (MCP) server gives an
AI client 22 **read-only** tools over SAP OData APIs.

**Contents:** [Architecture](#architecture) · [Stack](#stack) ·
[Tools](#tools) · [Setup](#setup-step-by-step) ·
[Connect a client](#connect-your-mcp-client) · [Hosting](#hosting-for-other-people) ·
[Sample tests](#sample-tests-on-a-local-llm) · [Limits](#limits)

## Architecture

```mermaid
flowchart LR
    U([User]) --> C["MCP client + LLM<br/>(LM Studio, Claude Code, ...)"]
    C -- "Streamable HTTP /mcp<br/>Bearer token per client" --> S
    subgraph S["SAP Inventory MCP server"]
        direction TB
        A["Token and host checks"] --> T["22 read-only tools<br/>+ audit log"]
        T --> D["SAP access layer (sap.py)<br/>GET only"]
    end
    D -- "OData v2<br/>SAP API key" --> SAP[("SAP sandbox")]
```

How one question flows:

1. You ask a question in your MCP client.
2. The LLM picks a tool and its arguments.
3. The server checks the client's token and logs the client name and tool name.
4. The server sends `GET` requests to SAP with **its own** API key.
5. SAP's answer is trimmed to a small, structured result and returned to the LLM.

Design choices:

- **Clients never see the SAP key.** Each client has its own server token.
- **Read-only.** Only `GET` requests are sent, and every tool is marked read-only.
- **Small results.** Lists are capped and say `truncated` when there is more.
- **Safe errors.** SAP failures come back as short messages, without internals.

### Project layout

```
sap_inventory/
  server.py       MCP server, authentication, 4 core tools
  config.py       settings from .env and the environment
  sap.py          SAP OData access, stock and material logic
  inventory.py    plants, partners, batches, serials, stock counts
  planning.py     availability, supply/demand, shortages
  sales.py        sales orders, deliveries, invoices
  purchasing.py   purchase orders, requisitions, production, reservations
  params.py       parameter types shared by all tools
scripts/          SAP connectivity check and model tool-choice evaluation
tests/            pytest suite with SAP sample responses
Dockerfile
```

## Stack

| Layer | Used |
|---|---|
| Language | Python 3.11 or newer (the Docker image uses 3.13) |
| MCP | Official `mcp` Python SDK 2.4, Streamable HTTP transport |
| Web server | Uvicorn |
| SAP access | `httpx` (async) against OData v2 |
| Models and validation | Pydantic |
| Configuration | `python-dotenv` |
| Tests | pytest |
| Packaging | Docker (optional) |

## Tools

22 tools in five modules.

### Core: `server.py`

| Tool | What it answers | Main SAP API |
|---|---|---|
| `search_materials` | material number from a description | Product |
| `get_material` | master data; with a plant also safety stock, price, locations | Product |
| `get_stock` | physical stock of one material | Material Stock |
| `get_material_movements` | past goods movements | Material Document |

### Inventory: `inventory.py`

| Tool | What it answers | Main SAP API |
|---|---|---|
| `search_partners` | customer or supplier number from a name | Business Partner |
| `list_plants` | plant codes and names | Plant |
| `list_plant_stock` | what a plant or storage location holds | Material Stock |
| `list_batches` | batches of a material | Batch |
| `list_serial_numbers` | serial numbers of a material | Material Stock |
| `list_inventory_counts` | stocktaking results | Physical Inventory |

### Planning: `planning.py`

| Tool | What it answers | Main SAP API |
|---|---|---|
| `check_availability` | what can be promised, and when (ATP) | Product Availability |
| `get_supply_demand` | future receipts and demand of one material | MRP |
| `list_shortages` | which materials are short | MRP |

### Sales: `sales.py`

| Tool | What it answers | Main SAP API |
|---|---|---|
| `list_sales_orders` | customer orders | Sales Order |
| `get_sales_order` | one order with deliveries and invoices | Sales Order, Delivery, Billing |
| `list_deliveries` | outbound and inbound shipments | Outbound / Inbound Delivery |
| `list_billing_documents` | invoices and credit memos | Billing Document |

### Purchasing and production: `purchasing.py`

| Tool | What it answers | Main SAP API |
|---|---|---|
| `list_purchase_orders` | orders to suppliers | Purchase Order |
| `get_purchase_order` | one order with inbound deliveries | Purchase Order, Inbound Delivery |
| `list_purchase_requisitions` | requests to buy | Purchase Requisition |
| `list_production_orders` | production and planned orders | Production Order, Planned Order |
| `list_reservations` | stock reserved for consumption | Reservation Document |

## Setup, step by step

The commands are for Windows PowerShell. Run them from the project folder.

### Step 1: Install the prerequisites

- Python 3.11 or newer, **or** Docker
- An MCP client that supports Streamable HTTP with custom headers
- A free SAP account for the sandbox API key

### Step 2: Get your SAP sandbox API key

1. Sign in at [api.sap.com](https://api.sap.com).
2. Open any S/4HANA Cloud API page.
3. Choose **Show API Key** and copy it.

### Step 3: Create your settings file

```powershell
Copy-Item .env.example .env
```

### Step 4: Generate a token for each client

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

No Python on the machine (Docker only)? Use:

```powershell
docker run --rm python:3.13-slim python -c "import secrets; print(secrets.token_urlsafe(32))"
```

### Step 5: Fill in `.env`

```ini
SAP_BASE_URL=https://sandbox.api.sap.com/s4hanacloud/sap/opu/odata/sap
SAP_AUTH_MODE=apikey
SAP_API_KEY=<your SAP API key>
MCP_TOKENS=alice:<token from step 4>,bob:<another token>
```

- `MCP_TOKENS` is `name:token,name:token`. Names and tokens must be unique, and
  each token needs at least 16 characters.
- Do not put quotes around values. Docker reads them literally.
- Never commit `.env`. It is already in `.gitignore`.

Optional settings:

| Setting | Default | Purpose |
|---|---|---|
| `MCP_HOST` | `127.0.0.1` | interface to listen on |
| `MCP_PORT` | `8000` | port |
| `MCP_PUBLIC_URL` | `http://127.0.0.1:<port>/mcp` | address clients use |
| `MCP_ALLOWED_HOSTS` | `127.0.0.1:<port>,localhost:<port>` | accepted `Host` headers |
| `SAP_LANGUAGE` | `EN` | language of material descriptions |

### Step 6: Start the server

**Option A: Python**

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m sap_inventory.server
```

On Linux or macOS use `.venv/bin/python` instead.

**Option B: Docker**

```powershell
docker build -t sap-inventory-mcp .
docker run --rm --env-file .env -p 127.0.0.1:8000:8000 sap-inventory-mcp
```

Do not set `MCP_HOST` in `.env` for Docker; the image sets it. If you change
`MCP_PORT`, change both port numbers in `-p` to match.

### Step 7: Check that it is running

In a second terminal:

```powershell
curl.exe -i -X POST http://127.0.0.1:8000/mcp
```

`401 Unauthorized` is the correct answer: the server is up and refuses requests
without a token.

## Connect your MCP client

Every client needs the same two things:

- **URL:** `http://127.0.0.1:8000/mcp`
- **Header:** `Authorization: Bearer <your token>` (the token only, not the name)

### LM Studio (local LLM)

1. Load a model that supports tool calling, with a context length of at least
   16,000 (32,000 is better). The tool definitions alone take about 4,700 tokens.
2. Open **Program** tab > **Install** > **Edit mcp.json**.
3. Add the server and save:

   ```json
   {
     "mcpServers": {
       "sap-inventory": {
         "url": "http://127.0.0.1:8000/mcp",
         "headers": { "Authorization": "Bearer <your token>" }
       }
     }
   }
   ```

4. Enable `sap-inventory` for your chat.

### Claude Code

```powershell
claude mcp add --transport http sap-inventory http://127.0.0.1:8000/mcp --header "Authorization: Bearer <your token>"
```

Then type `/mcp` inside Claude Code to check the connection.

### Other clients

Choose "Streamable HTTP" or "remote HTTP" server and enter the URL and header
above. The configuration keys differ between clients, so check your client's
documentation.

### Ask your first question

> How much TG11 do we have on hand in plant 1010?

You should see the client call `get_stock`.

## Sample business questions

Once your client is connected, try these. Each needs the model to choose tools,
and some need it to combine two.

| # | Role | Question | Expected tools |
|---|---|---|---|
| 1 | Supply planner | Which materials in plant 1010 have the largest shortages? For the worst one, what supply is expected and when? | `list_shortages`, `get_supply_demand` |
| 2 | Sales desk | A customer wants 500 pieces of TG11 from plant 1010. Can we promise that? If not, what is coming in? | `check_availability`, `get_supply_demand` |
| 3 | Buyer | Which purchase orders for TG11 in plant 1010 are still open? Has anything arrived against the newest one? | `list_purchase_orders`, `get_purchase_order` |
| 4 | Account manager | For customer USCU_L08, show the open sales orders and the latest invoices. | `list_sales_orders`, `list_billing_documents` |
| 5 | Warehouse lead | What were the latest goods movements for TG11 in plant 1010, and how much is in stock now? | `get_material_movements`, `get_stock` |

The sandbox is shared demo data, so answers change over time and some dates look
unusual. A small model may call only one of the two tools; ask a follow-up if so.

## Hosting for other people

By default the server is reachable only from your own computer. To share the demo:

1. Run it on a host your users can reach (a VM or a container service).
2. Put a reverse proxy with **HTTPS** in front of it. Never send tokens over
   plain HTTP across a network. The proxy must pass the original `Host` header
   (nginx: `proxy_set_header Host $host;`).

   If the proxy runs on another machine, set `MCP_HOST=0.0.0.0` (Python) or
   remove `127.0.0.1:` from `-p` (Docker), and let only the proxy reach the port.
3. Set the public address in `.env`:

   ```ini
   MCP_PUBLIC_URL=https://mcp.example.com/mcp
   MCP_ALLOWED_HOSTS=mcp.example.com
   ```

4. Give each user their own name and token in `MCP_TOKENS`, then restart. To
   revoke someone, remove their entry and restart.
5. Give users the public URL and their token. They do **not** need the SAP key.

All users share your SAP API key and its sandbox rate limits.

## Sample tests on a local LLM

Run in LM Studio with **qwen3-4b**. The sandbox is shared demo data, so your
numbers may differ.

These runs used a small 4B model on a local machine, which is why replies are
slow. In these samples it picked suitable tools but got parts of two summaries
wrong, most likely because of its size. A larger model should do better, but
**check totals against the tool output.**

### 1. Availability compared with stock

> Can we ship 100 pieces of TG11 from plant 1010 today, and how does that
> compare with stock on hand?

Tools called: `check_availability`, `get_stock`

![Availability and stock answer](docs/images/test-availability.png)

*Note: the answer adds 553 pieces of special stock (type `E`, sales order stock)
into "blocked" without saying so, and leaves out 5 blocked pieces in location 105W.*

### 2. Status of one sales order

> A customer is asking about sales order 1. Has it shipped and been invoiced?

Tool called: `get_sales_order`

![Sales order status answer](docs/images/test-sales-order.png)

### 3. Open orders for a customer

> Which sales orders for customer USCU_L08 are still open, and what are they worth?

Tool called: `list_sales_orders`

![Open sales orders answer](docs/images/test-open-orders.png)

*Note: the model's total is wrong. The ten rows add up to **USD 166,530**, not
148,770. There are also more than ten open orders: the tool returns 10 by default
(maximum 50) and marks the result `truncated`.*

## Testing the model's tool choice

With a model loaded and the local server on in LM Studio:

```powershell
.venv\Scripts\python.exe scripts\eval_tools.py
```

It asks the questions in `scripts/eval_questions.json` and reports which tool the
model picked. No tool runs and nothing is read from SAP.

It uses the first model LM Studio lists unless `EVAL_MODEL` names one:

```powershell
$env:EVAL_MODEL = "qwen/qwen3.6-27b"
```

For another OpenAI-compatible endpoint set `EVAL_BASE_URL`, `EVAL_MODEL` and
`EVAL_API_KEY`. Without a GPU expect minutes per question for a large model.

## Tests

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest
```

## Limits

- Sandbox and demo use only.
- Only `SAP_AUTH_MODE=apikey` is implemented. A real SAP system needs its own
  auth mode in `sap_inventory/sap.py`.
- Every client can read everything the SAP key can read, including customers,
  suppliers, prices and invoices. There are no per-user permissions.
- Search matches word fragments of the SAP description, which is often
  abbreviated. It ignores case on the sandbox; another SAP system may not.
- Lists are capped and say so (`truncated`). Narrow them with a material, plant,
  customer or supplier.
- `check_availability` uses checking rule `A` and `list_shortages` uses shortage
  profile `SAP000000001`. A customised SAP system may need other values
  (`sap_inventory/planning.py`).
- There is no list of storage locations: the sandbox refuses that API.
