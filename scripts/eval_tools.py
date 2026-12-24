"""Does a model pick the right tool? No tool is run and SAP is never called.

Sends the questions and tool definitions to an OpenAI-compatible endpoint:
    EVAL_BASE_URL     default http://127.0.0.1:1234/v1 (LM Studio)
    EVAL_MODEL        default: the first model the endpoint lists
    EVAL_API_KEY      only for endpoints that need one
    EVAL_TEMPERATURE  default 0; set empty if the model rejects it
    EVAL_TIMEOUT      seconds per question, default 900 (CPU models are slow)
Add --no-instructions to test without the server instructions.
Add --only=7,23 to ask just those question numbers.
"""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sap_inventory import config, server  # noqa: E402

QUESTIONS = ROOT / "scripts" / "eval_questions.json"


def tools() -> list[dict]:
    settings = config.Settings("http://unused", "apikey", "unused", {}, "127.0.0.1",
                               8000, "http://127.0.0.1:8000/mcp", [], "EN")
    mcp = server.build_server(settings, httpx.AsyncClient())
    return [{"type": "function", "function": {
                "name": t.name, "description": t.description or "",
                "parameters": t.input_schema}}
            for t in asyncio.run(mcp.list_tools())]


def same(got, want) -> bool:
    if isinstance(want, bool):
        return got is want or str(got).lower() == str(want).lower()
    if isinstance(want, (int, float)):
        try:
            return float(got) == want
        except (TypeError, ValueError):
            return False
    return str(got).strip().upper() == want.upper()


def judge(case: dict, message: dict) -> str | None:
    """None when correct, otherwise what was wrong."""
    calls = message.get("tool_calls") or []
    if not calls:
        return "no tool call"
    call = calls[0]["function"]
    if call["name"] != case["tool"]:
        return f"chose {call['name']}"
    try:
        args = json.loads(call.get("arguments") or "{}")
    except ValueError:
        return "arguments are not JSON"
    wrong = [f"{k}={args.get(k)!r}" for k, v in case.get("args", {}).items()
             if not same(args.get(k), v)]
    return "wrong " + ", ".join(wrong) if wrong else None


def main() -> None:
    base = os.environ.get("EVAL_BASE_URL", "http://127.0.0.1:1234/v1").rstrip("/")
    key = os.environ.get("EVAL_API_KEY")
    temperature = os.environ.get("EVAL_TEMPERATURE", "0")
    system = "You answer questions about an SAP system using the tools."
    if "--no-instructions" not in sys.argv:
        system += "\n" + server.INSTRUCTIONS
    definitions = tools()
    cases = json.loads(QUESTIONS.read_text("utf-8"))
    only = next((a[7:] for a in sys.argv if a.startswith("--only=")), "")
    wanted = {int(n) for n in only.split(",") if n}
    asked = [(n, c) for n, c in enumerate(cases, 1) if not wanted or n in wanted]
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    with httpx.Client(base_url=base + "/", headers=headers, timeout=float(os.environ.get("EVAL_TIMEOUT", "900"))) as client:
        try:
            model = os.environ.get("EVAL_MODEL") or client.get(
                "models").raise_for_status().json()["data"][0]["id"]
        except httpx.HTTPError as e:
            sys.exit(f"Cannot reach {base} ({type(e).__name__}). Is the model server on?")
        print(f"model: {model}, {len(definitions)} tools, {len(asked)} questions",
              flush=True)
        failed = 0
        for number, case in asked:
            body = {"model": model, "tools": definitions, "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": case["q"]}],
                # A small model can otherwise think without ever stopping.
                "max_tokens": 2000}
            if temperature:
                body["temperature"] = float(temperature)
            start = time.time()
            try:
                r = client.post("chat/completions", json=body)
                if r.status_code != 200:
                    sys.exit(f"HTTP {r.status_code}: {r.text[:300]}")
                problem = judge(case, r.json()["choices"][0]["message"])
            except httpx.TimeoutException:
                problem = "no answer in time"
            failed += bool(problem)
            print(f"{number:2} {'MISS' if problem else 'ok  '} "
                  f"{time.time() - start:4.0f}s {case['q']}", flush=True)
            if problem:
                print(f"        expected {case['tool']}, {problem}", flush=True)
    print(f"\n{len(asked) - failed}/{len(asked)} correct")


if __name__ == "__main__":
    main()
