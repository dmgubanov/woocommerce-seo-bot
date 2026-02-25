#!/usr/bin/env python3
"""
Получить SEO-данных: генерирует предложения из LLM и сохраняет в JSON файл.
После ручной проверки файл можно применить через send_seo.py
"""
# START_CHANGE_SUMMARY
# LAST_CHANGE: v1.2.0 - Added deterministic SEO title length normalization to keep new_seo_title within validation bounds before final checks.
# END_CHANGE_SUMMARY

import sys
import os

# Проверка виртуального окружения
if sys.prefix == sys.base_prefix:
    print("Виртуальное окружение не активировано!")
    print("   Выполните: .venv\\Scripts\\activate")
    print("   Или: .venv\\Scripts\\python.exe get_seo.py")
    sys.exit(1)

import os
import sys
import json
import time
import sqlite3
import logging
import re
from typing import Dict, Any, List, Optional
from datetime import datetime
from html import unescape, escape

from dotenv import load_dotenv
from openai import OpenAI, APIError, APIConnectionError, APITimeoutError, RateLimitError
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception
import requests
from bs4 import BeautifulSoup
from logging.handlers import RotatingFileHandler

load_dotenv()

# Configure logging
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

log_handler = RotatingFileHandler(
    "get_seo.log",
    maxBytes=5 * 1024 * 1024,
    backupCount=3,
    encoding='utf-8'
)
log_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
logger.addHandler(log_handler)
logger.addHandler(logging.StreamHandler())


RETRYABLE_HTTP_STATUS = {429, 500, 502, 503, 504}
TARGET_PRODUCTS_PER_RUN = 150
FETCH_PAGE_SIZE = 50
MAX_SCAN_PAGES = 200
BANNED_WORD_RETRY_ATTEMPTS = 2
BANNED_WORDS = {
    "современный",
    "надежный",
    "высококачественный",
    "идеальный",
    "лучший",
    "отличный",
    "инновационный",
    "уникальный дизайн",
    "купить",
    "цена",
    "недорого",
    "заказать",
}
BANNED_WORD_REPLACEMENTS = {
    "современный": "актуальный",
    "надежный": "прочный",
    "высококачественный": "качественный",
    "идеальный": "подходящий",
    "лучший": "популярный",
    "отличный": "хороший",
    "инновационный": "функциональный",
    "уникальный дизайн": "продуманный дизайн",
    "купить": "приобрести",
    "цена": "стоимость",
    "недорого": "по доступной стоимости",
    "заказать": "оформить заказ",
}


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
    if isinstance(exc, json.JSONDecodeError):
        return True
    return False


def is_retryable_llm_exception(exc: Exception) -> bool:
    """Определяет, нужно ли повторить запрос к LLM API."""
    if isinstance(exc, (APITimeoutError, APIConnectionError, RateLimitError)):
        return True
    if isinstance(exc, APIError):
        status = getattr(exc, "status_code", None)
        return status is None or status in RETRYABLE_HTTP_STATUS
    if isinstance(exc, (json.JSONDecodeError, ValueError)):
        return True
    return False


def strip_html(html: str) -> str:
    """Очищает HTML-теги из описания товара."""
    if not html:
        return ""
    text = BeautifulSoup(html, "html.parser").get_text(separator=" ", strip=True)
    return unescape(text)


class StateManager:
    """SQLite для отслеживания обработанных товаров."""
    
    def __init__(self, db_path: str = "state.db"):
        self.db_path = db_path
        self._init_db()
    
    def _init_db(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute('''
                CREATE TABLE IF NOT EXISTS processed_products (
                    product_id INTEGER PRIMARY KEY,
                    status TEXT NOT NULL,
                    processed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    error_message TEXT
                )
            ''')
    
    def is_processed(self, product_id: int) -> bool:
        """Проверяет, был ли товар уже обработан."""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                'SELECT status FROM processed_products WHERE product_id = ? AND status = ?',
                (product_id, 'Completed')
            )
            return cursor.fetchone() is not None
    
    def mark_processed(self, product_id: int, status: str, error_message: str = ""):
        """Помечает товар как обработанный."""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute('''
                INSERT INTO processed_products (product_id, status, error_message, processed_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(product_id) DO UPDATE SET
                    status=excluded.status,
                    error_message=excluded.error_message,
                    processed_at=CURRENT_TIMESTAMP
            ''', (product_id, status, error_message))
    
    def get_stats(self) -> Dict[str, int]:
        """Возвращает статистику обработанных товаров."""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT status, COUNT(*) FROM processed_products GROUP BY status')
            return {row[0]: row[1] for row in cursor.fetchall()}
    
    def clear_completed(self):
        """Очищает таблицу от выполненных записей."""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute('DELETE FROM processed_products WHERE status = "Completed"')


