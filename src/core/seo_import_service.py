# FILE: src/core/seo_import_service.py
# VERSION: 1.0.0
# START_MODULE_CONTRACT
# PURPOSE: Orchestrate import of approved SEO payloads into WooCommerce.
# SCOPE: Load export file, validate payloads, apply updates, persist apply timestamps.
# INPUTS: export_file path and service dependencies.
# OUTPUTS: import stats dictionary.
# DEPENDS: M-WOO, M-SEO-RULES.
# LINKS: M-IMPORT, M-CLI-SEND, M-CLI-ADMIN, M-LEGACY.
# END_MODULE_CONTRACT
#
# START_MODULE_MAP
# SeoImportService - end-to-end import orchestration service.
# run_import - apply approved seo entries and persist results.
# END_MODULE_MAP
#
# START_CHANGE_SUMMARY
# LAST_CHANGE: v1.0.0 - initial GRACE module implementation.
# END_CHANGE_SUMMARY

from __future__ import annotations

from datetime import datetime
import json
import os
import time
from typing import Any

from src.core.seo_rules_engine import SeoRulesEngine
from src.integrations.woocommerce_gateway import WooCommerceGateway


class SeoImportService:
    # START_CONTRACT: SeoImportService.__init__
    # PURPOSE: Initialize import orchestration dependencies.
    # INPUTS: optional gateway/rules/logger overrides.
    # OUTPUTS: ready SeoImportService instance.
    # SIDE_EFFECTS: may initialize network clients.
    # LINKS: M-IMPORT.
    # END_CONTRACT: SeoImportService.__init__
    def __init__(
        self,
        woo_gateway: WooCommerceGateway | None = None,
        rules_engine: SeoRulesEngine | None = None,
        logger=None,
    ):
        # START_BLOCK_INIT_DEPENDENCIES
        self.woo_gateway = woo_gateway or WooCommerceGateway()
        self.rules_engine = rules_engine or SeoRulesEngine()
        self.config = self.woo_gateway.config
        self.logger = logger or self.woo_gateway.logger
        # END_BLOCK_INIT_DEPENDENCIES

    # START_CONTRACT: run_import
    # PURPOSE: Apply approved seo payloads from export JSON to WooCommerce.
    # INPUTS: optional export file path override.
    # OUTPUTS: stats dictionary with applied/skipped/failed counters.
    # SIDE_EFFECTS: network updates and export file mutation.
    # LINKS: M-IMPORT.
    # END_CONTRACT: run_import
    def run_import(self, export_file: str | None = None) -> dict[str, int]:
        # START_BLOCK_LOAD_FILE
        path = export_file or self.config.export_file
        if not os.path.exists(path):
            raise FileNotFoundError(f"Export file not found: {path}")
        with open(path, "r", encoding="utf-8") as handle:
            export_data = json.load(handle)
        products = export_data.get("products", [])
        approved = [item for item in products if item.get("approved") is True]
        # END_BLOCK_LOAD_FILE

        # START_BLOCK_APPLY_APPROVED
        stats = {"applied": 0, "skipped": 0, "failed": 0}
        for product in approved:
            product_id = product.get("product_id")
            seo_data = product.get("seo")
            image_alts = product.get("image_alts", [])
            product_identity = product.get("product_identity", {})
            related_products = product.get("related_products", {})

            if not product_id or not isinstance(seo_data, dict):
                stats["skipped"] += 1
                continue

            valid, reason = self.rules_engine.validate_seo_payload(seo_data)
            if not valid:
                product["last_error"] = reason
                stats["skipped"] += 1
                continue

            try:
                self.woo_gateway.update_product_seo(
                    product_id=int(product_id),
                    seo_data=seo_data,
                    image_alts=image_alts,
                    product_identity=product_identity,
                    related_products=related_products,
                )
                product["applied_at"] = datetime.now().isoformat()
                product["approved"] = False
                product.pop("last_error", None)
                stats["applied"] += 1
            except Exception as exc:
                product["last_error"] = str(exc)
                stats["failed"] += 1

            time.sleep(self.config.request_delay_seconds)
        # END_BLOCK_APPLY_APPROVED

        # START_BLOCK_PERSIST_FILE
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(export_data, handle, ensure_ascii=False, indent=2)
        self.logger.info(
            "[SeoImportService][run_import][PERSIST_FILE] file=%s applied=%s skipped=%s failed=%s",
            path,
            stats["applied"],
            stats["skipped"],
            stats["failed"],
        )
        # END_BLOCK_PERSIST_FILE
        return stats

    def runImport(self, export_file: str | None = None) -> dict[str, int]:
        """Compatibility alias for development-plan export name."""
        return self.run_import(export_file=export_file)
