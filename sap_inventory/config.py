"""Settings, read from .env and the process environment (which wins)."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    sap_base_url: str
    sap_auth_mode: str
    sap_api_key: str = field(repr=False)
    tokens: dict[str, str] = field(repr=False)  # token -> client name
    host: str
    port: int
    public_url: str
    allowed_hosts: list[str]
    language: str


def parse_tokens(raw: str) -> dict[str, str]:
    """'name:token,name:token' -> {token: name}."""
    tokens: dict[str, str] = {}
    for pair in filter(None, (p.strip() for p in raw.split(","))):
        name, _, token = (s.strip() for s in pair.partition(":"))
        if not name or len(token) < 16 or "replace-with" in token:
            raise ConfigError(
                f"MCP_TOKENS: entry '{name if token else '?'}' needs name:token with a "
                "random token of 16+ characters, not the example text")
        if token in tokens or name in tokens.values():
            raise ConfigError("MCP_TOKENS: names and tokens must be unique")
        tokens[token] = name
    if not tokens:
        raise ConfigError("MCP_TOKENS is empty")
    return tokens


def load() -> Settings:
    env = {**dotenv_values(ENV_FILE, encoding="utf-8-sig"), **os.environ}
    # Docker's --env-file keeps stray spaces that python-dotenv would strip.
    env = {name: (value or "").strip() for name, value in env.items()}
    required = ["SAP_BASE_URL", "SAP_AUTH_MODE", "SAP_API_KEY", "MCP_TOKENS"]
    missing = [n for n in required if not env.get(n)]
    if missing:
        raise ConfigError(f"Missing setting(s): {', '.join(missing)}")
    port = int(env.get("MCP_PORT") or 8000)
    hosts = env.get("MCP_ALLOWED_HOSTS") or f"127.0.0.1:{port},localhost:{port}"
    return Settings(
        sap_base_url=env["SAP_BASE_URL"].rstrip("/"),
        sap_auth_mode=env["SAP_AUTH_MODE"],
        sap_api_key=env["SAP_API_KEY"],
        tokens=parse_tokens(env["MCP_TOKENS"]),
        host=env.get("MCP_HOST") or "127.0.0.1",
        port=port,
        public_url=env.get("MCP_PUBLIC_URL") or f"http://127.0.0.1:{port}/mcp",
        allowed_hosts=[h.strip() for h in hosts.split(",") if h.strip()],
        language=(env.get("SAP_LANGUAGE") or "EN").upper(),
    )
