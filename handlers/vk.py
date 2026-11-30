import asyncio
import hashlib
import logging
from weakref import WeakValueDictionary

from vkbottle import API, BotPolling, Keyboard, Text
from vkbottle.exception_factory import ErrorHandler

from models.chat import Reply

log = logging.getLogger(__name__)


def chunks(reply: Reply):
    text = "\n\n".join(
        [reply.text, *[f"{link.label}\n{link.url}" for link in reply.links]]
    )
    while len(text) > 3300:
        end = text.rfind("\n", 0, 3300)
        if end < 100:
            end = 3300
        yield text[:end]
        text = text[end:].lstrip()
    yield text


async def incoming(dialog, channel, user, event, text):
    if not text or not text.strip():
        return Reply(text="Пришлите задачу текстом.")
    if len(text) > 3000:
        return Reply(text="Сократите сообщение до 3000 символов.")
    return await dialog.receive(channel, str(user), str(event), text)


async def handle_vk(event, dialog, send):
    if event.get("type") != "message_new":
        return
    msg = event["object"]["message"]
    peer = msg["peer_id"]
    if peer != msg["from_id"] or peer <= 0 or msg.get("out"):
        return
    event_id = msg.get("conversation_message_id") or msg.get("id") or event["event_id"]
    reply = await incoming(dialog, "vk", peer, event_id, msg.get("text"))
    keyboard = Keyboard(one_time=True)
    for i, action in enumerate(reply.actions):
        if i:
            keyboard.row()
        keyboard.add(Text(action))
    parts = list(chunks(reply))
    for i, part in enumerate(parts):
        key = hashlib.blake2s(f"{peer}/{event_id}/{i}".encode(), digest_size=4).digest()
        await send(
            peer_id=peer,
            message=part,
            random_id=(int.from_bytes(key, "big") % 2147483646) + 1,
            keyboard=keyboard.get_json()
            if reply.actions and i == len(parts) - 1
            else None,
        )


class VKChannel:
    def __init__(self, settings):
        self.settings = settings
        self.delivery_locks = WeakValueDictionary()
        self.client_vk_group_id = None

    @staticmethod
    async def community_id(api):
        result = await api.request("groups.getById", {})
        groups = result["response"]["groups"]
        if len(groups) != 1 or not groups[0]["id"]:
            raise RuntimeError("Не удалось определить сообщество VK")
        return groups[0]["id"]

    async def deliver(self, lead):
        token = self.settings.vk_leads_token
        if (
            not token
            or not self.settings.vk_owner_id
            or token == self.settings.vk_token
        ):
            raise RuntimeError("Отдельное сообщество для заявок не настроено")
        api = API(token.get_secret_value())
        try:
            async with asyncio.timeout(12):
                sender = await self.community_id(api)
                if self.settings.vk_token and self.client_vk_group_id is None:
                    public = API(self.settings.vk_token.get_secret_value())
                    try:
                        self.client_vk_group_id = await self.community_id(public)
                    finally:
                        await public.http_client.close()
                if sender == self.client_vk_group_id:
                    raise RuntimeError("Для заявок требуется другое сообщество VK")
                receipts = await api.messages.send(
                    peer_ids=[self.settings.vk_owner_id],
                    # Keep VK receipt IDs compatible with existing databases.
                    random_id=-(lead.id * 2 + int(lead.channel == "vk")),
                    message=f"Новая заявка · {lead.channel}\n\n{lead.task}\n\nКонтакт: {lead.contact}",
                )
                if not any(
                    receipt.peer_id == self.settings.vk_owner_id
                    and not receipt.error
                    and (receipt.conversation_message_id or receipt.message_id) > 0
                    for receipt in receipts
                ):
                    raise RuntimeError("VK не подтвердил отправку")
        finally:
            await api.http_client.close()

    async def listen(self, dialog):
        token = self.settings.vk_token.get_secret_value()
        while True:
            try:
                await self.vk_loop(token, dialog)
            except Exception as exc:  # noqa: BLE001 - reconnect on SDK and network failures
                code = getattr(exc, "code", None)
                name = type(exc).__name__
                auth = (
                    "Unauthorized" in name or "Token" in name or code in (5, 15, 27, 28)
                )
                status = "проверьте ключ и права" if auth else "ошибка подключения"
                log.warning("VK Long Poll: %s (%s). Повтор через 30 с.", status, name)
            await asyncio.sleep(30)

    async def vk_loop(self, token, dialog):
        api = API(token)
        poll = BotPolling(
            api=api,
            skip_old_events=False,
            error_handler=ErrorHandler(raise_exceptions=True),
        )

        async def handle(event):
            if event.get("type") == "message_new":
                peer = event["object"]["message"]["peer_id"]
                lock = self.delivery_locks.setdefault(("vk", peer), asyncio.Lock())
                async with lock:
                    await handle_vk(event, dialog, api.messages.send)

        try:
            await poll.get_server()
            self.client_vk_group_id = poll.group_id
            log.info("VK Long Poll подключён")
            async for batch in poll.listen():
                await asyncio.gather(*(handle(e) for e in batch["updates"]))
        finally:
            await api.http_client.close()
