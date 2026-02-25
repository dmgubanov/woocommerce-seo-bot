# FILE: src/core/seo_rules_engine.py
# VERSION: 1.0.0
# START_MODULE_CONTRACT
# PURPOSE: Apply deterministic SEO validation, uniqueness, and enrichment rules.
# SCOPE: Validate payload quality, build html blocks, and derive identity/related fields.
# INPUTS: product structures and generated SEO payload dictionaries.
# OUTPUTS: validated/normalized payload and auxiliary metadata artifacts.
# DEPENDS: M-LOGGING, bs4, html, re.
# LINKS: M-SEO-RULES, M-EXPORT, M-IMPORT.
# END_MODULE_CONTRACT
#
# START_MODULE_MAP
# SeoRulesEngine - deterministic rules component for SEO data.
# validate_seo_payload - enforce required fields and quality gates.
# ensure_uniqueness - ensure slug/title/description uniqueness in run scope.
# build_faq_and_attributes - append HTML blocks and fallback FAQ records.
# build_identity_and_related - extract identity metadata and related product ids.
# END_MODULE_MAP
#
# START_CHANGE_SUMMARY
# LAST_CHANGE: v1.0.0 - initial GRACE module implementation.
# END_CHANGE_SUMMARY

from __future__ import annotations

from html import escape, unescape
import re
from typing import Any

from bs4 import BeautifulSoup

from src.common.logging_setup import build_logger

BANNED_WORDS = {
    "best",
    "perfect",
    "amazing",
    "cheap",
}


