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
    SIMPLE_SKIP_SECTION_PREFIX,
    FixedGroup,
    Group,
    IniDocument,
    SimpleSkipMember,
    StageSlot,
    SwitchMember,
    find_group_parent,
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

    def __init__(self) -> None:
        super().__init__()
        self._doc: IniDocument | None = None
        self._groups: list[Group] = []
        self._fixed_group = FixedGroup()
        self._simple_skips: list[SimpleSkipMember] = []
        self._current_index: int = -1
        self._current_group: Group | None = None
        self._current_slot: int = 0
        self._game: GameKind = GameKind.AUTO
        self._textures = TextureProject()
        self._current_color: ColorGroup | None = None
        self._root_order: list = []
        self._resource_preview_errors: dict = {}

    # ---- 文档 ----
    def document(self) -> IniDocument | None:
        return self._doc

    def set_document(self, doc: IniDocument | None) -> None:
        self._doc = doc
        self._resource_preview_errors.clear()
        from app.core.textures import generated_texture_resources
        self._textures = TextureProject(resources=generated_texture_resources(doc.raw_lines) if doc else [])
        self._current_color = None
        self._root_order = []
        # 切换 ini 时清空组、常显成员和简单跳过项
        self._groups = []
        self._fixed_group = FixedGroup()
        self._simple_skips = []
        self._current_index = -1
        self._current_group = None
        self._current_slot = 0
        self.document_changed.emit(doc)
        self.groups_changed.emit()
        self.current_group_changed.emit(-1)
        self.current_slot_changed.emit(-1)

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

    def root_groups(self) -> list:
        roots = [*self._groups, *self.color_groups()]
        ordered = [g for g in self._root_order if any(g is candidate for candidate in roots)]
        ordered.extend(g for g in roots if not any(g is candidate for candidate in ordered))
        self._root_order = ordered
        return ordered

    def texture_project(self) -> TextureProject:
        roots = self.root_groups()
        self._textures.group_order = [
            ("color:" + str(next(i for i, c in enumerate(self.color_groups()) if c is g)))
            if isinstance(g, ColorGroup) else ("ordinary:" + str(next(i for i, c in enumerate(self._groups) if c is g)))
            for g in roots
        ]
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
                candidates = project.color_groups if kind == "color" else self._groups
                if int(index) < len(candidates):
                    candidate = candidates[int(index)]
                    if not any(g is candidate for g in self._root_order):
                        self._root_order.append(candidate)
        self.groups_changed.emit()

    def move_root_group(self, source, target) -> None:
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
        used = {slot.var.casefold() for _, slot in self.iter_all_slots(self._groups)}
        used.update(g.var.casefold() for g in self.color_groups())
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
    ) -> None:
        """原子恢复工程配置，只发布一次完整状态。"""
        self._groups = list(groups)
        self._fixed_group = fixed_group
        self._simple_skips = list(simple_skips)
        self._current_index = 0 if self._groups else -1
        self._current_group = self._groups[0] if self._groups else None
        self._current_slot = 0
        self.groups_changed.emit()
        self.current_group_changed.emit(self._current_index)
        self.current_slot_changed.emit(0 if self._groups else -1)

    def remove_group(self, idx: int) -> None:
        if not (0 <= idx < len(self._groups)):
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
        """删除顶层组；挂有子组时拦截。返回 (是否成功, 提示文案)。"""
        if not (0 <= idx < len(self._groups)):
            return False, ""
        group = self._groups[idx]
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
        was_color = self._current_color is not None
        self._current_color = None
        if idx < 0 or idx >= len(self._groups):
            idx = -1
        new_group = self._groups[idx] if idx >= 0 else None
        changed_group = was_color or new_group is not self._current_group
        changed_slot = self._current_slot != 0
        self._current_index = idx
        self._current_group = new_group
        self._current_slot = 0
        if changed_group:
            self.current_group_changed.emit(idx)
        if changed_slot or changed_group:
            self.current_slot_changed.emit(0 if idx >= 0 else -1)

    def set_current_group_ref(self, group: Group) -> None:
        """按对象引用选中任意节点（含子组）。

        仅当目标组与当前选中组不同时才切换并重置挂载点；
        同一个组的重复选中（如 group_list 刷新回显）不重置 current_slot，
        避免编辑后跳回挂载点 0。
        """
        if group is None or not self._group_in_tree(group):
            return
        if group is self._current_group:
            if self._current_color is not None:
                self._current_color = None
                self.current_group_changed.emit(self._current_index)
                self.current_slot_changed.emit(self._current_slot)
            return
        self._current_color = None
        old_slot = self._current_slot
        self._current_group = group
        self._current_index = self._top_level_index_of(group)
        self._current_slot = 0
        self.current_group_changed.emit(self._current_index)
        if old_slot != 0:
            self.current_slot_changed.emit(0)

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
    def add_slot_to_current_group(self, parent_stage: int) -> bool:
        """给当前组新增一个挂载点（子组挂在父组某个档位）。

        仅子组有意义；根组恒 1 个挂载点。空档位（候选池为空）不能建挂载点。
        """
        g = self.current_group()
        current_slot = self.current_slot()
        if g is None or current_slot is None:
            return False
        parent = self.parent_of(g)
        if parent is None:
            return False  # 根组不允许加挂载点
        parent_group, _child_index = parent
        parent_slot_index = current_slot.parent_slot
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
        self._current_slot = len(g.slots) - 1
        self.groups_changed.emit()
        self.current_slot_changed.emit(self._current_slot)
        return True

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
        used = {" ".join(key.upper().split()) for node, _slot in self.iter_all_slots(self._groups) for key in (node.key, node.back) if key}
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
        g = self.current_group()
        if g is None or not (0 <= idx < len(g.slots)):
            return
        del g.slots[idx]
        if self._current_slot >= len(g.slots):
            self._current_slot = max(0, len(g.slots) - 1)
        self.groups_changed.emit()
        self.current_slot_changed.emit(self._current_slot)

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
        return self._fixed_group

    def set_fixed_group(self, group: FixedGroup) -> None:
        self._fixed_group = group
        self.groups_changed.emit()

    def member_owner(self, member: SwitchMember) -> Group | FixedGroup | None:
        """返回成员所属的第一个组或常显组；链内重复时返回最先出现的。

        parts_pool 用它判断置灰与右键可用性。要精确定位到挂载点用
        member_position()。
        """
        for group, slot in self.iter_all_slots(self._groups):
            if any(same_member(existing, member) for existing in slot.members):
                return group
        if any(
            same_member(existing, member)
            for existing in self._fixed_group.members
        ):
            return self._fixed_group
        return None

    def member_position(self, member: SwitchMember) -> tuple[Group, StageSlot] | None:
        """精确返回成员所在 (组, 挂载点)；未找到返回 None。"""
        for group, slot in self.iter_all_slots(self._groups):
            if any(same_member(existing, member) for existing in slot.members):
                return group, slot
        return None

    def is_fixed_member(self, member: SwitchMember) -> bool:
        return any(
            same_member(existing, member)
            for existing in self._fixed_group.members
        )

    def toggle_fixed_member(self, member: SwitchMember) -> bool:
        for index, existing in enumerate(self._fixed_group.members):
            if same_member(existing, member):
                del self._fixed_group.members[index]
                self.groups_changed.emit()
                return True
        if self.member_owner(member) is not None:
            return False
        self._fixed_group.members.append(member)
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
        """成员是否能加入 (group, slot)：同链允许、跨链禁止、常显互斥。"""
        if any(same_member(existing, member) for existing in self._fixed_group.members):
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
            - 已在当前挂载点或常显 → 占用；
            - 已在树中其他位置，且与当前挂载点不同链（跨根组/跨分支）→ 占用，
              因为跨链互斥、不可再加入；
            - 只在同一条祖先链上（如父档勾选、同级祖先节点）→ 不算占用，
              视为候选可拖入当前子组。
        """
        slot = self.current_slot()
        group = self.current_group()
        if slot is not None and any(
            same_member(existing, member) for existing in slot.members
        ):
            return True
        if any(
            same_member(existing, member)
            for existing in self._fixed_group.members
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
        """把成员加入当前组当前挂载点；校验候选池与跨链互斥。"""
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
        slot.members.append(member)
        if not slot.stages:
            slot.stages.append([])
        self._sort_group_members(group, slot)
        self.groups_changed.emit()
        return True

    # ---- 档位操作（只作用于当前挂载点）----
    def add_stage_to_current_slot(self) -> None:
        slot = self.current_slot()
        if slot is None:
            return
        if len(slot.stages) < 1:
            slot.stages.append([])
        else:
            slot.stages.append([])
        self.groups_changed.emit()

    def remove_last_stage_from_current_slot(self) -> None:
        """删除当前挂载点的最后一个档位；挂有子组时拦截。"""
        slot = self.current_slot()
        if slot is None or not slot.stages:
            return
        stage_idx = len(slot.stages) - 1
        ok, _msg = self.delete_stage_with_rules(stage_idx)
        if ok:
            self.groups_changed.emit()

    def delete_stage_with_rules(self, stage_idx: int) -> tuple[bool, str]:
        """删除当前挂载点的第 stage_idx 个档位。

        联动规则：
            - 档位上挂有子组且该子组还有其他挂载点 → 允许，解除该挂载点；
            - 档位上挂有子组且是最后挂载点 → 禁止；
            - 无子组 → 直接删除。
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
            del slot.stages[stage_idx]
            self.groups_changed.emit()
            return True, ""

        # 档位上挂了子组：检查是否还有别的挂载点
        affected: list[Group] = []
        blocked = False
        for child in mounted_children:
            if len(child.slots) <= 1:
                blocked = True
                break
            affected.append(child)
        if blocked:
            return False, _("该档位下挂有子组，且这是子组最后一个挂载点。\n请先删除该档位下的子组。")

        # 允许：解除挂载（丢弃挂在这些档位的子组挂载点）
        for child in affected:
            child.slots = [
                s for s in child.slots
                if not (s.parent_slot == slot_index and s.parent_stage == stage_idx)
            ]
        del slot.stages[stage_idx]
        # 同一子组挂在更靠后的档位上的 parent_stage 平移
        for child in affected:
            for s in child.slots:
                if s.parent_slot == slot_index and s.parent_stage > stage_idx:
                    s.parent_stage -= 1
        self.groups_changed.emit()
        msg = _("已删除档位 {n}，并解除其下挂载的子组。").format(n=stage_idx)
        return True, msg

    def move_stage_in_current_slot(self, stage_idx: int, delta: int) -> None:
        """当前挂载点内移动档位；同步重算子组 parent_stage。"""
        g = self.current_group()
        slot = self.current_slot()
        if g is None or slot is None:
            return
        target = stage_idx + delta
        if not (0 <= stage_idx < len(slot.stages) and 0 <= target < len(slot.stages)):
            return
        slot_index = self._slot_index_in(g, slot)
        stage = slot.stages.pop(stage_idx)
        slot.stages.insert(target, stage)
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
        for existing in self._fixed_group.members:
            if (
                isinstance(existing, SimpleSkipMember)
                and existing is not member
                and existing.section.casefold() == old_section.casefold()
                and existing.hash == old_hash
            ):
                existing.section = section
                existing.hash = hash_value
        for _node, slot in self.iter_all_slots(self._groups):
            for existing in slot.members:
                if (
                    isinstance(existing, SimpleSkipMember)
                    and existing is not member
                    and existing.section.casefold() == old_section.casefold()
                    and existing.hash == old_hash
                ):
                    existing.section = section
                    existing.hash = hash_value
        self.groups_changed.emit()

    def remove_simple_skip(self, member: SimpleSkipMember) -> None:
        self._simple_skips = [
            existing for existing in self._simple_skips if existing is not member
        ]
        self._fixed_group.members = [
            existing
            for existing in self._fixed_group.members
            if not (
                isinstance(existing, SimpleSkipMember)
                and existing.section.casefold() == member.section.casefold()
                and existing.hash == member.hash
            )
        ]
        for node, slot in self.iter_all_slots(self._groups):
            old_to_new: dict[int, int] = {}
            kept = []
            for old_index, existing in enumerate(slot.members):
                if (
                    isinstance(existing, SimpleSkipMember)
                    and existing.section.casefold() == member.section.casefold()
                    and existing.hash == member.hash
                ):
                    continue
                old_to_new[old_index] = len(kept)
                kept.append(existing)
            slot.members = kept
            slot.stages = [
                [old_to_new[index] for index in stage if index in old_to_new]
                for stage in slot.stages
            ]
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