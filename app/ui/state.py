"""全局 UI 状态：当前 IniDocument、切换组树、选中节点与挂载点。

各 panel 通过 AppState.signals 联动，不直接互相引用。

嵌套切换组：
    - 选中目标 = 组 + 挂载点（slot）。根组恒 1 个挂载点；子组每挂一个父档就有一个。
    - 档位增删/重排只作用于当前挂载点，不同步其他挂载点。
    - 成员归属：同一条祖先链内可重复出现，跨链互斥；常显与整棵树互斥。
    - 子挂载点候选池 = 对应父档已勾选的成员。
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from app.models.texture import ColorGroup, TextureProject, TextureResource
from app.core.game_template import GameKind
from app.i18n.core import _
from app.models import (
    DEFAULT_FIXED_GROUP_NAME,
    LINK_MODES,
    SIMPLE_SKIP_SECTION_PREFIX,
    BundleMember,
    DrawIndexedMember,
    FixedGroup,
    Group,
    IniDocument,
    LinkMode,
    PartBundle,
    SimpleSkipMember,
    StageSlot,
    SwitchMember,
    find_default_fixed_group,
    find_group_parent,
    iter_groups,
    make_default_fixed_group,
    member_identity,
    same_member,
)


class AppState(QObject):
    """UI 共享状态。"""

    # 加载了新的 ini（或清空），payload: IniDocument | None
    document_changed = Signal(object)
    # 任一切换组的成员/档位/属性发生改变
    groups_changed = Signal()
    # 当前选中的组发生改变，payload: index（-1 表示无选中）
    current_group_changed = Signal(int)
    # 当前选中的挂载点发生改变，payload: index（-1 表示无选中）
    current_slot_changed = Signal(int)
    # 当前游戏类型改变（用户在下拉里切换、或加载 ini 时自动识别）
    game_changed = Signal(object)  # payload: GameKind
    resource_previews_changed = Signal()
    # 当前编辑相对于已保存/已打开的源 INI 是否存在未写回更改
    dirty_changed = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self._doc: IniDocument | None = None
        self._groups: list[Group] = []
        self._simple_skips: list[SimpleSkipMember] = []
        self._part_bundles: list[PartBundle] = []
        self._current_index: int = -1
        self._current_group: Group | None = None
        self._current_slot: int = 0
        self._game: GameKind = GameKind.AUTO
        self._textures = TextureProject()
        self._current_color: ColorGroup | None = None
        self._root_order: list = []
        self._resource_preview_errors: dict = {}
        self._unsaved_ini_changes: bool = False
        self._suppress_dirty: bool = False
        self.groups_changed.connect(self._mark_dirty_on_change)
        self.game_changed.connect(lambda _g: self._mark_dirty_on_change())

    @property
    def unsaved_ini_changes(self) -> bool:
        return self._unsaved_ini_changes

    def set_dirty(self, dirty: bool) -> None:
        value = bool(dirty) and self._doc is not None
        if value != self._unsaved_ini_changes:
            self._unsaved_ini_changes = value
            self.dirty_changed.emit(value)

    def _mark_dirty_on_change(self) -> None:
        if self._suppress_dirty or self._doc is None:
            return
        self.set_dirty(True)

    # ---- 文档 ----
    def document(self) -> IniDocument | None:
        return self._doc

    def set_document(self, doc: IniDocument | None) -> None:
        self._suppress_dirty = True
        try:
            self._doc = doc
            self._resource_preview_errors.clear()
            from app.core.textures import generated_texture_resources
            self._textures = TextureProject(resources=generated_texture_resources(doc.raw_lines) if doc else [])
            self._current_color = None
            self._root_order = []
            # 切换 ini 时重置组、简单跳过与打包件；有文档时自动保留内置默认常显组
            self._simple_skips = []
            self._part_bundles = []
            if doc is not None:
                default_fixed = make_default_fixed_group(_("常显"))
                self._groups = [default_fixed]
                self._current_index = 0
                self._current_group = default_fixed
                self._current_slot = 0
            else:
                self._groups = []
                self._current_index = -1
                self._current_group = None
                self._current_slot = 0
            self.document_changed.emit(doc)
            self.groups_changed.emit()
            self.current_group_changed.emit(self._current_index)
            self.current_slot_changed.emit(0 if self._current_group is not None else -1)
        finally:
            self._suppress_dirty = False
        self.set_dirty(False)

    def replace_document(self, doc: IniDocument) -> None:
        """刷新当前源 INI 快照，但保留组、常显、简单跳过项和当前选中组。"""
        self._doc = doc
        self.document_changed.emit(doc)

    # ---- 独立贴图配置与共享根列表 ----
    def color_groups(self) -> list[ColorGroup]:
        return self._textures.color_groups

    def current_color_group(self) -> ColorGroup | None:
        return self._current_color

    def texture_sources(self) -> dict[str, list[str]]:
        return self._textures.source_records

    def registered_resources(self) -> list[TextureResource]:
        """只读返回当前工程登记的贴图资源列表（不触发 group_order 重算）。"""
        return self._textures.resources

    def resource_preview_errors(self) -> dict:
        return self._resource_preview_errors

    def selected_group(self):
        return self._current_color or self._current_group

    def select_color_group(self, group: ColorGroup) -> None:
        if not any(g is group for g in self.color_groups()):
            return
        self._current_color = group
        self.current_group_changed.emit(-1)
        self.current_slot_changed.emit(-1)

    # ---- 统一组双开关与生效前提 ----
    def default_fixed_group(self) -> Group | None:
        return find_default_fixed_group(self._groups)

    def _normalize_default_fixed_group(self, group: Group) -> Group:
        group.is_default_fixed = True
        group.enable_switch = False
        group.enable_condition = False
        group.key = ""
        group.back = ""
        group.children = []
        if not group.slots:
            group.slots = [StageSlot(parent_slot=0, parent_stage=0, var="", members=[], stages=[[]])]
        else:
            slot0 = group.slots[0]
            slot0.var = ""
            if not slot0.stages:
                slot0.stages = [[]]
            elif len(slot0.stages) > 1:
                slot0.stages = [slot0.stages[0]]
            group.slots = [slot0]
        return group

    def _ensure_default_fixed_group(self, *, insert_at_front: bool = False) -> Group:
        existing = find_default_fixed_group(self._groups)
        if existing is not None:
            return self._normalize_default_fixed_group(existing)
        dfg = make_default_fixed_group(_("常显"))
        if insert_at_front:
            self._groups.insert(0, dfg)
        else:
            self._groups.append(dfg)
        return dfg

    def set_group_enable_switch(self, group: Group, enabled: bool) -> tuple[bool, str]:
        """切换部件组的「启用按键切换」开关。"""
        if group.is_default_fixed:
            return False, _("内置「常显」组不支持修改按键切换开关。")
        if group.enable_switch == enabled:
            return True, ""
        if not enabled:
            if self.parent_of(group) is not None:
                return False, _("子组必须保持启用按键切换。")
            if group.children:
                return False, _("切换组「{name}」下还有子切换组，请先移出或删除子组后再关闭按键切换。").format(
                    name=group.name
                )
            group.enable_switch = False
            group.key = ""
            group.back = ""
            if not group.slots:
                group.slots = [StageSlot(parent_slot=0, parent_stage=0, var="", members=[], stages=[[]])]
            else:
                slot0 = group.slots[0]
                slot0.var = ""
                slot0.stages = [list(slot0.stages[0])] if slot0.stages else [[]]
                slot0.stage_names = [""]
                group.slots = [slot0]
            if self._current_group is group and self._current_slot != 0:
                self._current_slot = 0
                self.current_slot_changed.emit(0)
            self.groups_changed.emit()
            return True, ""
        # 开启按键切换
        group.enable_switch = True
        if not group.key:
            group.key = self.next_key()
        if not group.slots:
            group.slots = [StageSlot(
                parent_slot=0,
                parent_stage=0,
                var=self._next_var_for(group),
                members=[],
                stages=[[], []],
            )]
        else:
            slot0 = group.slots[0]
            if not slot0.var:
                slot0.var = self._next_var_for(group)
            while len(slot0.stages) < 2:
                slot0.stages.append([])
            slot0.sync_stage_names()
        self.groups_changed.emit()
        return True, ""

    def set_group_enable_condition(
        self,
        group: Group | ColorGroup,
        enabled: bool,
    ) -> bool:
        """切换部件组或换色组的「启用生效前提」开关。"""
        if isinstance(group, Group) and group.is_default_fixed:
            return False
        if group.enable_condition == enabled:
            return False
        group.enable_condition = enabled
        self.groups_changed.emit()
        return True

    def set_group_condition_mode(
        self,
        group: Group | ColorGroup,
        mode: LinkMode,
    ) -> bool:
        """修改部件组或换色组的生效前提模式（any / all / none）。"""
        if isinstance(group, Group) and group.is_default_fixed:
            return False
        if mode not in LINK_MODES or group.condition_mode == mode:
            return False
        group.condition_mode = mode
        self.groups_changed.emit()
        return True

    def set_group_condition_triggers(
        self,
        group: Group | ColorGroup,
        triggers: list[SwitchMember],
    ) -> bool:
        """整体替换部件组或换色组的生效前提触发源列表。"""
        if isinstance(group, Group) and group.is_default_fixed:
            return False
        deduped: list[SwitchMember] = []
        seen: set[tuple[str, ...]] = set()
        for m in triggers:
            ident = member_identity(m)
            if ident not in seen:
                seen.add(ident)
                deduped.append(m)
        group.condition_triggers = deduped
        self.groups_changed.emit()
        return True

    def add_condition_trigger(
        self,
        group: Group | ColorGroup,
        member: SwitchMember,
    ) -> bool:
        if isinstance(group, Group) and group.is_default_fixed:
            return False
        if any(same_member(existing, member) for existing in group.condition_triggers):
            return False
        group.condition_triggers.append(member)
        self.groups_changed.emit()
        return True

    def remove_condition_trigger(
        self,
        group: Group | ColorGroup,
        member: SwitchMember,
    ) -> bool:
        if isinstance(group, Group) and group.is_default_fixed:
            return False
        for i, existing in enumerate(group.condition_triggers):
            if same_member(existing, member):
                del group.condition_triggers[i]
                self.groups_changed.emit()
                return True
        return False

    # ---- 部件打包（PartBundle）----
    def part_bundles(self) -> list[PartBundle]:
        return self._part_bundles

    def bundle_by_id(self, bundle_id: str) -> PartBundle | None:
        for b in self._part_bundles:
            if b.id == bundle_id:
                return b
        return None

    def bundle_owner(self, member: SwitchMember) -> PartBundle | None:
        if not isinstance(member, DrawIndexedMember):
            return None
        for b in self._part_bundles:
            if any(same_member(existing, member) for existing in b.members):
                return b
        return None

    def _next_bundle_id(self) -> str:
        existing = {b.id for b in self._part_bundles}
        n = 1
        while f"b{n}" in existing:
            n += 1
        return f"b{n}"

    def create_part_bundle(
        self,
        name: str,
        members: list[DrawIndexedMember],
    ) -> tuple[PartBundle | None, str]:
        """将若干 DrawIndexedMember 打包为一个 PartBundle。

        若所选部件全部未纳管，直接新建；若已纳管，则仅当它们在所有普通组/常显组
        中的归属与勾选档位完全一致时，自动原地合并替换为打包件；否则拒绝并提示。
        """
        clean_name = name.strip()
        if not clean_name:
            return None, _("打包件名称不能为空。")
        deduped: list[DrawIndexedMember] = []
        seen_ids: set[tuple[str, ...]] = set()
        for m in members:
            if not isinstance(m, DrawIndexedMember):
                return None, _("只能打包普通部位（不支持简单跳过或嵌套打包）。")
            ident = member_identity(m)
            if ident not in seen_ids:
                seen_ids.add(ident)
                deduped.append(m)
        if len(deduped) < 2:
            return None, _("请至少选择 2 个不同部位进行打包。")

        for m in deduped:
            if self.bundle_owner(m) is not None:
                return None, _("部位「{label}」已属于其他打包件。").format(label=m.label)

        # 检查所有部件组（含内置常显组）中的槽位与档位一致性
        slot_signatures: list[list[tuple[int, int, tuple[int, ...]]]] = []
        for m in deduped:
            sig: list[tuple[int, int, tuple[int, ...]]] = []
            for g, slot in self.iter_all_slots(self._groups):
                idx = next((i for i, existing in enumerate(slot.members) if same_member(existing, m)), -1)
                if idx >= 0:
                    checked = tuple(si for si, st in enumerate(slot.stages) if idx in st)
                    sig.append((id(g), id(slot), checked))
            slot_signatures.append(sig)

        first_sig = slot_signatures[0]
        if any(sig != first_sig for sig in slot_signatures[1:]):
            return None, _("所选部位当前所在切换组或勾选档位不一致，请先移出冲突组后再打包。")

        bundle = PartBundle(id=self._next_bundle_id(), name=clean_name, members=deduped)
        bm = BundleMember(bundle_id=bundle.id)
        self._part_bundles.append(bundle)

        # 原地替换所有部件组（含内置常显组）各挂载点
        if first_sig:
            target_slot_ids = {slot_id for _gid, slot_id, _checked in first_sig}
            for _g, slot in self.iter_all_slots(self._groups):
                if id(slot) not in target_slot_ids:
                    continue
                first_idx = next(
                    i for i, existing in enumerate(slot.members)
                    if member_identity(existing) in seen_ids
                )
                new_members: list[SwitchMember] = []
                old_to_new: dict[int, int] = {}
                bundle_new_idx = -1
                for old_i, existing in enumerate(slot.members):
                    if member_identity(existing) in seen_ids:
                        if old_i == first_idx:
                            bundle_new_idx = len(new_members)
                            new_members.append(bm)
                        old_to_new[old_i] = bundle_new_idx
                    else:
                        old_to_new[old_i] = len(new_members)
                        new_members.append(existing)
                new_stages: list[list[int]] = []
                for stage in slot.stages:
                    mapped: list[int] = []
                    for old_i in stage:
                        ni = old_to_new.get(old_i)
                        if ni is not None and ni not in mapped:
                            mapped.append(ni)
                    new_stages.append(mapped)
                slot.members = new_members
                slot.stages = new_stages

        # 若任意部件组或换色组的 condition_triggers 中监听了这些原始部位，也合并为 BundleMember
        def _merge_triggers(triggers: list[SwitchMember]) -> list[SwitchMember]:
            if not any(member_identity(t) in seen_ids for t in triggers):
                return triggers
            new_trigs: list[SwitchMember] = []
            inserted = False
            for t in triggers:
                if member_identity(t) in seen_ids:
                    if not inserted:
                        new_trigs.append(bm)
                        inserted = True
                else:
                    new_trigs.append(t)
            return new_trigs

        for root in self._groups:
            for node in iter_groups(root):
                if node.condition_triggers:
                    node.condition_triggers = _merge_triggers(node.condition_triggers)
        for cg in self.color_groups():
            if cg.condition_triggers:
                cg.condition_triggers = _merge_triggers(cg.condition_triggers)

        self.groups_changed.emit()
        return bundle, ""

    def rename_part_bundle(self, bundle_id: str, new_name: str) -> bool:
        clean = new_name.strip()
        if not clean:
            return False
        bundle = self.bundle_by_id(bundle_id)
        if bundle is None or bundle.name == clean:
            return False
        bundle.name = clean
        self.groups_changed.emit()
        return True

    def dissolve_part_bundle(self, bundle_id: str) -> bool:
        """解散打包件，把所有引用原地展开还原为原始 DrawIndexedMember。"""
        bundle = self.bundle_by_id(bundle_id)
        if bundle is None:
            return False
        bm = BundleMember(bundle_id=bundle_id)

        # 1. 展开所有普通组挂载点
        for _g, slot in self.iter_all_slots(self._groups):
            if not any(same_member(m, bm) for m in slot.members):
                continue
            new_members: list[SwitchMember] = []
            old_to_new_list: dict[int, list[int]] = {}
            for old_i, existing in enumerate(slot.members):
                if same_member(existing, bm):
                    indices: list[int] = []
                    for raw in bundle.members:
                        indices.append(len(new_members))
                        new_members.append(raw)
                    old_to_new_list[old_i] = indices
                else:
                    old_to_new_list[old_i] = [len(new_members)]
                    new_members.append(existing)
            new_stages: list[list[int]] = []
            for stage in slot.stages:
                expanded_stage: list[int] = []
                for old_i in stage:
                    for ni in old_to_new_list.get(old_i, ()):
                        if ni not in expanded_stage:
                            expanded_stage.append(ni)
                new_stages.append(expanded_stage)
            slot.members = new_members
            slot.stages = new_stages

        # 2. 展开所有部件组和换色组的 condition_triggers
        def _expand_triggers(triggers: list[SwitchMember]) -> list[SwitchMember]:
            if not any(same_member(t, bm) for t in triggers):
                return triggers
            new_trigs: list[SwitchMember] = []
            seen_t: set[tuple[str, ...]] = set()
            for t in triggers:
                items = bundle.members if same_member(t, bm) else [t]
                for it in items:
                    ident = member_identity(it)
                    if ident not in seen_t:
                        seen_t.add(ident)
                        new_trigs.append(it)
            return new_trigs

        for root in self._groups:
            for node in iter_groups(root):
                if node.condition_triggers:
                    node.condition_triggers = _expand_triggers(node.condition_triggers)
        for cg in self.color_groups():
            if cg.condition_triggers:
                cg.condition_triggers = _expand_triggers(cg.condition_triggers)

        self._part_bundles = [b for b in self._part_bundles if b.id != bundle_id]
        self.groups_changed.emit()
        return True

    def root_groups(self) -> list:
        roots = [*self._groups, *self.color_groups()]
        ordered = [g for g in self._root_order if any(g is candidate for candidate in roots)]
        ordered.extend(g for g in roots if not any(g is candidate for candidate in ordered))
        # 内置常显组始终固定排在最前
        pinned = [g for g in ordered if isinstance(g, Group) and g.is_default_fixed]
        rest = [g for g in ordered if not (isinstance(g, Group) and g.is_default_fixed)]
        ordered = [*pinned, *rest]
        self._root_order = ordered
        return ordered

    def texture_project(self) -> TextureProject:
        roots = self.root_groups()
        order: list[str] = []
        for g in roots:
            if isinstance(g, ColorGroup):
                order.append("color:" + str(next(i for i, c in enumerate(self.color_groups()) if c is g)))
            else:
                order.append("ordinary:" + str(next(i for i, c in enumerate(self._groups) if c is g)))
        self._textures.group_order = order
        return self._textures

    def restore_textures(self, project: TextureProject) -> None:
        from app.core.textures import generated_texture_resources
        known = {r.name.casefold() for r in project.resources}
        if self._doc:
            project.resources.extend(r for r in generated_texture_resources(self._doc.raw_lines) if r.name.casefold() not in known)
        self._textures = project
        self._current_color = None
        self._root_order = []
        for key in project.group_order:
            kind, _, index = key.partition(":")
            if index.isdigit():
                if kind == "color":
                    candidates = project.color_groups
                elif kind == "ordinary":
                    candidates = self._groups
                else:
                    continue
                if int(index) < len(candidates):
                    candidate = candidates[int(index)]
                    if not any(g is candidate for g in self._root_order):
                        self._root_order.append(candidate)
        self.groups_changed.emit()

    def move_root_group(self, source, target) -> None:
        if (isinstance(source, Group) and source.is_default_fixed) or (
            isinstance(target, Group) and target.is_default_fixed
        ):
            return
        roots = self.root_groups()
        src = next(i for i, g in enumerate(roots) if g is source)
        dst = next(i for i, g in enumerate(roots) if g is target)
        roots.insert(dst, roots.pop(src))
        self._root_order = roots
        self._groups = [g for g in roots if isinstance(g, Group)]
        if self._current_group is not None:
            self._current_index = self._top_level_index_of(self._current_group)
        self.groups_changed.emit()
        self.current_group_changed.emit(-1 if self._current_color else self._current_index)

    def add_color_group(self, group: ColorGroup) -> None:
        self._textures.color_groups.append(group)
        self.root_groups()
        self._current_color = group
        self.groups_changed.emit()
        self.current_group_changed.emit(-1)
        self.current_slot_changed.emit(-1)

    def remove_color_group(self, group: ColorGroup) -> None:
        self._textures.color_groups.remove(group)
        self._current_color = None
        self.groups_changed.emit()
        self.current_group_changed.emit(self._current_index)
        self.current_slot_changed.emit(self._current_slot)

    def texture_owner(self, identity: str) -> ColorGroup | None:
        return next((g for g in self.color_groups() if identity in g.slots), None)

    def add_texture_slot(self, identity: str, default: str | None = None) -> None:
        group = self._current_color
        slot = next((s for s in self._doc.texture_slots if s.id == identity), None) if self._doc else None
        if group is None or slot is None or slot.reason or self.texture_owner(identity) is not None:
            raise ValueError(_("此贴图槽不能加入当前换色组"))
        if default is None:
            if len(slot.defaults) != 1:
                raise ValueError(_("请先选择默认冲突的资源"))
            default = slot.defaults[0]
        from app.core.textures import texture_source_records
        self._textures.source_records[identity] = texture_source_records(self._doc.raw_lines)[identity]
        group.slots.append(identity)
        group.stages[0][identity] = default
        self.groups_changed.emit()

    def remove_texture_slot(self, identity: str) -> None:
        group = self._current_color
        if group is None:
            return
        group.slots.remove(identity)
        for stage in group.stages:
            stage.pop(identity, None)
        self.groups_changed.emit()

    def set_texture_resource(self, identity: str, stage: int, resource: str | None) -> None:
        group = self._current_color
        if group is None or identity not in group.slots:
            return
        if resource is None:
            if stage == 0:
                raise ValueError(_("默认档不能沿用自身"))
            group.stages[stage].pop(identity, None)
        else:
            group.stages[stage][identity] = resource
        self.groups_changed.emit()

    def resources(self) -> list[TextureResource]:
        from app.core.textures import generated_texture_resources
        generated = {r.name.casefold() for r in generated_texture_resources(self._doc.raw_lines)} if self._doc else set()
        return [*(r for r in self._doc.texture_resources if r.name.casefold() not in generated), *self._textures.resources] if self._doc else list(self._textures.resources)

    def resource_references(self, name: str) -> list[str]:
        references = []
        for group in self.color_groups():
            for n, stage in enumerate(group.stages):
                references.extend(_("{group} / {slot} / 档 {stage}").format(group=group.name, slot=identity, stage=n) for identity, resource in stage.items() if resource.casefold() == name.casefold())
        if self._doc:
            from app.core.textures import restore_texture_sources, without_managed
            import re
            for line in without_managed(restore_texture_sources(self._doc.raw_lines)):
                if not line.lstrip().startswith((";", "[")) and re.search(r"(?<![\w.\\-])" + re.escape(name) + r"(?![\w.\\-])", line, re.I):
                    references.append(_("源 INI：") + line.strip())
        return references

    def register_resource(self, name: str, path: str, original: TextureResource | None = None) -> TextureResource:
        from app.core.textures import section_ranges, restore_texture_sources, without_managed, validate_registration
        if self._doc is None:
            raise ValueError(_("请先打开 INI"))
        if original and (not original.registered or any(ref.startswith(_("源 INI：")) for ref in self.resource_references(original.name))):
            raise ValueError(_("源资源或已有外部引用的资源不能修改"))
        occupied = {n for n, _, _ in section_ranges(without_managed(restore_texture_sources(self._doc.raw_lines)))}
        occupied.update(r.name for r in self._textures.resources if r is not original)
        name, path = validate_registration(name, path, occupied)
        if original:
            old_name = original.name
            for group in self.color_groups():
                for stage in group.stages:
                    for identity, resource in list(stage.items()):
                        if resource.casefold() == old_name.casefold():
                            stage[identity] = name
            original.name, original.path = name, path
            resource = original
        else:
            resource = TextureResource(name, path, True)
            self._textures.resources.append(resource)
        self.groups_changed.emit()
        return resource

    def remove_registered_resource(self, resource: TextureResource) -> None:
        if not resource.registered or self.resource_references(resource.name):
            raise ValueError(_("资源已引用或属于源 INI，不能移除登记"))
        self._textures.resources.remove(resource)
        self.groups_changed.emit()

    def used_variables(self) -> set[str]:
        from app.core.textures import restore_texture_sources, without_managed
        import re
        used = {
            slot.var.casefold()
            for node, slot in self.iter_all_slots(self._groups)
            if node.enable_switch and slot.var
        }
        used.update(g.var.casefold() for g in self.color_groups() if g.var)
        if self._doc:
            for line in without_managed(restore_texture_sources(self._doc.raw_lines)):
                if not line.lstrip().startswith(";"):
                    used.update(v.casefold() for v in re.findall(r"\$\w+", line))
        return used

    # ---- 切换组树 ----
    def groups(self) -> list[Group]:
        return self._groups

    def add_group(self, group: Group) -> None:
        self._groups.append(group)
        self.groups_changed.emit()
        self.set_current_group(len(self._groups) - 1)

    def set_groups(self, groups: list[Group]) -> None:
        """批量替换组列表（用于从工程文件恢复时）。

        会重置 current_index 到 0（若非空）或 -1（若空），并触发 groups_changed。
        """
        self._groups = list(groups)
        self._current_index = 0 if self._groups else -1
        self._current_group = self._groups[0] if self._groups else None
        self._current_slot = 0
        self.groups_changed.emit()
        self.current_group_changed.emit(self._current_index)
        self.current_slot_changed.emit(0 if self._groups else -1)

    def restore_project_configuration(
        self,
        groups: list[Group],
        fixed_group: FixedGroup,
        simple_skips: list[SimpleSkipMember],
        part_bundles: list[PartBundle] | None = None,
    ) -> None:
        """原子恢复工程配置，并把旧工程 fixed_members 无损合入内置默认常显组。"""
        self._groups = list(groups)
        dfg = self._ensure_default_fixed_group(insert_at_front=False)
        if fixed_group.members:
            slot0 = dfg.slots[0]
            if not slot0.stages:
                slot0.stages = [[]]
            for member in fixed_group.members:
                if not any(same_member(existing, member) for existing in slot0.members):
                    new_idx = len(slot0.members)
                    slot0.members.append(member)
                    slot0.stages[0].append(new_idx)
        self._simple_skips = list(simple_skips)
        self._part_bundles = list(part_bundles) if part_bundles is not None else []
        self._current_index = 0 if self._groups else -1
        self._current_group = self._groups[0] if self._groups else None
        self._current_slot = 0
        self.groups_changed.emit()
        self.current_group_changed.emit(self._current_index)
        self.current_slot_changed.emit(0 if self._groups else -1)

    def remove_group(self, idx: int) -> None:
        if not (0 <= idx < len(self._groups)):
            return
        if self._groups[idx].is_default_fixed:
            return

        old_group = self._current_group
        old_index = self._current_index
        old_slot = self._current_slot
        del self._groups[idx]

        if old_group is not None and self._group_in_tree(old_group):
            self._current_index = self._top_level_index_of(old_group)
        elif self._groups:
            self._current_index = min(idx, len(self._groups) - 1)
            self._current_group = self._groups[self._current_index]
            self._current_slot = 0
        else:
            self._current_index = -1
            self._current_group = None
            self._current_slot = 0

        changed_group = self._current_group is not old_group
        changed_index = self._current_index != old_index
        changed_slot = self._current_slot != old_slot
        self.groups_changed.emit()
        if changed_group or changed_index:
            self.current_group_changed.emit(self._current_index)
        if changed_group or changed_slot:
            self.current_slot_changed.emit(
                self._current_slot if self._current_group is not None else -1
            )

    def remove_child_group(self, parent: Group, child: Group) -> None:
        """从父组移除子组；用于子组删除。"""
        if child in parent.children:
            parent.children.remove(child)
            if self._current_group is child:
                self._current_group = parent
                self._current_index = self._top_level_index_of(parent)
                self._current_slot = 0
            self.groups_changed.emit()
            self.current_group_changed.emit(self._current_index)

    def remove_group_with_rules(self, idx: int) -> tuple[bool, str]:
        """删除顶层组；内置常显组或挂有子组时拦截。返回 (是否成功, 提示文案)。"""
        if not (0 <= idx < len(self._groups)):
            return False, ""
        group = self._groups[idx]
        if group.is_default_fixed:
            return False, _("内置「常显」组不可删除。")
        if self._group_has_children(group):
            return False, _group_has_children_message(group)
        self.remove_group(idx)
        return True, ""

    def move_group(self, old: int, new: int) -> None:
        """移动组顺序。new 是移动后的目标索引。"""
        if old == new:
            return
        if not (0 <= old < len(self._groups) and 0 <= new < len(self._groups)):
            return
        if self._groups[old].is_default_fixed or self._groups[new].is_default_fixed:
            return
        current_group = self.current_group()
        item = self._groups.pop(old)
        self._groups.insert(new, item)
        self.groups_changed.emit()
        self._current_slot = 0
        if current_group is not None and self._group_in_tree(current_group):
            self._current_index = self._top_level_index_of(current_group)
            self.current_group_changed.emit(self._current_index)
        elif current_group is not None:
            self._current_group = None
            self._current_index = -1
            self.current_group_changed.emit(-1)

    # ---- 当前选中（组 + 挂载点）----
    def current_index(self) -> int:
        return self._current_index

    def current_group(self) -> Group | None:
        return None if self._current_color is not None else self._current_group

    def _group_in_tree(self, group: Group) -> bool:
        stack = list(self._groups)
        while stack:
            node = stack.pop()
            if node is group:
                return True
            stack.extend(node.children)
        return False

    def _top_level_index_of(self, group: Group) -> int:
        for idx, node in enumerate(self._groups):
            if node is group:
                return idx
        return -1

    def set_current_group(self, idx: int) -> None:
        was_other = self._current_color is not None
        self._current_color = None
        if idx < 0 or idx >= len(self._groups):
            idx = -1
        new_group = self._groups[idx] if idx >= 0 else None
        changed_group = was_other or new_group is not self._current_group
        changed_slot = self._current_slot != 0
        self._current_index = idx
        self._current_group = new_group
        self._current_slot = 0
        if changed_group:
            self.current_group_changed.emit(idx)
        if changed_slot or changed_group:
            self.current_slot_changed.emit(0 if idx >= 0 else -1)

    def set_current_group_ref(
        self,
        group: Group,
        slot_index: int | None = None,
    ) -> None:
        """按对象引用选中任意节点（含子组）；可选同时定位到指定分表索引。

        仅当目标组与当前选中组不同时才重置分表为 0（除非显式传入 slot_index）；
        同一个组的重复选中不重置 current_slot，避免编辑后跳回分表 0。
        """
        if group is None or not self._group_in_tree(group):
            return
        target_slot = (
            slot_index
            if slot_index is not None and 0 <= slot_index < len(group.slots)
            else None
        )
        if group is self._current_group:
            slot_changed = target_slot is not None and target_slot != self._current_slot
            if slot_changed:
                self._current_slot = target_slot
            if self._current_color is not None:
                self._current_color = None
                self.current_group_changed.emit(self._current_index)
                self.current_slot_changed.emit(self._current_slot)
            elif slot_changed:
                self.current_slot_changed.emit(self._current_slot)
            return
        self._current_color = None
        old_slot = self._current_slot
        self._current_group = group
        self._current_index = self._top_level_index_of(group)
        self._current_slot = target_slot if target_slot is not None else 0
        self.current_group_changed.emit(self._current_index)
        if old_slot != self._current_slot:
            self.current_slot_changed.emit(self._current_slot)

    def current_slot_index(self) -> int:
        return self._current_slot

    def current_slot(self) -> StageSlot | None:
        g = self.current_group()
        if g is None or not (0 <= self._current_slot < len(g.slots)):
            return None
        return g.slots[self._current_slot]

    def set_current_slot(self, idx: int) -> None:
        g = self.current_group()
        if g is None:
            return
        if idx < 0 or idx >= len(g.slots):
            idx = 0
        if idx == self._current_slot:
            return
        self._current_slot = idx
        self.current_slot_changed.emit(idx)

    def notify_group_mutated(self) -> None:
        """成员/档位/属性变化后由外部调用，触发 UI 刷新。"""
        self.groups_changed.emit()

    # ---- 树辅助 ----
    @staticmethod
    def group_has_children(group: Group) -> bool:
        return bool(group.children)

    @staticmethod
    def iter_all_slots(groups: list[Group]):
        """遍历整棵树全部挂载点，产出 (组, slot)。"""
        stack = list(groups)
        while stack:
            node = stack.pop()
            for slot in node.slots:
                yield node, slot
            stack.extend(node.children)

    def find_group_path(self, groups: list[Group], target: Group) -> list[Group] | None:
        """返回从顶层组（含）到 target（含）的路径；找不到返回 None。"""
        for group in groups:
            path = self._find_group_path_inner(group, target)
            if path is not None:
                return path
        return None

    @staticmethod
    def _find_group_path_inner(root: Group, target: Group) -> list[Group] | None:
        if root is target:
            return [root]
        for child in root.children:
            sub = AppState._find_group_path_inner(child, target)
            if sub is not None:
                return [root, *sub]
        return None

    def parent_of(self, target: Group) -> tuple[Group, int] | None:
        """返回 target 的直接父组及其在 children 中的索引；顶层组返回 None。"""
        for group in self._groups:
            found = find_group_parent(group, target)
            if found is not None:
                return found
        return None

    # ---- 组内挂载点操作 ----
    def add_slot_to_current_group(
        self,
        parent_stage: int,
        parent_slot_index: int | None = None,
    ) -> bool:
        """给当前组新增一个分表（子组挂在父组某个档位）。

        仅子组有意义；根组恒 1 个挂载点。空档位（候选池为空）不能建挂载点。
        """
        g = self.current_group()
        current_slot = self.current_slot()
        if g is None or current_slot is None:
            return False
        target_parent_slot = (
            current_slot.parent_slot if parent_slot_index is None else parent_slot_index
        )
        return self.add_slot_to_group(g, target_parent_slot, parent_stage)

    def add_slot_to_group(
        self,
        g: Group,
        parent_slot_index: int,
        parent_stage: int,
    ) -> bool:
        """给指定子组新增一个分表并切到该分表。"""
        parent = self.parent_of(g)
        if parent is None:
            return False  # 根组不允许加挂载点
        parent_group, _child_index = parent
        if not (0 <= parent_slot_index < len(parent_group.slots)):
            return False
        parent_slot = parent_group.slots[parent_slot_index]
        if not (0 <= parent_stage < len(parent_slot.stages)):
            return False
        if not parent_slot.stages[parent_stage]:
            return False  # 空档位候选池为空，禁止挂载
        for slot in g.slots:
            if slot.parent_slot == parent_slot_index and slot.parent_stage == parent_stage:
                return False  # 同一父档不能挂两次
        g.slots.append(StageSlot(
            parent_slot=parent_slot_index,
            parent_stage=parent_stage,
            var=self._next_var_for(g),
        ))
        self._current_color = None
        self._current_group = g
        self._current_index = self._top_level_index_of(g)
        self._current_slot = len(g.slots) - 1
        self.groups_changed.emit()
        self.current_group_changed.emit(self._current_index)
        self.current_slot_changed.emit(self._current_slot)
        return True

    def available_mount_targets_for_child(
        self,
        child_group: Group,
    ) -> list[tuple[int, int, int, int]]:
        """返回子组可扩展挂载的全部上级目标：(parent_slot_idx, parent_stage_idx, free_count, total_count)。

        跨父组全部分表扫描，排除空档、已挂载档及全部部位均已被兄弟分支占用的档位。
        """
        parent = self.parent_of(child_group)
        if parent is None:
            return []
        parent_group, _child_index = parent
        parent_path = self.find_group_path(self._groups, parent_group)
        if parent_path is None:
            return []

        def member_is_available(member: SwitchMember) -> bool:
            if self.is_fixed_member(member):
                return False
            for owner, owner_slot in self.iter_all_slots(self._groups):
                if not any(same_member(existing, member) for existing in owner_slot.members):
                    continue
                owner_path = self.find_group_path(self._groups, owner)
                if owner_path is None:
                    continue
                owner_is_ancestor = (
                    owner is child_group
                    or (
                        len(owner_path) <= len(parent_path)
                        and all(a is b for a, b in zip(owner_path, parent_path))
                    )
                )
                if not owner_is_ancestor:
                    return False
            return True

        existing_mounts = {(s.parent_slot, s.parent_stage) for s in child_group.slots}
        targets: list[tuple[int, int, int, int]] = []
        for p_slot_idx, p_slot in enumerate(parent_group.slots):
            for stage_idx, stage in enumerate(p_slot.stages):
                if not stage or (p_slot_idx, stage_idx) in existing_mounts:
                    continue
                valid_members = [
                    p_slot.members[mi]
                    for mi in stage
                    if 0 <= mi < len(p_slot.members)
                ]
                if not valid_members:
                    continue
                free_count = sum(1 for m in valid_members if member_is_available(m))
                if free_count > 0:
                    targets.append((p_slot_idx, stage_idx, free_count, len(valid_members)))
        return targets

    def available_child_stages(
        self,
        parent: Group,
        parent_slot_index: int,
    ) -> list[int]:
        """返回仍有成员可分配给新并列子组的父档位。

        父组及其祖先链中的成员是新子组的候选来源；已被现有子分支、
        其他根分支或常显占用的成员不可再次分配。
        """
        if not (0 <= parent_slot_index < len(parent.slots)):
            return []
        parent_path = self.find_group_path(self._groups, parent)
        if parent_path is None:
            return []

        def member_is_available(member: SwitchMember) -> bool:
            if self.is_fixed_member(member):
                return False
            for owner, owner_slot in self.iter_all_slots(self._groups):
                if not any(same_member(existing, member) for existing in owner_slot.members):
                    continue
                owner_path = self.find_group_path(self._groups, owner)
                if owner_path is None:
                    continue
                owner_is_ancestor = (
                    len(owner_path) <= len(parent_path)
                    and all(a is b for a, b in zip(owner_path, parent_path))
                )
                if not owner_is_ancestor:
                    return False
            return True

        parent_slot = parent.slots[parent_slot_index]
        available: list[int] = []
        for stage_index, stage in enumerate(parent_slot.stages):
            if any(
                0 <= member_index < len(parent_slot.members)
                and member_is_available(parent_slot.members[member_index])
                for member_index in stage
            ):
                available.append(stage_index)
        return available

    def add_child_group(
        self,
        parent: Group,
        parent_slot_index: int,
        parent_stage: int,
    ) -> Group | None:
        """创建子组并挂载到父组指定的 (slot, stage)。

        同一父档允许并列多个子组；只有该档仍有未被其他分支占用的成员时
        才能创建。返回新建的子组；失败返回 None。
        """
        if not parent.enable_switch:
            return None
        if parent_stage not in self.available_child_stages(parent, parent_slot_index):
            return None
        child = Group(
            name=self._next_child_name(parent),
            key=self.next_key(),
            slots=[StageSlot(
                parent_slot=parent_slot_index,
                parent_stage=parent_stage,
            )],
        )
        child.slots[0].var = self._next_var_for(child)
        parent.children.append(child)
        self._current_slot = 0
        self.set_current_group_ref(child)
        self.groups_changed.emit()
        return child

    def _next_child_name(self, parent: Group) -> str:
        idx = 1
        while any(c.name == _("子组 {n}").format(n=idx) for c in parent.children):
            idx += 1
        return _("子组 {n}").format(n=idx)

    def used_keys(self) -> set[str]:
        from app.core.textures import restore_texture_sources, section_ranges, without_managed
        import re
        used = {
            " ".join(key.upper().split())
            for node, _slot in self.iter_all_slots(self._groups)
            if node.enable_switch
            for key in (node.key, node.back)
            if key
        }
        used.update(" ".join(key.upper().split()) for color in self.color_groups() for key in (color.key, color.back) if key)
        lines = without_managed(restore_texture_sources(self._doc.raw_lines)) if self._doc else []
        for name, start, end in section_ranges(lines):
            if name.casefold().startswith("key"):
                for line in lines[start + 1:end]:
                    match = re.match(r"\s*(?:key|back)\s*=\s*(.*?)\s*(?:;.*)?$", line, re.I)
                    if match:
                        used.add(" ".join(match[1].upper().split()))
        return used

    def next_key(self) -> str:
        used = self.used_keys()
        pool = [
            "VK_RIGHT", "VK_LEFT", "VK_UP", "VK_DOWN",
            *[f"VK_F{n}" for n in range(1, 13)],
            "VK_HOME", "VK_END", "VK_PRIOR", "VK_NEXT", "VK_RBUTTON", "VK_MBUTTON",
        ]
        return next((key for key in pool if key not in used), "VK_RIGHT")

    def remove_slot(self, idx: int) -> None:
        """移除当前组的第 idx 个挂载点（解除挂载，丢弃该挂载点配置）。"""
        self.remove_slot_with_rules(idx)

    def remove_slot_with_rules(self, idx: int) -> tuple[bool, str]:
        """安全移除当前子组的第 idx 个分表；保护唯一分表与下级唯一挂载。"""
        g = self.current_group()
        if g is None or not (0 <= idx < len(g.slots)):
            return False, ""
        if self.parent_of(g) is None or len(g.slots) <= 1:
            return False, _("至少保留一个分表；若不再需要请直接删除整个子组。")
        # 检查下级子组是否只挂在这个分表上
        for child in g.children:
            mounted_here = [s for s in child.slots if s.parent_slot == idx]
            if mounted_here and len(mounted_here) >= len(child.slots):
                return False, _("此分表下挂有下级子组「{name}」的唯一分表，请先删除该下级子组。").format(
                    name=child.name
                )
        for child in g.children:
            child.slots = [s for s in child.slots if s.parent_slot != idx]
            for s in child.slots:
                if s.parent_slot > idx:
                    s.parent_slot -= 1
        del g.slots[idx]
        if self._current_slot >= len(g.slots):
            self._current_slot = max(0, len(g.slots) - 1)
        self.groups_changed.emit()
        self.current_slot_changed.emit(self._current_slot)
        return True, ""

    def _next_var_for(self, g: Group) -> str:
        used = self.used_variables()
        idx = 1
        while f"$switch{idx}" in used:
            idx += 1
        return f"$switch{idx}"

    def _group_has_children(self, group: Group) -> bool:
        return bool(group.children)

    # ---- 成员归属 ----
    def fixed_group(self) -> FixedGroup:
        """过渡期兼容接口：常显成员已统一收拢至内置默认常显组，此处返回空容器避免双写。"""
        return FixedGroup()

    def set_fixed_group(self, group: FixedGroup) -> None:
        dfg = self._ensure_default_fixed_group(insert_at_front=False)
        slot0 = dfg.slots[0]
        slot0.members = list(group.members)
        slot0.stages = [list(range(len(slot0.members)))]
        self.groups_changed.emit()

    def member_owner(self, member: SwitchMember) -> Group | None:
        """返回成员所属的第一个部件组（含内置常显组）；链内重复时返回最先出现的。

        parts_pool 用它判断置灰与右键可用性。要精确定位到挂载点用
        member_position()。
        """
        for group, slot in self.iter_all_slots(self._groups):
            if any(same_member(existing, member) for existing in slot.members):
                return group
        return None

    def member_position(self, member: SwitchMember) -> tuple[Group, StageSlot] | None:
        """精确返回成员所在 (组, 挂载点)；未找到返回 None。"""
        for group, slot in self.iter_all_slots(self._groups):
            if any(same_member(existing, member) for existing in slot.members):
                return group, slot
        return None

    def is_fixed_member(self, member: SwitchMember) -> bool:
        dfg = self.default_fixed_group()
        if dfg is None or not dfg.slots:
            return False
        return any(
            same_member(existing, member)
            for existing in dfg.slots[0].members
        )

    def toggle_fixed_member(self, member: SwitchMember) -> bool:
        dfg = self._ensure_default_fixed_group(insert_at_front=False)
        slot0 = dfg.slots[0]
        if not slot0.stages:
            slot0.stages = [[]]
        for index, existing in enumerate(slot0.members):
            if same_member(existing, member):
                del slot0.members[index]
                slot0.stages = [
                    [i - 1 if i > index else i for i in stage if i != index]
                    for stage in slot0.stages
                ]
                self.groups_changed.emit()
                return True
        if isinstance(member, DrawIndexedMember) and self.bundle_owner(member) is not None:
            return False
        if self.member_owner(member) is not None:
            return False
        new_idx = len(slot0.members)
        slot0.members.append(member)
        # 普通部件/打包件默认勾选（常显）；简单跳过 IB 默认取消勾选（始终跳过）
        if not isinstance(member, SimpleSkipMember):
            slot0.stages[0].append(new_idx)
        self._sort_group_members(dfg, slot0)
        self.groups_changed.emit()
        return True

    # ---- 候选池 ----
    def candidate_members(self) -> list[SwitchMember]:
        """当前挂载点的候选池。

        根组挂载点为全部部位（None 表示不限制）；子组挂载点 = 对应父档
        已勾选的成员列表。
        """
        group = self.current_group()
        slot = self.current_slot()
        if group is None or slot is None:
            return []
        parent = self.parent_of(group)
        if parent is None:
            return []  # 根组：由调用方显示全部（见 PoolController）
        parent_group, _child_index = parent
        parent_slot_index = slot.parent_slot
        if not (0 <= parent_slot_index < len(parent_group.slots)):
            return []
        parent_slot = parent_group.slots[parent_slot_index]
        if not (0 <= slot.parent_stage < len(parent_slot.stages)):
            return []
        stage = parent_slot.stages[slot.parent_stage]
        return [parent_slot.members[i] for i in stage if 0 <= i < len(parent_slot.members)]

    def member_allowed_in_chain(
        self,
        member: SwitchMember,
        group: Group,
        slot: StageSlot,
    ) -> bool:
        """成员是否能加入 (group, slot)：同链允许、跨链禁止、已打包互斥。"""
        if isinstance(member, DrawIndexedMember) and self.bundle_owner(member) is not None:
            return False
        target_path = self.find_group_path(self._groups, group)
        if target_path is None:
            return False
        for owner, owner_slot in self.iter_all_slots(self._groups):
            if not any(same_member(existing, member) for existing in owner_slot.members):
                continue
            if owner is group and owner_slot is slot:
                return False  # 同一挂载点重复加入
            owner_path = self.find_group_path(self._groups, owner)
            if owner_path is None:
                continue
            if self._paths_same_chain(owner_path, target_path):
                continue
            return False  # 跨链
        return True

    def is_candidate_member(self, member: SwitchMember) -> bool:
        """成员在当前挂载点是否可用（可拖入）。

        根组挂载点不设候选池限制，返回 True；子挂载点只允许
        对应父档已勾选的成员（候选池）。
        """
        group = self.current_group()
        if group is None:
            return True
        parent = self.parent_of(group)
        if parent is None:
            return True
        return any(same_member(existing, member) for existing in self.candidate_members())

    def is_managed_in_current_mount(self, member: SwitchMember) -> bool:
        """成员在当前挂载点视角是否已占用（左栏标 ✓ 并禁拖）。

        占用判定：
            - 已在当前挂载点 → 占用；
            - 已在树中其他位置（含内置常显组），且与当前挂载点不同链 → 占用，
              因为跨链互斥、不可再加入；
            - 只在同一条祖先链上（如父档勾选、同级祖先节点）→ 不算占用，
              视为候选可拖入当前子组。
        """
        slot = self.current_slot()
        group = self.current_group()
        if isinstance(member, DrawIndexedMember) and self.bundle_owner(member) is not None:
            return True
        if slot is not None and any(
            same_member(existing, member) for existing in slot.members
        ):
            return True
        if group is None:
            return any(
                same_member(existing, member)
                for _owner, owner_slot in self.iter_all_slots(self._groups)
                for existing in owner_slot.members
            )
        current_path = self.find_group_path(self._groups, group)
        if current_path is None:
            return False
        for owner, owner_slot in self.iter_all_slots(self._groups):
            if not any(
                same_member(existing, member) for existing in owner_slot.members
            ):
                continue
            if owner is group and owner_slot is slot:
                continue
            owner_path = self.find_group_path(self._groups, owner)
            if owner_path is None:
                continue
            if self._paths_same_chain(owner_path, current_path):
                continue  # 同链来源：候选，不占用
            return True  # 跨链：已占用
        return False

    @staticmethod
    def _paths_same_chain(
        left: list[Group],
        right: list[Group],
    ) -> bool:
        """两条组路径是否在同一条祖先链上（一条是另一条的前缀）。

        按对象身份比较，避免 dataclass 值相等造成误判。
        """
        shorter, longer = (left, right) if len(left) <= len(right) else (right, left)
        return all(a is b for a, b in zip(longer, shorter))

    def add_member_to_current_group(self, member: SwitchMember) -> bool:
        """把成员加入当前组当前挂载点；校验候选池与互斥。"""
        group = self.current_group()
        slot = self.current_slot()
        if group is None or slot is None:
            return False
        # 候选池校验（根组不限制）
        parent = self.parent_of(group)
        if parent is not None:
            candidates = self.candidate_members()
            if not any(same_member(existing, member) for existing in candidates):
                return False
        if not self.member_allowed_in_chain(member, group, slot):
            return False
        if any(same_member(existing, member) for existing in slot.members):
            return False
        new_idx = len(slot.members)
        slot.members.append(member)
        if not slot.stages:
            slot.stages.append([])
        if not group.enable_switch:
            # 单列显示模式：普通件/打包件默认勾选；简单跳过在无前提固定组默认不勾（始终跳过），有前提组默认勾选
            should_check = (
                not isinstance(member, SimpleSkipMember)
                or group.enable_condition
            )
            if should_check:
                slot.stages[0].append(new_idx)
        self._sort_group_members(group, slot)
        self.groups_changed.emit()
        return True

    # ---- 档位操作（只作用于当前挂载点）----
    def add_stage_to_current_slot(self) -> None:
        g = self.current_group()
        slot = self.current_slot()
        if g is None or slot is None or not g.enable_switch:
            return
        slot.sync_stage_names()
        slot.stages.append([])
        slot.stage_names.append("")
        self.groups_changed.emit()

    def rename_stage(self, stage_idx: int, name: str) -> None:
        """重命名当前分表的第 stage_idx 档（空字符串表示恢复默认 '档 N'）。"""
        g = self.current_group()
        slot = self.current_slot()
        if g is None or slot is None or not g.enable_switch or not (0 <= stage_idx < len(slot.stages)):
            return
        slot.sync_stage_names()
        cleaned = name.strip()
        if slot.stage_names[stage_idx] == cleaned:
            return
        slot.stage_names[stage_idx] = cleaned
        self.groups_changed.emit()

    def duplicate_stage(self, stage_idx: int) -> int:
        """在右侧复制当前分表的第 stage_idx 档，同步后方子组的 parent_stage。返回新档位索引。"""
        g = self.current_group()
        slot = self.current_slot()
        if g is None or slot is None or not g.enable_switch or not (0 <= stage_idx < len(slot.stages)):
            return -1
        slot_index = self._slot_index_in(g, slot)
        slot.sync_stage_names()
        insert_at = stage_idx + 1
        slot.stages.insert(insert_at, list(slot.stages[stage_idx]))
        src_name = slot.stage_names[stage_idx]
        dup_name = _("{name} 副本").format(name=src_name) if src_name else ""
        slot.stage_names.insert(insert_at, dup_name)
        for child in g.children:
            for s in child.slots:
                if s.parent_slot == slot_index and s.parent_stage >= insert_at:
                    s.parent_stage += 1
        self.groups_changed.emit()
        return insert_at

    def set_stage_all_checked(self, stage_idx: int, checked: bool) -> None:
        """全选或清空当前分表的指定档位。"""
        slot = self.current_slot()
        if slot is None or not (0 <= stage_idx < len(slot.stages)):
            return
        new_members = list(range(len(slot.members))) if checked else []
        if slot.stages[stage_idx] == new_members:
            return
        slot.stages[stage_idx] = new_members
        self.groups_changed.emit()

    def set_member_all_stages(self, member_idx: int, checked: bool) -> None:
        """在当前分表的所有档位中勾选或取消指定成员。"""
        slot = self.current_slot()
        if slot is None or not (0 <= member_idx < len(slot.members)):
            return
        changed = False
        for stage in slot.stages:
            if checked and member_idx not in stage:
                stage.append(member_idx)
                changed = True
            elif not checked and member_idx in stage:
                stage.remove(member_idx)
                changed = True
        if changed:
            self.groups_changed.emit()

    def remove_last_stage_from_current_slot(self) -> tuple[bool, str]:
        """删除当前挂载点的最后一个档位；挂有子组时拦截并返回 (是否成功, 提示)。"""
        slot = self.current_slot()
        if slot is None or not slot.stages:
            return False, ""
        stage_idx = len(slot.stages) - 1
        return self.delete_stage_with_rules(stage_idx)

    def delete_stage_with_rules(self, stage_idx: int) -> tuple[bool, str]:
        """删除当前挂载点的第 stage_idx 个档位。

        联动规则：
            - 档位上挂有子组且该子组还有其他挂载点 → 允许，解除该挂载点；
            - 档位上挂有子组且是最后挂载点 → 禁止；
            - 无子组 → 直接删除；
            - 无论该档是否直接挂有子组，所有挂在更靠后档位上的子组 `parent_stage` 必须同步减 1。
        返回 (是否成功, 提示文案)。
        """
        g = self.current_group()
        slot = self.current_slot()
        if g is None or slot is None:
            return False, ""
        slot_index = self._slot_index_in(g, slot)
        if not (0 <= stage_idx < len(slot.stages)):
            return False, ""

        mounted_children = self._children_mounted_on(g, slot_index, stage_idx)
        if not mounted_children:
            slot.sync_stage_names()
            del slot.stages[stage_idx]
            if stage_idx < len(slot.stage_names):
                del slot.stage_names[stage_idx]
            # 关键：所有挂在更靠后档位上的子组 parent_stage 必须同步平移
            for child in g.children:
                for s in child.slots:
                    if s.parent_slot == slot_index and s.parent_stage > stage_idx:
                        s.parent_stage -= 1
            self.groups_changed.emit()
            return True, ""

        # 档位上挂了子组：检查是否还有别的挂载点，且该子分表没有唯一依赖的孙子组
        affected: list[Group] = []
        for child in mounted_children:
            if len(child.slots) <= 1:
                return False, _("该档位下挂有子组，且这是子组最后一个挂载点。\n请先删除该档位下的子组。")
            removed_indices = [
                idx for idx, s in enumerate(child.slots)
                if s.parent_slot == slot_index and s.parent_stage == stage_idx
            ]
            for grandchild in child.children:
                if grandchild.slots and all(gs.parent_slot in removed_indices for gs in grandchild.slots):
                    return False, _("该档位下的子组「{child}」还挂有下级子组「{gc}」，请先删除下级子组。").format(
                        child=child.name, gc=grandchild.name
                    )
            affected.append(child)

        # 允许：解除挂载（丢弃挂在这些档位的子组挂载点，并维护孙子组 parent_slot）
        for child in affected:
            removed_indices = [
                idx for idx, s in enumerate(child.slots)
                if s.parent_slot == slot_index and s.parent_stage == stage_idx
            ]
            for r_idx in reversed(removed_indices):
                for grandchild in child.children:
                    grandchild.slots = [gs for gs in grandchild.slots if gs.parent_slot != r_idx]
                    for gs in grandchild.slots:
                        if gs.parent_slot > r_idx:
                            gs.parent_slot -= 1
                del child.slots[r_idx]

        slot.sync_stage_names()
        del slot.stages[stage_idx]
        if stage_idx < len(slot.stage_names):
            del slot.stage_names[stage_idx]
        # 全部子组（不仅 affected）挂在更靠后档位上的 parent_stage 统一平移
        for child in g.children:
            for s in child.slots:
                if s.parent_slot == slot_index and s.parent_stage > stage_idx:
                    s.parent_stage -= 1
        self.groups_changed.emit()
        msg = _("已删除档位 {n}，并解除其下挂载的子组。").format(n=stage_idx)
        return True, msg

    def move_stage_in_current_slot(self, stage_idx: int, delta: int) -> None:
        """当前挂载点内移动档位；同步重算 stage_names 与子组 parent_stage。"""
        g = self.current_group()
        slot = self.current_slot()
        if g is None or slot is None:
            return
        target = stage_idx + delta
        if not (0 <= stage_idx < len(slot.stages) and 0 <= target < len(slot.stages)):
            return
        slot_index = self._slot_index_in(g, slot)
        slot.sync_stage_names()
        stage = slot.stages.pop(stage_idx)
        slot.stages.insert(target, stage)
        name = slot.stage_names.pop(stage_idx)
        slot.stage_names.insert(target, name)
        # 同步挂载状态：被移动档位上的子挂载点 parent_stage 跟着变
        for child in g.children:
            for s in child.slots:
                if s.parent_slot != slot_index:
                    continue
                if s.parent_stage == stage_idx:
                    s.parent_stage = target
                elif stage_idx < s.parent_stage <= target and delta > 0:
                    s.parent_stage -= 1
                elif target <= s.parent_stage < stage_idx and delta < 0:
                    s.parent_stage += 1
        self.groups_changed.emit()

    # ---- 嵌套语义与展示辅助 ----
    def children_on_stage(
        self,
        parent_group: Group,
        parent_slot_idx: int,
        parent_stage_idx: int,
    ) -> list[tuple[Group, int]]:
        """返回挂载在 (parent_group, parent_slot_idx, parent_stage_idx) 的全部 (子组, 子分表索引)。"""
        result: list[tuple[Group, int]] = []
        for child in parent_group.children:
            for c_slot_idx, c_slot in enumerate(child.slots):
                if c_slot.parent_slot == parent_slot_idx and c_slot.parent_stage == parent_stage_idx:
                    result.append((child, c_slot_idx))
        return result

    def child_controlling_member(
        self,
        parent_group: Group,
        parent_slot_idx: int,
        parent_stage_idx: int,
        member: SwitchMember,
    ) -> Group | None:
        """返回在指定父档中实际接管了 member（在子组任意档位勾选）的子组；未被接管返回 None。"""
        target_id = member_identity(member)
        for child, c_slot_idx in self.children_on_stage(parent_group, parent_slot_idx, parent_stage_idx):
            c_slot = child.slots[c_slot_idx]
            for stage in c_slot.stages:
                for mi in stage:
                    if 0 <= mi < len(c_slot.members) and member_identity(c_slot.members[mi]) == target_id:
                        return child
        return None

    def passthrough_members_for_stage(
        self,
        parent_group: Group,
        parent_slot_idx: int,
        parent_stage_idx: int,
    ) -> list[SwitchMember]:
        """返回指定父档中已勾选但未被该档任何子组接管的「本档常驻（直出）」成员。"""
        if not (0 <= parent_slot_idx < len(parent_group.slots)):
            return []
        p_slot = parent_group.slots[parent_slot_idx]
        if not (0 <= parent_stage_idx < len(p_slot.stages)):
            return []
        taken: set[tuple[str, ...]] = set()
        for child, c_slot_idx in self.children_on_stage(parent_group, parent_slot_idx, parent_stage_idx):
            c_slot = child.slots[c_slot_idx]
            for stage in c_slot.stages:
                for mi in stage:
                    if 0 <= mi < len(c_slot.members):
                        taken.add(member_identity(c_slot.members[mi]))
        out: list[SwitchMember] = []
        for mi in p_slot.stages[parent_stage_idx]:
            if 0 <= mi < len(p_slot.members):
                m = p_slot.members[mi]
                if member_identity(m) not in taken:
                    out.append(m)
        return out

    def passthrough_members_for_slot(
        self,
        group: Group,
        slot_idx: int,
    ) -> list[SwitchMember]:
        """子组视角：返回其对应父档中未被任何子组接管、会自动一起显示的常驻成员。"""
        parent = self.parent_of(group)
        if parent is None or not (0 <= slot_idx < len(group.slots)):
            return []
        parent_group, _child_idx = parent
        slot = group.slots[slot_idx]
        return self.passthrough_members_for_stage(parent_group, slot.parent_slot, slot.parent_stage)

    def sibling_subgroups_for_slot(
        self,
        group: Group,
        slot_idx: int,
    ) -> list[tuple[Group, int, int]]:
        """返回与 (group, slot_idx) 挂在同一父档的同级并列子组：[(子组, 分表索引, 成员数)]。"""
        parent = self.parent_of(group)
        if parent is None or not (0 <= slot_idx < len(group.slots)):
            return []
        parent_group, _child_idx = parent
        slot = group.slots[slot_idx]
        siblings: list[tuple[Group, int, int]] = []
        for child, c_slot_idx in self.children_on_stage(parent_group, slot.parent_slot, slot.parent_stage):
            if child is group:
                continue
            siblings.append((child, c_slot_idx, len(child.slots[c_slot_idx].members)))
        return siblings

    def member_cross_chain_owner(self, member: SwitchMember) -> Group | None:
        """若 member 因跨链（被其他根组或同级分支占用）而无法加入当前挂载点，返回占用组。"""
        group = self.current_group()
        slot = self.current_slot()
        if slot is not None and any(same_member(existing, member) for existing in slot.members):
            return None
        if self.is_fixed_member(member):
            return None
        current_path = self.find_group_path(self._groups, group) if group is not None else None
        for owner, owner_slot in self.iter_all_slots(self._groups):
            if not any(same_member(existing, member) for existing in owner_slot.members):
                continue
            if group is None:
                return owner
            if owner is group and owner_slot is slot:
                continue
            owner_path = self.find_group_path(self._groups, owner)
            if owner_path is None or current_path is None:
                continue
            if self._paths_same_chain(owner_path, current_path):
                continue
            return owner
        return None

    def stage_display_label(self, slot: StageSlot, stage_idx: int) -> str:
        """返回档位显示名：已命名时为 '0 · 穿鞋'，未命名时为本地化 '档 0'。"""
        name = slot.stage_short_name(stage_idx)
        if name:
            return f"{stage_idx} · {name}"
        return _("档 {n}").format(n=stage_idx)

    def stage_summary_text(self, slot: StageSlot, stage_idx: int) -> str:
        """返回档位部位简述，例如 '6 部位：穿鞋身体 等' 或 '空档位'。"""
        if not (0 <= stage_idx < len(slot.stages)):
            return _("空档位")
        names: list[str] = []
        for mi in slot.stages[stage_idx]:
            if 0 <= mi < len(slot.members):
                m = slot.members[mi]
                if isinstance(m, BundleMember):
                    bundle = self.bundle_by_id(m.bundle_id)
                    label = bundle.name if bundle is not None else m.bundle_id
                elif isinstance(m, SimpleSkipMember):
                    label = m.name
                else:
                    label = m.label or _("<未命名>")
                # 去掉尾部 (顶点数) 让摘要更紧凑
                short = label.rsplit(" (", 1)[0].strip() if " (" in label else label
                names.append(short or label)
        if not names:
            return _("空档位")
        if len(names) == 1:
            return _("1 部位：{first}").format(first=names[0])
        return _("{count} 部位：{first} 等").format(count=len(names), first=names[0])

    def slot_mount_short_label(self, group: Group, slot_idx: int) -> str:
        """返回子分表的挂载来源简述，例如 '0 · 穿鞋'（若父组有多分表则带上级区分）。"""
        parent = self.parent_of(group)
        if parent is None or not (0 <= slot_idx < len(group.slots)):
            return ""
        parent_group, _child_idx = parent
        slot = group.slots[slot_idx]
        if not (0 <= slot.parent_slot < len(parent_group.slots)):
            return _("分表 {n}").format(n=slot_idx + 1)
        p_slot = parent_group.slots[slot.parent_slot]
        stage_lbl = self.stage_display_label(p_slot, slot.parent_stage)
        if len(parent_group.slots) > 1:
            grand_lbl = self.slot_mount_short_label(parent_group, slot.parent_slot)
            if grand_lbl:
                return f"{grand_lbl} › {stage_lbl}"
        return stage_lbl

    def slot_breadcrumb(self, group: Group, slot_idx: int) -> str:
        """返回根到当前分表的可读面包屑，例如 '鞋 › 0 · 穿鞋 › 腿部'。"""
        parts: list[str] = [group.name]
        cur_group = group
        cur_slot_idx = slot_idx
        visited: set[int] = set()
        while id(cur_group) not in visited:
            visited.add(id(cur_group))
            parent = self.parent_of(cur_group)
            if parent is None:
                break
            parent_group, _child_idx = parent
            if not (0 <= cur_slot_idx < len(cur_group.slots)):
                parts.append(parent_group.name)
                break
            cur_slot = cur_group.slots[cur_slot_idx]
            if 0 <= cur_slot.parent_slot < len(parent_group.slots):
                p_slot = parent_group.slots[cur_slot.parent_slot]
                parts.append(self.stage_display_label(p_slot, cur_slot.parent_stage))
            parts.append(parent_group.name)
            cur_group = parent_group
            cur_slot_idx = cur_slot.parent_slot
        parts.reverse()
        return " › ".join(parts)

    def slot_condition_expr(self, group: Group, slot_idx: int) -> str:
        """返回该分表 Key Section 的完整生效 condition 表达式（含路径与生效前提）。"""
        from app.core.condition_solver import solve_group_condition, wrap_for_and
        from app.core.ini_writer import slot_path_conditions
        paths = slot_path_conditions(self._groups)
        parts = ["$active == 1"]
        path_cond = paths.get((id(group), slot_idx), "")
        if path_cond:
            parts.append(wrap_for_and(path_cond))
        if group.enable_condition:
            res = solve_group_condition(group, self._groups, self._part_bundles)
            if res.show_condition:
                parts.append(wrap_for_and(res.show_condition))
        return " && ".join(parts)

    def original_constant_vars(self) -> set[str]:
        """返回原 INI 非托管区 [Constants] 中已声明的变量名集合（小写）。"""
        if self._doc is None:
            return set()
        from app.core.ini_writer import (
            _collect_existing_constant_vars,
            _find_section_ranges,
            _strip_iswm_ranges,
        )
        cleaned = _strip_iswm_ranges(self._doc.raw_lines)
        ranges = _find_section_ranges(cleaned)
        return {v.casefold() for v in _collect_existing_constant_vars(cleaned, ranges)}

    def validate_slot_var(
        self,
        group: Group | ColorGroup,
        slot_idx: int,
        raw_var: str,
    ) -> str | None:
        """校验变量语法、组内/换色组重名、原 [Constants] 冲突和 Key Section 冲突。"""
        if isinstance(group, Group) and not group.enable_switch:
            return None
        import re
        from app.core.ini_writer import group_key_section_conflicts
        cleaned = raw_var.strip()
        if not cleaned:
            return _("变量名不能为空。")
        var_body = cleaned.lstrip("$")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", var_body):
            return _("变量名只能包含英文字母、数字和下划线，且不能以数字开头。")
        full_var = "$" + var_body
        folded = full_var.casefold()
        if folded == "$active":
            return _("变量名不能使用保留变量 $active。")
        if folded in self.original_constant_vars():
            return _("变量 {var} 已在原 INI 的 [Constants] 中定义，请换一个变量名。").format(var=full_var)
        # 检查其他分表或换色组重名
        for node, s in self.iter_all_slots(self._groups):
            if not node.enable_switch or not s.var:
                continue
            for idx, own in enumerate(node.slots):
                if own is s:
                    s_idx = idx
                    break
            else:
                s_idx = 0
            if isinstance(group, Group) and node is group and s_idx == slot_idx:
                continue
            if s.var.casefold() == folded:
                return _("变量 {var} 已被「{name}」使用。").format(var=full_var, name=node.name)
        for cg in self.color_groups():
            if cg is group:
                continue
            if cg.var.casefold() == folded:
                return _("变量 {var} 已被换色组「{name}」使用。").format(var=full_var, name=cg.name)
        # 检查 Key Section 冲突（只针对当前分表）
        doc = self._doc
        conflicts = group_key_section_conflicts(
            self._groups,
            tuple(doc.source_section_names) if doc is not None else (),
            self.color_groups(),
        )
        key_tuple = (id(group), 0 if isinstance(group, ColorGroup) else slot_idx)
        conflict_sec = conflicts.get(key_tuple)
        if conflict_sec:
            return _("将生成重复 Section：[{section}]").format(section=conflict_sec)
        return None

    def key_conflict_warning(self, group: Group | ColorGroup) -> str | None:
        """检查当前组的按键是否与其他组（不含合法的父子链同键）或原 INI Key 冲突。"""
        if isinstance(group, Group) and not group.enable_switch:
            return None
        keys = [
            " ".join(k.upper().split())
            for k in (group.key, group.back)
            if k and k.strip()
        ]
        if not keys:
            return _("按键不能为空。")
        if len(keys) == 2 and keys[0] == keys[1]:
            return _("按键与反向按键不能相同。")
        key_set = set(keys)
        my_path = self.find_group_path(self._groups, group) if isinstance(group, Group) else None
        # 检查其他启用切换的普通组（排除同链父子合法复用同一按键的情况）
        for other_root in self._groups:
            stack = [other_root]
            while stack:
                other = stack.pop()
                stack.extend(other.children)
                if other is group or not other.enable_switch:
                    continue
                if my_path is not None:
                    other_path = self.find_group_path(self._groups, other)
                    if other_path is not None and self._paths_same_chain(my_path, other_path):
                        continue
                other_keys = {
                    " ".join(k.upper().split())
                    for k in (other.key, other.back)
                    if k and k.strip()
                }
                overlap = key_set & other_keys
                if overlap:
                    return _("按键 {key} 与「{name}」重复。").format(
                        key=next(iter(overlap)), name=other.name
                    )
        # 检查换色组
        for cg in self.color_groups():
            if cg is group:
                continue
            other_keys = {
                " ".join(k.upper().split())
                for k in (cg.key, cg.back)
                if k and k.strip()
            }
            overlap = key_set & other_keys
            if overlap:
                return _("按键 {key} 与换色组「{name}」重复。").format(
                    key=next(iter(overlap)), name=cg.name
                )
        return None

    # ---- 成员删除与级联 ----
    def delete_member_from_current_slot(self, member_idx: int) -> tuple[bool, str]:
        """从当前挂载点删除成员；子挂载点引用同一成员时级联删除。

        返回 (是否成功, 影响的挂载点说明文案)。
        """
        g = self.current_group()
        slot = self.current_slot()
        if g is None or slot is None:
            return False, ""
        if not (0 <= member_idx < len(slot.members)):
            return False, ""
        member = slot.members[member_idx]
        identity = member_identity(member)
        slot_index = self._slot_index_in(g, slot)

        del slot.members[member_idx]

        def remap(i: int) -> int | None:
            if i == member_idx:
                return None
            return i - 1 if i > member_idx else i

        slot.stages = [
            [j for j in (remap(i) for i in stage) if j is not None]
            for stage in slot.stages
        ]

        # 级联清理子挂载点中的同一成员
        affected: list[str] = []

        def clean_subtree(node: Group) -> None:
            for child_slot in node.slots:
                for i in range(len(child_slot.members) - 1, -1, -1):
                    if member_identity(child_slot.members[i]) != identity:
                        continue
                    del child_slot.members[i]
                    def remap2(j: int) -> int | None:
                        if j == i:
                            return None
                        return j - 1 if j > i else j
                    child_slot.stages = [
                        [k for k in (remap2(j) for j in stage) if k is not None]
                        for stage in child_slot.stages
                    ]
                    affected.append(_("{name} › 档 {stage}").format(
                        name=node.name, stage=child_slot.parent_stage,
                    ))
            for child in node.children:
                clean_subtree(child)

        for child in g.children:
            clean_subtree(child)

        self.groups_changed.emit()
        msg = ""
        if affected:
            msg = _("并级联移除了子组挂载点中的同一成员：{list}").format(
                list="、".join(affected),
            )
        return True, msg

    def switch_member_in_current_slot(self, m_idx: int, target: int) -> None:
        """在当前挂载点 members 中交换两个成员，同步档位索引。"""
        g = self.current_group()
        slot = self.current_slot()
        if g is None or slot is None:
            return
        if not (0 <= m_idx < len(slot.members) and 0 <= target < len(slot.members)):
            return
        slot.members[m_idx], slot.members[target] = slot.members[target], slot.members[m_idx]

        def remap(i: int) -> int:
            if i == m_idx:
                return target
            if i == target:
                return m_idx
            return i
        slot.stages = [[remap(i) for i in stage] for stage in slot.stages]
        self.groups_changed.emit()

    def _slot_index_in(self, group: Group, slot: StageSlot) -> int:
        for idx, s in enumerate(group.slots):
            if s is slot:
                return idx
        return 0

    def _children_mounted_on(
        self,
        group: Group,
        slot_index: int,
        stage_idx: int,
    ) -> list[Group]:
        """返回挂载在 (slot_index, stage_idx) 下的子组。"""
        result: list[Group] = []
        for child in group.children:
            if any(
                s.parent_slot == slot_index and s.parent_stage == stage_idx
                for s in child.slots
            ):
                result.append(child)
        return result

    def _sort_group_members(self, group: Group, slot: StageSlot) -> None:
        if self._doc is None or not slot.members:
            return
        section_order = {
            name: index for index, name in enumerate(self._doc.sections.keys())
        }
        draw_order = {
            (section, call.raw_args or ""): index
            for section, calls in self._doc.sections.items()
            for index, call in enumerate(calls)
        }

        def key(member: SwitchMember) -> tuple[int, int]:
            if isinstance(member, BundleMember):
                bundle = self.bundle_by_id(member.bundle_id)
                if bundle and bundle.members:
                    first = bundle.members[0]
                    return (
                        section_order.get(first.section, 9998),
                        draw_order.get((first.section, first.raw_args), 9998),
                    )
                return 9998, 9998
            section_index = section_order.get(member.section, 9999)
            if isinstance(member, SimpleSkipMember):
                return section_index, 9999
            return section_index, draw_order.get(
                (member.section, member.raw_args), 9999
            )

        indexed = list(enumerate(slot.members))
        sorted_indexed = sorted(indexed, key=lambda item: key(item[1]))
        old_to_new = {
            old_index: new_index
            for new_index, (old_index, _member) in enumerate(sorted_indexed)
        }
        slot.members = [member for _old_index, member in sorted_indexed]
        slot.stages = [
            [old_to_new[index] for index in stage if index in old_to_new]
            for stage in slot.stages
        ]

    # ---- 简单跳过 IB ----
    def simple_skips(self) -> list[SimpleSkipMember]:
        return self._simple_skips

    def set_simple_skips(self, members: list[SimpleSkipMember]) -> None:
        self._simple_skips = list(members)
        self.groups_changed.emit()

    def add_simple_skip(self, member: SimpleSkipMember) -> None:
        self._simple_skips.append(member)
        self.groups_changed.emit()

    def is_simple_skip_in_group(self, member: SimpleSkipMember) -> bool:
        return any(
            isinstance(existing, SimpleSkipMember)
            and existing.section.casefold() == member.section.casefold()
            for _node, slot in self.iter_all_slots(self._groups)
            for existing in slot.members
        )

    def is_simple_skip_managed(self, member: SimpleSkipMember) -> bool:
        return self.member_owner(member) is not None

    def update_simple_skip(
        self,
        member: SimpleSkipMember,
        section: str,
        hash_value: str,
    ) -> None:
        old_section = member.section
        old_hash = member.hash
        member.section = section
        member.hash = hash_value

        def _sync_member_list(items: list[SwitchMember]) -> None:
            for existing in items:
                if (
                    isinstance(existing, SimpleSkipMember)
                    and existing is not member
                    and existing.section.casefold() == old_section.casefold()
                    and existing.hash == old_hash
                ):
                    existing.section = section
                    existing.hash = hash_value

        for _node, slot in self.iter_all_slots(self._groups):
            _sync_member_list(slot.members)
        for root in self._groups:
            for node in iter_groups(root):
                _sync_member_list(node.condition_triggers)
        for cg in self.color_groups():
            _sync_member_list(cg.condition_triggers)
        self.groups_changed.emit()

    def remove_simple_skip(self, member: SimpleSkipMember) -> None:
        self._simple_skips = [
            existing for existing in self._simple_skips if existing is not member
        ]

        def _is_target(existing: SwitchMember) -> bool:
            return (
                isinstance(existing, SimpleSkipMember)
                and existing.section.casefold() == member.section.casefold()
                and existing.hash == member.hash
            )

        for node, slot in self.iter_all_slots(self._groups):
            old_to_new: dict[int, int] = {}
            kept = []
            for old_index, existing in enumerate(slot.members):
                if _is_target(existing):
                    continue
                old_to_new[old_index] = len(kept)
                kept.append(existing)
            slot.members = kept
            slot.stages = [
                [old_to_new[index] for index in stage if index in old_to_new]
                for stage in slot.stages
            ]
        for root in self._groups:
            for node in iter_groups(root):
                if node.condition_triggers:
                    node.condition_triggers = [t for t in node.condition_triggers if not _is_target(t)]
        for cg in self.color_groups():
            if cg.condition_triggers:
                cg.condition_triggers = [t for t in cg.condition_triggers if not _is_target(t)]
        self.groups_changed.emit()

    def next_simple_skip_section(self) -> str:
        used = {
            name.casefold()
            for name in (self._doc.source_section_names if self._doc is not None else [])
        }
        used.update(member.section.casefold() for member in self._simple_skips)
        base = f"{SIMPLE_SKIP_SECTION_PREFIX}SimpleSkipIB"
        if base.casefold() not in used:
            return base
        suffix = 2
        while f"{base}{suffix}".casefold() in used:
            suffix += 1
        return f"{base}{suffix}"

    # ---- 游戏类型 ----
    def game(self) -> GameKind:
        return self._game

    def set_game(self, game: GameKind) -> None:
        if game == self._game:
            return
        self._game = game
        self.game_changed.emit(game)


def _group_has_children_message(group: Group) -> str:
    return _("切换组「{name}」下还有子切换组，请先删除子组。").format(
        name=group.name,
    )