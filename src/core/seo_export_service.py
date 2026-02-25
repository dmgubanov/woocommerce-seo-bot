# FILE: src/core/seo_export_service.py
# VERSION: 1.0.1
# START_MODULE_CONTRACT
# PURPOSE: Orchestrate export pipeline for SEO draft generation.
# SCOPE: Fetch products, generate SEO via LLM, apply rules, and write export JSON.
# INPUTS: run_options dictionary and runtime dependencies.
# OUTPUTS: export_data dictionary persisted to export file.
# DEPENDS: M-STATE, M-WOO, M-LLM, M-SEO-RULES.
# LINKS: M-EXPORT, M-CLI-GET, M-CLI-ADMIN, M-LEGACY.
# END_MODULE_CONTRACT
#
# START_MODULE_MAP
# SeoExportService - end-to-end export orchestration service.
# run_export - execute pipeline and persist seo_export.json.
# END_MODULE_MAP
#
# START_CHANGE_SUMMARY
# LAST_CHANGE: v1.0.1 - export target now defaults from TARGET_PRODUCTS_PER_RUN env via Config.
# END_CHANGE_SUMMARY

from __future__ import annotations

from datetime import datetime
import json
import time
from typing import Any

from bs4 import BeautifulSoup

from src.core.seo_rules_engine import SeoRulesEngine
from src.data.state_repository import StateRepository
from src.integrations.openrouter_gateway import OpenRouterGateway
from src.integrations.woocommerce_gateway import WooCommerceGateway

TARGET_PRODUCTS_PER_RUN = 150
FETCH_PAGE_SIZE = 50
MAX_SCAN_PAGES = 200


