import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from pydantic import SecretStr

from bot.app import create_dialog
from bot.config import Settings
from database.store import Store
from handlers.vk import VKChannel, handle_vk
from services.llm import Answer, ModelFailure
from services.model_relay import ModelRelay


async def replay(dialog, handler, visitor, event_id, text):
    event = {
        "type": "message_new",
        "object": {
            "message": {
                "peer_id": visitor,
                "from_id": visitor,
                "conversation_message_id": event_id,
                "text": text,
            }
        },
    }
    send = AsyncMock()
    await handler(event, dialog, send)
    return [call.kwargs for call in send.await_args_list]


class VKDialogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = Settings(database_path=Path(tmp.name) / "vk.db")
        self.store = Store(self.settings.database_path)
        await self.store.start()
        self.addAsyncCleanup(self.store.engine.dispose)
        self.deliver = AsyncMock()
        self.dialog = create_dialog(self.settings, self.store, self.deliver)
        self.dialog.model.answer = AsyncMock(side_effect=ModelFailure("offline"))

    async def test_reference_conversation(self):
        fixture = json.loads(
            Path(__file__).with_name("vk_reference.json").read_text(encoding="utf-8")
        )
        for turn in fixture:
            with self.subTest(text=turn["text"]):
                sent = await replay(
                    self.dialog,
                    handle_vk,
                    turn["visitor"],
                    turn["event_id"],
                    turn["text"],
                )
                self.assertEqual(sent, turn["sent"])
        self.deliver.assert_awaited_once()

    async def test_model_receives_history_and_vk_choices(self):
        self.dialog.model.answer = AsyncMock(
            side_effect=[
                Answer(
                    kind="advice",
                    text="Какой товар будет выбирать покупатель?",
                    projects=[],
                ),
                Answer(
                    kind="advice",
                    text="После выбора размера заказ можно отправить в сообщения ВК.",
                    projects=[],
                ),
            ]
        )
        await replay(self.dialog, handle_vk, 15, 1, "Хочу магазин обуви")
        second = await replay(self.dialog, handle_vk, 15, 2, "Заказы только в ВК")
        self.assertIn("сообщения ВК", second[0]["message"])
        history = self.dialog.model.answer.await_args.args[0]
        self.assertIn(("user", "Хочу магазин обуви"), history)

    async def test_outgoing_and_group_messages_are_ignored(self):
        send = AsyncMock()
        for delta in [{"out": 1}, {"peer_id": 2000000001}, {"peer_id": -4}]:
            msg = {"text": "Привет", "peer_id": 1, "from_id": 1, "id": 7, **delta}
            await handle_vk(
                {"type": "message_new", "object": {"message": msg}}, self.dialog, send
            )
        send.assert_not_awaited()

    async def test_delivery_requires_vk_confirmation(self):
        channel = VKChannel(
            self.settings.model_copy(
                update={
                    "vk_token": SecretStr("client"),
                    "vk_leads_token": SecretStr("notifier"),
                    "vk_owner_id": 55,
                }
            )
        )
        channel.client_vk_group_id = 32
        api = Mock()
        api.http_client.close = AsyncMock()
        api.request = AsyncMock(return_value={"response": {"groups": [{"id": 98}]}})
        receipt = SimpleNamespace(
            peer_id=55, error=None, message_id=3, conversation_message_id=3
        )
        api.messages.send = AsyncMock(return_value=[receipt])
        lead = SimpleNamespace(
            id=12, channel="vk", task="Тест", contact="demo@example.invalid"
        )
        with patch("handlers.vk.API", return_value=api):
            await channel.deliver(lead)
            self.assertEqual(api.messages.send.await_args.kwargs["random_id"], -25)
            receipt.peer_id = 56
            with self.assertRaises(RuntimeError):
                await channel.deliver(lead)
            channel.client_vk_group_id = 98
            with self.assertRaises(RuntimeError):
                await channel.deliver(lead)
        self.assertEqual(api.messages.send.await_count, 2)

    def test_https_relay_selected_when_configured(self):
        settings = Settings(
            model_relay_url="https://example.invalid/", model_relay_secret="x" * 36
        )
        self.assertIsInstance(
            create_dialog(settings, self.store, self.deliver).model, ModelRelay
        )