class WooCommerceClient:
    def __init__(self):
        url = os.getenv("WOO_URL")
        key = os.getenv("WOO_KEY")
        secret = os.getenv("WOO_SECRET")
        if not all([url, key, secret]):
            raise ValueError("WooCommerce credentials missing in .env")

        # Убираем trailing slash
        self.url = url.rstrip("/")
        self.key = key
        self.secret = secret
        
        # Создаём сессию для сохранения cookies
        self.session = requests.Session()
        self.session.auth = (key, secret)
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
        })
        
        # Сначала получаем cookies хостинга
        self._init_cookies()

    def _init_cookies(self):
        """Получаем cookies защиты Beget."""
        try:
            # Устанавливаем cookie для обхода защиты Beget
            self.session.cookies.set("beget", "begetok", domain=self.url.replace("https://", "").replace("http://", "").split("/")[0])
            logger.info("Beget cookie set manually")
        except Exception as e:
            logger.warning(f"Could not set beget cookie: {e}")

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception(is_retryable_http_exception),
        reraise=True
    )
    def get_products(self, page: int = 1, per_page: int = FETCH_PAGE_SIZE, category: Optional[int] = None, status: str = "publish", modified_after: Optional[str] = None) -> List[Dict[Any, Any]]:
        logger.info(f"Fetching WooCommerce products page {page}")
        params = {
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

        url = f"{self.url}/wp-json/wc/v3/products"
        response = self.session.get(url, params=params, timeout=30)
        
        logger.info(f"Response status: {response.status_code}")
        
        if response.status_code != 200:
            logger.error(f"Failed to fetch products: {response.text[:200]}")
            if response.status_code in RETRYABLE_HTTP_STATUS:
                raise requests.exceptions.HTTPError(
                    f"Retryable HTTP status {response.status_code}",
                    response=response
                )
            raise NonRetryableAPIError(f"Non-retryable Woo status {response.status_code}: {response.text[:500]}")
        
        # Проверяем, не вернулась ли страница защиты
        if response.text.strip().startswith("<html"):
            logger.error("Received HTML instead of JSON - possible bot protection")
            raise requests.exceptions.HTTPError("Bot protection detected")
        
        try:
            return response.json()
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse JSON response: {response.text[:200]}")
            raise


class LLMProcessor:
    REQUIRED_KEYS = {"new_name", "new_description", "new_seo_title", "new_seo_description"}
    OPTIONAL_KEYS = {"new_short_description", "faq_items"}

    def __init__(self, prompt_file: str = "seo_prompt.txt"):
        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key:
            raise ValueError("OPENROUTER_API_KEY missing in .env")

        self.client = OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=api_key,
        )
        self.model = os.getenv("LLM_MODEL", "google/gemini-2.0-flash-001").strip() or "google/gemini-2.0-flash-001"
        fallback_raw = os.getenv("LLM_FALLBACK_MODELS", "").strip()
        fallback_models = [m.strip() for m in fallback_raw.split(",") if m.strip()]
        self.models: List[str] = []
        for m in [self.model] + fallback_models:
            if m and m not in self.models:
                self.models.append(m)
        self.active_model = self.models[0]
        self.timeout = int(os.getenv("LLM_TIMEOUT", "30"))
        self.prompt_template = self._load_prompt(prompt_file)

    def _load_prompt(self, prompt_file: str) -> str:
        try:
            with open(prompt_file, "r", encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            logger.warning(f"Prompt file '{prompt_file}' not found, using default")
            return """
            Act as an expert SEO copywriter. Rewrite the following WooCommerce product title and description to be SEO-optimized, highly engaging, and in Russian.
            Also generate an SEO title and SEO meta description (for Yoast SEO).

            Original Name: {name}
            Original Description: {description}

            You MUST return ONLY a valid JSON object with the exact keys:
            "new_name", "new_description", "new_seo_title", "new_seo_description".
            No markdown, no backticks, no other text.
            """

    def _clean_json(self, text: str) -> str:
        text = text.strip()
        while text.startswith("```"):
            first_newline = text.find("\n")
            if first_newline == -1:
                text = text[3:]
            else:
                text = text[first_newline + 1:]
            text = text.strip()
        while text.endswith("```"):
            text = text[:-3].strip()
        return text

    def _extract_json_object(self, text: str) -> str:
        """
        Пытается достать JSON-объект даже если модель добавила лишний префикс/суффикс.
        """
        cleaned = self._clean_json(text)
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            return cleaned[start:end + 1]
        return cleaned

    def _normalize_short_description(self, text: str, max_len: int = 320) -> str:
        plain = strip_html(text).strip()
        if len(plain) <= max_len:
            return plain
        truncated = plain[:max_len].rsplit(" ", 1)[0].strip()
        return truncated + "..."

    def _normalize_faq_items(self, faq_items: Any) -> List[Dict[str, str]]:
        """
        Нормализует FAQ в формат:
        [{"question": "...", "answer": "..."}, ...]
        """
        normalized: List[Dict[str, str]] = []
        if not isinstance(faq_items, list):
            return normalized

        for item in faq_items:
            if not isinstance(item, dict):
                continue
            question = strip_html(str(item.get("question", "")).strip())
            answer = strip_html(str(item.get("answer", "")).strip())
            if question and answer:
                normalized.append({"question": question, "answer": answer})

        return normalized[:4]

    def _render_prompt(self, name: str, description: str, attributes: str) -> str:
        """
        Безопасный рендер промпта только для известных переменных.
        Не использует str.format(), чтобы JSON-скобки в тексте промпта
        не приводили к KeyError.
        """
        return (
            self.prompt_template
            .replace("{name}", name)
            .replace("{description}", description)
            .replace("{attributes}", attributes)
        )

    def _is_location_restricted_error(self, exc: Exception) -> bool:
        text = str(exc).lower()
        return "user location is not supported for the api use" in text

    def _create_completion_with_fallback(self, request_payload: Dict[str, Any]):
        last_error: Exception | None = None

        for model in self.models:
            payload = dict(request_payload)
            payload["model"] = model
            try:
                response = self.client.chat.completions.create(**payload)
                self.active_model = model
                return response
            except APIError as e:
                # Некоторые провайдеры не поддерживают response_format.
                if "response_format" in str(e).lower():
                    logger.warning(
                        f"Model {model} does not support response_format=json_object. Retrying without it."
                    )
                    payload.pop("response_format", None)
                    try:
                        response = self.client.chat.completions.create(**payload)
                        self.active_model = model
                        return response
                    except Exception as inner:
                        last_error = inner
                        continue

                if self._is_location_restricted_error(e):
                    logger.warning(
                        f"Model {model} rejected by provider due to location restriction. Trying fallback model."
                    )
                    last_error = e
                    continue

                raise
            except Exception as e:
                last_error = e
                continue

        if last_error:
            raise last_error
        raise RuntimeError("LLM request failed without detailed error")

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=4, max=20),
        retry=retry_if_exception(is_retryable_llm_exception),
        reraise=True
    )
    def generate_seo_data(self, name: str, description: str, attributes: str = "") -> Dict[str, str]:
        logger.info(f"Generating SEO data via LLM for: {name[:50]}...")

        prompt = self._render_prompt(name=name, description=description, attributes=attributes)

        request_payload = {
            "model": self.active_model,
            "messages": [
                {"role": "system", "content": "You are a JSON-only API. Return only valid JSON object."},
                {"role": "user", "content": prompt}
            ],
            "temperature": 0.3,
            "timeout": self.timeout,
            "response_format": {"type": "json_object"},
        }
        response = self._create_completion_with_fallback(request_payload)

        if not response.choices or not response.choices[0].message.content:
            logger.error("LLM returned empty response")
            raise ValueError("Empty response from LLM")

        raw_content = response.choices[0].message.content
        cleaned_json = self._extract_json_object(raw_content)

        try:
            parsed = json.loads(cleaned_json)
        except json.JSONDecodeError as e:
            logger.error(f"LLM returned invalid JSON")
            logger.error(f"Raw content: {raw_content}")
            logger.error(f"Cleaned: {cleaned_json}")
            logger.error(f"JSON decode error: {e}")
            raise ValueError("Invalid JSON from LLM") from e

        if not isinstance(parsed, dict):
            raise ValueError("LLM response is not a JSON object")

        missing_keys = self.REQUIRED_KEYS - set(parsed.keys())
        if missing_keys:
            logger.error(f"LLM missing required keys: {missing_keys}")
            raise ValueError(f"LLM missing keys: {missing_keys}")

        normalized = {}
        for key in self.REQUIRED_KEYS:
            value = parsed.get(key)
            if value is None:
                raise ValueError(f"LLM returned null for key: {key}")
            normalized[key] = str(value).strip()
            if not normalized[key]:
                raise ValueError(f"LLM returned empty value for key: {key}")

        short_value = parsed.get("new_short_description")
        if short_value is None or not str(short_value).strip():
            short_value = normalized["new_description"]
        normalized["new_short_description"] = self._normalize_short_description(str(short_value))
        normalized["faq_items"] = self._normalize_faq_items(parsed.get("faq_items", []))

        return normalized


