# FILE: src/integrations/openrouter_gateway.py
# VERSION: 1.0.0
# START_MODULE_CONTRACT
# PURPOSE: Generate SEO payloads from OpenRouter-compatible LLM models.
# SCOPE: Build prompts, request JSON responses, apply fallback models, normalize data.
# INPUTS: product name, description, optional attributes text.
# OUTPUTS: normalized SEO dictionary with required keys and FAQ list.
# DEPENDS: M-CONFIG, M-LOGGING, openai SDK, tenacity.
# LINKS: M-LLM, M-EXPORT.
# END_MODULE_CONTRACT
#
# START_MODULE_MAP
# OpenRouterGateway - LLM adapter with JSON parsing and fallback strategy.
# generate_seo_data - main SEO generation API.
# try_fallback_models - iterate configured models until one succeeds.
# END_MODULE_MAP
#
# START_CHANGE_SUMMARY
# LAST_CHANGE: v1.0.0 - initial GRACE module implementation.
# END_CHANGE_SUMMARY

from __future__ import annotations

import json
from typing import Any

from openai import APIConnectionError, APIError, APITimeoutError, OpenAI, RateLimitError
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from src.common.logging_setup import build_logger
from src.config.config_provider import Config, REQUIRED_BASE_KEYS, load_config

REQUIRED_KEYS = {"new_name", "new_description", "new_seo_title", "new_seo_description"}


def _is_retryable_llm_exception(exc: Exception) -> bool:
    if isinstance(exc, (APITimeoutError, APIConnectionError, RateLimitError)):
        return True
    if isinstance(exc, APIError):
        code = getattr(exc, "status_code", None)
        return code is None or code in {429, 500, 502, 503, 504}
    if isinstance(exc, (json.JSONDecodeError, ValueError)):
        return True
    return False


