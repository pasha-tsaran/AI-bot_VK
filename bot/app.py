from bot.config import Settings
from database.store import Store
from models.chat import Link
from services.catalog import Catalog
from services.dialog import Dialog
from services.llm import AssistantModel
from services.model_relay import ModelRelay


def create_dialog(settings: Settings, store: Store, deliver):
    catalog = Catalog(settings.catalog_path, settings.github_profile_url)
    model = (
        ModelRelay(settings) if settings.model_relay_url else AssistantModel(settings)
    )
    return Dialog(
        store,
        catalog,
        model,
        deliver,
        settings.contact_url,
        project_links=[
            Link(label="На сайте", url=str(settings.site_url).split("#")[0] + "#work"),
            Link(label="На GitHub", url=str(settings.github_profile_url)),
        ],
    )
