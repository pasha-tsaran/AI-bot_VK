from typing import Literal

from pydantic import AnyHttpUrl, BaseModel, Field


class Project(BaseModel):
    id: str
    category: Literal["web", "landing", "bot", "business", "tool", "unreviewed"] = (
        "unreviewed"
    )
    title: str
    summary: str
    tags: list[str]
    broad_tags: list[str] = Field(default_factory=list)
    qualifiers: list[str] = Field(default_factory=list)
    technologies: list[str] = Field(default_factory=list)
    demo: AnyHttpUrl | None = None
    repo: AnyHttpUrl | None = None
    private_repo: str | None = None

    @property
    def family(self):
        return "web" if self.category == "landing" else self.category


class Link(BaseModel):
    label: str
    url: AnyHttpUrl


class Reply(BaseModel):
    text: str
    links: list[Link] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)


Channel = Literal["vk"]
