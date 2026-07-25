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
│   │   ├── project.py          # .iswm.json 加载/保存
│   │   ├── migrator.py         # 旧分组 → 新 ini 增量迁移
│   │   └── rollback.py         # 保存前/恢复前回滚点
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
└── projects/                   # 工程文件与回滚点（工具自管，不动 mod 目录）
```

## 解析器边界（ini_parser）

**识别原始 / 已手改的 ini，按"原始视角"统一展现**：

| 语法 | 处理 |
|---|---|
| `; 注释` | 紧贴下一行 drawindexed 且匹配 `; <名字> (数字)` 模式 → 部位名；其它注释忽略 |
| `[Section]` | 节边界，按节名分类（constants/present/key/textureoverride/other） |
| `drawindexed = a, b, c` | 核心数据，标记 fixed/index/label，进入 `IniDocument.sections` |
| `hash` / `vb0` / `vb1` / `vb2` / `handling` / 其他键值 | 不进模型，回写时仍保留原行 |
| `[Constants]` 内 `global [persist] $var [= initial]` | 进 `IniDocument.constants`（**多个 Constants 节合并**），同时记入 `existing_vars` |
| `[Present]` | 仅设置 `has_present=True`（其 `post $active = 0` 由我们生成时统一写入，不读取） |
| `[Key*]` 内 `condition / key / type / $var = a,b,c` | 聚合成 `KeyBinding` 进 `IniDocument.key_bindings`；同时把 var 记入 `existing_vars`，并发出 Key 节警告 |
| `if / elif / else / endif`（含 `$var`） | 发出"用户切换条件块"警告；解析仍按"忽略条件、收集块内 drawindexed"读取 |
| `if / elif / else / endif`（含 `DRAW_TYPE` 等 3DMigoto 内建） | 不警告 |
| 任意 `$active = ...` 赋值 | 设置 `has_active=True`，并加入 `existing_vars` |

**`drawindexed` 参数语义**：

- Direct3D 11 的三个参数依次是 `IndexCount, StartIndexLocation, BaseVertexLocation`。
- 第一项是索引数量，不是可直接用于迁移的唯一顶点数量；只看这一行无法知道索引缓冲区实际引用了多少个不同顶点。
- 增量迁移中的“顶点数”使用 XXMITools 紧邻注释 `; 名字 (数字)` 的括号数字。

**部位识别（XXMITools 输出对齐）**：

- 每个 `TextureOverride` 节内逐行扫描。
- `drawindexed` 紧邻上一行的 `;` 注释，且匹配 `; <名字> (数字)` 模式 → 该 drawindexed 的部位名；不匹配则 `label=""`。
- 孤立的 collection 标题（如 `; HyacineBodyA` 这种无数字括号、不紧贴 drawindexed 的注释）一律忽略。
- 每个 `TextureOverride` 节的第一个 `drawindexed` 默认 `fixed=True`（始终显示，不参与切换）。右键可解锁。

**重复 drawindexed 去重**：

- 一旦触发"用户切换条件块"警告（说明 ini 已被手改、同一 drawindexed 可能在多个 if 分支被列出），对每个节按 `(section, raw_args)` 去重，**只保留首次**。
- 去重后重排 `index_in_section`，第 0 个重新标 `fixed=True`。

**编码 / 行尾**：

- 编码探测：BOM > UTF-8 > GBK > 兜底 `utf-8 errors=replace`。结果记入 `IniDocument.encoding`。
- 行尾保留：源文件首 4KB 含 `\r\n` 视为 CRLF，否则 LF。回写时按原行尾还原。

## 数据模型

```python
@dataclass
class DrawCall:
    section: str             # 所属 TextureOverride 节名
    index_in_section: int    # 该节内第几个 drawindexed（0-based）
    label: str               # 部位名。来自紧贴上方匹配 "; <名字> (数字)" 的注释；无匹配为空串
    raw_args: str            # "1518, 612, 0"
    line_no: int             # drawindexed 在原文件的行号
    fixed: bool              # 是否锁定为始终显示（每节第 0 个 drawindexed 默认锁定）

@dataclass
class ConstantVar:
    """[Constants] 块里的一条 global [persist] $var [= initial] 声明。

    多个 [Constants] 节会被合并到 IniDocument.constants 单一列表里。
    """
    name: str                # "$coat"
    persist: bool            # 是否带 persist
    initial: str | None      # 初值原文；无等号则为 None（如 "global $active"）
    line_no: int

