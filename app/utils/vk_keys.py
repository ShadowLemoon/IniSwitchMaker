"""VK 按键名常量表。用于 UI 下拉选择。

来源：Windows VK_* + 3DMigoto d3dx.ini 常见值。
不追求完整覆盖，覆盖 mod 切换常用键即可。
"""
from __future__ import annotations

VK_KEYS: list[str] = [
    "VK_UP",
    "VK_DOWN",
    "VK_LEFT",
    "VK_RIGHT",
    "VK_RETURN",
    "VK_SPACE",
    "VK_TAB",
    "VK_BACK",
    "VK_INSERT",
    "VK_DELETE",
    "VK_HOME",
    "VK_END",
    "VK_PRIOR",  # PageUp
    "VK_NEXT",  # PageDown
    *[f"VK_F{i}" for i in range(1, 13)],
    *[f"VK_NUMPAD{i}" for i in range(0, 10)],
    "VK_OEM_PLUS",
    "VK_OEM_MINUS",
    "VK_OEM_COMMA",
    "VK_OEM_PERIOD",
    "VK_OEM_1",  # ;:
    "VK_OEM_2",  # /?
    "VK_OEM_3",  # `~
    "VK_OEM_4",  # [{
    "VK_OEM_5",  # \|
    "VK_OEM_6",  # ]}
    "VK_OEM_7",  # '"
    # 字母 / 数字 直接用 ascii
    *[chr(c) for c in range(ord("A"), ord("Z") + 1)],
    *[str(d) for d in range(10)],
]