class SeoRulesEngine:
    # START_CONTRACT: SeoRulesEngine.__init__
    # PURPOSE: Initialize deterministic rules engine with logger.
    # INPUTS: optional logger.
    # OUTPUTS: ready rules engine instance.
    # SIDE_EFFECTS: creates logger handlers if needed.
    # LINKS: M-SEO-RULES.
    # END_CONTRACT: SeoRulesEngine.__init__
    def __init__(self, logger=None):
        self.logger = logger or build_logger("grace.rules", "seo_rules.log")

    # START_CONTRACT: validate_seo_payload
    # PURPOSE: Validate required SEO payload fields and quality constraints.
    # INPUTS: seo dictionary.
    # OUTPUTS: tuple(valid, reason).
    # SIDE_EFFECTS: logs validation failure reason.
    # LINKS: M-SEO-RULES, M-IMPORT.
    # END_CONTRACT: validate_seo_payload
    def validate_seo_payload(self, seo: dict[str, Any]) -> tuple[bool, str]:
        # START_BLOCK_VALIDATE_FIELDS
        checks = [
            ("new_name", 10, 150),
            ("new_description", 100, 4000),
            ("new_short_description", 30, 500),
            ("new_seo_title", 20, 80),
            ("new_seo_description", 50, 220),
            ("new_slug", 3, 200),
        ]
        for field, min_len, max_len in checks:
            value = self.strip_html(str(seo.get(field, "")).strip())
            if not value:
                return False, f"empty field: {field}"
            if len(value) < min_len or len(value) > max_len:
                return False, f"invalid length for {field}: {len(value)}"
            if "```" in value:
                return False, f"markdown fence in {field}"
        # END_BLOCK_VALIDATE_FIELDS

        # START_BLOCK_CHECK_BANNED_WORDS
        joined = " ".join(
            self.strip_html(str(seo.get(key, ""))).lower()
            for key in (
                "new_name",
                "new_description",
                "new_short_description",
                "new_seo_title",
                "new_seo_description",
            )
        )
        joined = re.sub(r"\s+", " ", joined).strip()
        for word in BANNED_WORDS:
            if re.search(rf"\b{re.escape(word)}\b", joined):
                return False, f"banned word detected: {word}"
        # END_BLOCK_CHECK_BANNED_WORDS
        return True, ""

    def validateSeoPayload(self, seo: dict[str, Any]) -> tuple[bool, str]:
        """Compatibility alias for development-plan export name."""
        return self.validate_seo_payload(seo)

    # START_CONTRACT: ensure_uniqueness
    # PURPOSE: Ensure unique slug title and description across run scope.
    # INPUTS: seo_data + run context sets and product identifiers.
    # OUTPUTS: mutated seo_data with unique values.
    # SIDE_EFFECTS: updates used_* sets provided by caller.
    # LINKS: M-SEO-RULES, M-EXPORT.
    # END_CONTRACT: ensure_uniqueness
    def ensure_uniqueness(
        self,
        seo_data: dict[str, Any],
        product_id: int,
        sku: str,
        current_slug: str,
        existing_slugs: set[str],
        used_slugs: set[str],
        used_titles: set[str],
        used_descriptions: set[str],
    ) -> dict[str, Any]:
        # START_BLOCK_UNIQUE_SLUG
        base_slug = self._slugify(seo_data.get("new_name", "product"))
        candidate = base_slug
        suffix_index = 1
        while candidate in used_slugs or (candidate in existing_slugs and candidate != current_slug):
            suffix_index += 1
            candidate = f"{base_slug}-{product_id}-{suffix_index}"
        used_slugs.add(candidate)
        seo_data["new_slug"] = candidate
        # END_BLOCK_UNIQUE_SLUG

        # START_BLOCK_UNIQUE_META
        suffix = f"SKU-{sku}" if sku else f"ID-{product_id}"
        seo_data["new_seo_title"] = self._ensure_unique_text(
            str(seo_data.get("new_seo_title", "")).strip(),
            used_titles,
            f"| {suffix}",
            80,
        )
        seo_data["new_seo_description"] = self._ensure_unique_text(
            str(seo_data.get("new_seo_description", "")).strip(),
            used_descriptions,
            suffix,
            220,
        )
        # END_BLOCK_UNIQUE_META
        return seo_data

    def ensureUniqueness(
        self,
        seo_data: dict[str, Any],
        product_id: int,
        sku: str,
        current_slug: str,
        existing_slugs: set[str],
        used_slugs: set[str],
        used_titles: set[str],
        used_descriptions: set[str],
    ) -> dict[str, Any]:
        """Compatibility alias for development-plan export name."""
        return self.ensure_uniqueness(
            seo_data=seo_data,
            product_id=product_id,
            sku=sku,
            current_slug=current_slug,
            existing_slugs=existing_slugs,
            used_slugs=used_slugs,
            used_titles=used_titles,
            used_descriptions=used_descriptions,
        )

    # START_CONTRACT: build_faq_and_attributes
    # PURPOSE: Build deterministic FAQ and attributes blocks for description.
    # INPUTS: description, faq_items, attributes.
    # OUTPUTS: tuple(description_with_blocks, normalized_faq_items).
    # SIDE_EFFECTS: None.
    # LINKS: M-SEO-RULES, M-EXPORT.
    # END_CONTRACT: build_faq_and_attributes
    def build_faq_and_attributes(
        self,
        description: str,
        faq_items: list[dict[str, Any]],
        attributes: list[dict[str, Any]],
    ) -> tuple[str, list[dict[str, str]]]:
        # START_BLOCK_NORMALIZE_FAQ
        normalized_faq = self._normalize_faq_items(faq_items)
        if not normalized_faq:
            normalized_faq = [
                {
                    "question": "What is this product suitable for?",
                    "answer": "Designed for professional kitchen operations and daily commercial use.",
                },
                {
                    "question": "What should be checked before purchase?",
                    "answer": "Review dimensions, material, and compatibility with your workflow.",
                },
            ]
        # END_BLOCK_NORMALIZE_FAQ

        # START_BLOCK_BUILD_HTML_BLOCKS
        rendered = description.strip()
        attr_block = self._build_attributes_html_block(attributes)
        faq_block = self._build_faq_html_block(normalized_faq)
        if attr_block and "Specifications" not in rendered:
            rendered = f"{rendered}\n\n{attr_block}".strip()
        if faq_block and "<h3>FAQ</h3>" not in rendered:
            rendered = f"{rendered}\n\n{faq_block}".strip()
        # END_BLOCK_BUILD_HTML_BLOCKS
        return rendered, normalized_faq

    def buildFaqAndAttributes(
        self,
        description: str,
        faq_items: list[dict[str, Any]],
        attributes: list[dict[str, Any]],
    ) -> tuple[str, list[dict[str, str]]]:
        """Compatibility alias for development-plan export name."""
        return self.build_faq_and_attributes(description, faq_items, attributes)

    # START_CONTRACT: build_identity_and_related
    # PURPOSE: Derive identity metadata and related ids from product catalog context.
    # INPUTS: product and candidate catalog list.
    # OUTPUTS: dictionary with product_identity and related_products.
    # SIDE_EFFECTS: None.
    # LINKS: M-SEO-RULES, M-EXPORT.
    # END_CONTRACT: build_identity_and_related
    def build_identity_and_related(
        self,
        product: dict[str, Any],
        catalog_candidates: list[dict[str, Any]],
    ) -> dict[str, Any]:
        # START_BLOCK_EXTRACT_IDENTITY
        identity = {
            "brand": self._extract_attribute_or_meta(
                product,
                attr_names=["brand", "manufacturer"],
                meta_keys=["brand", "_brand", "_wpm_brand"],
            ),
            "gtin": self._extract_attribute_or_meta(
                product,
                attr_names=["gtin", "ean", "barcode"],
                meta_keys=["gtin", "_gtin", "_wc_gla_gtin", "_wpm_gtin_code", "_ean", "ean"],
            ),
            "mpn": self._extract_attribute_or_meta(
                product,
                attr_names=["mpn", "model", "sku"],
                meta_keys=["mpn", "_mpn", "_wpm_mpn_code"],
            )
            or str(product.get("sku", "")).strip(),
        }
        if identity["gtin"] and not re.fullmatch(r"[0-9]{8,14}", identity["gtin"]):
            identity["gtin"] = ""
        # END_BLOCK_EXTRACT_IDENTITY

        # START_BLOCK_SUGGEST_RELATED
        product_id = int(product.get("id", 0) or 0)
        product_tokens = self._tokenize_name(str(product.get("name", "")))
        product_cats = {c.get("id") for c in product.get("categories", []) if isinstance(c, dict) and c.get("id")}
        scored: list[tuple[int, int]] = []
        for candidate in catalog_candidates:
            candidate_id = int(candidate.get("id", 0) or 0)
            if candidate_id <= 0 or candidate_id == product_id:
                continue
            candidate_tokens = self._tokenize_name(str(candidate.get("name", "")))
            candidate_cats = set(candidate.get("category_ids", []))
            score = len(product_tokens & candidate_tokens) + (5 * len(product_cats & candidate_cats))
            if score > 0:
                scored.append((score, candidate_id))
        scored.sort(key=lambda item: item[0], reverse=True)
        related_ids = [candidate_id for _, candidate_id in scored[:8]]
        # END_BLOCK_SUGGEST_RELATED
        return {
            "product_identity": identity,
            "related_products": {"upsell_ids": related_ids[:4], "cross_sell_ids": related_ids[4:8]},
        }

    def buildIdentityAndRelated(
        self,
        product: dict[str, Any],
        catalog_candidates: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Compatibility alias for development-plan export name."""
        return self.build_identity_and_related(product, catalog_candidates)

    def build_image_alts(self, images: list[dict[str, Any]], new_name: str) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        base_alt = self.strip_html(new_name).strip()
        for index, image in enumerate(images, start=1):
            image_id = image.get("id")
            if not image_id or not base_alt:
                continue
            alt = base_alt if index == 1 else f"{base_alt} photo {index}"
            output.append({"id": image_id, "alt": alt})
        return output

    def strip_html(self, html: str) -> str:
        if not html:
            return ""
        text = BeautifulSoup(html, "html.parser").get_text(separator=" ", strip=True)
        return unescape(text)

    def _build_attributes_html_block(self, attributes: list[dict[str, Any]]) -> str:
        rows: list[str] = []
        for attr in attributes:
            name = str(attr.get("name", "")).strip()
            options = attr.get("options", [])
            if not name or not isinstance(options, list):
                continue
            clean_values = [str(item).strip() for item in options if str(item).strip()]
            if not clean_values:
                continue
            rows.append(f"<li><strong>{escape(name)}:</strong> {escape(', '.join(clean_values))}</li>")
        if not rows:
            return ""
        return "<h3>Specifications</h3>\n<ul>\n" + "\n".join(rows) + "\n</ul>"

    def _build_faq_html_block(self, faq_items: list[dict[str, str]]) -> str:
        rows: list[str] = []
        for item in faq_items[:4]:
            question = escape(self.strip_html(item.get("question", "")).strip())
            answer = escape(self.strip_html(item.get("answer", "")).strip())
            if question and answer:
                rows.append(
                    "<li><strong>Question:</strong> "
                    f"{question}<br><strong>Answer:</strong> {answer}</li>"
                )
        if not rows:
            return ""
        return "<h3>FAQ</h3>\n<ul>\n" + "\n".join(rows) + "\n</ul>"

    def _normalize_faq_items(self, faq_items: list[dict[str, Any]]) -> list[dict[str, str]]:
        output: list[dict[str, str]] = []
        for item in faq_items:
            if not isinstance(item, dict):
                continue
            question = self.strip_html(str(item.get("question", "")).strip())
            answer = self.strip_html(str(item.get("answer", "")).strip())
            if question and answer:
                output.append({"question": question, "answer": answer})
        return output[:4]

    def _extract_attribute_or_meta(
        self,
        product: dict[str, Any],
        attr_names: list[str],
        meta_keys: list[str],
    ) -> str:
        target_attrs = {name.lower() for name in attr_names}
        target_meta = {key.lower() for key in meta_keys}
        for attr in product.get("attributes", []):
            if not isinstance(attr, dict):
                continue
            name = str(attr.get("name", "")).strip().lower()
            if name not in target_attrs:
                continue
            options = attr.get("options", [])
            if isinstance(options, list):
                joined = ", ".join(str(item).strip() for item in options if str(item).strip())
                if joined:
                    return joined
        for item in product.get("meta_data", []):
            if not isinstance(item, dict):
                continue
            key = str(item.get("key", "")).strip().lower()
            value = str(item.get("value", "")).strip()
            if key in target_meta and value:
                return value
        return ""

    def _slugify(self, text: str) -> str:
        lowered = self.strip_html(text).lower().strip()
        slug = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
        slug = re.sub(r"-{2,}", "-", slug)
        return slug[:180] or "product"

    def _ensure_unique_text(
        self,
        text: str,
        used_values: set[str],
        suffix: str,
        max_len: int,
    ) -> str:
        base = text.strip()
        key = base.lower()
        if key not in used_values:
            used_values.add(key)
            return base
        candidate = f"{base} {suffix}".strip()
        if len(candidate) > max_len:
            candidate = candidate[:max_len].rsplit(" ", 1)[0].strip()
        key = candidate.lower()
        if key in used_values:
            candidate = f"{candidate}-{len(used_values) + 1}"[:max_len].strip()
            key = candidate.lower()
        used_values.add(key)
        return candidate

    def _tokenize_name(self, name: str) -> set[str]:
        tokens = re.findall(r"[a-zA-Z0-9]{3,}", name.lower())
        stop_words = {"for", "the", "and", "with"}
        return {token for token in tokens if token not in stop_words}
