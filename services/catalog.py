import json
import re
from pathlib import Path

from pydantic import TypeAdapter

from models.chat import Link, Project, Reply


def tokens(text):
    return re.findall(r"[a-zа-я0-9]+", text.casefold().replace("ё", "е"))


def near_prefix(word, stem):
    """Tolerate one substitution, insertion, deletion or transposition in long stems."""
    for length in (len(stem) - 1, len(stem), len(stem) + 1):
        part = word[:length]
        i = next(
            (i for i, (a, b) in enumerate(zip(stem, part)) if a != b),
            min(len(part), len(stem)),
        )
        if len(part) == len(stem):
            if part[i + 1 :] == stem[i + 1 :] or (
                part[i : i + 2] == stem[i : i + 2][::-1]
                and part[i + 2 :] == stem[i + 2 :]
            ):
                return True
        elif (
            len(part) == len(stem) + 1
            and part[i + 1 :] == stem[i:]
            or len(part) == len(stem) - 1
            and part[i:] == stem[i + 1 :]
        ):
            return True
    return False


def matches(word, pattern):
    if not pattern.endswith("*"):
        return word == pattern
    stem = pattern[:-1]
    return word.startswith(stem) or (len(stem) >= 7 and near_prefix(word, stem))


def contains(terms, phrase):
    parts = phrase.split()
    return any(
        all(matches(word, part) for word, part in zip(terms[i:], parts))
        for i in range(len(terms) - len(parts) + 1)
    )


# Keep inflections and synonyms together so the vocabulary is easy to review.
# fmt: off
FAMILIES = {
    "web": [
        "сайт", "сайты", "сайта", "сайту", "сайте", "сайтов", "сайтам", "сайтах", "вебсайт*",
        "лендинг*", "лэндинг*", "landing", "одностранич*", "многостранич*", "магазин*",
        "витрин*", "website",
    ],
    "bot": [
        "бот", "бота", "боту", "ботом", "боты", "ботов", "ботам", "ботах", "bot", "chatbot",
        "чатбот*", "агент", "агента", "агенты", "агентов", "ассистент*", "помощник*",
    ],
    "business": [
        "crm", "срм", "админк*",
    ],
}
STOREFRONT = [
    "продаж*", "продавать", "продать", "продаю", "магазин*", "витрин*", "товар*",
]
HOUSE_FEATURES = [
    "калькулятор*", "многостранич*",
]
GENERIC = [
    "привет", "здравствуй*", "добрый", "день", "прнивет", "павел", "мне", "нам", "я", "мы", "а", "и",
    "но", "на", "в", "для", "с", "со", "по", "к", "у", "ты", "вы", "вас", "ваш", "ваши", "есть",
    "делал", "делали", "делаете", "умеешь", "умеет", "каких", "были", "какой", "какая", "какие",
    "что", "как", "ли", "можно", "нужен", "нужн*", "надо", "хочу", "хотим", "сдела*", "созда*",
    "разработ*", "реализ*", "покажи*", "показ*", "пришл*", "пришли", "дай", "дайте", "подскаж*",
    "проект*", "пример*", "похож*", "работ", "работах", "работу", "теперь", "еще", "другой",
    "другое", "просто", "такой", "интернет", "онлайн", "через", "под", "или", "услуг*",
    "клиент*", "бизнес*", "компан*", "моих", "свой", "свою", "товар*", "продукци*", "каталог*",
    "продаж*", "продавать", "продать", "продаю", "стек", "wordpress", "телеграм*", "telegram",
    "тг", "вк", "вконтакте", "vk", "ии", "ai", "чат", "диалог*", "умн*", "искусственн*",
    "интеллект*",
]
FEATURE_FOLLOWUP = [
    "а", "и", "туда", "же", "еще", "также", "добав*", "нужн*", "можно", "ли", "чтобы", "там",
    "для", "него", "нее", "да", "хочу", "будет", "с", "со", "без", "в", "на", "по", "как",
    "это", "такой", "каталог*", "карточк*", "оплат*", "отзыв*", "доставк*", "фильтр*",
    "функци*", "калькулятор*", "смет*", "запись", "форм*", "уведомлен*", "статус*", "выбор",
    "мест*", "брон*", "билет*", "памят*", "поиск*", "ссылк*", "пример*", "покажи*", "проект*",
    "подробнее",
]
# fmt: on


