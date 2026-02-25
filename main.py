# <MODULE_MAP ref="CONT_002, CONT_003, CONT_004, CONT_005, CONT_006">
# DevelopmentPlan: .grace/DevelopmentPlan.xml

import os
import time
import json
import sqlite3
import logging
import re
from typing import Dict, Any, List, Optional
from html import unescape, escape
from logging.handlers import RotatingFileHandler

from dotenv import load_dotenv
from openai import OpenAI, APIError, APIConnectionError, APITimeoutError, RateLimitError
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception
import requests
from bs4 import BeautifulSoup

# Load environment variables
load_dotenv()

# Configure logging with rotation
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

log_handler = RotatingFileHandler(
    "seo_updater.log",
    maxBytes=5 * 1024 * 1024,  # 5 MB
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
    # <FUNCTION_CONTRACT> Actor: System -> Action: Initialize SQLite DB -> Goal: Persist state to prevent double processing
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

    def get_or_mark_processing(self, product_id: int) -> bool:
        """
        Атомарно проверяет и помечает товар как обрабатываемый.
        Возвращает True, если товар уже обработан (Completed), False иначе.
        """
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT status FROM processed_products WHERE product_id = ?', (product_id,))
            row = cursor.fetchone()
            if row and row[0] == 'Completed':
                return True  # уже обработан
            
            # Помечаем как Processing (или обновляем статус)
            conn.execute('''
                INSERT INTO processed_products (product_id, status, error_message, processed_at)
                VALUES (?, 'Processing', '', CURRENT_TIMESTAMP)
                ON CONFLICT(product_id) DO UPDATE SET
                    status='Processing',
                    error_message='',
                    processed_at=CURRENT_TIMESTAMP
            ''', (product_id,))
            return False

    def mark_status(self, product_id: int, status: str, error_message: str = ""):
        # <LOG_ANCHOR id="STATE_UPDATE">
        logger.info(f"Setting status {status} for product {product_id}")
        with sqlite3.connect(self.db_path) as conn:
            conn.execute('''
                INSERT INTO processed_products (product_id, status, error_message, processed_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(product_id) DO UPDATE SET
                    status=excluded.status,
                    error_message=excluded.error_message,
                    processed_at=CURRENT_TIMESTAMP
            ''', (product_id, status, error_message))


class WooCommerceClient:
    # <FUNCTION_CONTRACT> Actor: System -> Action: Interface with Woo API -> Goal: Fetch and update products
    def __init__(self):
        url = os.getenv("WOO_URL")
        key = os.getenv("WOO_KEY")
        secret = os.getenv("WOO_SECRET")
        if not all([url, key, secret]):
            raise ValueError("[CONT_ERR_001] WooCommerce credentials missing in .env")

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

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception(is_retryable_http_exception),
        reraise=True
    )
    def get_products(self, page: int = 1, per_page: int = FETCH_PAGE_SIZE, category: Optional[int] = None, status: str = "publish", modified_after: Optional[str] = None) -> List[Dict[Any, Any]]:
        # <LOG_ANCHOR id="WOO_FETCH_PRODUCTS">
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
            logger.error(f"[CONT_ERR_002] Failed to fetch products: {response.text}")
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
        # <LOG_ANCHOR id="WOO_UPDATE_PRODUCT">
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
            logger.error(f"[CONT_ERR_003] Failed to update product {product_id}: {response.text}")
            if response.status_code in RETRYABLE_HTTP_STATUS:
                raise requests.exceptions.HTTPError(
                    f"Retryable HTTP status {response.status_code}",
                    response=response
                )
            raise NonRetryableAPIError(f"Non-retryable Woo status {response.status_code}: {response.text[:500]}")
        return response.json()


