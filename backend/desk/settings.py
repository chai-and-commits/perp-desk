"""Operator settings. Loaded from env + config/*.yaml. Agents and chat get read-only views.

Only the keys for the ACTIVE network are ever loaded into memory (testnet and mainnet keys are
never loaded together). Secrets are SecretStr and never logged, traced or put in a prompt.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

Network = Literal["paper", "testnet", "mainnet"]
ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = Path(os.environ.get("DESK_CONFIG_DIR", ROOT / "config"))


class Env(BaseSettings):
    model_config = SettingsConfigDict(env_file=(ROOT / ".env"), extra="ignore")

    desk_network: Network = "paper"
    desk_model_profile: str = "free"
    database_url: str = "postgresql+psycopg://desk:desk@localhost:5433/desk"
    desk_admin_user: str = "admin"
    desk_admin_password: SecretStr = SecretStr("change-me")
    desk_session_secret: SecretStr = SecretStr("dev-secret-change-me")
    groq_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    discord_webhook_url: SecretStr | None = None
    # set true when the web app is served over https so the session cookie gets the Secure flag
    desk_cookie_secure: bool = False
    # browser origins allowed to make state-changing requests (CSRF check), comma-separated
    desk_allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    def allowed_origins(self) -> set[str]:
        return {o.strip().rstrip("/") for o in self.desk_allowed_origins.split(",") if o.strip()}


# Placeholder credentials shipped in code and .env.example. Fine on paper; refused on real-money networks.
DEFAULT_ADMIN_PASSWORDS = frozenset({"change-me"})
DEFAULT_SESSION_SECRETS = frozenset({"dev-secret-change-me", "change-me", "change-me-to-a-long-random-string"})
MIN_SESSION_SECRET_LEN = 32


def insecure_credentials(e: Env) -> list[str]:
    """Reasons the operator credentials are unsafe outside the paper venue (empty list = fine)."""
    out: list[str] = []
    secret = e.desk_session_secret.get_secret_value()
    if e.desk_admin_password.get_secret_value() in DEFAULT_ADMIN_PASSWORDS:
        out.append("DESK_ADMIN_PASSWORD is the shipped default")
    if secret in DEFAULT_SESSION_SECRETS:
        out.append("DESK_SESSION_SECRET is the shipped default")
    elif len(secret) < MIN_SESSION_SECRET_LEN:
        out.append(f"DESK_SESSION_SECRET is shorter than {MIN_SESSION_SECRET_LEN} characters")
    return out


class Limits(BaseModel):
    symbol_allowlist: list[str]
    max_order_notional_usd: float
    max_position_notional_usd: float
    max_total_exposure_usd: float
    max_leverage: float
    max_daily_loss_usd: float
    price_band_bps: float
    stale_data_seconds: float
    require_stop_on_open: bool = True


class NetworkConfig(BaseModel):
    name: Network
    api_url: str
    ws_url: str
    limits: Limits
    starts_locked: bool = False
    force_approval_mode: bool = False
    starting_equity_usd: float | None = None


class VenueKeys(BaseModel):
    """Agent-wallet credentials for exactly one network."""
    network: Network
    account_address: str
    agent_private_key: SecretStr

    def __repr__(self) -> str:  # never leak
        return f"VenueKeys(network={self.network}, account={self.account_address})"


def _load_yaml(name: str) -> dict[str, Any]:
    with open(CONFIG_DIR / name) as f:
        return yaml.safe_load(f)


@lru_cache
def env() -> Env:
    return Env()


@lru_cache
def networks_yaml() -> dict[str, Any]:
    return _load_yaml("networks.yaml")


@lru_cache
def models_yaml() -> dict[str, Any]:
    return _load_yaml("models.yaml")


def symbols() -> list[str]:
    return list(networks_yaml()["symbols"])


def network_config(network: Network) -> NetworkConfig:
    raw = networks_yaml()["networks"][network]
    return NetworkConfig(name=network, **raw)


def market_data_urls() -> tuple[str, str]:
    y = networks_yaml()
    return y["market_data_url"], y["market_data_ws"]


def load_venue_keys(network: Network) -> VenueKeys | None:
    """Load keys for ONE network only. Paper never has keys."""
    if network == "paper":
        return None
    prefix = f"HL_{network.upper()}_"
    addr = os.environ.get(prefix + "ACCOUNT_ADDRESS") or _dotenv_value(prefix + "ACCOUNT_ADDRESS")
    key = os.environ.get(prefix + "AGENT_PRIVATE_KEY") or _dotenv_value(prefix + "AGENT_PRIVATE_KEY")
    if not addr or not key:
        return None
    return VenueKeys(network=network, account_address=addr, agent_private_key=SecretStr(key))


def venue_address(network: Network) -> str | None:
    """Public account address for read-only access (no signing) when only the address is configured."""
    if network == "paper":
        return None
    name = f"HL_{network.upper()}_ACCOUNT_ADDRESS"
    return os.environ.get(name) or _dotenv_value(name)


def _dotenv_value(name: str) -> str | None:
    path = ROOT / ".env"
    if not path.exists():
        return None
    for line in path.read_text().splitlines():
        if line.startswith(name + "="):
            return line.split("=", 1)[1].strip() or None
    return None


def active_network() -> Network:
    """Operator-selected network: operator_settings row wins over DESK_NETWORK env."""
    from desk.db import fetch_one  # local import to avoid cycle

    try:
        row = fetch_one("SELECT value FROM operator_settings WHERE key = 'network'")
    except Exception:
        row = None
    return (row["value"] if row else env().desk_network)  # type: ignore[return-value]


def active_model_profile() -> str:
    from desk.db import fetch_one

    try:
        row = fetch_one("SELECT value FROM operator_settings WHERE key = 'model_profile'")
    except Exception:
        row = None
    return row["value"] if row else env().desk_model_profile
