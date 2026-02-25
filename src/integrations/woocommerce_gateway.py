# FILE: src/integrations/woocommerce_gateway.py
# VERSION: 1.0.0
# START_MODULE_CONTRACT
# PURPOSE: Provide resilient WooCommerce product read/write API integration.
# SCOPE: Fetch paginated products and update SEO payload fields with retries.
# INPUTS: paging/filter arguments and product SEO payloads.
# OUTPUTS: product lists and update responses from WooCommerce API.
# DEPENDS: M-CONFIG, M-LOGGING, requests, tenacity.
# LINKS: M-WOO, M-EXPORT, M-IMPORT.
# END_MODULE_CONTRACT
#
# START_MODULE_MAP
# WooCommerceGateway - API client wrapper for WooCommerce.
# get_products - fetch products with filters and retry rules.
# update_product_seo - update product SEO/meta/image/related fields.
# END_MODULE_MAP
#
# START_CHANGE_SUMMARY
# LAST_CHANGE: v1.0.0 - initial GRACE module implementation.
# END_CHANGE_SUMMARY

from __future__ import annotations

from typing import Any

import requests
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from src.common.logging_setup import build_logger
from src.config.config_provider import Config, REQUIRED_BASE_KEYS, load_config

RETRYABLE_HTTP_STATUS = {429, 500, 502, 503, 504}


class NonRetryableAPIError(Exception):
    """Raised when API status should not be retried."""


def _is_retryable_http_exception(exc: Exception) -> bool:
    if isinstance(exc, requests.exceptions.Timeout):
        return True
    if isinstance(exc, requests.exceptions.ConnectionError):
        return True
    if isinstance(exc, requests.exceptions.HTTPError):
        status = exc.response.status_code if exc.response is not None else None
        return status in RETRYABLE_HTTP_STATUS
    if isinstance(exc, requests.exceptions.RequestException):
        return True
    return False


