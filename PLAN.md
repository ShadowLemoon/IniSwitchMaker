# IniSwitchMaker — 骨架计划

## 目标

为 3DMigoto SRMI mod 的**原始 ini**（只有注释 + `drawindexed`）提供图形化部位切换编辑器：用户在 UI 上把跨节的部位拖入分组、勾选档位矩阵，工具回写出银狼 Lv999 那种 `[KeyXxx]` + `if $var == N / elif / endif` 的稳定模板。

技术栈：**PySide6 + QFluentWidgets**（仅用作控件库，不用其翻译机制）。

## 项目位置

`D:/Game/3DmMod/SRMI/Mods/IniSwitchMaker/`

```
IniSwitchMaker/
├── PLAN.md                     # 本文件
├── README.md
├── pyproject.toml
├── babel.cfg
├── main.py                     # 入口
├── app/
│   ├── core/
│   │   ├── ini_parser.py       # 原始 ini → IniDocument
│   │   ├── ini_writer.py       # IniDocument + 分组方案 → 回写
│   │   ├── project.py          # .switchproj.json 加载/保存
│   │   ├── migrator.py         # 旧分组 → 新 ini 增量迁移
│   │   └── backup.py
│   ├── models/
│   │   ├── ini_doc.py          # IniDocument / DrawCall
│   │   └── group.py            # Group / GroupMember
│   ├── i18n/
│   │   ├── __init__.py         # install(locale) / _ / language_changed 信号
│   │   └── retranslatable.py   # RetranslatableMixin
│   ├── ui/
│   │   ├── main_window.py
│   │   ├── parts_pool.py       # 左栏：部位池
│   │   ├── group_list.py       # 中栏：分组列表
│   │   ├── stage_matrix.py     # 右栏：档位矩阵
│   │   ├── preview.py          # 导出预览
│   │   └── dialogs.py          # 统一封装的 MessageBox / 输入框（自带 retranslate）
│   └── utils/vk_keys.py
├── locales/
│   ├── app.pot
│   ├── zh_CN/LC_MESSAGES/app.po + app.mo
│   └── en_US/LC_MESSAGES/app.po + app.mo
├── backups/                    # 源 ini 备份（工具自管，不动 mod 目录）
└── projects/                   # 用户保存的 .switchproj.json
```

## 解析器边界（ini_parser）

**只识别原始格式**：

| 语法 | 处理 |
|---|---|
| `; 注释` | 收集 |
| `[Section]` | 节边界 |
| `drawindexed = a, b, c` | 核心数据，关联紧邻上方注释 |
| `hash` / `vb0` / `vb1` / `vb2` / `handling` / 其他键值 | 原样保留供回写 |
| `if / elif / else / endif` | **警告**「文件已含切换逻辑」；按"忽略条件、收集块内 drawindexed"读 |
| `[KeyXxx]` / `[Constants]` / `[Present]` | 警告，记录原文供回写时跳过/覆盖 |
| `global $var` | 记录已存在变量名 |

**部位识别（B 规则）**：

- 每个 `TextureOverride` 节内逐行扫描。
- `drawindexed` 紧邻上方的 `;` 注释 = 该 drawindexed 的部位名。
- 连续两行 `;` 注释：第一行 = 段标题（不作为部位名），第二行 = 部位名。
- 每个 `TextureOverride` 节的第一个 `drawindexed` 默认 `fixed=True`（始终显示，不参与切换）。右键可解锁。

**编码 / 行尾**：

- 解析时 UTF-8 失败回退 GBK，记录到 `IniDocument.encoding`。
- 行尾保留源文件原 `\r\n` / `\n`（回写时一致）。

## 数据模型

