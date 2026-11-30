import asyncio
import re
from typing import Literal

import httpx
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_ollama import ChatOllama
from ollama import ResponseError
from pydantic import BaseModel, Field, ValidationError

from services.catalog import Catalog
from services.consultation import design_notes, echoes_question, repeated_answer


class Answer(BaseModel):
    kind: Literal["advice", "portfolio", "profile", "contact", "handoff"]
    text: str = Field(min_length=1, max_length=2000)
    projects: list[str] = Field(max_length=2)


class ModelFailure(Exception):
    pass


def reply_kinds(text):
    # A portfolio card in the context can otherwise make small models classify
    # a customer's order as a request to browse the portfolio.
    kinds = ["advice"]
    for kind, pattern in (
        (
            "portfolio",
            r"пример\w* (?:работ|проект)|портфолио|готовые работы|похож\w* проект|делал павел",
        ),
        ("profile", r"услуги павла|специализация павла|о себе|о павле|об авторе"),
        (
            "contact",
            r"(?:контакты|почта|телефон) павла|(?:написать|позвонить) павлу|как найти павла",
        ),
        (
            "handoff",
            r"свяжи\w* меня с павлом|(?:переда\w*|отправ\w*) (?:это |сообщение )?павлу",
        ),
    ):
        if re.search(pattern, text, re.IGNORECASE):
            kinds.append(kind)
    return kinds


SYSTEM_PROMPT = """Вы — менеджер Павла Царана. Клиент хочет заказать у Павла сайт, бота или автоматизацию.
Дайте решение для последней реплики. Начните с конкретного действия в проекте клиента:
что человек выбирает или вводит и что происходит дальше. Учтите уже принятые и исправленные решения.
Если нужен вопрос, спросите одну недостающую деталь после ответа. При смене задачи обсуждайте новую.
Пишите по-русски на «вы», в 1–3 коротких предложениях. Цену и сроки согласует Павел.
Ссылки и контакты показывает приложение. Описывайте будущую работу как предложение."""

ROUTING_PROMPT = """Сведения о готовых работах берите только из карточек. Для обсуждения задачи выбирайте advice. Только по запросу примеров — portfolio, сведений
о Павле — profile, его контактов — contact, передачи сообщения Павлу — handoff.
В projects укажите ID подходящих карточек или []. В text пишите только для клиента."""


class AssistantModel:
    def __init__(self, settings):
        self.timeout = settings.model_timeout
        self.limit = settings.context_tokens
        headers = {}
        if settings.ollama_api_key:
            headers["Authorization"] = (
                f"Bearer {settings.ollama_api_key.get_secret_value()}"
            )
        self.client = ChatOllama(
            base_url=str(settings.ollama_url).rstrip("/"),
            model=settings.ollama_model,
            temperature=0.2,
            seed=42,
            num_ctx=self.limit,
            num_predict=200,
            reasoning=False,
            client_kwargs={
                "timeout": self.timeout,
                "trust_env": False,
                "headers": headers,
            },
        )
        self.capacity = asyncio.Semaphore(2)

    async def answer(self, history, text, projects):
        instructions = SYSTEM_PROMPT
        kinds = reply_kinds(text)
        schema = None
        if projects or len(kinds) > 1:
            schema = Answer.model_json_schema()
            schema["properties"]["kind"]["enum"] = kinds
            project_ids = schema["properties"]["projects"]
            if projects:
                project_ids["items"]["enum"] = [p.id for p in projects]
            else:
                project_ids["maxItems"] = 0
            instructions += (
                "\n" + ROUTING_PROMPT + "\nКарточки: " + Catalog.context(projects)
            )
        if notes := design_notes(text, history):
            instructions += (
                "\nИспользуйте в ответе подходящие к вопросу детали: " + notes
            )
        # Conservative character budget for Russian; leave space for template and output.
        available = max(0, (self.limit - 850) * 2 - len(instructions))
        current = text[:available]
        remaining = available - len(current)
        messages = []
        for role, value in reversed(history):
            if len(value) + 24 > remaining:
                break
            remaining -= len(value) + 24
            messages.append(
                (HumanMessage if role == "user" else AIMessage)(content=value)
            )
        prompt = [
            SystemMessage(content=instructions),
            *reversed(messages),
            HumanMessage(content=current),
        ]
        try:
            async with asyncio.timeout(self.timeout):
                async with self.capacity:
                    try:
                        answer = await self.generate(prompt, schema)
                    except ModelFailure as exc:
                        if str(exc) != "format":
                            raise
                    else:
                        if answer.kind != "advice" or not (
                            repeated_answer(answer.text, history)
                            or echoes_question(answer.text, current)
                        ):
                            return answer
                    prompt[0] = SystemMessage(
                        content=instructions
                        + (
                            "\nПереформулируйте ответ. Дайте один конкретный шаг по последнему "
                            "сообщению, без ссылок, кода и встречных вопросов."
                        )
                    )
                    return await self.generate(prompt, schema)
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ModelFailure("timeout") from exc
        except (ResponseError, httpx.HTTPStatusError) as exc:
            status = (
                exc.status_code
                if isinstance(exc, ResponseError)
                else exc.response.status_code
            )
            raise ModelFailure(
                {401: "auth", 403: "auth", 429: "limit"}.get(status, "offline")
            ) from exc
        except (httpx.TransportError, ConnectionError, OSError) as exc:
            raise ModelFailure("offline") from exc
        except (ValueError, ValidationError, TypeError) as exc:
            raise ModelFailure("format") from exc

    async def generate(self, prompt, schema):
        result = await self.client.ainvoke(prompt, format=schema, stream=False)
        if result.response_metadata.get("done_reason") == "length":
            raise ModelFailure("timeout")
        if not result.content:
            raise ModelFailure("empty")
        try:
            answer = (
                Answer.model_validate_json(result.content)
                if schema
                else Answer(kind="advice", text=result.content, projects=[])
            )
        except ValidationError as exc:
            raise ModelFailure("format") from exc
        if not answer.text.strip():
            raise ModelFailure("empty")
        if answer.kind == "advice" and re.search(
            r"(?:https?://|www\.|<think>|\A\s*[{`]|\b[\w-]+\.(?:ru|com|org|net|io|dev|рф|me)\b)",
            answer.text,
            re.IGNORECASE,
        ):
            raise ModelFailure("format")
        return answer