class LLMProcessor:
    # <FUNCTION_CONTRACT> Actor: System -> Action: Send to OpenRouter -> Goal: Generate SEO metadata strictly in JSON
    REQUIRED_KEYS = {"new_name", "new_description", "new_seo_title", "new_seo_description"}
    OPTIONAL_KEYS = {"new_short_description", "faq_items"}

    def __init__(self, prompt_file: str = "seo_prompt.txt"):
        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key:
            raise ValueError("[CONT_ERR_004] OPENROUTER_API_KEY missing in .env")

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
        
        # Загрузка промта из файла
        self.prompt_template = self._load_prompt(prompt_file)

    def _load_prompt(self, prompt_file: str) -> str:
        """Загружает шаблон промта из файла."""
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
        """Очищает Markdown-обёртки от JSON-ответа LLM."""
        text = text.strip()
        # Удаляем ```json или ``` в начале
        while text.startswith("```"):
            first_newline = text.find("\n")
            if first_newline == -1:
                text = text[3:]
            else:
                text = text[first_newline + 1:]
            text = text.strip()
        # Удаляем ``` в конце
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
        # <LOG_ANCHOR id="LLM_GENERATE_SEO">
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

        # Проверка на пустой ответ
        if not response.choices or not response.choices[0].message.content:
            logger.error("[CONT_ERR_005] LLM returned empty response")
            raise ValueError("Empty response from LLM")

        raw_content = response.choices[0].message.content
        cleaned_json = self._extract_json_object(raw_content)

        try:
            parsed = json.loads(cleaned_json)
        except json.JSONDecodeError as e:
            logger.error(f"[CONT_ERR_005] LLM returned invalid JSON: {raw_content}")
            raise ValueError("Invalid JSON from LLM") from e

        if not isinstance(parsed, dict):
            raise ValueError("LLM response is not a JSON object")

        # Валидация обязательных ключей
        missing_keys = self.REQUIRED_KEYS - set(parsed.keys())
        if missing_keys:
            logger.error(f"[CONT_ERR_005] LLM missing required keys: {missing_keys}")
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