class OpenRouterGateway:
    # START_CONTRACT: OpenRouterGateway.__init__
    # PURPOSE: Initialize OpenRouter client and prompt template.
    # INPUTS: optional config, prompt_file, logger.
    # OUTPUTS: ready gateway instance.
    # SIDE_EFFECTS: reads prompt file and env values.
    # LINKS: M-LLM.
    # END_CONTRACT: OpenRouterGateway.__init__
    def __init__(
        self,
        config: Config | None = None,
        prompt_file: str | None = None,
        logger=None,
    ):
        # START_BLOCK_RESOLVE_DEPENDENCIES
        required = (*REQUIRED_BASE_KEYS, "OPENROUTER_API_KEY")
        self.config = config or load_config(required_keys=required)
        if not self.config.openrouter_api_key:
            raise ValueError("OPENROUTER_API_KEY is required for LLM generation")
        self.logger = logger or build_logger("grace.llm", "llm_gateway.log")
        # END_BLOCK_RESOLVE_DEPENDENCIES

        # START_BLOCK_INIT_CLIENT
        self.client = OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=self.config.openrouter_api_key,
        )
        models = [self.config.llm_model, *self.config.llm_fallback_models]
        self.models: list[str] = []
        for model in models:
            model_name = str(model).strip()
            if model_name and model_name not in self.models:
                self.models.append(model_name)
        self.active_model = self.models[0] if self.models else "google/gemini-3-flash-preview"
        self.timeout = self.config.llm_timeout
        prompt_path = prompt_file or self.config.prompt_file
        self.prompt_template = self._load_prompt(prompt_path)
        # END_BLOCK_INIT_CLIENT

    def _load_prompt(self, prompt_file: str) -> str:
        try:
            with open(prompt_file, "r", encoding="utf-8") as handle:
                return handle.read()
        except FileNotFoundError:
            self.logger.warning(
                "[OpenRouterGateway][_load_prompt][LOAD_PROMPT] Prompt file %s not found, using default",
                prompt_file,
            )
            return (
                "Act as an SEO copywriter. Return valid JSON with keys "
                "new_name,new_description,new_short_description,new_seo_title,new_seo_description,faq_items. "
                "Name: {name}\nDescription: {description}\nAttributes: {attributes}"
            )

    # START_CONTRACT: try_fallback_models
    # PURPOSE: Attempt request payload across configured models until success.
    # INPUTS: request_payload dictionary.
    # OUTPUTS: successful completion response object.
    # SIDE_EFFECTS: network requests to OpenRouter API.
    # LINKS: M-LLM.
    # END_CONTRACT: try_fallback_models
    def try_fallback_models(self, request_payload: dict[str, Any]):
        # START_BLOCK_ITERATE_MODELS
        last_error: Exception | None = None
        for model in self.models:
            payload = dict(request_payload)
            payload["model"] = model
            try:
                response = self.client.chat.completions.create(**payload)
                self.active_model = model
                return response
            except APIError as exc:
                if "response_format" in str(exc).lower():
                    payload.pop("response_format", None)
                    try:
                        response = self.client.chat.completions.create(**payload)
                        self.active_model = model
                        return response
                    except Exception as inner_exc:  # pragma: no cover
                        last_error = inner_exc
                        continue
                if "user location is not supported for the api use" in str(exc).lower():
                    last_error = exc
                    continue
                raise
            except Exception as exc:  # pragma: no cover
                last_error = exc
                continue
        # END_BLOCK_ITERATE_MODELS
        if last_error:
            raise last_error
        raise RuntimeError("No model could satisfy request")

    def tryFallbackModels(self, request_payload: dict[str, Any]):
        """Compatibility alias for development-plan export name."""
        return self.try_fallback_models(request_payload)

    # START_CONTRACT: generate_seo_data
    # PURPOSE: Generate normalized SEO payload from model response.
    # INPUTS: name, description, attributes.
    # OUTPUTS: SEO dictionary with required and optional normalized keys.
    # SIDE_EFFECTS: network requests and logging.
    # LINKS: M-LLM, M-EXPORT.
    # END_CONTRACT: generate_seo_data
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=4, max=20),
        retry=retry_if_exception(_is_retryable_llm_exception),
        reraise=True,
    )
    def generate_seo_data(self, name: str, description: str, attributes: str = "") -> dict[str, Any]:
        # START_BLOCK_RENDER_PROMPT
        prompt = (
            self.prompt_template.replace("{name}", name)
            .replace("{description}", description)
            .replace("{attributes}", attributes)
        )
        request_payload = {
            "model": self.active_model,
            "messages": [
                {"role": "system", "content": "You are a JSON-only API. Return only valid JSON object."},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.3,
            "timeout": self.timeout,
            "response_format": {"type": "json_object"},
        }
        # END_BLOCK_RENDER_PROMPT

        # START_BLOCK_REQUEST_MODEL
        response = self.try_fallback_models(request_payload)
        if not response.choices or not response.choices[0].message.content:
            raise ValueError("Empty response from LLM")
        raw_content = response.choices[0].message.content
        # END_BLOCK_REQUEST_MODEL

        # START_BLOCK_PARSE_AND_NORMALIZE
        cleaned = self._extract_json_object(raw_content)
        parsed = json.loads(cleaned)
        if not isinstance(parsed, dict):
            raise ValueError("LLM response is not a JSON object")
        missing = REQUIRED_KEYS - set(parsed.keys())
        if missing:
            missing_keys = ", ".join(sorted(missing))
            raise ValueError(f"LLM missing required keys: {missing_keys}")

        normalized: dict[str, Any] = {}
        for key in REQUIRED_KEYS:
            value = str(parsed.get(key, "")).strip()
            if not value:
                raise ValueError(f"Empty required value for {key}")
            normalized[key] = value
        short = str(parsed.get("new_short_description") or normalized["new_description"]).strip()
        normalized["new_short_description"] = self._normalize_short_description(short)
        normalized["faq_items"] = self._normalize_faq_items(parsed.get("faq_items", []))
        # END_BLOCK_PARSE_AND_NORMALIZE
        return normalized

    def generateSeoData(self, name: str, description: str, attributes: str = "") -> dict[str, Any]:
        """Compatibility alias for development-plan export name."""
        return self.generate_seo_data(name=name, description=description, attributes=attributes)

    def _extract_json_object(self, text: str) -> str:
        cleaned = text.strip()
        while cleaned.startswith("```"):
            first_newline = cleaned.find("\n")
            cleaned = cleaned[first_newline + 1 :] if first_newline != -1 else cleaned[3:]
            cleaned = cleaned.strip()
        while cleaned.endswith("```"):
            cleaned = cleaned[:-3].strip()
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            return cleaned[start : end + 1]
        return cleaned

    def _normalize_short_description(self, text: str, max_len: int = 320) -> str:
        if len(text) <= max_len:
            return text
        compact = text[:max_len].rsplit(" ", 1)[0].strip()
        return f"{compact}..."

    def _normalize_faq_items(self, faq_items: Any) -> list[dict[str, str]]:
        normalized: list[dict[str, str]] = []
        if not isinstance(faq_items, list):
            return normalized
        for item in faq_items:
            if not isinstance(item, dict):
                continue
            question = str(item.get("question", "")).strip()
            answer = str(item.get("answer", "")).strip()
            if question and answer:
                normalized.append({"question": question, "answer": answer})
        return normalized[:4]
