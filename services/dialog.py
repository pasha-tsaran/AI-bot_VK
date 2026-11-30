import asyncio
import logging
import re
from uuid import uuid4
from weakref import WeakValueDictionary

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from database.store import Conversation, Lead, Message, Receipt, now
from models.chat import Channel, Link, Reply
from services.consultation import (
    NEW_BRIEF,
    books_occupied_slot,
    changes_storefront,
    continue_brief,
    conversation_history,
    design_notes,
    echoes_question,
    focused_history,
    only_asks_for_features,
    practical_reply,
    repeated_answer,
)
from services.llm import ModelFailure
from services.sales import (
    CONTACTS,
    DISCUSS,
    EMAIL,
    FEEDBACK,
    PROFILE,
    PROJECTS,
    SKILLS,
    TELEGRAM,
    WELCOME,
    navigation,
)

log = logging.getLogger(__name__)
LEAD_SENT = "Заявка сохранена. Направил письмо Павлу."
LEAD_FAILED = "Заявку не получилось сохранить. Попробуйте позже"
LEAD_UNCONFIRMED = "Ваше сообщение сохранено, но подтверждение доставки не пришло. Вы можете написать Павлу напрямую."
PRIVATE = "Закрытые проекты"
YES = "Да, согласен"
NO = "Отказаться"
USE_BRIEF = "Всё верно"
EDIT_BRIEF = "Изменить текст"
LETTER_LIMIT = 3000
CONSENT = "Можно передать Павлу ваше сообщение и контакт, чтобы он с вами связался?"
PRICE = re.compile(
    r"сколько.{0,35}(?:стои|обойд|бер[её]|денег|времени)|поч[её]м|за сколько|успе[ею]|"
    r"(?:каки[ехем]|како[йевя]|какая|назовите|подскажите|уточнить|ориентир|что по|скажите)"
    r".{0,18}(?:цен|стоимост|срок|бюджет)|(?:цен[ау]|стоимость|сроки) (?:работ|разработки|проекта)|"
    r"когда (?:будет готов|сможете)|^(?:по )?(?:цен[аыу]|стоимость|срок[иам]*|бюджет|расценки)\W*$",
    re.IGNORECASE,
)
INTENT = re.compile(
    r"^(?:/lead|обсудить (?:заказ|проект))\W*$|"
    r"\b(?:оставить|оставлю|отправить|передать) (?:вам |павлу |свой |свою )*(?:заявку|отклик|отзыв|сообщение|обратную связь)\b|"
    r"^(?:заявка|отклик|отзыв|обратная связь|откликнуться)\W*$|"
    r"(?:хочу|хотим|готов[аы]?|давайте).{0,40}(?:обсудить|заказать)|переда(?:й|йте).{0,25}павлу",
    re.IGNORECASE,
)
CONTACT = re.compile(
    r"(?:@[\w]{4,32}|[\w.+-]+@[\w.-]+\.[a-zа-я]{2,}|\+?\d[\d ()-]{7,20}\d|(?:https?://)?(?:t\.me|vk\.(?:com|ru))/[\w.]+)",
    re.IGNORECASE,
)
# Model decisions belong to the structured response, never to client-facing copy.
INTERNAL_REFERENCE = re.compile(
    r"\b(?:id|kind|projects|идентификатор\w*)\b|"
    r"(?:подходит|соответству\w*|сопостав\w*|выбира\w*|выбра\w*).{0,32}карточк|"
    r"карточк\w* (?:из (?:портфолио|каталога проектов)|проекта|с (?:номером|кодом))|"
    r"верн(?:уть|ите) (?:json|список id)",
    re.IGNORECASE,
)


def client_advice(text):
    sentences = re.split(r"(?<=[.!?…])\s+|\n+", text.strip())
    return " ".join(
        part
        for part in sentences
        if not INTERNAL_REFERENCE.search(part)
        and not CONTACT.search(part)
        and not re.match(r"^(?:павел|паша)\s*,", part, re.IGNORECASE)
    )


def normalized(text):
    return " ".join(re.findall(r"[\w]+", text.casefold().replace("ё", "е")))


