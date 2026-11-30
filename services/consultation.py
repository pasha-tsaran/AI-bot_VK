import re
from difflib import SequenceMatcher

from services.catalog import family, tokens
from services.sales import PROFILE, navigation

COURSE = re.compile(
    r"\b(?:обучени|по английск|изучени\w* английск|курсы?\b|курса\b|школ[ауы]|урок|преподавател|репетитор)"
)
ESTATE = re.compile(r"\bнедвижимост")
SIMPLER = re.compile(
    r"\b(?:не (?:совсем )?(?:понял[аи]?|понимаю|понятно)|поясни(?:те)?|(?:объясни(?:те)?|скажи(?:те)?) (?:по)?проще|что (?:вы |ты )?(?:имеете|имеешь) в виду)\b"
)
COUNT = re.compile(
    r"\b(\d{1,2}|две|два|три|четыре|пять)\s+(?:отдельн\w* )?(?:страниц|раздел|блок)"
)
NUMBERS = {"две": 2, "два": 2, "три": 3, "четыре": 4, "пять": 5}
PAGES = [
    "Главная",
    "Программа курса",
    "Преподаватели",
    "Запись на урок",
    "Отзывы учеников",
]
NEW_BRIEF = re.compile(
    r"\b(?:нуж(?:ен|на|но|ны)|хоч[уеи]\w*|хотим|сделать|создать|заказать)\s+"
    r"(?:(?:сделать|создать|заказать|нов\w+|небольш\w+|интернет|телеграм|чат|веб|многостраничный)\W+){0,3}"
    r"(?:сайт|магазин|лендинг|лэндинг|бот|crm|срм|админк|сервис|приложени|каталог|помощник|ии.агент)\b",
    re.IGNORECASE,
)
RETAIL = re.compile(
    r"интернет[ -]магазин|\bмагазин|\bпродаж[аиу]\b|\bпродавать\b|\bвитрин"
)
SIZES = re.compile(r"кроссов|обув|одежд|плать|футболк|кед[ыао]")
TOPIC_SWITCH = re.compile(
    r"\b(?:друг(?:ая|ой|ую) (?:задач|проект|тем)|новая задача|а теперь|вместо этого)",
    re.IGNORECASE,
)


def conversation_history(text, history):
    start, previous = 0, None
    for i, (role, turn) in enumerate([*history, ("user", text)]):
        if role != "user":
            continue
        brief = NEW_BRIEF.search(turn)
        if not brief:
            continue
        kind = family(tokens(brief[0]))
        if TOPIC_SWITCH.search(turn) or (kind and previous and kind != previous):
            start = i
        if kind:
            previous = kind
    return history[start:]


def design_notes(text, history):
    """Domain facts, kept separate from what this particular visitor agreed to."""
    brief = " ".join([*(v for r, v in history if r == "user"), text]).casefold()
    if re.search(
        r"бронир|двойн\w* запис|запис[ьи]\s+(?:на|к|в)\b", text, re.IGNORECASE
    ):
        if re.search(r"групп|вместимост|мест на занят", brief):
            return "При подтверждении записи проверяют остаток мест на занятии. Когда мест больше нет, посетителю предлагают другое время."
        return "При подтверждении записи система ещё раз проверяет выбранное время и сразу резервирует его. Если время уже заняли, клиенту показывают свободные варианты."
    if RETAIL.search(brief) and SIZES.search(brief):
        if re.search(
            r"нет в наличии|нет размера|размера нет|распродан|законч|отсутств",
            text,
            re.IGNORECASE,
        ):
            return "В карточке можно пометить распроданный размер как «Нет в наличии» и отключить его выбор. Покупатель увидит, какие размеры ещё можно заказать."
        if re.search(r"\b(?:вк|vk|вконтакте)\b", brief) and re.search(
            r"заказ|переда|отправ|оформ|\bвк\b", text, re.IGNORECASE
        ):
            return "После выбора размера сайт может собрать название модели, размер и количество в текст заказа. Кнопка скопирует текст и откроет сообщения сообщества ВК, где покупатель вставит и отправит заказ."
        if RETAIL.search(text.casefold()) or re.search(
            r"размер|остатк|наличи|выбор товар", text, re.IGNORECASE
        ):
            return "В карточке товара можно показать доступные размеры, а распроданные отключить. В заказ входят товар, размер и количество."
    return ""


def focused_history(text, history):
    """Keep the transcript intact, but ground inference in the current topic."""
    if NEW_BRIEF.search(text) or navigation(text):
        return []
    for i in range(len(history) - 1, -1, -1):
        role, turn = history[i]
        if role == "user" and (NEW_BRIEF.search(turn) or navigation(turn)):
            return history[i:]
    return history


def website_brief(text, history):
    """Start at the most recent explicit project type, including a change of subject."""
    parts = []
    for turn in [text, *(s for role, s in reversed(history) if role == "user")]:
        parts.append(turn)
        kind = family(tokens(turn))
        if kind:
            return " ".join(reversed(parts)).casefold() if kind == "web" else ""
    return ""


def changes_storefront(response, text, history):
    brief = website_brief(text, history)
    if not RETAIL.search(brief):
        return False
    # A store can include a landing page. Calling the entire order a business
    # card or a portfolio site, however, changes what the customer is buying.
    return any(
        re.search(label, response, re.IGNORECASE) and not re.search(label, brief)
        for label in (r"визитк", r"сайт[ -]портфолио")
    )