```python
@dataclass
class DrawCall:
    section: str             # 所属 TextureOverride 节名
    index_in_section: int    # 该节内第几个 drawindexed（0-based）
    label: str               # 部位名（来自注释）
    raw_args: str            # "1518, 612, 0"
    section_title: str|None  # 段标题（如 "HyacineBodyA"）
    line_no: int
    fixed: bool

@dataclass
class IniDocument:
    path: Path
    encoding: str
    line_ending: str
    raw_lines: list[str]
    sections: dict[str, list[DrawCall]]
    has_active: bool
    has_constants: bool
    has_present: bool
    existing_vars: set[str]
    warnings: list[str]

@dataclass
class GroupMember:
    section: str
    index_in_section: int
    label_snapshot: str      # 创建时的部位名，用于迁移匹配

@dataclass
class Group:
    name: str                # 用户起的组名
    key: str                 # "VK_UP"
    var: str                 # "$chest"
    members: list[GroupMember]
    stages: list[list[int]]  # stages[档N] = members 索引数组；档 0 通常空

@dataclass
class SwitchProject:
    source_ini_name: str
    source_sha256: str
    backup_path: str         # 工具备份目录里的副本
    groups: list[Group]
```

## UI 三栏

**左栏 PartsPool**：
- 按 `TextureOverride` 节折叠展示（复用 `ExpandSettingCardGroup` 经验；注意之前踩过的 HeaderSettingCard 事件冒泡与 ExpandSettingCard 父布局不同步两个坑）。
- 段首 `fixed` 部位灰色 + 锁图标，右键"解除固定"。
- 已被某组占用的部位变淡，尾部小标签显示归属组。
- 顶部一块大区："拖入 ini 或点击选择"。

**中栏 GroupList**：
- 分组卡列表：名称 / 按键 / 变量 / 档位数 / 删除。
- 点击切到右栏编辑。
- "+ 新建分组"按钮。

**右栏 StageMatrix**：
- 顶部：组名 / 按键下拉 / 变量名输入。
- 矩阵：行按 `BodyA / BodyB / BodyC` 自然分块，列为档位 0..N，单元格 = QCheckBox。`[+ 新增档位]`。
- 底部 PreviewPanel：实时显示该组导出的 ini 片段。

**全局工具栏**：打开 ini、保存工程、导出（覆盖源 ini）、还原备份、设置（语言切换）。

## 导出器（ini_writer，固定模板）

**不生成 else / `!= 0`**，全统一为 `if / elif / endif`：

1. **自动补全**（仅在缺失时插入）：
   - `[Constants]` 节加 `global $active`、每个组的 `global persist $var = 1`
   - `[Present]` 节加 `post $active = 0`
   - 第一个 `TextureOverride*Blend` 节末尾加 `$active = 1`
2. **`[KeyXxx]` 节**统一格式：
   ```
   [KeyXxx]
   condition = $active == 1
   key = <VK_xxx>
   type = cycle
   $var = 0,1,...,N
   ```
3. **切换块插入位置**：每个 `TextureOverride*` 节内，**第一个可切换 drawindexed 的位置**插入 `if $var == 0 / elif ... / endif` 块，把原 drawindexed 行（含注释）按矩阵勾选移入对应分支。固定段首 drawindexed 保持原位。
4. **跨节分组**：同一组在 BodyA / BodyB / BodyC 各写一段独立 if/elif/endif，共享 `$var`。
5. 写回前 `backup.py` 复制源 ini → `backups/<basename>_<timestamp>.ini`。
6. **保留原编码、原行尾**。

## 备份与工程文件

- **备份**：工具自身目录 `backups/<basename>_<timestamp>.ini`，源 mod 目录不留任何文件。
- **工程文件**：`projects/<basename>.switchproj.json`，含 `source_sha256` + `backup_path` + `groups`。
- 打开 ini：UI 接受**拖入**或**按钮选择**。命中已存在的工程时优先以备份目录里的副本作为"原始视角"。

## 增量迁移（migrator）

打开 ini 时若已存在同名 `.switchproj.json` 且 sha256 不一致 → 提示"源 ini 已变更，尝试迁移旧分组？"

每个 `GroupMember` 匹配三色：
- **绿**：`(section, label_snapshot)` 在新 ini 里唯一命中。
- **黄**：`section` 命中但 `label` 变了 → 按 `index_in_section` 兜底；或 `label` 命中但 `section` 变了。
- **红**：都对不上 → 占位禁用，UI 标红，让用户重新拖。

新 ini 多出的 drawindexed 显示在左栏候选池，不自动入组。

## 国际化（i18n）

**路线**：`gettext` + `.po/.mo`，**不**使用 QFluentWidgets 的 `FluentTranslator`。所有 Fluent 控件文案在我们这一层用 `_()` 包好，通过统一的 `retranslate_ui()` 强制覆盖。

