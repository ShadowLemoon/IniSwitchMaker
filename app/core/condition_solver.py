"""统一组模型（Group / ColorGroup）与打包件（PartBundle）的共享条件求解器。

供 `ini_writer.py`、`preview.py`、`group_meta_bar.py` 与 `group_list.py` 共用，
确保写回 INI、预览摘要和实时条件展示 100% 同语义。

核心特性：
- 有效条件递归传播：若组 A 含生效前提 P_A，则成员 M 在组 A 的有效条件为 P_A && S_M。
- DNF 化简与子集吸收：自动消去矛盾、冗余与子集冗余（例如 (A && B) || A == A）。
- 严格兼容 3DMigoto/XXMI：仅使用 `==`、`!=`、`&&`、`||` 与括号，绝不使用 `!`。
- DAG 防环：求解期检测循环依赖并返回 `has_cycle=True`，同时提供 UI 候选过滤。
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.models import (
    BundleMember,
    DrawIndexedMember,
    Group,
    LinkMode,
    PartBundle,
    StageSlot,
    SwitchMember,
    bundles_map,
    expand_member,
    iter_groups,
    member_identity,
)

# 原子比较：(var, stage_index, is_equal)，True 表示 var == stage，False 表示 var != stage
Atom = tuple[str, int, bool]
# 合取子句：所有原子以 && 连接；空 frozenset 表示恒真 True
Clause = frozenset[Atom]
# 析取范式：所有子句以 || 连接；空 tuple 表示恒假 False，(frozenset(),) 表示恒真 True
DNF = tuple[Clause, ...]

TRUE_DNF: DNF = (frozenset(),)
FALSE_DNF: DNF = ()
_MAX_DNF_CLAUSES = 64


@dataclass(frozen=True)
class ConditionResult:
    """组前提或条件表达式的求解结果。"""

    show_condition: str
    """满足条件时的 INI 表达式；always_true 或 always_false 时为空串。"""

    hide_condition: str
    """条件不满足（逻辑非，用于 SimpleSkipMember）的 INI 表达式；恒真/恒假时为空串。"""

    always_true: bool
    """条件恒真。"""

    always_false: bool
    """条件恒假。"""

    missing_triggers: tuple[SwitchMember, ...] = ()
    """已不在任何部件组中的失效依赖成员。"""

    has_cycle: bool = False
    """是否检测到循环依赖。"""

    dnf: DNF = FALSE_DNF
    """化简后的内部 DNF 表示，供上游递归传播与合并使用。"""


# 向后兼容别名
LinkConditionResult = ConditionResult


def wrap_for_and(expr: str) -> str:
    """当 expr 含顶层 || 时加括号，安全拼入 && 链。"""
    s = expr.strip()
    if not s:
        return ""
    if _has_top_level_op(s, "||"):
        return f"({s})"
    return s


def wrap_for_or(expr: str) -> str:
    """当 expr 含顶层 && 时加括号，安全拼入 || 链。"""
    s = expr.strip()
    if not s:
        return ""
    if _has_top_level_op(s, "&&"):
        return f"({s})"
    return s


def _has_top_level_op(expr: str, op: str) -> bool:
    depth = 0
    i = 0
    n = len(expr)
    op_len = len(op)
    while i < n:
        ch = expr[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and expr[i : i + op_len] == op:
            return True
        i += 1
    return False


def _simplify_clause(
    clause: Clause,
    stage_counts: dict[str, int],
) -> Clause | None:
    """化简单个合取子句；若矛盾返回 None。"""
    if not clause:
        return frozenset()

    by_var: dict[str, tuple[set[int], set[int]]] = {}
    for var, stage, is_eq in clause:
        eqs, neqs = by_var.setdefault(var, (set(), set()))
        if is_eq:
            eqs.add(stage)
        else:
            neqs.add(stage)

    result: set[Atom] = set()
    for var, (eqs, neqs) in by_var.items():
        if len(eqs) > 1:
            return None
        if eqs:
            s = next(iter(eqs))
            if s in neqs:
                return None
            result.add((var, s, True))
        else:
            total = stage_counts.get(var, 0)
            if total > 0:
                remaining = [i for i in range(total) if i not in neqs]
                if not remaining:
                    return None
                if len(remaining) == 1:
                    result.add((var, remaining[0], True))
                    continue
            for s in neqs:
                result.add((var, s, False))
    return frozenset(result)


def _simplify_dnf(
    clauses: Sequence[Clause],
    stage_counts: dict[str, int],
) -> DNF:
    """化简 DNF：矛盾消去、子集吸收（(A && B) || A == A）与单变量全档覆盖归约。"""
    cleaned: list[Clause] = []
    seen: set[Clause] = set()
    for c in clauses:
        sc = _simplify_clause(c, stage_counts)
        if sc is None:
            continue
        if not sc:
            return TRUE_DNF
        if sc not in seen:
            seen.add(sc)
            cleaned.append(sc)

    if not cleaned:
        return FALSE_DNF

    # 子集吸收：按长度升序，保留最简子句
    cleaned.sort(key=len)
    absorbed: list[Clause] = []
    for c in cleaned:
        if any(existing <= c for existing in absorbed):
            continue
        absorbed.append(c)

    # 单变量全档覆盖归约：若某组子句仅有同一变量 v 的 eq 原子不同且覆盖 0..total-1，则消去 v
    changed = True
    while changed and absorbed:
        changed = False
        by_rest: dict[tuple[Clause, str], set[int]] = {}
        for c in absorbed:
            for atom in c:
                var, stage, is_eq = atom
                if is_eq and stage_counts.get(var, 0) > 0:
                    rest = c - {atom}
                    by_rest.setdefault((rest, var), set()).add(stage)
        for (rest, var), stages in by_rest.items():
            total = stage_counts.get(var, 0)
            if total > 0 and len(stages) >= total and all(i in stages for i in range(total)):
                if not rest:
                    return TRUE_DNF
                absorbed = [
                    c for c in absorbed
                    if not (rest <= c and len(c) == len(rest) + 1)
                ]
                absorbed.append(rest)
                # 再次做子集吸收
                absorbed.sort(key=len)
                dedup: list[Clause] = []
                for c in absorbed:
                    if not any(existing <= c for existing in dedup):
                        dedup.append(c)
                absorbed = dedup
                changed = True
                break

    return tuple(absorbed)


def _or_dnf(a: DNF, b: DNF, stage_counts: dict[str, int]) -> DNF:
    if a == TRUE_DNF or b == TRUE_DNF:
        return TRUE_DNF
    if not a:
        return b
    if not b:
        return a
    return _simplify_dnf([*a, *b], stage_counts)


def _and_dnf(a: DNF, b: DNF, stage_counts: dict[str, int]) -> DNF:
    if not a or not b:
        return FALSE_DNF
    if a == TRUE_DNF:
        return b
    if b == TRUE_DNF:
        return a
    combined: list[Clause] = []
    for ca in a:
        for cb in b:
            combined.append(ca | cb)
            if len(combined) > _MAX_DNF_CLAUSES * 4:
                break
        if len(combined) > _MAX_DNF_CLAUSES * 4:
            break
    return _simplify_dnf(combined, stage_counts)


def _negate_atom(atom: Atom) -> Atom:
    return (atom[0], atom[1], not atom[2])


def _negate_dnf(dnf: DNF, stage_counts: dict[str, int]) -> tuple[DNF | None, str]:
    """对 DNF 取逻辑非，返回 (negated_dnf_or_none, formatted_expr)。

    若 DNF 展开可控（<= _MAX_DNF_CLAUSES），返回精确化简后的 DNF 及其格式化文本；
    否则直接用 De Morgan 格式化为无 `!` 文本（negated_dnf 返回 None）。
    """
    if not dnf:
        return TRUE_DNF, ""
    if dnf == TRUE_DNF:
        return FALSE_DNF, ""

    # 单变量快速路径：精确求补集档位
    if all(len(c) == 1 for c in dnf):
        vars_used = {next(iter(c))[0] for c in dnf}
        if len(vars_used) == 1:
            var = next(iter(vars_used))
            total = stage_counts.get(var, 0)
            if total > 0:
                active: set[int] = set()
                for c in dnf:
                    _, s, is_eq = next(iter(c))
                    if is_eq:
                        active.add(s)
                    else:
                        active.update(i for i in range(total) if i != s)
                inactive = [i for i in range(total) if i not in active]
                if not inactive:
                    return FALSE_DNF, ""
                if len(inactive) == total:
                    return TRUE_DNF, ""
                if len(active) == 1:
                    s0 = next(iter(active))
                    neg_dnf: DNF = (frozenset({(var, s0, False)}),)
                    return neg_dnf, f"{var} != {s0}"
                if len(inactive) == 1:
                    s0 = inactive[0]
                    neg_dnf = (frozenset({(var, s0, True)}),)
                    return neg_dnf, f"{var} == {s0}"
                if len(inactive) <= len(active):
                    neg_dnf = tuple(frozenset({(var, s, True)}) for s in inactive)
                    return neg_dnf, " || ".join(f"{var} == {s}" for s in inactive)
                neg_clause = frozenset((var, s, False) for s in sorted(active))
                return (neg_clause,), " && ".join(f"{var} != {s}" for s in sorted(active))

    # 尝试精确 DNF 取反：~(C1 || C2 || ...) = (~C1) && (~C2) && ...
    acc: DNF = TRUE_DNF
    overflow = False
    for clause in dnf:
        clause_neg: DNF = tuple(frozenset({_negate_atom(atom)}) for atom in clause)
        if len(acc) * len(clause_neg) > _MAX_DNF_CLAUSES * 2:
            overflow = True
            break
        acc = _and_dnf(acc, clause_neg, stage_counts)
        if not acc:
            return FALSE_DNF, ""
        if len(acc) > _MAX_DNF_CLAUSES:
            overflow = True
            break

    if not overflow:
        if acc == TRUE_DNF:
            return TRUE_DNF, ""
        if not acc:
            return FALSE_DNF, ""
        return acc, _format_dnf(acc, var_order=_collect_var_order(dnf))

    # 兜底：直接 De Morgan 格式化（无 `!`）
    var_order = _collect_var_order(dnf)
    neg_terms: list[str] = []
    for clause in dnf:
        sorted_atoms = _sort_atoms(clause, var_order)
        if len(sorted_atoms) == 1:
            neg_terms.append(_format_atom(_negate_atom(sorted_atoms[0])))
        else:
            inner = " || ".join(_format_atom(_negate_atom(a)) for a in sorted_atoms)
            neg_terms.append(f"({inner})")
    return None, " && ".join(neg_terms)


def _collect_var_order(dnf: DNF) -> dict[str, int]:
    order: dict[str, int] = {}
    for clause in dnf:
        for var, _s, _eq in sorted(clause, key=lambda a: (a[0], a[1], not a[2])):
            if var not in order:
                order[var] = len(order)
    return order


def _sort_atoms(clause: Clause, var_order: dict[str, int]) -> list[Atom]:
    return sorted(
        clause,
        key=lambda a: (var_order.get(a[0], 999999), a[0], a[1], not a[2]),
    )


def _format_atom(atom: Atom) -> str:
    var, stage, is_eq = atom
    return f"{var} == {stage}" if is_eq else f"{var} != {stage}"


def _format_clause(clause: Clause, var_order: dict[str, int]) -> str:
    return " && ".join(_format_atom(a) for a in _sort_atoms(clause, var_order))


def _format_dnf(dnf: DNF, var_order: dict[str, int] | None = None) -> str:
    if not dnf or dnf == TRUE_DNF:
        return ""
    order = var_order if var_order is not None else _collect_var_order(dnf)
    ordered_clauses = sorted(
        dnf,
        key=lambda c: tuple(
            (order.get(a[0], 999999), a[0], a[1], not a[2])
            for a in _sort_atoms(c, order)
        ),
    )
    parts = [_format_clause(c, order) for c in ordered_clauses]
    if len(parts) == 1:
        return parts[0]
    wrapped = [f"({p})" if " && " in p else p for p in parts]
    return " || ".join(wrapped)


def _slot_matches_target(
    slot_member: SwitchMember,
    target_id: tuple[str, ...],
    target: SwitchMember,
    bundles_by_id: dict[str, PartBundle],
) -> bool:
    """判断 slot 内的成员是否匹配被监听目标。"""
    if member_identity(slot_member) == target_id:
        return True
    if isinstance(target, DrawIndexedMember) and isinstance(slot_member, BundleMember):
        return any(
            member_identity(raw) == target_id
            for raw in expand_member(slot_member, bundles_by_id)
        )
    return False


def _collect_all_stage_counts(groups: Sequence[Group]) -> dict[str, int]:
    """收集整棵组树中所有启用切换的挂载点变量总档位数。"""
    counts: dict[str, int] = {}
    for root in groups:
        for node in iter_groups(root):
            if not node.enable_switch:
                continue
            for slot in node.slots:
                if slot.var and slot.var.startswith("$") and slot.stages:
                    counts[slot.var] = len(slot.stages)
    return counts


def _collect_trigger_dnf(
    target: SwitchMember,
    groups: Sequence[Group],
    bundles_by_id: dict[str, PartBundle],
    stage_counts: dict[str, int],
    visiting: frozenset[int],
    var_order: dict[str, int],
) -> tuple[bool, DNF, bool]:
    """在所有部件组中反查 target 的有效显示条件 DNF。

    返回 `(found_in_groups, effective_dnf, has_cycle)`。
    """
    target_id = member_identity(target)
    found = False
    has_cycle = False
    acc: DNF = FALSE_DNF

    def visit_switch_slot(
        group: Group,
        slot: StageSlot,
        slot_index: int,
        prefix: DNF,
    ) -> None:
        nonlocal found, has_cycle, acc
        if not slot.var or not slot.var.startswith("$") or not slot.stages:
            return
        if slot.var not in var_order:
            var_order[slot.var] = len(var_order)

        mounted: dict[int, list[tuple[Group, StageSlot, int]]] = {}
        taken_by_stage: dict[int, set[tuple[str, ...]]] = {}
        for child in group.children:
            for child_slot_idx, child_slot in enumerate(child.slots):
                if child_slot.parent_slot != slot_index:
                    continue
                mounted.setdefault(child_slot.parent_stage, []).append(
                    (child, child_slot, child_slot_idx)
                )
                expanded_taken: set[tuple[str, ...]] = set()
                for stage in child_slot.stages:
                    for mi in stage:
                        if 0 <= mi < len(child_slot.members):
                            cm = child_slot.members[mi]
                            expanded_taken.add(member_identity(cm))
                            for raw in expand_member(cm, bundles_by_id):
                                expanded_taken.add(member_identity(raw))
                taken_by_stage.setdefault(child_slot.parent_stage, set()).update(
                    expanded_taken
                )

        matched_indices: list[int] = []
        for idx, m in enumerate(slot.members):
            if _slot_matches_target(m, target_id, target, bundles_by_id):
                found = True
                matched_indices.append(idx)

        if prefix == FALSE_DNF:
            # 前提恒假时不产出有效子句，但仍需遍历子组以准确统计 found_in_groups
            for stage_idx in range(len(slot.stages)):
                for child, child_slot, child_slot_idx in mounted.get(stage_idx, []):
                    visit_switch_slot(child, child_slot, child_slot_idx, FALSE_DNF)
            return

        for stage_idx, stage in enumerate(slot.stages):
            stage_atom: DNF = (frozenset({(slot.var, stage_idx, True)}),)
            cur_dnf = _and_dnf(prefix, stage_atom, stage_counts)
            taken = taken_by_stage.get(stage_idx, set())

            if matched_indices and any(mi in stage for mi in matched_indices):
                if target_id not in taken:
                    acc = _or_dnf(acc, cur_dnf, stage_counts)

            for child, child_slot, child_slot_idx in mounted.get(stage_idx, []):
                child_prefix = cur_dnf
                if child.enable_condition:
                    child_res = _solve_group_condition_internal(
                        child, groups, bundles_by_id, stage_counts, visiting, var_order
                    )
                    if child_res.has_cycle:
                        has_cycle = True
                        return
                    child_prefix = _and_dnf(cur_dnf, child_res.dnf, stage_counts)
                visit_switch_slot(child, child_slot, child_slot_idx, child_prefix)

    for root in groups:
        if not root.enable_switch:
            if not root.slots:
                continue
            slot = root.slots[0]
            matched_indices = [
                idx
                for idx, m in enumerate(slot.members)
                if _slot_matches_target(m, target_id, target, bundles_by_id)
            ]
            if not matched_indices:
                continue
            found = True
            if id(root) in visiting:
                has_cycle = True
                return True, FALSE_DNF, True
            checked = bool(slot.stages) and any(
                mi in slot.stages[0] for mi in matched_indices
            )
            if not checked:
                continue
            if not root.enable_condition:
                acc = TRUE_DNF
            else:
                root_res = _solve_group_condition_internal(
                    root, groups, bundles_by_id, stage_counts, visiting, var_order
                )
                if root_res.has_cycle:
                    has_cycle = True
                    return True, FALSE_DNF, True
                acc = _or_dnf(acc, root_res.dnf, stage_counts)
        else:
            # 先检测该组子树是否包含目标（避免无关组触发无谓递归）
            root_prefix = TRUE_DNF
            if root.enable_condition and _subtree_contains_target(
                root, target_id, target, bundles_by_id
            ):
                if id(root) in visiting:
                    has_cycle = True
                    return True, FALSE_DNF, True
                root_res = _solve_group_condition_internal(
                    root, groups, bundles_by_id, stage_counts, visiting, var_order
                )
                if root_res.has_cycle:
                    has_cycle = True
                    return True, FALSE_DNF, True
                root_prefix = root_res.dnf
            for slot_index, slot in enumerate(root.slots):
                visit_switch_slot(root, slot, slot_index, root_prefix)
                if has_cycle:
                    return found, FALSE_DNF, True

    return found, acc, has_cycle


def _subtree_contains_target(
    group: Group,
    target_id: tuple[str, ...],
    target: SwitchMember,
    bundles_by_id: dict[str, PartBundle],
) -> bool:
    for node in iter_groups(group):
        for slot in node.slots:
            for m in slot.members:
                if _slot_matches_target(m, target_id, target, bundles_by_id):
                    return True
    return False


def _solve_condition_spec_internal(
    mode: LinkMode,
    triggers: Sequence[SwitchMember],
    groups: Sequence[Group],
    bundles_by_id: dict[str, PartBundle],
    stage_counts: dict[str, int],
    visiting: frozenset[int],
    var_order: dict[str, int],
) -> ConditionResult:
    if not triggers:
        return ConditionResult(
            show_condition="",
            hide_condition="",
            always_true=False,
            always_false=True,
            missing_triggers=(),
            has_cycle=False,
            dnf=FALSE_DNF,
        )

    trigger_dnfs: list[DNF] = []
    missing: list[SwitchMember] = []
    for trig in triggers:
        found, trig_dnf, cyc = _collect_trigger_dnf(
            trig, groups, bundles_by_id, stage_counts, visiting, var_order
        )
        if cyc:
            return ConditionResult(
                show_condition="",
                hide_condition="",
                always_true=False,
                always_false=True,
                missing_triggers=tuple(missing),
                has_cycle=True,
                dnf=FALSE_DNF,
            )
        if not found:
            missing.append(trig)
        trigger_dnfs.append(trig_dnf)

    missing_tuple = tuple(missing)

    if mode == "any":
        combined: DNF = FALSE_DNF
        for d in trigger_dnfs:
            combined = _or_dnf(combined, d, stage_counts)
    elif mode == "all":
        combined = TRUE_DNF
        for d in trigger_dnfs:
            combined = _and_dnf(combined, d, stage_counts)
            if not combined:
                break
    elif mode == "none":
        combined = TRUE_DNF
        for d in trigger_dnfs:
            neg_dnf, _neg_str = _negate_dnf(d, stage_counts)
            if neg_dnf is None:
                # 极端大表达式兜底
                neg_parts: list[str] = []
                for dd in trigger_dnfs:
                    _, ns = _negate_dnf(dd, stage_counts)
                    if ns:
                        neg_parts.append(wrap_for_and(ns))
                merged_any: DNF = FALSE_DNF
                for dd in trigger_dnfs:
                    merged_any = _or_dnf(merged_any, dd, stage_counts)
                return ConditionResult(
                    show_condition=" && ".join(neg_parts),
                    hide_condition=_format_dnf(merged_any, var_order),
                    always_true=not neg_parts,
                    always_false=False,
                    missing_triggers=missing_tuple,
                    has_cycle=False,
                    dnf=FALSE_DNF,
                )
            combined = _and_dnf(combined, neg_dnf, stage_counts)
            if not combined:
                break
    else:
        combined = FALSE_DNF

    if combined == TRUE_DNF:
        return ConditionResult(
            show_condition="",
            hide_condition="",
            always_true=True,
            always_false=False,
            missing_triggers=missing_tuple,
            has_cycle=False,
            dnf=TRUE_DNF,
        )
    if not combined:
        return ConditionResult(
            show_condition="",
            hide_condition="",
            always_true=False,
            always_false=True,
            missing_triggers=missing_tuple,
            has_cycle=False,
            dnf=FALSE_DNF,
        )

    show_expr = _format_dnf(combined, var_order)
    _neg_dnf, hide_expr = _negate_dnf(combined, stage_counts)
    return ConditionResult(
        show_condition=show_expr,
        hide_condition=hide_expr,
        always_true=False,
        always_false=False,
        missing_triggers=missing_tuple,
        has_cycle=False,
        dnf=combined,
    )


def _solve_group_condition_internal(
    group: Group,
    groups: Sequence[Group],
    bundles_by_id: dict[str, PartBundle],
    stage_counts: dict[str, int],
    visiting: frozenset[int],
    var_order: dict[str, int],
) -> ConditionResult:
    if not group.enable_condition:
        return ConditionResult(
            show_condition="",
            hide_condition="",
            always_true=True,
            always_false=False,
            missing_triggers=(),
            has_cycle=False,
            dnf=TRUE_DNF,
        )
    gid = id(group)
    if gid in visiting:
        return ConditionResult(
            show_condition="",
            hide_condition="",
            always_true=False,
            always_false=True,
            missing_triggers=(),
            has_cycle=True,
            dnf=FALSE_DNF,
        )
    return _solve_condition_spec_internal(
        group.condition_mode,
        group.condition_triggers,
        groups,
        bundles_by_id,
        stage_counts,
        visiting | {gid},
        var_order,
    )


def solve_group_condition(
    group: Group,
    groups: Sequence[Group],
    part_bundles: Sequence[PartBundle] | None = None,
) -> ConditionResult:
    """推导一个部件组的生效前提 INI 条件表达式与依赖状态。"""
    bundles_by_id = bundles_map(part_bundles)
    stage_counts = _collect_all_stage_counts(groups)
    return _solve_group_condition_internal(
        group, groups, bundles_by_id, stage_counts, frozenset(), {}
    )


def solve_condition_spec(
    mode: LinkMode,
    triggers: Sequence[SwitchMember],
    groups: Sequence[Group],
    part_bundles: Sequence[PartBundle] | None = None,
    *,
    exclude_group: Group | None = None,
) -> ConditionResult:
    """通用前提求解入口：供 ColorGroup 及独立条件表达式调用。"""
    bundles_by_id = bundles_map(part_bundles)
    stage_counts = _collect_all_stage_counts(groups)
    visiting = frozenset({id(exclude_group)}) if exclude_group is not None else frozenset()
    return _solve_condition_spec_internal(
        mode, triggers, groups, bundles_by_id, stage_counts, visiting, {}
    )


def _group_dependency_edges(
    groups: Sequence[Group],
    bundles_by_id: dict[str, PartBundle],
) -> dict[int, set[int]]:
    """构建组依赖图：{upstream_group_id: {dependent_group_id, ...}}。

    若组 B 的 condition_triggers 引用了组 A 中的成员，则 B 依赖 A（A -> B）。
    """
    # 建立 member_identity -> 所属组 id 集合
    member_to_groups: dict[tuple[str, ...], set[int]] = {}
    all_groups: list[Group] = []
    for root in groups:
        for node in iter_groups(root):
            all_groups.append(node)
            nid = id(node)
            for slot in node.slots:
                for m in slot.members:
                    member_to_groups.setdefault(member_identity(m), set()).add(nid)
                    for raw in expand_member(m, bundles_by_id):
                        member_to_groups.setdefault(member_identity(raw), set()).add(nid)

    downstream: dict[int, set[int]] = {}
    for node in all_groups:
        if not node.enable_condition:
            continue
        nid = id(node)
        for trig in node.condition_triggers:
            for owner_id in member_to_groups.get(member_identity(trig), ()):
                downstream.setdefault(owner_id, set()).add(nid)
    return downstream


def collect_downstream_group_ids(
    target_group: Group,
    groups: Sequence[Group],
    part_bundles: Sequence[PartBundle] | None = None,
) -> set[int]:
    """返回 target_group 自身、其子孙组及所有直接/间接依赖它们的下游组 id 集合。"""
    bundles_by_id = bundles_map(part_bundles)
    edges = _group_dependency_edges(groups, bundles_by_id)
    forbidden: set[int] = {id(n) for n in iter_groups(target_group)}
    stack = list(forbidden)
    while stack:
        cur = stack.pop()
        for nxt in edges.get(cur, ()):
            if nxt not in forbidden:
                forbidden.add(nxt)
                stack.append(nxt)
    return forbidden


def collect_condition_trigger_candidates(
    groups: Sequence[Group],
    *,
    exclude_group: Group | None = None,
    part_bundles: Sequence[PartBundle] | None = None,
) -> list[SwitchMember]:
    """收集可作为生效前提触发源的部件成员（去重、保序），自动排除成环候选与内置常显组。"""
    forbidden: set[int] = set()
    if exclude_group is not None:
        forbidden = collect_downstream_group_ids(exclude_group, groups, part_bundles)

    seen: set[tuple[str, ...]] = set()
    result: list[SwitchMember] = []

    def visit(group: Group) -> None:
        if group.is_default_fixed or id(group) in forbidden:
            return
        for slot in group.slots:
            for m in slot.members:
                ident = member_identity(m)
                if ident not in seen:
                    seen.add(ident)
                    result.append(m)
        for child in group.children:
            visit(child)

    for root in groups:
        visit(root)
    return result


# 兼容旧名称
collect_normal_group_members = collect_condition_trigger_candidates