def books_occupied_slot(response):
    for action, condition in re.findall(
        r"([^.!?]*?(?:резервир|брониру|забронир|подтверд|подтвержд)[^.!?]{0,40}),?\s+если\s+([^.!?]+)",
        response.casefold(),
    ):
        if "не " not in action and re.match(
            r"(?:(?:это время|время|интервал|слот|он[оа]?)\s+)?(?:уже\s+)?занят",
            condition,
        ):
            return True
    return False


def only_asks_for_features(response, notes):
    if not notes or not re.search(
        r"какой функционал|какие функци\w* (?:вам )?нужны", response, re.IGNORECASE
    ):
        return False
    details = {
        w[:5]
        for w in tokens(notes)
        if len(w) >= 5 and w not in {"можно", "после", "чтобы"}
    }
    return not any(word[:5] in details for word in tokens(response))


def practical_reply(text, history):
    key = text.casefold().replace("ё", "е")
    brief = website_brief(text, history)
    education = COURSE.search(brief)
    if SIMPLER.search(key) and any(role == "assistant" for role, _ in history):
        if education:
            return "Например, ученик открывает сайт, читает, чему научится, и нажимает «Записаться на урок». Программу и запись можно разместить на отдельных страницах."
        if brief:
            return "Представьте посетителя вашего сайта. Он нашёл нужную информацию. Что ему удобнее сделать дальше — написать вам, записаться или оформить заказ?"
        return "Попробуем на примере. Опишите, что клиент делает сейчас вручную и что должно происходить автоматически."
    if education:
        count = COUNT.search(key)
        if count:
            word = count[1]
            n = int(word) if word.isdigit() else NUMBERS[word]
            if 2 <= n <= len(PAGES):
                pages = [*PAGES[: n - 1], PAGES[3]] if n < 4 else PAGES[:n]
                labels = ", ".join(f"«{name}»" for name in pages)
                unit = "страницы" if n < 5 else "страниц"
                return f"Можно сделать {n} {unit} — {labels}. На странице записи ученик сможет оставить контакт."
        if COURSE.search(key) and family(tokens(key)) == "web" and "?" not in text:
            return "На сайте курса можно показать программу и записать ученика на пробное занятие. Как сейчас проходит запись на урок?"
    if (
        ESTATE.search(key)
        and re.search(r"прода[жвть]", key)
        and family(tokens(key)) == "web"
        and "?" not in text
    ):
        return "Для продажи недвижимости подойдёт каталог с фотографиями, ценой и планировкой каждого объекта. Посетителю удобно сразу записаться на просмотр. Какие объекты вы продаёте?"
    if (
        NEW_BRIEF.search(key)
        and family(tokens(key)) == "web"
        and RETAIL.search(key)
        and SIZES.search(key)
        and not re.search(
            r"[?]|\b(?:как|без|уже|не|сколько|какие|покаж\w*|пример\w*|расскаж\w*)\b",
            key,
        )
    ):
        goods = "кроссовок" if "кроссов" in key else "товаров"
        if re.search(r"оплат\w*|корзин\w*|мессенджер\w*", key):
            return f"Для такого магазина Павел может собрать каталог {goods} с выбором размера и учётом остатков. Где вы сейчас храните информацию о размерах в наличии?"
        return f"Павел может сделать для вас магазин с каталогом {goods}. Покупатель выберет модель и размер. Заказ нужно оплачивать на сайте или вы хотите принимать его в мессенджере?"
    if "?" in key:
        return booking_advice(key, brief)
    return ""


def repeated_answer(answer, history):
    def phrases(text):
        advice = text.split("\n\nИз портфолио")[0]
        return [
            tokens(advice),
            *(tokens(q) for q in re.findall(r"[^.?!\n]*\?", advice)),
        ]

    previous = [s for role, s in history if role == "assistant"][-2:]
    return any(
        a == b or (len(a) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.78)
        for prior in previous
        for a in phrases(answer)
        for b in phrases(prior)
        if a and b
    )


def echoes_question(response, text):
    if (
        "?" not in text
        or not response.endswith("?")
        or re.search(r"[.!?]\s+\w", response)
    ):
        return False
    subject = {w[:5] for w in tokens(text) if len(w) >= 5}
    return len(subject.intersection(w[:5] for w in tokens(response))) >= 2


def booking_advice(text, brief):
    if re.search(r"брони|бронь|запис|выбрать время|свободн", brief) and re.search(
        r"одновременно|занят[оа]|двойн", text.casefold()
    ):
        return "При подтверждении сайт ещё раз проверит время. Если его уже заняли, второй посетитель увидит ближайшие свободные варианты."
    if brief and re.search(
        r"выбрать время|свободн\w+ (?:время|места|окна|дорожки)", text.casefold()
    ):
        return "В календаре посетитель выбирает дату и видит доступное время. После подтверждения записи это время исчезает из списка свободных."
    return ""


def continue_brief(text, history):
    brief = website_brief(text, history)
    booking = booking_advice(text, brief)
    if booking:
        suggestion = booking
    elif brief and RETAIL.search(brief):
        suggestion = "Для магазина Павел может собрать витрину с карточками товаров и формой заказа. Могу передать ему ваши пожелания."
    elif brief:
        suggestion = "Павел делает сайты с каталогами и формами заявок. Могу передать ему описание вашего сайта, чтобы вы обсудили детали напрямую."
    elif history or NEW_BRIEF.search(text):
        suggestion = "Могу передать ваш вопрос Павлу. Нажмите «Обсудить заказ», чтобы проверить текст и оставить контакт для ответа."
    else:
        suggestion = PROFILE + " О какой работе хотите узнать подробнее?"
    if repeated_answer(suggestion, history):
        return "Уже написанное можно передать Павлу. Нажмите «Обсудить заказ», и я покажу текст письма перед отправкой."
    return suggestion
