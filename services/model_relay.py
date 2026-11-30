from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, Field

from services.llm import Answer, ModelFailure

Turn = tuple[Literal["assistant", "user"], Annotated[str, Field(max_length=4000)]]


class Query(BaseModel):
    text: str = Field(min_length=1, max_length=3000)
    history: list[Turn] = Field(max_length=24)
    projects: list[Annotated[str, Field(max_length=80)]] = Field(max_length=3)


class Result(BaseModel):
    answer: Answer | None = None
    error: str | None = None


class ModelRelay:
    def __init__(self, settings):
        self.url = str(settings.model_relay_url).rstrip("/") + "/api/inference"
        self.timeout = settings.model_timeout
        self.headers = {
            "Authorization": "Bearer " + settings.model_relay_secret.get_secret_value()
        }

    async def answer(self, history, text, projects):
        job = Query(history=history, text=text, projects=[p.id for p in projects])
        try:
            async with httpx.AsyncClient(
                trust_env=False, timeout=self.timeout
            ) as client:
                response = await client.post(
                    self.url, headers=self.headers, json=job.model_dump(mode="json")
                )
            response.raise_for_status()
            result = Result.model_validate_json(response.content)
        except httpx.TimeoutException as exc:
            raise ModelFailure("timeout") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ModelFailure("offline") from exc
        if not result.answer:
            raise ModelFailure(result.error or "empty")
        return result.answer
