#!/usr/bin/env python3
"""
Отправить SEO-данных: применяет утверждённые изменения из JSON файла в WooCommerce.
Перед запуском убедитесь, что в файле seo_export.json нужные товары имеют "approved": true
"""

import sys
import os

# Проверка виртуального окружения
if sys.prefix == sys.base_prefix:
    print("⚠️  Виртуальное окружение не активировано!")
    print("   Выполните: .venv\\Scripts\\activate")
    print("   Или: .venv\\Scripts\\python.exe send_seo.py")
    sys.exit(1)

import os
import sys
import json
import time
import logging
from typing import Dict, Any, List
from datetime import datetime

from dotenv import load_dotenv
import requests
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception
from logging.handlers import RotatingFileHandler

load_dotenv()

# Configure logging
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

log_handler = RotatingFileHandler(
    "send_seo.log",
    maxBytes=5 * 1024 * 1024,
    backupCount=3,
    encoding='utf-8'
)
log_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
logger.addHandler(log_handler)
logger.addHandler(logging.StreamHandler())


RETRYABLE_HTTP_STATUS = {429, 500, 502, 503, 504}


class NonRetryableAPIError(Exception):
    """Исключение для ошибок, которые нельзя ретраить."""


def is_retryable_http_exception(exc: Exception) -> bool:
    """Определяет, нужно ли повторить запрос к WooCommerce API."""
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


class WooCommerceClient:
    def __init__(self):
        url = os.getenv("WOO_URL")
        key = os.getenv("WOO_KEY")
        secret = os.getenv("WOO_SECRET")
        if not all([url, key, secret]):
            raise ValueError("WooCommerce credentials missing in .env")

        # Убираем trailing slash
        self.url = url.rstrip("/")
        
        # Создаём сессию для сохранения cookies
        self.session = requests.Session()
        self.session.auth = (key, secret)
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
        })
        
        # Устанавливаем cookie для обхода защиты Beget
        try:
            self.session.cookies.set("beget", "begetok", domain=self.url.replace("https://", "").replace("http://", "").split("/")[0])
            logger.info("Beget cookie set manually")
        except Exception as e:
            logger.warning(f"Could not set beget cookie: {e}")

    def _build_seo_meta_data(self, seo_data: Dict[str, str]) -> list[dict[str, str]]:
        seo_plugin = os.getenv("SEO_PLUGIN", "yoast").strip().lower()
        title = seo_data.get("new_seo_title", "")
        description = seo_data.get("new_seo_description", "")

        meta_data = []
        if seo_plugin in {"yoast", "both"}:
            meta_data.extend([
                {"key": "_yoast_wpseo_title", "value": title},
                {"key": "_yoast_wpseo_metadesc", "value": description},
            ])
        if seo_plugin in {"rankmath", "both"}:
            meta_data.extend([
                {"key": "rank_math_title", "value": title},
                {"key": "rank_math_description", "value": description},
            ])

        if not meta_data:
            raise ValueError(f"Invalid SEO_PLUGIN value: {seo_plugin}. Use yoast, rankmath, or both.")
        return meta_data

    def _normalize_image_alts(self, image_alts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        normalized: List[Dict[str, Any]] = []
        for item in image_alts:
            image_id = item.get("id")
            alt = str(item.get("alt", "")).strip()
            if image_id and alt:
                normalized.append({"id": image_id, "alt": alt})
        return normalized

    def _build_identity_meta_data(self, product_identity: Dict[str, str]) -> list[dict[str, str]]:
        if not product_identity:
            return []
        brand = str(product_identity.get("brand", "")).strip()
        gtin = str(product_identity.get("gtin", "")).strip()
        mpn = str(product_identity.get("mpn", "")).strip()

        meta_data = []
        if gtin:
            for key in ("gtin", "_gtin", "_wc_gla_gtin", "_wpm_gtin_code"):
                meta_data.append({"key": key, "value": gtin})
        if mpn:
            for key in ("mpn", "_mpn", "_wpm_mpn_code"):
                meta_data.append({"key": key, "value": mpn})
        if brand:
            for key in ("brand", "_brand", "_wpm_brand"):
                meta_data.append({"key": key, "value": brand})
        return meta_data

    def _normalize_related_ids(self, ids: List[Any], product_id: int) -> List[int]:
        normalized: List[int] = []
        seen = set()
        for item in ids:
            try:
                pid = int(item)
            except (TypeError, ValueError):
                continue
            if pid <= 0 or pid == product_id or pid in seen:
                continue
            seen.add(pid)
            normalized.append(pid)
        return normalized

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception(is_retryable_http_exception),
        reraise=True
    )
    def update_product_seo(
        self,
        product_id: int,
        seo_data: Dict[str, str],
        image_alts: List[Dict[str, Any]] | None = None,
        product_identity: Dict[str, str] | None = None,
        related_products: Dict[str, Any] | None = None,
    ):
        logger.info(f"Updating WooCommerce product {product_id}")

        meta_data = self._build_seo_meta_data(seo_data)
        meta_data.extend(self._build_identity_meta_data(product_identity or {}))

        data = {
            "name": seo_data.get("new_name"),
            "description": seo_data.get("new_description"),
            "short_description": seo_data.get("new_short_description", ""),
            "meta_data": meta_data
        }

        new_slug = str(seo_data.get("new_slug", "")).strip()
        if new_slug:
            data["slug"] = new_slug

        normalized_image_alts = self._normalize_image_alts(image_alts or [])
        if normalized_image_alts:
            data["images"] = normalized_image_alts

        rel = related_products or {}
        upsell_ids = self._normalize_related_ids(rel.get("upsell_ids", []), product_id=product_id)
        cross_sell_ids = self._normalize_related_ids(rel.get("cross_sell_ids", []), product_id=product_id)
        if upsell_ids:
            data["upsell_ids"] = upsell_ids
        if cross_sell_ids:
            data["cross_sell_ids"] = cross_sell_ids

        url = f"{self.url}/wp-json/wc/v3/products/{product_id}"
        response = self.session.put(url, json=data, timeout=30)
        
        if response.status_code != 200:
            logger.error(f"Failed to update product {product_id}: {response.text}")
            if response.status_code in RETRYABLE_HTTP_STATUS:
                raise requests.exceptions.HTTPError(
                    f"Retryable HTTP status {response.status_code}",
                    response=response
                )
            raise NonRetryableAPIError(f"Non-retryable Woo status {response.status_code}: {response.text[:500]}")
        return response.json()