@dataclass
class KeyBinding:
    """从 [Key*] 节解析出的切换绑定。仅在 ini 已被手改过时出现。

    用于：
        - 自动补全时避免变量/按键重名
        - 识别已手改 ini 中已有的切换逻辑
    """
    section: str             # "KeyCoat"
    condition: str | None    # "$active == 1"
    key: str | None          # "VK_RIGHT"
    type_: str | None        # "cycle"
    var: str | None          # "$coat"
    values: list[str]        # ["0", "1", "2"]
    line_no: int

@dataclass
class IniDocument:
    path: Path
    encoding: str            # utf-8 / utf-8-sig / gbk
    line_ending: str         # "\r\n" / "\n"，写回保留
    raw_lines: list[str]     # 不含行尾的原始行；用于回写时精确插入/替换

    sections: dict[str, list[DrawCall]]  # 节名 → 该节内 drawindexed 列表（按出现顺序）

    has_active: bool         # 是否存在 $active（声明或赋值）
    has_constants: bool      # 是否至少存在一个 [Constants] 节
    has_present: bool        # 是否至少存在一个 [Present] 节

    constants: list[ConstantVar]    # 所有 [Constants] 节里 global 声明的合并列表
    key_bindings: list[KeyBinding]  # 所有 [Key*] 节解析出的切换绑定
    existing_vars: set[str]         # 已存在的全局变量名（带 $），导出时避免重名
    warnings: list[str]             # 解析时收集的警告

@dataclass
class GroupMember:
    section: str
    label: str               # 完整标签，例如 "护肩 (351)"
    raw_args: str            # drawindexed 等号右侧原文

@dataclass
class Group:
    name: str                # 用户起的组名
    key: str                 # "VK_UP"
    var: str                 # "$chest"
    members: list[GroupMember]
    stages: list[list[int]]  # stages[档N] = members 索引数组；档 0 通常空

@dataclass
class SwitchProject:
    source_ini_path: str
    parts_fingerprint: str
    game: str
    fixed_members: list[GroupMember]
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

**全局工具栏**：打开 ini、保存（覆盖源 ini 前创建回滚点）、工程历史、回滚历史、设置（语言切换）。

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
5. 写回前创建回滚点：复制源 ini → `projects/ini-switch-maker/rollbacks/<stem>-<pathhash6>/<timestamp>.ini`。
6. **保留原编码、原行尾**。

## 回滚点与工程文件

- **回滚点**：覆盖源 ini 前创建 `before_save`；恢复历史版本前创建 `before_restore`，使恢复操作可撤销。
- **路径隔离**：回滚目录为 `projects/ini-switch-maker/rollbacks/<ini-stem>-<pathhash6>/`，不同目录下同名 ini 不混用历史。
- **工程文件**：`projects/ini-switch-maker/projects/<ini-stem>-<hash6>.iswm.json`，含 `source_ini_path` + `parts_fingerprint` + `game` + `groups` + `fixed_members`。
- 打开 ini：UI 接受**拖入**或**按钮选择**，不创建备份或回滚点。

## 增量迁移（migrator）

打开 ini 时若同路径 `.iswm.json` 的 `parts_fingerprint` 与新 ini 不一致，直接进入迁移：

- 只在旧成员所属的同一 section 内匹配。
- 完整三元组 `(section, label, raw_args)` 仍存在：直接恢复。
- 注释名字和括号顶点数相同、仅 `raw_args` 变化：自动更新到新 drawindexed 参数。
- 注释名字相同、括号顶点数变化：逐项显示“旧顶点数 → 新顶点数”候选，由用户选择迁移或移除。
- 未选择、名字变化、无法解析标签、section 改名/移动或候选歧义：移除该成员。

成员被移除后，各组 `stages` 会过滤被删索引并重排剩余成员索引；常显成员使用相同规则。新 ini 多出的 drawindexed 留在左栏候选池，不自动入组。映射弹窗关闭时终止本次打开，不覆盖旧工程文件。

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