### 接口

```python
# app/i18n/__init__.py
from PySide6.QtCore import QObject, Signal
class _I18N(QObject):
    language_changed = Signal()
    def install(self, locale: str): ...    # 加载对应 .mo，切到当前域
    def t(self, msgid: str) -> str: ...    # _ 别名
i18n = _I18N()
_ = i18n.t
```

业务代码统一：`from app.i18n import _, i18n`。

### RetranslatableMixin

```python
class RetranslatableMixin:
    def _bind_i18n(self):
        i18n.language_changed.connect(self.retranslate_ui)
        self.retranslate_ui()
    def retranslate_ui(self): raise NotImplementedError
```

约定：
- `_build_ui()` 只搭骨架，**不写文案**。
- `retranslate_ui()` 集中 setText 所有可见文本。
- 构造结尾调一次 `_bind_i18n()`。

### Fluent 控件覆盖原则

- 凡是用到的 `PrimaryPushButton` / `TitleLabel` / `MessageBox` / `SettingCard` 等，**全部存 widget 引用 + 在 `retranslate_ui()` 里 setText**。
- MessageBox 用 helper 包：
  ```python
  def show_confirm(parent, title_msgid, body_msgid, yes="确定", no="取消"): ...
  ```
- 遇到 Fluent 控件文案"改不掉"（属性未暴露）时记入 `i18n_quirks.md`，必要时换控件或提 issue。

### msgid 策略

- **中文原文做 msgid**（不用抽象 key），代码可读性优先。
- 同一原文需要不同翻译时用 `pgettext(context, msgid)`。
- pybabel 同时识别 `_(...)` 和 `t(...)` 两种写法。

### 提取 / 编译

`babel.cfg`：
```ini
[python: app/**.py]
```

命令：
```bash
pybabel extract -F babel.cfg -k _ -k t -o locales/app.pot app/
pybabel update -i locales/app.pot -d locales -l zh_CN
pybabel update -i locales/app.pot -d locales -l en_US
pybabel compile -d locales
```

### 切换 UX

- 设置页下拉：跟随系统 / 简体中文 / English。
- 切换 → `i18n.install(locale)` → 发 `language_changed` → 所有页面 retranslate。
- 持久化到 `projects/config.json` 的 `locale` 字段。
- 启动顺序：读 config → install locale → 构造主窗口（每个页面 `_bind_i18n()` 内自动跑一次 retranslate）。

### 打包

```python
def locale_dir():
    if getattr(sys, "frozen", False):
        return os.path.join(sys._MEIPASS, "locales")
    return os.path.join(os.path.dirname(__file__), "..", "locales")
```

### 首期范围

- `zh_CN.po` 全量翻译（开发期就是中文）。
- `en_US.po` 仅生成 pot 骨架，msgstr 留空——gettext 在 msgstr 为空时 fallback 到 msgid，不会崩。
- UI 稳定后再批量翻译英文。

## 实施阶段

- **P0** 解析器 + 数据模型，CLI 自测能正确输出 sections + drawcalls。
- **P1** i18n 骨架（`_`、`RetranslatableMixin`、空 .po）+ 最小 UI（三栏静态 + 单组矩阵勾选 + 预览片段）。
- **P2** 导出器，覆盖源 ini，3DMigoto 加载验证通过。
- **P3** 工程文件 + 备份目录。
- **P4** 增量迁移（sha256 + 三色匹配）。
- **P5** 打磨：按键冲突检测、空档位提示、英文翻译补全、Fluent 控件 i18n_quirks 收尾。

## 已知风险

- ini 编码 UTF-8 / GBK 混用。
- 行尾保留（CRLF/LF 不一致会导致后续 patch 失败，参考过往教训）。
- QFluentWidgets `HeaderSettingCard.eventFilter` 会在 MouseButtonRelease 时触发 expand，左栏折叠卡内若加可点击控件需注意。
- `ExpandSettingCard` 不会主动同步父级布局，复杂嵌套下需要在动画帧内手动 `updateGeometry() + layout.activate()`。
- 标准库 `gettext` 在 PyInstaller 打包后路径需手动处理（见上）。
- Fluent 控件部分内部文案可能改不掉，遇到记录到 `i18n_quirks.md`。