class SeoImporter:
    def __init__(self):
        self.woo_client = WooCommerceClient()
        self.export_file = os.getenv("EXPORT_FILE", "seo_export.json")
        self.request_delay = float(os.getenv("REQUEST_DELAY_SECONDS", "1"))
        self.stats = {"applied": 0, "skipped": 0, "failed": 0}

    def _validate_seo_payload(self, seo: Dict[str, Any]) -> tuple[bool, str]:
        checks = [
            ("new_name", 10, 150),
            ("new_description", 300, 4000),
            ("new_short_description", 80, 500),
            ("new_seo_title", 40, 80),
            ("new_seo_description", 100, 220),
        ]
        for field, min_len, max_len in checks:
            value = str(seo.get(field, "")).strip()
            if not value:
                return False, f"empty field: {field}"
            if len(value) < min_len or len(value) > max_len:
                return False, f"invalid length for {field}: {len(value)}"
            if "```" in value:
                return False, f"markdown fence in {field}"
        return True, ""

    def run(self):
        # Загрузка файла экспорта
        if not os.path.exists(self.export_file):
            logger.error(f"Export file not found: {self.export_file}")
            logger.info("Сначала запустите get_seo.py для генерации файла")
            return self.stats

        with open(self.export_file, "r", encoding="utf-8") as f:
            export_data = json.load(f)

        products = export_data.get("products", [])
        total = len(products)
        approved = [p for p in products if p.get("approved") is True]

        logger.info(f"Starting SEO import from {self.export_file}")
        logger.info(f"Total products in file: {total}")
        logger.info(f"Approved for import: {len(approved)}")

        if not approved:
            logger.warning("No products approved for import. Set \"approved\": true in the JSON file.")
            logger.info("Обработано успешно: 0 товаров.")
            return self.stats

        successful_ids = set()

        for i, product in enumerate(approved, 1):
            prod_id = product.get("product_id")
            name = product.get("name", "Unknown")
            seo = product.get("seo")
            image_alts = product.get("image_alts", [])
            product_identity = product.get("product_identity", {})
            related_products = product.get("related_products", {})

            if not prod_id:
                logger.warning(f"Skipping product without ID: {product}")
                self.stats["skipped"] += 1
                continue

            if not seo:
                logger.warning(f"Skipping product {prod_id} - no SEO data")
                self.stats["skipped"] += 1
                continue

            valid, reason = self._validate_seo_payload(seo)
            if not valid:
                logger.warning(f"Skipping product {prod_id} - invalid SEO payload: {reason}")
                product["last_error"] = f"invalid SEO payload: {reason}"
                self.stats["skipped"] += 1
                continue

            try:
                logger.info(f"[{i}/{len(approved)}] Updating product {prod_id}: {name[:50]}...")
                self.woo_client.update_product_seo(
                    prod_id,
                    seo,
                    image_alts=image_alts,
                    product_identity=product_identity,
                    related_products=related_products,
                )
                logger.info(f"✓ Product {prod_id} updated successfully")
                self.stats["applied"] += 1
                successful_ids.add(prod_id)
                product.pop("last_error", None)

            except Exception as e:
                logger.error(f"✗ Error updating product {prod_id}: {e}")
                product["last_error"] = str(e)
                self.stats["failed"] += 1

            # Мягкий rate limit для WordPress API
            time.sleep(self.request_delay)

        # Обновление файла экспорта (помечаем только реально применённые)
        for product in products:
            if product.get("product_id") in successful_ids:
                product["applied_at"] = datetime.now().isoformat()
                product["approved"] = False  # Сбрасываем, чтобы не применить повторно

        with open(self.export_file, "w", encoding="utf-8") as f:
            json.dump(export_data, f, ensure_ascii=False, indent=2)

        logger.info(f"\n{'='*60}")
        logger.info(f"Import complete!")
        logger.info(f"Stats: applied={self.stats['applied']}, skipped={self.stats['skipped']}, failed={self.stats['failed']}")
        logger.info(f"Обработано успешно: {self.stats['applied']} товаров.")
        logger.info(f"File {self.export_file} updated with applied_at timestamps")
        logger.info(f"{'='*60}")

        return self.stats


if __name__ == "__main__":
    try:
        importer = SeoImporter()
        importer.run()
    except KeyboardInterrupt:
        logger.info("\nImport cancelled by user")
        sys.exit(0)
    except Exception as e:
        logger.error(f"Application failed: {e}")
        sys.exit(1)