def family(terms):
    embedded_on_site = False
    for i, term in enumerate(terms):
        for group, patterns in FAMILIES.items():
            if any(matches(term, p) for p in patterns):
                # "на сайте нужен бот" describes a bot embedded on a website.
                if i and terms[i - 1] == "на" and term in ("сайте", "сайт"):
                    embedded_on_site = True
                    continue
                return group
    return "web" if embedded_on_site else None


def generic(terms, topics=()):
    known = (
        [part for phrase in topics for part in phrase.split()]
        + GENERIC
        + STOREFRONT
        + HOUSE_FEATURES
        + [p for values in FAMILIES.values() for p in values]
    )
    return all(any(matches(t, p) for p in known) for t in terms)


class Catalog:
    def __init__(self, path: Path, github_profile=None):
        self.github_profile = github_profile
        self.projects = TypeAdapter(list[Project]).validate_json(
            path.read_text(encoding="utf-8")
        )
        if len({p.id for p in self.projects}) != len(self.projects):
            raise ValueError("Повтор идентификатора проекта")

    def client_safe(self, text):
        terms = set(tokens(text))
        if any(
            term.startswith(
                ("учебн", "тренировочн", "демонстрационн", "технологи", "стек")
            )
            for term in terms
        ):
            return False
        stack = {
            t for p in self.projects for name in p.technologies for t in tokens(name)
        }
        return not terms.intersection(
            stack
            | {"fastapi", "woocommerce", "react", "mcp", "django", "api", "тестовый"}
        )

    def selected(self, candidates, text, model_ids):
        if not candidates:
            return []
        project = candidates[0]
        # If all substantive terms match the reviewed card, keep the explicit match.
        # For specific briefs the model may reject a lexical overlap (e.g. tickets
        # for trains vs. seats in an arena). It cannot add another project.
        if project in self.named(text) or project.id in model_ids or generic(
            tokens(text), project.tags + project.broad_tags + project.qualifiers
        ):
            return [project]
        return []

    def browse(self, text):
        terms = tokens(text)
        group = family(terms)
        if (
            not group
            or not generic(terms)
            or not any(
                contains(terms, p)
                for p in ("покажи*", "какие", "примеры", "делал*", "есть")
            )
        ):
            return []
        # A specified subject (goods, calculator, channel, etc.) goes through matching.
        if any(
            contains(terms, p)
            for p in STOREFRONT
            + HOUSE_FEATURES
            + ["вк", "вконтакте", "telegram", "телеграм*", "тг"]
        ):
            return []
        landing = any(
            contains(terms, p) for p in ("лендинг*", "лэндинг*", "одностранич*")
        )
        return [
            p
            for p in self.projects
            if p.family == group and (not landing or p.category == "landing")
        ][:3]

    def advice_fits(self, response, current, selected):
        proposed = family(tokens(response))
        expected = selected[0].family if selected else family(tokens(current))
        if selected:
            mentioned = self.candidates(response)
            if mentioned and not any(project in selected for project in mentioned):
                return False
        # A proposed implementation may mention a framework. The verified-project
        # copy filter applies to portfolio claims, not to an ordinary design answer.
        return (not selected or self.client_safe(response)) and (
            not proposed or not expected or proposed == expected
        )

    def candidates(self, text, history=()):
        terms = tokens(text)
        previous = [
            (i, s)
            for i, (role, s) in reversed(list(enumerate(history)))
            if role == "user"
        ]
        group = family(terms)
        named = [p for p in self.named(text) if not group or p.family == group]
        if named:
            return named[:1]
        if not group:
            for _, old in previous:
                group = family(tokens(old))
                if not group:
                    refs = self.named(old)
                    group = refs[0].family if len(refs) == 1 else None
                if group:
                    break
        eligible = [
            p
            for p in self.projects
            if p.category != "unreviewed" and (not group or p.family == group)
        ]
        ranked = []
        for project in eligible:
            hits = sum(contains(terms, tag) for tag in project.tags)
            broad = sum(contains(terms, tag) for tag in project.broad_tags)
            if broad and generic(
                terms, project.tags + project.broad_tags + project.qualifiers
            ):
                hits += broad
            ranked.append((hits, project))
        best = max((score for score, _ in ranked), default=0)
        hits = [p for score, p in ranked if score == best and best]
        if hits:
            return hits if len(hits) == 1 else []
        # Carry an existing brief through short functional clarifications. Stop at
        # a new product or industry, even if an older conversation had a match.
        if (
            previous
            and not family(terms)
            and all(
                any(matches(t, pattern) for pattern in FEATURE_FOLLOWUP) for t in terms
            )
        ):
            if any(contains(terms, p) for p in ("оплат*", "отзыв*", "доставк*")):
                return []
            index, old = previous[0]
            return self.candidates(old, history[:index])
        if not generic(terms):
            return []
        if group == "bot":
            target = "telegram"
            if set(terms) & {"вк", "вконтакте", "vk"}:
                target = "vk"
            elif not set(terms) & {"telegram", "телеграм", "тг"} and any(
                t.startswith(("агент", "ассистент", "помощник")) for t in terms
            ):
                target = "agent"
        elif group == "web" and any(contains(terms, p) for p in HOUSE_FEATURES):
            target = "house"
        else:
            return []
        return [p for p in eligible if p.id == target]

    @staticmethod
    def links(p: Project):
        links = []
        if p.demo:
            links.append(Link(label=p.title, url=p.demo))
        if p.repo:
            links.append(Link(label=f"Код проекта «{p.title}»", url=p.repo))
        return links

    def named(self, text):
        normalized = text.casefold().replace("‑", "-")
        result = []
        for project in self.projects:
            if project.category == "unreviewed":
                continue
            public_name = str(project.repo).rsplit("/", 1)[-1] if project.repo else None
            aliases = [public_name, project.private_repo]
            title = project.title.casefold()
            if (
                title not in project.broad_tags
                or normalized.strip() == title
                or f"«{title}»" in normalized
                or f"{title} —" in normalized
            ):
                aliases.append(title)
            if any(
                re.search(
                    r"(?<![\w-])" + re.escape(name.casefold()) + r"(?![\w-])",
                    normalized,
                )
                for name in aliases
                if name
            ):
                result.append(project)
        return result

    @staticmethod
    def facts(project):
        return f"{project.title} — {project.summary}"

    def listing(self, private=False, page=1):
        projects = [
            p
            for p in self.projects
            if p.category != "unreviewed" and (not private or p.private_repo)
        ]
        last_page = max(1, (len(projects) + 4) // 5)
        page = max(1, min(page, last_page))
        projects = projects[(page - 1) * 5 : page * 5]
        lines = [self.facts(p) for p in projects]
        links = [link for p in projects for link in self.links(p)]
        if self.github_profile and not private:
            links.append(Link(label="GitHub Павла", url=self.github_profile))
        actions = [f"Ещё проекты · {page + 1}"] if page < last_page else []
        return Reply(
            text="\n\n".join(lines), links=links, actions=[*actions, "Обсудить заказ"]
        )

    @staticmethod
    def context(projects):
        return json.dumps(
            [
                {
                    "id": p.id,
                    "title": p.title,
                    "facts": p.summary,
                    "technologies": p.technologies,
                }
                for p in projects
            ],
            ensure_ascii=False,
        )
