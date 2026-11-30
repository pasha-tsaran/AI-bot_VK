import asyncio
import logging
import signal

from pydantic import ValidationError

from bot.app import create_dialog
from bot.config import Settings
from database.store import Store
from handlers.vk import VKChannel


async def run():
    settings = Settings.load()
    if not settings.vk_token:
        raise SystemExit(
            "Укажите VK_TOKEN в .env. Для демонстрации выполните python -m bot.demo"
        )
    channel = VKChannel(settings)
    store = Store(settings.database_path)
    dialog = create_dialog(settings, store, channel.deliver)
    await store.start()
    try:
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        try:
            loop.add_signal_handler(signal.SIGTERM, task.cancel)
        except NotImplementedError:
            pass  # Windows consoles use Ctrl+C.
        await channel.listen(dialog)
    finally:
        await store.engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("vkbottle").disabled = True
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        asyncio.run(run())
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    except ValidationError as exc:
        fields = ", ".join(
            ".".join(map(str, e["loc"])) for e in exc.errors(include_input=False)
        )
        raise SystemExit(f"Проверьте настройки в .env ({fields})") from None