class SeoUpdaterPipeline:
    # <FUNCTION_CONTRACT> Actor: User/Cron -> Action: Run Pipeline -> Goal: Process products iteratively
    def __init__(self):
        self.state_manager = StateManager()
        self.woo_client = WooCommerceClient()
        self.llm_processor = LLMProcessor(prompt_file=os.getenv("PROMPT_FILE", "seo_prompt.txt"))
        self.dry_run = os.getenv("DRY_RUN", "True").lower() == "true"
        self.category_id = self._parse_int_env("CATEGORY_ID")
        self.modified_after = os.getenv("MODIFIED_AFTER")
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
        
        # Статистика
        self.stats = {"processed": 0, "skipped": 0, "failed": 0}

    def _parse_int_env(self, env_name: str) -> Optional[int]:
        """Парсит целое число из переменной окружения."""
        value = os.getenv(env_name)
        if value and value.strip():
            try:
                return int(value)
            except ValueError:
                logger.warning(f"Invalid integer value for {env_name}: {value}")
        return None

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
        return {"brand": brand.strip(), "gtin": gtin.strip(), "mpn": mpn.strip()}

    def _build_fallback_faq_items(self, new_name: str, attributes: List[Dict[str, Any]]) -> List[Dict[str, str]]:
        attr_text = self._build_attributes_prompt_text(attributes).replace("\n", " ").strip()
        attr_text = re.sub(r"\s+", " ", attr_text)
        if len(attr_text) > 200:
            attr_text = attr_text[:200].rsplit(" ", 1)[0] + "..."
        return [
            {
                "question": f"Для каких задач подходит {new_name}?",
                "answer": "Оборудование рассчитано на профессиональное использование на кухнях HoReCa.",
            },
            {
                "question": f"Какие ключевые характеристики важно проверить у {new_name}?",
                "answer": attr_text or "Проверьте габариты, материал, подключение и рабочие параметры под вашу зону установки.",
            },
        ]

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
        if key in used_values:
            with_suffix = f"{with_suffix}-{len(used_values) + 1}"[:max_len].strip()
            key = with_suffix.lower()
        used_values.add(key)
        return with_suffix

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
            text=seo_data["new_seo_title"],
            used_values=used_titles,
            suffix=f"| {suffix}",
            max_len=70,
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

    def _tokenize_name(self, name: str) -> set[str]:
        tokens = re.findall(r"[a-zA-Zа-яА-Я0-9]{3,}", name.lower())
        stop = {"для", "или", "под", "без", "with", "the", "and"}
        return {t for t in tokens if t not in stop}

    def _suggest_related_products(
        self,
        product_id: int,
        product_name: str,
        category_ids: List[int],
        catalog_candidates: List[Dict[str, Any]]
    ) -> Dict[str, List[int]]:
        current_cats = set(category_ids)
        current_tokens = self._tokenize_name(product_name)
        scored: List[tuple[int, int]] = []
        for cand in catalog_candidates:
            cid = cand.get("id")
            if cid == product_id:
                continue
            cand_cats = set(cand.get("category_ids", []))
            cand_tokens = self._tokenize_name(cand.get("name", ""))
            score = len(current_cats & cand_cats) * 5 + len(current_tokens & cand_tokens)
            if score > 0:
                scored.append((score, int(cid)))
        scored.sort(key=lambda x: x[0], reverse=True)
        ids = [cid for _, cid in scored[:8]]
        return {"upsell_ids": ids[:4], "cross_sell_ids": ids[4:8]}

    def run(self):
        logger.info(
            f"Starting pipeline. Dry Run: {self.dry_run}, "
            f"Target new products: {self.target_products}, Fetch page size: {self.fetch_page_size}, "
            f"Max scan pages: {self.max_scan_pages}"
        )
        logger.info(f"Filters: category_id={self.category_id}, status={self.product_status}, modified_after={self.modified_after}")
        logger.info(f"Include attributes: {self.include_attributes}")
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
                logger.error(f"[CONT_ERR_006] Fatal error fetching products: {e}")
                break

            if not products:
                logger.info("No more products found. Finished.")
                break

            logger.info(f"Processing Woo page {page}, found {len(products)} products")

            for product in products:
                if self.stats["processed"] >= self.target_products:
                    break

                prod_id = product["id"]
                name = product.get("name", "")
                desc_html = product.get("description", "")
                sku = str(product.get("sku", "")).strip()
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
                # Очищаем HTML из описания
                desc_plain = strip_html(desc_html)
                
                # Собираем атрибуты для LLM
                attributes_text = self._build_attributes_prompt_text(attributes) if self.include_attributes else ""

                # Атомарная проверка и блокировка
                if self.state_manager.get_or_mark_processing(prod_id):
                    logger.info(f"Skipping product {prod_id}, already processed.")
                    self.stats["skipped"] += 1
                    continue

                try:
                    seo_data = self.llm_processor.generate_seo_data(name, desc_plain, attributes_text)
                    seo_data = self._apply_uniqueness_rules(
                        seo_data=seo_data,
                        product_id=prod_id,
                        sku=sku,
                        current_slug=current_slug,
                        existing_slugs=existing_slugs,
                        used_slugs=used_slugs,
                        used_titles=used_titles,
                        used_descriptions=used_descriptions,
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
                    self._validate_seo_data(seo_data)
                    image_alts = self._build_image_alts(images, seo_data["new_name"])
                    product_identity = self._extract_product_identity(product)
                    related_products = self._suggest_related_products(
                        product_id=prod_id,
                        product_name=name,
                        category_ids=category_ids,
                        catalog_candidates=catalog_candidates,
                    )

                    if self.dry_run:
                        logger.info(f"[DRY RUN] Generated for {prod_id}: {seo_data}")
                        self.state_manager.mark_status(prod_id, "Completed")
                    else:
                        self.woo_client.update_product_seo(
                            prod_id,
                            seo_data,
                            image_alts=image_alts,
                            product_identity=product_identity,
                            related_products=related_products,
                        )
                        self.state_manager.mark_status(prod_id, "Completed")
                    
                    self.stats["processed"] += 1

                except Exception as e:
                    logger.error(f"[CONT_ERR_007] Error processing product {prod_id}: {e}")
                    self.state_manager.mark_status(prod_id, "Failed", str(e))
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

        logger.info(f"Pipeline finished. Stats: processed={self.stats['processed']}, skipped={self.stats['skipped']}, failed={self.stats['failed']}")


if __name__ == "__main__":
    try:
        pipeline = SeoUpdaterPipeline()
        pipeline.run()
    except Exception as e:
        logger.error(f"[CONT_ERR_008] Application failed to start: {e}")
