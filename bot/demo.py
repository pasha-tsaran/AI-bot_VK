"""Interactive VK events with real inference, a temporary database and local output."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from bot.app import create_dialog
from bot.config import Settings
from database.store import Store
from handlers.vk import handle_vk


async def show_reply(*, message, keyboard=None, **_):
    print(f"\nKenaiService › {message}")
    if keyboard:
        labels = [
            button["action"]["label"]
            for row in json.loads(keyboard)["buttons"]
            for button in row
        ]
        print("Кнопки › " + " · ".join(labels))
    print()


async def local_delivery(_lead):
    raise RuntimeError("В деморежиме доставка в ВК отключена")


async def run():
    settings = Settings.load()
    with TemporaryDirectory() as state:
        store = Store(Path(state) / "demo.sqlite3")
        await store.start()
        try:
            dialog = create_dialog(settings, store, local_delivery)
            print("KenaiService · демонстрация обработчика ВКонтакте")
            print(
                "Модель:",
                "HTTPS-шлюз" if settings.model_relay_url else settings.ollama_model,
            )
            print(
                "Сообщения и кнопки выводятся в терминал. Для выхода введите /exit.\n"
            )
            event_id = 0
            while True:
                try:
                    text = input("Вы › ")
                except EOFError:
                    break
                if text.strip() == "/exit":
                    break
                event_id += 1
                await handle_vk(
                    {
                        "type": "message_new",
                        "object": {
                            "message": {
                                "peer_id": 1,
                                "from_id": 1,
                                "conversation_message_id": event_id,
                                "text": text,
                            }
                        },
                    },
                    dialog,
                    show_reply,
                )
        finally:
            await store.engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
