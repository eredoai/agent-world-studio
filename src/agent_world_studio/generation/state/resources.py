"""Separate limits for model requests, provider sessions and control replays."""

import asyncio
from collections.abc import Callable

from ...config import ScenarioSettings
from ...llm.client import ResponseT, StructuredGenerator
from ...models import ModelSettings


class LimitedGenerator:
    def __init__(self, generator: StructuredGenerator, limit: int):
        self._generator = generator
        self._slots = asyncio.Semaphore(limit)

    async def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[ResponseT],
        settings: ModelSettings,
        validation_context: object | None = None,
    ) -> ResponseT:
        async with self._slots:
            return await self._generator.generate(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_model=response_model,
                settings=settings,
                validation_context=validation_context,
            )


class ScenarioResources:
    def __init__(self, settings: ScenarioSettings):
        self.providers = asyncio.Semaphore(
            settings.max_provider_concurrency or settings.max_concurrency
        )
        self.replays = asyncio.Semaphore(
            settings.max_replay_concurrency or settings.max_concurrency
        )

    async def provider[T](self, work: Callable[[], T]) -> T:
        # Open, use and close each session on the same thread as its SQLite connection.
        async with self.providers:
            return await asyncio.to_thread(work)

    async def replay[T](self, work: Callable[[], T]) -> T:
        async with self.replays:
            return await self.provider(work)
