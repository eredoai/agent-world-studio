"""Generate validated model output from an OpenAI-compatible endpoint."""

import os
from typing import Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from ..models import ModelSettings

ResponseT = TypeVar("ResponseT", bound=BaseModel)
_MAX_REPAIRS = 2
_REQUEST_TIMEOUT = httpx.Timeout(60.0)


class GenerationError(ValueError):
    """A model request could not produce a valid structured response."""


class InvalidModelResponse(GenerationError):
    """The endpoint returned content that failed validation after bounded repair."""


class StructuredGenerator(Protocol):
    async def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[ResponseT],
        settings: ModelSettings,
        validation_context: object | None = None,
    ) -> ResponseT: ...


class OpenAICompatibleGenerator:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[ResponseT],
        settings: ModelSettings,
        validation_context: object | None = None,
    ) -> ResponseT:
        api_key = os.environ.get(settings.api_key_env)
        if not api_key or not api_key.strip():
            raise GenerationError(
                f"Set {settings.api_key_env} before requesting model generation"
            )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        repairs_remaining = _MAX_REPAIRS
        while True:
            content = await self._complete(settings, api_key, messages)
            try:
                return response_model.model_validate_json(
                    content, context=validation_context
                )
            except ValidationError as error:
                issues = error.errors(
                    include_input=False, include_context=False, include_url=False
                )
                repair_details = "\n".join(
                    f"{'.'.join(map(str, item['loc'])) or 'response'}: {item['msg']}"
                    for item in issues
                )
                if repairs_remaining == 0:
                    raise InvalidModelResponse(
                        f"Model {settings.model!r} returned invalid {response_model.__name__} "
                        f"after {_MAX_REPAIRS + 1} attempts.\n{repair_details}"
                    ) from None

                messages.extend(
                    [
                        {"role": "assistant", "content": content},
                        {
                            "role": "user",
                            "content": "Return a corrected JSON object. Fix these validation errors:\n"
                            + repair_details,
                        },
                    ]
                )
                repairs_remaining -= 1

    async def _complete(
        self, settings: ModelSettings, api_key: str, messages: list[dict[str, str]]
    ) -> str:
        endpoint = f"{str(settings.base_url).rstrip('/')}/chat/completions"
        try:
            response = await self._client.post(
                endpoint,
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": settings.model,
                    "temperature": settings.temperature,
                    "response_format": {"type": "json_object"},
                    "messages": messages,
                },
                timeout=_REQUEST_TIMEOUT,
                follow_redirects=False,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            raise GenerationError(
                f"Model endpoint returned HTTP {error.response.status_code}"
            ) from None
        except httpx.RequestError as error:
            raise GenerationError(
                f"Could not reach model endpoint ({type(error).__name__})"
            ) from None

        try:
            message = response.json()["choices"][0]["message"]
        except (ValueError, TypeError, KeyError, IndexError):
            raise GenerationError(
                "Model endpoint returned an invalid chat completion"
            ) from None
        if isinstance(message, dict):
            if message.get("refusal"):
                raise GenerationError("Model refused the generation request")
            if isinstance(content := message.get("content"), str):
                return content
        raise GenerationError("Model endpoint returned no text content")