def confirms(text):
    words = set(normalized(text).split())
    affirmative = {
        "да",
        "согласен",
        "согласна",
        "верно",
        "правильно",
        "подтверждаю",
        "передай",
        "передайте",
        "передавай",
        "передавайте",
        "отправь",
        "отправьте",
        "отправляй",
        "отправляйте",
        "ок",
        "окей",
    }
    return bool(words & affirmative) and words <= affirmative | {
        "все",
        "так",
        "это",
        "можно",
        "павлу",
        "пожалуйста",
        "заявку",
        "письмо",
        "текст",
        "описание",
        "задачу",
    }


def letter_line(text):
    line = CONTACT.sub("", text.replace("[контакт скрыт]", "")).strip()
    key = normalized(line)
    if (
        len(key) < 3
        or confirms(key)
        or (navigation(line) and not NEW_BRIEF.search(line))
        or key
        in {
            "привет",
            "здравствуйте",
            "добрый день",
            "спасибо",
            "нет",
            "обсудить заказ",
            "обсудить проект",
            "оставить заявку",
            "изменить текст",
            "посмотреть проекты",
            "отказаться",
            "все верно",
        }
        or line.startswith("/")
    ):
        return ""
    if request := INTENT.search(line):
        suffix = line[request.end() :].strip()
        if not suffix.strip(" .!?") and not NEW_BRIEF.search(line):
            return ""
        if detail := re.match(r"[:.!?—-]\s*(.+)", suffix, re.DOTALL):
            return detail[1].strip()
    return line


def preview(brief):
    return Reply(
        text=f"Такое письмо передать Павлу?\n\n{brief}",
        actions=[USE_BRIEF, EDIT_BRIEF, NO],
    )


