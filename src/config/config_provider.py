# FILE: src/config/config_provider.py
# VERSION: 1.0.1
# START_MODULE_CONTRACT
# PURPOSE: Load and validate runtime configuration from environment variables.
# SCOPE: Parse .env values, normalize flags, and expose typed settings.
# INPUTS: env_file path and optional required_keys set.
# OUTPUTS: Config dataclass and normalized feature flags dictionary.
# DEPENDS: python-dotenv, os, dataclasses.
# LINKS: M-CONFIG, M-LOGGING, M-WOO, M-LLM, M-EXPORT, M-IMPORT.
# END_MODULE_CONTRACT
#
# START_MODULE_MAP
# Config - typed runtime configuration container.
# load_config - parse environment and return validated Config object.
# parse_feature_flags - normalize bool/int/float options from environment.
# END_MODULE_MAP
#
# START_CHANGE_SUMMARY
# LAST_CHANGE: v1.0.1 - added TARGET_PRODUCTS_PER_RUN env parsing for configurable export batch size.
# END_CHANGE_SUMMARY

from __future__ import annotations

from dataclasses import dataclass, field
import os
from typing import Any, Mapping, Sequence

from dotenv import load_dotenv

REQUIRED_BASE_KEYS = ("WOO_URL", "WOO_KEY", "WOO_SECRET")


@dataclass(slots=True)
class Config:
    """Typed runtime settings used by GRACE modules."""

    woo_url: str
    woo_key: str
    woo_secret: str
    openrouter_api_key: str = ""
    llm_model: str = "google/gemini-3-flash-preview"
    llm_fallback_models: list[str] = field(default_factory=list)
    dry_run: bool = True
    auto_approve: bool = False
    seo_plugin: str = "yoast"
    request_delay_seconds: float = 1.0
    target_products_per_run: int = 150
    category_id: int | None = None
    product_status: str = "publish"
    modified_after: str | None = None
    include_attributes: bool = False
    llm_timeout: int = 60
    export_file: str = "seo_export.json"
    prompt_file: str = "seo_prompt.txt"
    state_db_path: str = "state.db"


# START_CONTRACT: parse_feature_flags
# PURPOSE: Normalize feature flags from environment values.
# INPUTS: source mapping with raw string values.
# OUTPUTS: dictionary with bool/int/float normalized values.
# SIDE_EFFECTS: None.
# LINKS: M-CONFIG.
# END_CONTRACT: parse_feature_flags
def parse_feature_flags(source: Mapping[str, str] | None = None) -> dict[str, Any]:
    # START_BLOCK_PICK_SOURCE
    values: Mapping[str, str] = source or os.environ
    # END_BLOCK_PICK_SOURCE

    # START_BLOCK_NORMALIZE_VALUES
    flags = {
        "dry_run": _parse_bool(values.get("DRY_RUN", "True")),
        "auto_approve": _parse_bool(values.get("AUTO_APPROVE", "False")),
        "include_attributes": _parse_bool(values.get("INCLUDE_ATTRIBUTES", "False")),
        "request_delay_seconds": _parse_float(values.get("REQUEST_DELAY_SECONDS", "1"), 1.0),
        "target_products_per_run": _parse_int(values.get("TARGET_PRODUCTS_PER_RUN", "150"), 150),
        "llm_timeout": _parse_int(values.get("LLM_TIMEOUT", "60"), 60),
        "category_id": _parse_optional_int(values.get("CATEGORY_ID", "")),
        "log_max_mb": _parse_int(values.get("LOG_MAX_MB", "5"), 5),
        "log_backup_count": _parse_int(values.get("LOG_BACKUP_COUNT", "3"), 3),
    }
    # END_BLOCK_NORMALIZE_VALUES
    return flags


# START_CONTRACT: load_config
# PURPOSE: Load and validate project configuration from environment.
# INPUTS: env_file path and optional required_keys list.
# OUTPUTS: Config object with normalized values.
# SIDE_EFFECTS: Loads dotenv values into process environment.
# LINKS: M-CONFIG.
# END_CONTRACT: load_config
def load_config(
    env_file: str = ".env",
    required_keys: Sequence[str] | None = None,
) -> Config:
    # START_BLOCK_LOAD_ENV
    load_dotenv(env_file)
    env = os.environ
    # END_BLOCK_LOAD_ENV

    # START_BLOCK_VALIDATE_REQUIRED
    required = tuple(required_keys) if required_keys is not None else REQUIRED_BASE_KEYS
    missing = [key for key in required if not str(env.get(key, "")).strip()]
    if missing:
        missing_keys = ", ".join(missing)
        raise ValueError(f"Missing required environment keys: {missing_keys}")
    # END_BLOCK_VALIDATE_REQUIRED

    # START_BLOCK_BUILD_CONFIG
    flags = parse_feature_flags(env)
    fallback_models = _split_models(env.get("LLM_FALLBACK_MODELS", ""))
    config = Config(
        woo_url=str(env.get("WOO_URL", "")).strip(),
        woo_key=str(env.get("WOO_KEY", "")).strip(),
        woo_secret=str(env.get("WOO_SECRET", "")).strip(),
        openrouter_api_key=str(env.get("OPENROUTER_API_KEY", "")).strip(),
        llm_model=str(env.get("LLM_MODEL", "google/gemini-3-flash-preview")).strip(),
        llm_fallback_models=fallback_models,
        dry_run=bool(flags["dry_run"]),
        auto_approve=bool(flags["auto_approve"]),
        seo_plugin=str(env.get("SEO_PLUGIN", "yoast")).strip().lower(),
        request_delay_seconds=float(flags["request_delay_seconds"]),
        target_products_per_run=int(flags["target_products_per_run"]),
        category_id=flags["category_id"],
        product_status=str(env.get("PRODUCT_STATUS", "publish")).strip(),
        modified_after=str(env.get("MODIFIED_AFTER", "")).strip() or None,
        include_attributes=bool(flags["include_attributes"]),
        llm_timeout=int(flags["llm_timeout"]),
        export_file=str(env.get("EXPORT_FILE", "seo_export.json")).strip() or "seo_export.json",
        prompt_file=str(env.get("PROMPT_FILE", "seo_prompt.txt")).strip() or "seo_prompt.txt",
        state_db_path=str(env.get("STATE_DB_PATH", "state.db")).strip() or "state.db",
    )
    # END_BLOCK_BUILD_CONFIG
    return config


def loadConfig(env_file: str = ".env", required_keys: Sequence[str] | None = None) -> Config:
    """Compatibility alias for development-plan export name."""
    return load_config(env_file=env_file, required_keys=required_keys)


def parseFeatureFlags(source: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Compatibility alias for development-plan export name."""
    return parse_feature_flags(source=source)


def _parse_bool(value: str) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _parse_float(value: str, default: float) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def _parse_optional_int(value: str) -> int | None:
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _split_models(raw_models: str) -> list[str]:
    return [item.strip() for item in str(raw_models).split(",") if item.strip()]