class SeoExportService:
    # START_CONTRACT: SeoExportService.__init__
    # PURPOSE: Initialize export orchestration dependencies.
    # INPUTS: optional dependency overrides and logger.
    # OUTPUTS: ready SeoExportService instance.
    # SIDE_EFFECTS: may initialize network clients and sqlite repository.
    # LINKS: M-EXPORT.
    # END_CONTRACT: SeoExportService.__init__
    def __init__(
        self,
        state_repository: StateRepository | None = None,
        woo_gateway: WooCommerceGateway | None = None,
        llm_gateway: OpenRouterGateway | None = None,
        rules_engine: SeoRulesEngine | None = None,
        logger=None,
    ):
        # START_BLOCK_INIT_DEPENDENCIES
        self.woo_gateway = woo_gateway or WooCommerceGateway()
        self.llm_gateway = llm_gateway or OpenRouterGateway(config=self.woo_gateway.config)
        self.state_repository = state_repository or StateRepository()
        self.rules_engine = rules_engine or SeoRulesEngine()
        self.config = self.woo_gateway.config
        self.logger = logger or self.woo_gateway.logger
        # END_BLOCK_INIT_DEPENDENCIES

    # START_CONTRACT: run_export
    # PURPOSE: Execute the SEO draft generation pipeline.
    # INPUTS: run_options dictionary to override defaults.
    # OUTPUTS: export_data dictionary with products and stats.
    # SIDE_EFFECTS: network calls, sqlite state updates, file write.
    # LINKS: M-EXPORT.
    # END_CONTRACT: run_export
    def run_export(self, run_options: dict[str, Any] | None = None) -> dict[str, Any]:
        # START_BLOCK_RESOLVE_OPTIONS
        options = run_options or {}
        default_target = int(getattr(self.config, "target_products_per_run", TARGET_PRODUCTS_PER_RUN))
        target_products = int(options.get("target_products", default_target))
        fetch_page_size = int(options.get("fetch_page_size", FETCH_PAGE_SIZE))
        max_scan_pages = int(options.get("max_scan_pages", MAX_SCAN_PAGES))
        dry_run = bool(options.get("dry_run", self.config.dry_run))
        export_file = str(options.get("export_file", self.config.export_file))
        include_attributes = bool(options.get("include_attributes", self.config.include_attributes))
        request_delay = float(options.get("request_delay", self.config.request_delay_seconds))
        # END_BLOCK_RESOLVE_OPTIONS

        # START_BLOCK_INIT_STATE
        stats = {"processed": 0, "skipped": 0, "failed": 0}
        export_data: dict[str, Any] = {
            "generated_at": datetime.now().isoformat(),
            "total_products": 0,
            "products": [],
            "stats": stats,
        }
        used_slugs: set[str] = set()
        used_titles: set[str] = set()
        used_descriptions: set[str] = set()
        existing_slugs: set[str] = set()
        catalog_candidates: list[dict[str, Any]] = []
        page = 1
        # END_BLOCK_INIT_STATE

        # START_BLOCK_SCAN_PRODUCTS
        while stats["processed"] < target_products and page <= max_scan_pages:
            products = self.woo_gateway.get_products(
                page=page,
                per_page=fetch_page_size,
                category=self.config.category_id,
                status=self.config.product_status,
                modified_after=self.config.modified_after,
            )
            if not products:
                break
            for product in products:
                if stats["processed"] >= target_products:
                    break
                self._process_product(
                    product=product,
                    export_data=export_data,
                    stats=stats,
                    catalog_candidates=catalog_candidates,
                    existing_slugs=existing_slugs,
                    used_slugs=used_slugs,
                    used_titles=used_titles,
                    used_descriptions=used_descriptions,
                    include_attributes=include_attributes,
                    dry_run=dry_run,
                )
                time.sleep(request_delay)
            page += 1
        # END_BLOCK_SCAN_PRODUCTS

        # START_BLOCK_PERSIST_OUTPUT
        export_data["total_products"] = len(export_data["products"])
        with open(export_file, "w", encoding="utf-8") as handle:
            json.dump(export_data, handle, ensure_ascii=False, indent=2)
        self.logger.info(
            "[SeoExportService][run_export][PERSIST_OUTPUT] file=%s processed=%s skipped=%s failed=%s",
            export_file,
            stats["processed"],
            stats["skipped"],
            stats["failed"],
        )
        # END_BLOCK_PERSIST_OUTPUT
        return export_data

    def runExport(self, run_options: dict[str, Any] | None = None) -> dict[str, Any]:
        """Compatibility alias for development-plan export name."""
        return self.run_export(run_options=run_options)

    def _process_product(
        self,
        product: dict[str, Any],
        export_data: dict[str, Any],
        stats: dict[str, int],
        catalog_candidates: list[dict[str, Any]],
        existing_slugs: set[str],
        used_slugs: set[str],
        used_titles: set[str],
        used_descriptions: set[str],
        include_attributes: bool,
        dry_run: bool,
    ) -> None:
        product_id = int(product.get("id", 0) or 0)
        if product_id <= 0:
            stats["skipped"] += 1
            return

        name = str(product.get("name", "")).strip()
        description_html = str(product.get("description", ""))
        description_plain = self._strip_html(description_html)
        sku = str(product.get("sku", "")).strip()
        attributes = product.get("attributes", []) if isinstance(product.get("attributes", []), list) else []
        images = product.get("images", []) if isinstance(product.get("images", []), list) else []
        categories = product.get("categories", []) if isinstance(product.get("categories", []), list) else []
        category_ids = [item.get("id") for item in categories if isinstance(item, dict) and item.get("id")]
        current_slug = str(product.get("slug", "")).strip()
        if current_slug:
            existing_slugs.add(current_slug)
        catalog_candidates.append({"id": product_id, "name": name, "category_ids": category_ids})

        if self.state_repository.get_or_mark_processing(product_id):
            stats["skipped"] += 1
            return

        try:
            attributes_text = self._build_attributes_prompt_text(attributes) if include_attributes else ""
            seo_data = self.llm_gateway.generate_seo_data(name=name, description=description_plain, attributes=attributes_text)
            seo_data = self.rules_engine.ensure_uniqueness(
                seo_data=seo_data,
                product_id=product_id,
                sku=sku,
                current_slug=current_slug,
                existing_slugs=existing_slugs,
                used_slugs=used_slugs,
                used_titles=used_titles,
                used_descriptions=used_descriptions,
            )
            rendered_description, faq_items = self.rules_engine.build_faq_and_attributes(
                description=seo_data["new_description"],
                faq_items=seo_data.get("faq_items", []),
                attributes=attributes,
            )
            seo_data["new_description"] = rendered_description
            seo_data["faq_items"] = faq_items
            is_valid, reason = self.rules_engine.validate_seo_payload(seo_data)
            if not is_valid:
                raise ValueError(reason)

            aux = self.rules_engine.build_identity_and_related(product, catalog_candidates)
            image_alts = self.rules_engine.build_image_alts(images, seo_data["new_name"])
            if dry_run:
                self.logger.info(
                    "[SeoExportService][_process_product][DRY_RUN] product=%s generated only",
                    product_id,
                )
            self.state_repository.mark_status(product_id, "Completed")
            export_data["products"].append(
                {
                    "product_id": product_id,
                    "sku": sku,
                    "name": name,
                    "permalink": str(product.get("permalink", "")),
                    "original_description": description_plain[:500],
                    "seo": seo_data,
                    "faq_items": faq_items,
                    "image_alts": image_alts,
                    "product_identity": aux["product_identity"],
                    "related_products": aux["related_products"],
                    "approved": True,
                    "applied_at": None,
                }
            )
            stats["processed"] += 1
        except Exception as exc:
            self.state_repository.mark_status(product_id, "Failed", str(exc))
            export_data["products"].append(
                {
                    "product_id": product_id,
                    "sku": sku,
                    "name": name,
                    "approved": False,
                    "error": str(exc),
                }
            )
            stats["failed"] += 1

    def _build_attributes_prompt_text(self, attributes: list[dict[str, Any]]) -> str:
        rows: list[str] = []
        for attr in attributes:
            if not isinstance(attr, dict):
                continue
            name = str(attr.get("name", "")).strip()
            options = attr.get("options", [])
            if not name or not isinstance(options, list):
                continue
            values = [str(item).strip() for item in options if str(item).strip()]
            if values:
                rows.append(f"- {name}: {', '.join(values)}")
        return "\n".join(rows)

    def _strip_html(self, html: str) -> str:
        if not html:
            return ""
        text = BeautifulSoup(html, "html.parser").get_text(separator=" ", strip=True)
        return text