class Dialog:
    def __init__(self, store, catalog, model, deliver, contact_url, project_links=()):
        self.store, self.catalog, self.model = store, catalog, model
        self.deliver, self.contact_url = deliver, contact_url
        self.locks = WeakValueDictionary()
        self.project_links = list(project_links)

    def welcome(self):
        return Reply(
            text=WELCOME,
            links=self.project_links,
            actions=[SKILLS, PROJECTS, CONTACTS, FEEDBACK],
        )

    def contact_reply(self):
        return Reply(
            text=f"Напишите Павлу в Telegram или на почту {EMAIL}. Можно также оставить сообщение здесь.",
            links=[
                Link(label="Написать Павлу в Telegram", url=TELEGRAM),
                Link(label="Контакты на сайте", url=self.contact_url),
            ],
            actions=[FEEDBACK],
        )

    def profile_reply(self):
        return Reply(
            text=PROFILE,
            links=self.project_links,
            actions=[PROJECTS, CONTACTS, FEEDBACK],
        )

    async def receive(self, channel: Channel, user: str, event: str, text: str):
        lock = self.locks.setdefault((channel, user), asyncio.Lock())
        async with lock, self.store.session() as db:
            key = (channel, user, event)
            receipt = await db.get(Receipt, key)
            if receipt:
                return Reply.model_validate(receipt.reply)
            conv = await db.scalar(
                select(Conversation).where(
                    Conversation.channel == channel, Conversation.user_id == user
                )
            )
            if not conv:
                conv = Conversation(channel=channel, user_id=user)
                db.add(conv)
                await db.commit()
            history = list(
                reversed(
                    (
                        await db.execute(
                            select(Message.role, Message.text)
                            .where(
                                Message.session_id == conv.session_id,
                                Message.for_model.is_(True),
                            )
                            .order_by(Message.id.desc())
                            .limit(24)
                        )
                    ).all()
                )
            )
            text = text.strip()
            if (
                conv.stage == "consent"
                and not confirms(text)
                and (
                    navigation(text)
                    or NEW_BRIEF.search(text)
                    or ("?" in text and not self.order_requested(text))
                )
            ):
                conv.stage, conv.brief, conv.consent_at = "chat", "", None
            starting_order = conv.stage == "chat" and self.order_requested(text)
            if starting_order:
                conv.brief = await self.order_brief(db, conv, text)
            elif (
                conv.stage in ("consent", "brief", "contact")
                and conv.brief
                and not letter_line(conv.brief)
            ):
                # Repair drafts saved by older releases before they can be sent.
                conv.brief = await self.order_brief(db, conv, "")
                if conv.stage == "contact":
                    conv.stage = "brief"
            await db.commit()  # No open read transaction during network calls.
            reply, include, lead = await self.step(conv, history, text)
            user_msg = self.message(
                conv,
                "user",
                CONTACT.sub("[контакт скрыт]", text) if include else text,
                include,
            )
            bot_msg = self.message(conv, "assistant", reply.text, include, reply)
            record = Receipt(
                channel=channel,
                user_id=user,
                event_id=event,
                reply=reply.model_dump(mode="json"),
            )
            db.add_all([user_msg, bot_msg, record])
            if lead:
                db.add(lead)
            try:
                await db.commit()
            except SQLAlchemyError:
                if not lead:
                    raise
                await db.rollback()
                log.error("Не удалось записать заявку")
                return Reply(text=LEAD_FAILED)
            if lead:
                try:
                    await self.deliver(lead)
                except Exception as exc:  # noqa: BLE001 - preserve a durable receipt even on unknown delivery failures.
                    # A transport timeout may follow a successful send. Never replay automatically.
                    log.warning(
                        "Доставка заявки %s не подтверждена (%s)",
                        lead.id,
                        type(exc).__name__,
                    )
                    lead.status = "unconfirmed"
                    reply = Reply(
                        text=LEAD_UNCONFIRMED, links=self.contact_reply().links
                    )
                else:
                    lead.status = "sent"
                    reply = Reply(text=LEAD_SENT)
                bot_msg.text, bot_msg.presentation = (
                    reply.text,
                    reply.model_dump(mode="json"),
                )
                record.reply = bot_msg.presentation
                try:
                    await db.commit()
                except SQLAlchemyError:
                    await db.rollback()
                    log.error("Не удалось сохранить результат доставки заявки")
                    return Reply(
                        text=LEAD_UNCONFIRMED, links=self.contact_reply().links
                    )
            return reply

    @staticmethod
    def order_requested(text):
        return not navigation(text) and (
            INTENT.search(text)
            or PRICE.search(text)
            or (confirms(text) and re.search(r"переда|отправ", text, re.IGNORECASE))
        )

    @staticmethod
    async def order_brief(db, conv, current):
        # The LLM has a short context window. Build the letter from this customer's
        # own messages since their previous order, including the opening request.
        line = letter_line(current)
        if NEW_BRIEF.search(current) or re.search(
            r"\bотзыв\b|\b(?:отклик|сообщение)\s*:", current, re.IGNORECASE
        ):
            return line if len(line) <= LETTER_LIMIT else ""
        last_order = (
            select(func.max(Lead.created_at))
            .where(Lead.conversation_id == conv.id, Lead.session_id == conv.session_id)
            .scalar_subquery()
        )
        statement = (
            select(Message.text)
            .where(
                Message.session_id == conv.session_id,
                Message.role == "user",
                Message.for_model.is_(True),
                Message.at >= func.coalesce(last_order, ""),
            )
            .order_by(Message.id.desc())
        )
        lines = (
            [line]
            if line
            and (
                not PRICE.search(current)
                or re.search(
                    r"сайт|магазин|лендинг|бот|приложение|систему|каталог|crm",
                    current,
                    re.IGNORECASE,
                )
            )
            else []
        )
        size = sum(map(len, lines))
        result = await db.stream_scalars(statement.execution_options(yield_per=64))
        try:
            async for raw in result:
                if (line := letter_line(raw)) and (not lines or line != lines[-1]):
                    size += len(line) + bool(lines)
                    if size > LETTER_LIMIT:
                        return ""
                    lines.append(line)
                if NEW_BRIEF.search(raw):
                    break
        finally:
            await result.close()
        brief = "\n".join(reversed(lines))
        return brief if len(brief) <= LETTER_LIMIT else ""

    @staticmethod
    def message(conv, role, text, include, reply=None):
        return Message(
            channel=conv.channel,
            user_id=conv.user_id,
            session_id=conv.session_id,
            role=role,
            text=text,
            for_model=include,
            presentation=reply.model_dump(mode="json") if reply else None,
        )

    async def transcript(self, channel, user):
        async with self.store.session() as db:
            stmt = (
                select(Message)
                .join(Conversation, Conversation.session_id == Message.session_id)
                .where(Conversation.channel == channel, Conversation.user_id == user)
                .order_by(Message.id.desc())
                .limit(50)
            )
            rows = reversed((await db.scalars(stmt)).all())
            return [
                dict(
                    role=m.role,
                    **(m.presentation or {"text": m.text, "links": [], "actions": []}),
                )
                for m in rows
            ]

    async def step(self, conv, history, text):
        key = text.lower().strip(" .!?")
        if key in ("/start", "/reset", "новый диалог"):
            conv.session_id, conv.stage, conv.brief, conv.consent_at = (
                uuid4().hex,
                "chat",
                "",
                None,
            )
            return (
                self.welcome(),
                False,
                None,
            )
        if conv.stage != "chat":
            return self.lead_step(conv, text, key)
        route = navigation(text)
        if route == "contact":
            return self.contact_reply(), True, None
        if route == "profile":
            return self.profile_reply(), True, None
        page = re.fullmatch(r"ещё проекты · (\d{1,2})", key)
        if (
            page
            or route == "projects"
            or key
            in (
                "/projects",
                PROJECTS.lower(),
                "проекты",
                "покажи проекты",
                "покажи портфолио",
                "проекты на github",
                "github",
                PRIVATE.lower(),
                "покажи закрытые проекты",
                "/private",
            )
        ):
            return (
                self.catalog.listing(
                    private=("закрыт" in key or key == "/private"),
                    page=int(page[1]) if page else 1,
                ),
                False,
                None,
            )
        if self.order_requested(text):
            conv.stage = "consent"
            prefix = (
                "Цены и сроки Павел обсуждает лично. " if PRICE.search(text) else ""
            )
            return Reply(text=prefix + CONSENT, actions=[YES, NO]), False, None
        if key in ("привет", "здравствуйте", "добрый день"):
            return (
                self.welcome(),
                False,
                None,
            )
        current = CONTACT.sub("[контакт скрыт]", text)
        history = conversation_history(current, history)
        # Retrieval is scoped to the current project. The model also needs earlier
        # turns when the visitor restates a brief, corrects it or refers back to it.
        topic = focused_history(current, history)
        if examples := self.catalog.browse(current):
            return self.project_reply(examples), True, None
        candidates = self.catalog.candidates(current, topic)
        fact_question = re.search(
            r"расскажи|покажи|на ч[её]м|написан|сделан|реализован|использовал|какой там стек|какие там технолог|что умеет|ссылк|репозитор|исходник|демо|github",
            key,
        )
        if fact_question:
            if candidates and self.catalog.named(current):
                return self.project_reply(candidates, question=key), True, None
            if re.fullmatch(
                r"(?:а )?(?:на ч[её]м (?:он[аи]? |это )?(?:сделан[аы]?|написан[аы]?)|(?:дай|пришли|покажи) (?:на него |на него же )?ссылку|что (?:он|она) умеет)",
                key,
            ):
                last_answer = next(
                    (s for role, s in reversed(history) if role == "assistant"), ""
                )
                refs = self.catalog.named(last_answer)
                if len(refs) == 1:
                    return self.project_reply(refs, question=key), True, None
        try:
            answer = await self.model.answer(history, current, candidates)
        except ModelFailure as exc:
            log.info("Ответ модели недоступен: %s", exc.args[0])
            selected = self.catalog.selected(candidates, current, [])
            suggestion = practical_reply(current, topic) or design_notes(
                current, history
            )
            if suggestion and not repeated_answer(suggestion, history):
                return self.advice_reply(suggestion, selected), True, None
            if selected:
                example = self.project_reply(selected)
                if not repeated_answer(example.text, history):
                    return example, True, None
            return (
                Reply(
                    text="Сейчас у меня не получается ответить на этот вопрос. Можно попробовать позже или написать Павлу напрямую.",
                    links=[Link(label="Связаться с Павлом", url=self.contact_url)],
                    actions=[DISCUSS, PROJECTS],
                ),
                True,
                None,
            )
        if answer.kind == "profile":
            return self.profile_reply(), True, None
        if answer.kind == "contact":
            return self.contact_reply(), True, None
        if answer.kind == "handoff":
            return (
                Reply(
                    text="Могу передать Павлу ваше сообщение. Нажмите «Оставить отклик», чтобы проверить текст и оставить контакт.",
                    actions=[FEEDBACK],
                ),
                True,
                None,
            )
        selected = self.catalog.selected(candidates, current, answer.projects)
        if answer.kind == "portfolio":
            return self.project_reply(selected), True, None
        response = client_advice(answer.text)
        notes = design_notes(current, history)
        if (
            not response
            or not self.catalog.advice_fits(response, current, selected)
            or changes_storefront(response, current, history)
            or (notes and books_occupied_slot(response))
            or only_asks_for_features(response, notes)
        ):
            if selected:
                return self.project_reply(selected), True, None
            response = (
                notes
                or practical_reply(current, topic)
                or continue_brief(current, topic)
            )
        if repeated_answer(response, history) or echoes_question(response, current):
            response = (
                notes
                if notes and not repeated_answer(notes, history)
                else continue_brief(current, history)
            )
        return self.advice_reply(response, selected), True, None

    def advice_reply(self, response, selected):
        if selected:
            response += "\n\nИз портфолио Павла:\n" + "\n".join(
                self.catalog.facts(p) for p in selected
            )
        links = [link for p in selected for link in self.catalog.links(p)]
        return Reply(text=response, links=links, actions=[DISCUSS])

    def project_reply(self, projects, question=""):
        facts = [self.catalog.facts(p) for p in projects]
        if len(projects) == 1 and re.search(
            r"на ч[её]м|стек|технолог|написан", question
        ):
            stack = projects[0].technologies
            facts.append(
                "В проекте используются " + ", ".join(stack) + "."
                if stack
                else "Павел может уточнить технические детали лично."
            )
        return Reply(
            text="\n\n".join(facts) or "Похожего примера в каталоге Павла пока нет.",
            links=[link for p in projects for link in self.catalog.links(p)],
            actions=[DISCUSS],
        )

    def lead_step(self, conv, text, key):
        if key in (
            NO.lower(),
            "нет",
            "отмена",
            "/cancel",
            "не согласен",
            "не согласна",
        ) or re.match(
            r"^(?:нет\W+)?не (?:передавай|отправляй|отправляйте|передавайте)\b", key
        ):
            conv.stage, conv.brief, conv.consent_at = "chat", "", None
            return (
                Reply(text="Заявка отменена. Можем продолжить обсуждение здесь."),
                False,
                None,
            )
        if conv.stage == "consent":
            if not confirms(text):
                return Reply(text=CONSENT, actions=[YES, NO]), False, None
            conv.consent_at, conv.stage = now(), "brief"
            if conv.brief:
                return preview(conv.brief), False, None
            return (
                Reply(
                    text="Коротко напишите, что хотите передать Павлу.", actions=[NO]
                ),
                False,
                None,
            )
        if (
            conv.stage in ("brief", "edit_brief", "contact")
            and key == EDIT_BRIEF.lower()
        ):
            conv.stage = "edit_brief"
            return (
                Reply(text="Напишите новый текст письма Павлу целиком.", actions=[NO]),
                False,
                None,
            )
        if conv.stage in ("brief", "edit_brief"):
            if conv.stage == "brief" and conv.brief:
                if not confirms(text):
                    return preview(conv.brief), False, None
            else:
                line = letter_line(text)
                if not line or len(line) > LETTER_LIMIT:
                    return (
                        Reply(text="Напишите сам текст сообщения Павлу.", actions=[NO]),
                        False,
                        None,
                    )
                conv.brief = line
            if conv.stage == "edit_brief":
                conv.stage = "brief"
                return preview(conv.brief), False, None
            conv.stage = "contact"
            return (
                Reply(
                    text=f"Письмо Павлу\n\n{conv.brief}\n\nКуда вам ответить? Укажите @username, почту, телефон или ссылку на профиль VK.",
                    actions=[EDIT_BRIEF, NO],
                ),
                False,
                None,
            )
        match = CONTACT.search(text)
        if not match:
            return (
                Reply(
                    text="Укажите один контакт для ответа, например имя в Telegram с @ или почту.",
                    actions=[NO],
                ),
                False,
                None,
            )
        if not conv.consent_at or not conv.brief:
            conv.stage = "consent"
            return Reply(text=CONSENT, actions=[YES, NO]), False, None
        lead = Lead(
            conversation_id=conv.id,
            session_id=conv.session_id,
            channel=conv.channel,
            task=conv.brief,
            contact=match.group(),
            consent_at=conv.consent_at,
        )
        conv.stage, conv.brief, conv.consent_at = "chat", "", None
        return (
            Reply(text=LEAD_UNCONFIRMED, links=self.contact_reply().links),
            False,
            lead,
        )
