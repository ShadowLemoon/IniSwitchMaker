"""独立贴图入口、资源和换色配置；不参与普通成员归属链。"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.models.group import LinkMode, SwitchMember


@dataclass
class TextureResource:
    name: str
    path: str
    registered: bool = False


@dataclass
class TextureSource:
    section: str
    line: int
    start: int
    end: int
    target: str
    resource: str
    ref: bool = False
    commented: bool = False
    reason: str = ""


@dataclass
class TextureSlot:
    id: str
    name: str
    kind: str
    sources: list[TextureSource] = field(default_factory=list)

    @property
    def defaults(self) -> list[str]:
        return list(dict.fromkeys(source.resource for source in self.sources))

    @property
    def reason(self) -> str:
        return next((source.reason for source in self.sources if source.reason), "")


@dataclass
class ColorGroup:
    name: str
    key: str
    var: str
    back: str = ""
    slots: list[str] = field(default_factory=list)
    stages: list[dict[str, str]] = field(default_factory=lambda: [{}])
    enable_condition: bool = False
    condition_mode: LinkMode = "any"
    condition_triggers: list[SwitchMember] = field(default_factory=list)

    def resource_at(self, slot_id: str, stage: int) -> str:
        return self.stages[stage].get(slot_id, self.stages[0][slot_id])


@dataclass
class TextureProject:
    color_groups: list[ColorGroup] = field(default_factory=list)
    resources: list[TextureResource] = field(default_factory=list)
    group_order: list[str] = field(default_factory=list)
    source_records: dict[str, list[str]] = field(default_factory=dict)