class SeoExporter:
    def __init__(self):
        self.woo_client = WooCommerceClient()
        self.llm_processor = LLMProcessor(prompt_file=os.getenv("PROMPT_FILE", "seo_prompt.txt"))
        self.state_manager = StateManager()
        self.export_file = os.getenv("EXPORT_FILE", "seo_export.json")
        self.category_id = self._parse_int_env("CATEGORY_ID")
        self.modified_after = os.getenv("MODIFIED_AFTER")  # ISO формат: 2024-01-01T00:00:00
        self.product_status = os.getenv("PRODUCT_STATUS", "publish")
        self.include_attributes = os.getenv("INCLUDE_ATTRIBUTES", "False").lower() == "true"
        self.request_delay = float(os.getenv("REQUEST_DELAY_SECONDS", "1"))
        target_products_env = self._parse_int_env("TARGET_PRODUCTS_PER_RUN")
        if target_products_env is not None and target_products_env > 0:
            self.target_products = target_products_env
        else:
            if target_products_env is not None:
                logger.warning(
                    f"TARGET_PRODUCTS_PER_RUN must be > 0. Using default: {TARGET_PRODUCTS_PER_RUN}"
                )
            self.target_products = TARGET_PRODUCTS_PER_RUN
        self.fetch_page_size = FETCH_PAGE_SIZE
        self.max_scan_pages = MAX_SCAN_PAGES
        self.stats = {"processed": 0, "skipped": 0, "failed": 0}

    def _extract_meta_value(self, product: Dict[str, Any], keys: List[str]) -> str:
        meta_data = product.get("meta_data", [])
        if not isinstance(meta_data, list):
            return ""
        key_set = {k.lower() for k in keys}
        for item in meta_data:
            if not isinstance(item, dict):
                continue
            key = str(item.get("key", "")).strip().lower()
            value = str(item.get("value", "")).strip()
            if key in key_set and value:
                return value
        return ""

    def _extract_attribute_value(self, product: Dict[str, Any], names: List[str]) -> str:
        attributes = product.get("attributes", [])
        if not isinstance(attributes, list):
            return ""
        names_set = {n.lower() for n in names}
        for attr in attributes:
            if not isinstance(attr, dict):
                continue
            attr_name = str(attr.get("name", "")).strip().lower()
            if attr_name in names_set:
                options = attr.get("options", [])
                if isinstance(options, list):
                    value = ", ".join(str(o).strip() for o in options if str(o).strip())
                    if value:
                        return value
        return ""

    def _extract_product_identity(self, product: Dict[str, Any]) -> Dict[str, str]:
        brand = (
            self._extract_attribute_value(product, ["бренд", "brand", "марка", "manufacturer"])
            or self._extract_meta_value(product, ["brand", "_brand", "_wpm_brand"])
        )
        gtin = (
            self._extract_meta_value(product, ["gtin", "_gtin", "_wc_gla_gtin", "_wpm_gtin_code", "_ean", "ean"])
            or self._extract_attribute_value(product, ["gtin", "ean", "штрихкод", "barcode"])
        )
        mpn = (
            self._extract_meta_value(product, ["mpn", "_mpn", "_wpm_mpn_code"])
            or self._extract_attribute_value(product, ["mpn", "артикул", "модель", "model"])
            or str(product.get("sku", "")).strip()
        )

        if gtin and not re.fullmatch(r"[0-9]{8,14}", gtin):
            gtin = ""

        return {
            "brand": brand.strip(),
            "gtin": gtin.strip(),
            "mpn": mpn.strip(),
        }

    def _build_attributes_prompt_text(self, attributes: List[Dict[str, Any]]) -> str:
        if not attributes:
            return ""
        attr_lines = []
        for attr in attributes:
            attr_name = attr.get("name", "")
            attr_options = attr.get("options", [])
            if attr_name and attr_options:
                attr_lines.append(f"- {attr_name}: {', '.join(attr_options)}")
        if not attr_lines:
            return ""
        return "\nХарактеристики:\n" + "\n".join(attr_lines)

    def _build_attributes_html_block(self, attributes: List[Dict[str, Any]]) -> str:
        rows = []
        for attr in attributes:
            attr_name = str(attr.get("name", "")).strip()
            attr_options = attr.get("options", [])
            if not attr_name or not attr_options:
                continue
            safe_name = escape(attr_name)
            safe_value = escape(", ".join(str(v) for v in attr_options if str(v).strip()))
            if safe_value:
                rows.append(f"<li><strong>{safe_name}:</strong> {safe_value}</li>")

        if not rows:
            return ""

        return (
            "<h3>Характеристики</h3>\n"
            "<ul>\n"
            + "\n".join(rows)
            + "\n</ul>"
        )

    def _append_attributes_block_to_description(self, description: str, attributes: List[Dict[str, Any]]) -> str:
        block = self._build_attributes_html_block(attributes)
        if not block:
            return description

        if "Характеристики" in description:
            return description

        return f"{description}\n\n{block}".strip()

    def _build_image_alts(self, images: List[Dict[str, Any]], new_name: str) -> List[Dict[str, Any]]:
        image_alts: List[Dict[str, Any]] = []
        base_alt = strip_html(new_name).strip()
        if not base_alt:
            return image_alts

        for idx, image in enumerate(images, start=1):
            image_id = image.get("id")
            if not image_id:
                continue
            alt = base_alt if idx == 1 else f"{base_alt} - фото {idx}"
            image_alts.append({"id": image_id, "alt": alt})
        return image_alts

    def _build_fallback_faq_items(self, new_name: str, attributes: List[Dict[str, Any]]) -> List[Dict[str, str]]:
        attr_text = self._build_attributes_prompt_text(attributes).replace("\n", " ").strip()
        attr_text = re.sub(r"\s+", " ", attr_text)
        if len(attr_text) > 200:
            attr_text = attr_text[:200].rsplit(" ", 1)[0] + "..."

        faq = [
            {
                "question": f"Для каких задач подходит {new_name}?",
                "answer": "Оборудование рассчитано на профессиональное использование на кухнях HoReCa.",
            },
            {
                "question": f"Какие ключевые характеристики важно проверить у {new_name}?",
                "answer": attr_text or "Проверьте габариты, материал, подключение и рабочие параметры под вашу зону установки.",
            },
        ]
        return faq

    def _build_faq_html_block(self, faq_items: List[Dict[str, str]]) -> str:
        if not faq_items:
            return ""
        rows = []
        for item in faq_items[:4]:
            question = escape(strip_html(str(item.get("question", "")).strip()))
            answer = escape(strip_html(str(item.get("answer", "")).strip()))
            if not question or not answer:
                continue
            rows.append(
                "<li>"
                f"<strong>Вопрос:</strong> {question}<br>"
                f"<strong>Ответ:</strong> {answer}"
                "</li>"
            )

        if not rows:
            return ""

        return (
            "<h3>FAQ</h3>\n"
            "<ul>\n"
            + "\n".join(rows)
            + "\n</ul>"
        )

    def _append_faq_block_to_description(self, description: str, faq_items: List[Dict[str, str]]) -> str:
        faq_block = self._build_faq_html_block(faq_items)
        if not faq_block:
            return description
        if "<h3>FAQ</h3>" in description:
            return description
        return f"{description}\n\n{faq_block}".strip()

    def _slugify(self, text: str) -> str:
        translit = {
            "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z",
            "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
            "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
            "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
        }
        source = strip_html(text).lower().strip()
        lat = "".join(translit.get(ch, ch) for ch in source)
        slug = re.sub(r"[^a-z0-9]+", "-", lat).strip("-")
        slug = re.sub(r"-{2,}", "-", slug)
        return slug[:180] or "product"

    def _ensure_unique_slug(
        self,
        base_slug: str,
        product_id: int,
        current_slug: str,
        existing_slugs: set[str],
        used_slugs: set[str]
    ) -> str:
        candidate = base_slug
        idx = 1
        while (
            candidate in used_slugs
            or (candidate in existing_slugs and candidate != current_slug)
        ):
            idx += 1
            candidate = f"{base_slug}-{product_id}-{idx}"
        used_slugs.add(candidate)
        return candidate

    def _ensure_unique_text(
        self,
        text: str,
        used_values: set[str],
        suffix: str,
        max_len: int
    ) -> str:
        candidate = text.strip()
        key = candidate.lower()
        if key not in used_values:
            used_values.add(key)
            return candidate

        with_suffix = f"{candidate} {suffix}".strip()
        if len(with_suffix) > max_len:
            with_suffix = with_suffix[:max_len].rsplit(" ", 1)[0].strip()
        key = with_suffix.lower()

        # Защита от редких повторов после тримминга.
        if key in used_values:
            with_suffix = f"{with_suffix}-{len(used_values) + 1}"[:max_len].strip()
            key = with_suffix.lower()

        used_values.add(key)
        return with_suffix

    def _normalize_seo_title_length(
        self,
        title: str,
        product_name: str,
        sku: str,
        product_id: int,
        min_len: int = 40,
        max_len: int = 80,
    ) -> str:
        normalized_title = strip_html(title).strip()
        name_title = strip_html(product_name).strip()
        id_part = f"Арт.{sku}" if sku else f"ID{product_id}"

        def trim_to_max(text: str, limit: int) -> str:
            if len(text) <= limit:
                return text
            trimmed = text[:limit].rstrip()
            if " " in trimmed:
                trimmed = trimmed.rsplit(" ", 1)[0].rstrip()
            return trimmed

        # Собираем детерминированный title из ключевых частей, чтобы гарантировать минимум длины.
        parts: List[str] = []
        if normalized_title:
            parts.append(normalized_title)
        if name_title and name_title.lower() not in normalized_title.lower():
            parts.append(name_title)
        if id_part:
            parts.append(id_part)

        dedup_parts: List[str] = []
        for part in parts:
            key = part.lower()
            if key not in [p.lower() for p in dedup_parts]:
                dedup_parts.append(part)

        candidate = " | ".join(dedup_parts).strip(" |")
        if not candidate:
            candidate = f"{name_title} | {id_part}".strip(" |")

        candidate = trim_to_max(candidate, max_len)
        if len(candidate) < min_len:
            tail = "для профессиональной кухни"
            candidate_with_tail = f"{candidate} | {tail}".strip(" |")
            candidate = trim_to_max(candidate_with_tail, max_len)

        if len(candidate) < min_len:
            needed = min_len - len(candidate)
            padding = " оборудование"
            while needed > 0 and len(candidate) < max_len:
                chunk = padding[: min(len(padding), max_len - len(candidate))]
                candidate = f"{candidate}{chunk}"
                needed = min_len - len(candidate)

        return candidate.strip()

    def _apply_uniqueness_rules(
        self,
        seo_data: Dict[str, Any],
        product_id: int,
        sku: str,
        current_slug: str,
        existing_slugs: set[str],
        used_slugs: set[str],
        used_titles: set[str],
        used_descriptions: set[str],
    ) -> Dict[str, Any]:
        suffix = f"Арт.{sku}" if sku else f"ID{product_id}"

        slug = self._slugify(seo_data["new_name"])
        seo_data["new_slug"] = self._ensure_unique_slug(
            base_slug=slug,
            product_id=product_id,
            current_slug=current_slug,
            existing_slugs=existing_slugs,
            used_slugs=used_slugs,
        )

        seo_data["new_seo_title"] = self._ensure_unique_text(
            text=self._normalize_seo_title_length(
                title=seo_data["new_seo_title"],
                product_name=seo_data["new_name"],
                sku=sku,
                product_id=product_id,
                min_len=40,
                max_len=80,
            ),
            used_values=used_titles,
            suffix=f"| {suffix}",
            max_len=80,
        )
        seo_data["new_seo_description"] = self._ensure_unique_text(
            text=seo_data["new_seo_description"],
            used_values=used_descriptions,
            suffix=suffix,
            max_len=200,
        )

        return seo_data

    def _validate_seo_data(self, seo_data: Dict[str, Any]):
        checks = [
            ("new_name", 10, 150),
            ("new_description", 300, 4000),
            ("new_short_description", 80, 500),
            ("new_seo_title", 40, 80),
            ("new_seo_description", 100, 220),
            ("new_slug", 3, 200),
        ]
        for field, min_len, max_len in checks:
            value = strip_html(str(seo_data.get(field, "")).strip())
            if not value:
                raise ValueError(f"Validation failed: empty field {field}")
            if not (min_len <= len(value) <= max_len):
                raise ValueError(
                    f"Validation failed: {field} length {len(value)} outside [{min_len}, {max_len}]"
                )
            if "```" in value:
                raise ValueError(f"Validation failed: markdown fence in {field}")

        combined_text = " ".join(
            strip_html(str(seo_data.get(k, "")).lower())
            for k in ("new_name", "new_description", "new_short_description", "new_seo_title", "new_seo_description")
        )
        combined_text = re.sub(r"\s+", " ", combined_text).strip()
        # Технический термин "цена деления" не считаем рекламным словом.
        combined_text = re.sub(r"\bцена\s+(поверочного\s+)?делени[яе]\b", "", combined_text)

        for word in BANNED_WORDS:
            if re.search(rf"\b{re.escape(word.lower())}\b", combined_text):
                raise ValueError(f"Validation failed: banned word detected: {word}")

    def _sanitize_banned_words_text(self, text: str) -> str:
        cleaned = text
        for word in BANNED_WORDS:
            replacement = BANNED_WORD_REPLACEMENTS.get(word, "")
            cleaned = re.sub(
                rf"\b{re.escape(word)}\b",
                replacement,
                cleaned,
                flags=re.IGNORECASE,
            )
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
        return cleaned

    def _sanitize_banned_words_in_seo_data(self, seo_data: Dict[str, Any]) -> Dict[str, Any]:
        sanitized = dict(seo_data)
        for field in ("new_name", "new_description", "new_short_description", "new_seo_title", "new_seo_description"):
            sanitized[field] = self._sanitize_banned_words_text(str(sanitized.get(field, "")))
        return sanitized

    def _tokenize_name(self, name: str) -> set[str]:
        tokens = re.findall(r"[a-zA-Zа-яА-Я0-9]{3,}", name.lower())
        stop = {"для", "или", "под", "без", "with", "the", "and"}
        return {t for t in tokens if t not in stop}

    def _assign_related_products(
        self,
        export_products: List[Dict[str, Any]],
        catalog_candidates: List[Dict[str, Any]],
    ):
        candidate_map: Dict[int, Dict[str, Any]] = {}
        for item in catalog_candidates:
            pid = item.get("id")
            if isinstance(pid, int):
                candidate_map[pid] = item

        for product in export_products:
            pid = product.get("product_id")
            if not isinstance(pid, int):
                continue

            product_cats = set(product.get("_category_ids", []))
            product_tokens = self._tokenize_name(product.get("name", ""))
            scored: List[tuple[int, int]] = []

            for cand_id, cand in candidate_map.items():
                if cand_id == pid:
                    continue
                cand_cats = set(cand.get("category_ids", []))
                cand_tokens = self._tokenize_name(cand.get("name", ""))

                cat_overlap = len(product_cats & cand_cats)
                token_overlap = len(product_tokens & cand_tokens)
                score = cat_overlap * 5 + token_overlap
                if score > 0:
                    scored.append((score, cand_id))

            scored.sort(key=lambda x: x[0], reverse=True)
            related_ids = [cand_id for _, cand_id in scored[:8]]
            product["related_products"] = {
                "upsell_ids": related_ids[:4],
                "cross_sell_ids": related_ids[4:8],
            }

    def _parse_int_env(self, env_name: str) -> Optional[int]:
        """Парсит целое число из переменной окружения."""
        value = os.getenv(env_name)
        if value and value.strip():
            try:
                return int(value)
            except ValueError:
                logger.warning(f"Invalid integer value for {env_name}: {value}")
        return None

    def run(self):
        logger.info(
            f"Starting SEO export. Target new products: {self.target_products}, "
            f"Fetch page size: {self.fetch_page_size}, Max scan pages: {self.max_scan_pages}, "
            f"Output: {self.export_file}"
        )
        logger.info(f"Filters: category_id={self.category_id}, status={self.product_status}, modified_after={self.modified_after}")
        logger.info(f"Include attributes: {self.include_attributes}")

        export_data = {
            "generated_at": datetime.now().isoformat(),
            "total_products": 0,
            "products": []
        }
        used_slugs: set[str] = set()
        used_titles: set[str] = set()
        used_descriptions: set[str] = set()
        existing_slugs: set[str] = set()
        catalog_candidates: List[Dict[str, Any]] = []

        page = 1
        while self.stats["processed"] < self.target_products and page <= self.max_scan_pages:
            try:
                products = self.woo_client.get_products(
                    page=page,
                    per_page=self.fetch_page_size,
                    category=self.category_id,
                    status=self.product_status,
                    modified_after=self.modified_after
                )
            except Exception as e:
                logger.error(f"Fatal error fetching products: {e}")
                break

            if not products:
                logger.info("No more products found. Finished.")
                break

            logger.info(f"Processing Woo page {page}, found {len(products)} products")
            
            # Показываем статистику из SQLite
            db_stats = self.state_manager.get_stats()
            logger.info(f"SQLite: {db_stats.get('Completed', 0)} товаров уже обработано ранее")

            for product in products:
                if self.stats["processed"] >= self.target_products:
                    break

                prod_id = product["id"]
                name = product.get("name", "")
                desc_html = product.get("description", "")
                desc_plain = strip_html(desc_html)
                sku = product.get("sku", "")
                permalink = product.get("permalink", "")
                attributes = product.get("attributes", [])
                images = product.get("images", [])
                category_ids = [c.get("id") for c in product.get("categories", []) if c.get("id")]
                current_slug = str(product.get("slug", "")).strip()
                if current_slug:
                    existing_slugs.add(current_slug)
                catalog_candidates.append({
                    "id": prod_id,
                    "name": name,
                    "category_ids": category_ids,
                })
                
                # Проверяем, был ли товар уже обработан
                if self.state_manager.is_processed(prod_id):
                    logger.info(f"Skipping product {prod_id} ({name[:30]}...) - already processed")
                    self.stats["skipped"] += 1
                    continue

                # Собираем атрибуты для LLM
                attributes_text = self._build_attributes_prompt_text(attributes) if self.include_attributes else ""

                try:
                    seo_data: Optional[Dict[str, Any]] = None
                    faq_items: List[Dict[str, str]] = []

                    for attempt in range(1, BANNED_WORD_RETRY_ATTEMPTS + 2):
                        seo_data = self.llm_processor.generate_seo_data(name, desc_plain, attributes_text)
                        attempt_used_slugs = set(used_slugs)
                        attempt_used_titles = set(used_titles)
                        attempt_used_descriptions = set(used_descriptions)

                        seo_data = self._apply_uniqueness_rules(
                            seo_data=seo_data,
                            product_id=prod_id,
                            sku=sku,
                            current_slug=current_slug,
                            existing_slugs=existing_slugs,
                            used_slugs=attempt_used_slugs,
                            used_titles=attempt_used_titles,
                            used_descriptions=attempt_used_descriptions,
                        )

                        faq_items = seo_data.get("faq_items", [])
                        if not faq_items:
                            faq_items = self._build_fallback_faq_items(seo_data["new_name"], attributes)

                        seo_data["new_description"] = self._append_attributes_block_to_description(
                            seo_data["new_description"],
                            attributes
                        )
                        seo_data["new_description"] = self._append_faq_block_to_description(
                            seo_data["new_description"],
                            faq_items,
                        )

                        try:
                            self._validate_seo_data(seo_data)
                        except ValueError as validation_error:
                            is_banned_word_error = "banned word detected" in str(validation_error).lower()
                            if is_banned_word_error and attempt <= BANNED_WORD_RETRY_ATTEMPTS:
                                logger.warning(
                                    f"Product {prod_id}: banned word validation failed on attempt {attempt}. "
                                    f"Regenerating SEO data."
                                )
                                continue
                            if is_banned_word_error:
                                logger.warning(
                                    f"Product {prod_id}: banned word persisted after retries. "
                                    f"Applying deterministic sanitization."
                                )
                                seo_data = self._sanitize_banned_words_in_seo_data(seo_data)
                                self._validate_seo_data(seo_data)
                            else:
                                raise

                        used_slugs.update(attempt_used_slugs)
                        used_titles.update(attempt_used_titles)
                        used_descriptions.update(attempt_used_descriptions)
                        break

                    if seo_data is None:
                        raise RuntimeError(f"SEO generation failed unexpectedly for product {prod_id}")

                    image_alts = self._build_image_alts(images, seo_data["new_name"])
                    identity = self._extract_product_identity(product)
                    self.state_manager.mark_processed(prod_id, "Completed")

                    export_data["products"].append({
                        "product_id": prod_id,
                        "sku": sku,
                        "name": name,
                        "permalink": permalink,
                        "original_description": desc_plain[:500] + "..." if len(desc_plain) > 500 else desc_plain,
                        "seo": seo_data,
                        "faq_items": faq_items,
                        "image_alts": image_alts,
                        "product_identity": identity,
                        "related_products": {"upsell_ids": [], "cross_sell_ids": []},
                        "_category_ids": category_ids,
                        "approved": True  # По умолчанию готово к применению
                    })

                    self.stats["processed"] += 1
                    logger.info(f"✓ Product {prod_id} ({name[:30]}...) - generated")

                except Exception as e:
                    import traceback
                    logger.error(f"✗ Error processing product {prod_id}: {e}")
                    logger.error(f"Traceback: {traceback.format_exc()}")
                    self.state_manager.mark_processed(prod_id, "Failed", str(e))
                    export_data["products"].append({
                        "product_id": prod_id,
                        "sku": sku,
                        "name": name,
                        "error": str(e),
                        "approved": False
                    })
                    self.stats["failed"] += 1

                # Rate limit safety
                time.sleep(self.request_delay)

            page += 1

        if self.stats["processed"] >= self.target_products:
            logger.info(f"Target reached: {self.target_products} new products processed.")
        elif page > self.max_scan_pages:
            logger.warning(
                f"Scan limit reached ({self.max_scan_pages} pages). "
                f"Processed {self.stats['processed']} new products."
            )

        self._assign_related_products(export_data["products"], catalog_candidates)
        for item in export_data["products"]:
            item.pop("_category_ids", None)

        export_data["total_products"] = len(export_data["products"])
        export_data["stats"] = self.stats
        
        # Показываем итоговую статистику
        db_stats = self.state_manager.get_stats()
        logger.info(f"SQLite stats: {db_stats}")

        # Сохранение в JSON
        with open(self.export_file, "w", encoding="utf-8") as f:
            json.dump(export_data, f, ensure_ascii=False, indent=2)

        logger.info(f"Export complete. Saved to {self.export_file}")
        logger.info(f"Stats: processed={self.stats['processed']}, failed={self.stats['failed']}")
        logger.info(f"\n{'='*60}")
        logger.info(f"В файле {self.export_file} новые товары отмечены как \"approved\": true")
        logger.info("Экспорт подготовлен для автоматической отправки на сайт.")
        logger.info(f"{'='*60}")

        return export_data


if __name__ == "__main__":
    try:
        exporter = SeoExporter()
        export_data = exporter.run()

        approved_count = sum(1 for item in export_data.get("products", []) if item.get("approved") is True)
        if approved_count == 0:
            logger.warning("Нет товаров с approved=true. Импорт пропущен.")
            logger.info("Обработано успешно: 0 товаров.")
            sys.exit(0)

        logger.info(f"Автоматический импорт: найдено {approved_count} товаров для отправки.")
        from send_seo import SeoImporter

        importer = SeoImporter()
        import_stats = importer.run() or {}
        applied_count = int(import_stats.get("applied", 0))
        logger.info(f"Обработано успешно: {applied_count} товаров.")
    except Exception as e:
        logger.error(f"Application failed: {e}")
        sys.exit(1)