- **P0** 解析器 + 数据模型，CLI 自测能正确输出 sections + drawcalls + constants + key_bindings。**已完成**
- **P1** i18n 骨架（`_`、`RetranslatableMixin`、空 .po）+ 最小 UI（FluentWindow + 编辑器/设置两个子页 + 三栏（PartsPool / GroupList / StageMatrix）+ 预览片段 + 主题切换）。**已完成**
- **P2** 整文件回写 + 已含切换块 ini 的处理。详见 `.pai/plan/P2.md` 和 `docs/WRITEBACK_POLICY.md`。**已完成**
    - P2-A：旧打开即备份机制已由 P4 回滚点机制取代；当前打开 ini 不创建备份或回滚点。
    - P2-B：未追踪 ini 若检测到 `$var` 切换逻辑，弹窗提示；已追踪且 `parts_fingerprint` 匹配的工程不弹切换逻辑/解析警告。
    - P2-C：`app/core/ini_writer.py`。保存前删除旧 `ISWM BEGIN/END` 托管区；新 `HEADER` 插到第一个 `; Constants -----` 上方，找不到则插文件头；`SECTION` 只包本工具管理的 drawindexed 区。
    - P2-D：原文件已有 `[Constants]/[Present]/[Key*]` 不搬运、不删除；只扫描已有变量用于冲突检查。切换变量若与原 `[Constants]` 重复，阻止保存并提示改变量名。
    - P2-E：`TextureOverride` 节内保留所有非 drawindexed 原逻辑；原 drawindexed 和紧贴上一行部位注释移入 ISWM SECTION 重建；输出缩进统一 4 空格。
    - P2-F：`$active = 1` 不包区间；目标节已有则跳过，没有则补到目标节末尾。HSR/ZZZ 优先 Blend，GI/HI3/HI3P2 优先 Position。
    - P2-G：原外部 if 块因 drawindexed 被接管后留下的空 if/空分支会保守清理；复杂条件、else、嵌套 if 和含真实命令的逻辑不自动改写。
    - P2-H：EditorPage 顶部“保存”按钮 + `.tmp` 后 `os.replace` 原子写回；失败不污染原文件。
- **P3** 工程文件，自动持久化 Group 配置 + 游戏类型识别 + 工程历史。详见 `.pai/plan/P3.md`。**已完成**
    - P3-A：工程文件路径 `projects/ini-switch-maker/projects/<ini-stem>-<hash6>.iswm.json`，存 `source_ini_path / parts_fingerprint / game / groups / fixed_members`。
    - P3-B：打开 ini 时按 `parts_fingerprint` 恢复 Group、常显成员和游戏类型；指纹不匹配时进入 P5 增量迁移流程。
    - P3-C：任何 Group、常显成员或游戏类型变更通过 AppState 的统一 hook 防抖序列化到 `.iswm.json`，不需要用户手动保存工程。
    - P3-D：JSON schema 版本号 `format_version: 1`，损坏 JSON 自动改名为 `.broken-<timestamp>` 兜底。
    - P3-E：工程历史弹窗支持列出工程、打开、刷新、删除。
- **P3.5** UI 交互与 Fluent 打磨。详见 `docs/UI_OPTIMIZATIONS.md`。**已完成**
    - PartsPool：已接管和常显部位置灰/禁拖/✓ 标记，右键 Fluent 菜单加入/移出常显，随 groups_changed 自动刷新。
    - GroupList：右键 Fluent 菜单、双击编辑、自动避开已占用按键、变量名自动补 `$`、组列表拖动排序并同步底层数据。
    - GroupMetaBar：右栏顶部独立元数据输入条，直接编辑组名/按键/变量名。
    - StageMatrix：按 section 分组显示；行头/列表头右键菜单；行列拖动重排；删除二次确认；标题行禁 hover；固定行列尺寸；内部网格线与表头颜色一致。
    - ProjectHistoryDialog：由原生 QDialog 改为 Fluent MessageBoxBase，解决暗色/亮色主题不一致。
- **P4** 保存前回滚点 + 回滚历史。详见 `.pai/plan/P4.md` 和 `docs/WRITEBACK_POLICY.md`。**已完成**
    - P4-A：删除旧 `backup.py` 和打开时备份调用；打开 ini 不创建备份或回滚点。
    - P4-B：保存覆盖源 ini 前创建 `before_save` 回滚点，失败则中止保存。
    - P4-C：回滚历史按 `<ini-stem>-<pathhash6>` 隔离；恢复前创建 `before_restore` 回滚点，恢复后重新加载 ini。
- **P5** 增量迁移（基于 `parts_fingerprint` / 部位签名）：**已完成**。指纹变化时直接迁移同 section、同名字同顶点数的成员；顶点数变化的成员逐项选择迁移或移除，移除后重排档位矩阵；映射弹窗关闭不会覆盖旧工程。
- **P6** 质量收尾：按键合法性/冲突提示、空档位提示、英文翻译补全、手动测试清单和打包路径检查。

## 已知风险

- ini 编码 UTF-8 / GBK 混用。
- 行尾保留（CRLF/LF 不一致会导致后续 patch 失败，参考过往教训）。
- QFluentWidgets `HeaderSettingCard.eventFilter` 会在 MouseButtonRelease 时触发 expand，左栏折叠卡内若加可点击控件需注意。
- `ExpandSettingCard` 不会主动同步父级布局，复杂嵌套下需要在动画帧内手动 `updateGeometry() + layout.activate()`。
- 标准库 `gettext` 在 PyInstaller 打包后路径需手动处理（见上）。
- Fluent 控件部分内部文案可能改不掉，遇到记录到 `i18n_quirks.md`。