class WooCommerceGateway:
    # START_CONTRACT: WooCommerceGateway.__init__
    # PURPOSE: Initialize authenticated requests session for WooCommerce API.
    # INPUTS: optional config and logger overrides.
    # OUTPUTS: ready WooCommerceGateway instance.
    # SIDE_EFFECTS: sets persistent session headers and cookies.
    # LINKS: M-WOO.
    # END_CONTRACT: WooCommerceGateway.__init__
    def __init__(self, config: Config | None = None, logger=None):
        # START_BLOCK_RESOLVE_DEPENDENCIES
        self.config = config or load_config(required_keys=REQUIRED_BASE_KEYS)
        self.logger = logger or build_logger("grace.woo", "woo_gateway.log")
        # END_BLOCK_RESOLVE_DEPENDENCIES

        # START_BLOCK_BUILD_SESSION
        self.url = self.config.woo_url.rstrip("/")
        self.session = requests.Session()
        self.session.auth = (self.config.woo_key, self.config.woo_secret)
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json",
                "Accept-Language": "en-US,en;q=0.9",
            }
        )
        self._set_beget_cookie()
        # END_BLOCK_BUILD_SESSION

    def _set_beget_cookie(self) -> None:
        domain = self.url.replace("https://", "").replace("http://", "").split("/")[0]
        try:
            self.session.cookies.set("beget", "begetok", domain=domain)
            self.logger.info("[WooCommerceGateway][_set_beget_cookie][SET_COOKIE] Cookie configured")
        except Exception as exc:  # pragma: no cover
            self.logger.warning(
                "[WooCommerceGateway][_set_beget_cookie][SET_COOKIE] Cookie skipped: %s",
                exc,
            )

    # START_CONTRACT: get_products
    # PURPOSE: Fetch products from WooCommerce with paging and filters.
    # INPUTS: page, per_page, category, status, modified_after.
    # OUTPUTS: list of product dictionaries.
    # SIDE_EFFECTS: network requests to WooCommerce API.
    # LINKS: M-WOO, M-EXPORT.
    # END_CONTRACT: get_products
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception(_is_retryable_http_exception),
        reraise=True,
    )
    def get_products(
        self,
        page: int = 1,
        per_page: int = 50,
        category: int | None = None,
        status: str = "publish",
        modified_after: str | None = None,
    ) -> list[dict[str, Any]]:
        # START_BLOCK_BUILD_PARAMS
        params: dict[str, Any] = {
            "page": page,
            "per_page": per_page,
            "status": status,
            "orderby": "date",
            "order": "desc",
        }
        if category:
            params["category"] = category
        if modified_after:
            params["modified_after"] = modified_after
        # END_BLOCK_BUILD_PARAMS

        # START_BLOCK_FETCH_PRODUCTS
        endpoint = f"{self.url}/wp-json/wc/v3/products"
        response = self.session.get(endpoint, params=params, timeout=30)
        self.logger.info(
            "[WooCommerceGateway][get_products][FETCH_PRODUCTS] page=%s status=%s",
            page,
            response.status_code,
        )
        # END_BLOCK_FETCH_PRODUCTS

        # START_BLOCK_VALIDATE_RESPONSE
        if response.status_code != 200:
            if response.status_code in RETRYABLE_HTTP_STATUS:
                raise requests.exceptions.HTTPError(
                    f"Retryable HTTP status {response.status_code}",
                    response=response,
                )
            raise NonRetryableAPIError(
                f"Non-retryable Woo status {response.status_code}: {response.text[:500]}"
            )
        if response.text.strip().startswith("<html"):
            raise requests.exceptions.HTTPError("Bot protection page detected", response=response)
        # END_BLOCK_VALIDATE_RESPONSE
        return response.json()

    def getProducts(
        self,
        page: int = 1,
        per_page: int = 50,
        category: int | None = None,
        status: str = "publish",
        modified_after: str | None = None,
    ) -> list[dict[str, Any]]:
        """Compatibility alias for development-plan export name."""
        return self.get_products(page, per_page, category, status, modified_after)

    # START_CONTRACT: update_product_seo
    # PURPOSE: Apply generated SEO payload and metadata fields to a product.
    # INPUTS: product_id, seo_data, image_alts, product_identity, related_products.
    # OUTPUTS: WooCommerce product JSON response.
    # SIDE_EFFECTS: network update request to WooCommerce API.
    # LINKS: M-WOO, M-IMPORT.
    # END_CONTRACT: update_product_seo
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception(_is_retryable_http_exception),
        reraise=True,
    )
    def update_product_seo(
        self,
        product_id: int,
        seo_data: dict[str, Any],
        image_alts: list[dict[str, Any]] | None = None,
        product_identity: dict[str, str] | None = None,
        related_products: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        # START_BLOCK_BUILD_PAYLOAD
        meta_data = self._build_seo_meta_data(seo_data)
        meta_data.extend(self._build_identity_meta_data(product_identity or {}))

        payload: dict[str, Any] = {
            "name": seo_data.get("new_name"),
            "description": seo_data.get("new_description"),
            "short_description": seo_data.get("new_short_description", ""),
            "meta_data": meta_data,
        }
        new_slug = str(seo_data.get("new_slug", "")).strip()
        if new_slug:
            payload["slug"] = new_slug
        normalized_alts = self._normalize_image_alts(image_alts or [])
        if normalized_alts:
            payload["images"] = normalized_alts

        rel = related_products or {}
        upsell_ids = self._normalize_related_ids(rel.get("upsell_ids", []), product_id)
        cross_sell_ids = self._normalize_related_ids(rel.get("cross_sell_ids", []), product_id)
        if upsell_ids:
            payload["upsell_ids"] = upsell_ids
        if cross_sell_ids:
            payload["cross_sell_ids"] = cross_sell_ids
        # END_BLOCK_BUILD_PAYLOAD

        # START_BLOCK_SEND_UPDATE
        endpoint = f"{self.url}/wp-json/wc/v3/products/{product_id}"
        response = self.session.put(endpoint, json=payload, timeout=30)
        self.logger.info(
            "[WooCommerceGateway][update_product_seo][SEND_UPDATE] id=%s status=%s",
            product_id,
            response.status_code,
        )
        # END_BLOCK_SEND_UPDATE

        # START_BLOCK_VALIDATE_UPDATE
        if response.status_code != 200:
            if response.status_code in RETRYABLE_HTTP_STATUS:
                raise requests.exceptions.HTTPError(
                    f"Retryable HTTP status {response.status_code}",
                    response=response,
                )
            raise NonRetryableAPIError(
                f"Non-retryable Woo status {response.status_code}: {response.text[:500]}"
            )
        # END_BLOCK_VALIDATE_UPDATE
        return response.json()

    def updateProductSeo(
        self,
        product_id: int,
        seo_data: dict[str, Any],
        image_alts: list[dict[str, Any]] | None = None,
        product_identity: dict[str, str] | None = None,
        related_products: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Compatibility alias for development-plan export name."""
        return self.update_product_seo(
            product_id=product_id,
            seo_data=seo_data,
            image_alts=image_alts,
            product_identity=product_identity,
            related_products=related_products,
        )

    def _build_seo_meta_data(self, seo_data: dict[str, Any]) -> list[dict[str, str]]:
        seo_plugin = self.config.seo_plugin.strip().lower()
        title = str(seo_data.get("new_seo_title", "")).strip()
        description = str(seo_data.get("new_seo_description", "")).strip()
        meta_data: list[dict[str, str]] = []
        if seo_plugin in {"yoast", "both"}:
            meta_data.extend(
                [
                    {"key": "_yoast_wpseo_title", "value": title},
                    {"key": "_yoast_wpseo_metadesc", "value": description},
                ]
            )
        if seo_plugin in {"rankmath", "both"}:
            meta_data.extend(
                [
                    {"key": "rank_math_title", "value": title},
                    {"key": "rank_math_description", "value": description},
                ]
            )
        if not meta_data:
            raise ValueError("Invalid SEO_PLUGIN value. Use yoast, rankmath, or both.")
        return meta_data

    def _build_identity_meta_data(self, identity: dict[str, str]) -> list[dict[str, str]]:
        brand = str(identity.get("brand", "")).strip()
        gtin = str(identity.get("gtin", "")).strip()
        mpn = str(identity.get("mpn", "")).strip()
        out: list[dict[str, str]] = []
        if gtin:
            for key in ("gtin", "_gtin", "_wc_gla_gtin", "_wpm_gtin_code"):
                out.append({"key": key, "value": gtin})
        if mpn:
            for key in ("mpn", "_mpn", "_wpm_mpn_code"):
                out.append({"key": key, "value": mpn})
        if brand:
            for key in ("brand", "_brand", "_wpm_brand"):
                out.append({"key": key, "value": brand})
        return out

    def _normalize_image_alts(self, image_alts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in image_alts:
            image_id = item.get("id")
            alt = str(item.get("alt", "")).strip()
            if image_id and alt:
                out.append({"id": image_id, "alt": alt})
        return out

    def _normalize_related_ids(self, ids: list[Any], product_id: int) -> list[int]:
        out: list[int] = []
        seen: set[int] = set()
        for item in ids:
            try:
                candidate = int(item)
            except (TypeError, ValueError):
                continue
            if candidate <= 0 or candidate == product_id or candidate in seen:
                continue
            seen.add(candidate)
            out.append(candidate)
        return out
