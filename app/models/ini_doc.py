"""数据模型：原始 ini 文档与切换组方案。

仅描述结构，不掺入解析或导出逻辑。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class DrawCall:
    """一条 drawindexed 指令及其元数据。"""

    section: str
    """所属 [TextureOverrideXxx] 节名。"""

    index_in_section: int
    """该节内第几个 drawindexed（0-based）。"""

    label: str
    """部位名。来自紧贴上方匹配 `; <名字> (数字)` 模式的注释；若无匹配则为空。"""

    raw_args: str
    """drawindexed 等号右侧原文，如 "1518, 612, 0"。"""

    line_no: int
    """在原文件中的行号（1-based）。"""

    fixed: bool
    """是否锁定为始终显示（每节第一个 drawindexed 默认锁定）。"""


@dataclass
class ConstantVar:
    """[Constants] 块里的一条变量声明（来自 global / global persist）。"""

    name: str
    """变量名，带 $ 前缀，例如 "$coat"。"""

    persist: bool
    """是否声明为 persist。"""

    initial: str | None
    """初始值原文。无等号则为 None。"""

    line_no: int


@dataclass
class KeyBinding:
    """从 [KeyXxx] 节解析出的切换绑定。仅在 ini 已被手改过时出现。"""

    section: str
    """节名，例如 "KeyCoat"。"""

    condition: str | None
    """condition 行原文，如 "$active == 1"；缺省时为 None。"""

    key: str | None
    """key 行的按键名，如 "VK_RIGHT"；缺省时为 None。"""

    type_: str | None
    """type 行原文，如 "cycle"；缺省时为 None。"""

    var: str | None
    """循环变量名，带 $ 前缀；解析自 "$xxx = 0,1,2" 那一行。"""

    values: list[str]
    """变量取值序列，如 ["0", "1", "2"]。"""

    line_no: int


@dataclass
class IniDocument:
    """原始 ini 文档的解析结果。"""

    path: Path
    encoding: str
    """实际成功解码使用的编码（utf-8 / utf-8-sig / gbk）。"""

    line_ending: str
    """源文件行尾，\"\\r\\n\" 或 \"\\n\"，写回时保留。"""

    raw_lines: list[str]
    """原始行（不含行尾）。用于回写时精确插入/替换。"""

    sections: dict[str, list[DrawCall]] = field(default_factory=dict)
    """节名 → 该节内 drawindexed 列表（按出现顺序）。仅记录含至少一个 drawindexed 的节。"""

    has_active: bool = False
    """是否已存在 $active 变量（声明或赋值）。"""

    has_constants: bool = False
    """是否至少存在一个 [Constants] 节。"""

    has_present: bool = False
    """是否至少存在一个 [Present] 节。"""

    constants: list[ConstantVar] = field(default_factory=list)
    """所有 [Constants] 节里 `global [persist] $var [= initial]` 声明的合并列表。"""

    key_bindings: list[KeyBinding] = field(default_factory=list)
    """所有 [Key*] 节解析出的切换绑定。"""

    existing_vars: set[str] = field(default_factory=set)
    """已存在的全局变量名集合（带 $ 前缀），导出时避免重名。"""

    warnings: list[str] = field(default_factory=list)
    """解析时收集的警告，例如检测到已含切换逻辑、Key 节等。"""
