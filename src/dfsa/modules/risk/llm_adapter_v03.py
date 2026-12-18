"""FactChat LLM adapter for DFSA Module C."""

import http.client
import json
import os

from dataclasses import dataclass, field
from pydantic import ValidationError

from .llm_contracts_v03 import (
    LLMRequest,
    LLMResponse,
)


FACTCHAT_HOST = "factchat-cloud.mindlogic.ai"
FACTCHAT_ENDPOINT = "/v1/gateway/chat/completions/"
DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_TIMEOUT = 30
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class LLMAdapterError(RuntimeError):
    pass


class LLMConfigurationError(LLMAdapterError):
    pass


class LLMAuthenticationError(LLMAdapterError):
    pass


class LLMTimeoutError(LLMAdapterError):
    pass


class LLMRequestError(LLMAdapterError):
    pass


class LLMResponseError(LLMAdapterError):
    pass


@dataclass(frozen=True)
class FactChatConfig:

    api_key: str = field(repr=False)
    model: str = DEFAULT_MODEL
    timeout: int = DEFAULT_TIMEOUT
    max_tokens: int = 8192 

    def __post_init__(self):

        if not self.api_key.strip():
            raise LLMConfigurationError(
                "FactChat API key is missing."
            )

        if not self.model.strip():
            raise LLMConfigurationError(
                "FactChat model is missing."
            )

        if not 1 <= self.timeout <= 120:
            raise LLMConfigurationError(
                "Invalid LLM timeout."
            )

        if not 1 <= self.max_tokens <= 16384:
            raise LLMConfigurationError(
                "Invalid LLM token limit."
            )

    @classmethod
    def from_env(cls):

        return cls(
            api_key=os.getenv(
                "DFSA_C_FACTCHAT_API_KEY", ""
            ),
            model=os.getenv(
                "DFSA_C_FACTCHAT_MODEL",
                DEFAULT_MODEL,
            ),
        )


class FactChatAdapter:

    def __init__(self, config: FactChatConfig):
        self.config = config

    @classmethod
    def from_env(cls):
        return cls(FactChatConfig.from_env())

    def _post(self, payload: dict) -> dict:

        connection = http.client.HTTPSConnection(
            FACTCHAT_HOST,
            timeout=self.config.timeout,
        )

        try:

            connection.request(
                "POST",
                FACTCHAT_ENDPOINT,
                body=json.dumps(
                    payload,
                    ensure_ascii=False,
                ).encode("utf-8"),
                headers={
                    "Authorization": (
                        f"Bearer {self.config.api_key}"
                    ),
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )

            response = connection.getresponse()

            if response.status in (401, 403):
                raise LLMAuthenticationError(
                    "FactChat authentication failed."
                )

            if response.status != 200:
                raise LLMRequestError(
                    f"FactChat returned HTTP "
                    f"{response.status}."
                )

            raw = response.read(
                MAX_RESPONSE_BYTES + 1
            )

            if len(raw) > MAX_RESPONSE_BYTES:
                raise LLMResponseError(
                    "FactChat response exceeds size limit."
                )

            try:
                result = json.loads(raw)

            except (ValueError, UnicodeError):
                raise LLMResponseError(
                    "FactChat returned invalid JSON."
                ) from None

            if not isinstance(result, dict):
                raise LLMResponseError(
                    "Invalid FactChat response structure."
                )

            return result

        except TimeoutError:
            raise LLMTimeoutError(
                "FactChat request timed out."
            ) from None

        except (
            OSError,
            http.client.HTTPException,
        ):
            raise LLMRequestError(
                "FactChat connection failed."
            ) from None

        finally:
            connection.close()

    def generate(
        self,
        request: LLMRequest,
        system_prompt: str,
    ) -> LLMResponse:

        if not system_prompt.strip():
            raise LLMConfigurationError(
                "System prompt is missing."
            )

        payload = {
            "model": self.config.model,
            "messages": [
                {
                    "role": "system",
                    "content": system_prompt,
                },
                {
                    "role": "user",
                    "content": request.model_dump_json(),
                },
            ],
            "max_tokens": self.config.max_tokens,
            "stream": False,
        }

        result = self._post(payload)

        try:

            choice = result["choices"][0]

            if choice.get("finish_reason") != "stop":
                raise LLMResponseError(
                    "LLM generation did not complete normally."
                )

            content = choice["message"]["content"]

        except (
            KeyError,
            IndexError,
            TypeError,
            AttributeError,
        ):
            raise LLMResponseError(
                "Missing LLM response content."
            ) from None

        if not isinstance(content, str):
            raise LLMResponseError(
                "LLM response must contain text."
            )

        if not content.strip():
            raise LLMResponseError(
                "LLM response is empty."
            )

        try:
            return LLMResponse.model_validate_json(
                content
            )

        except ValidationError:
            raise LLMResponseError(
                "LLM response violates the output contract."
            ) from None
