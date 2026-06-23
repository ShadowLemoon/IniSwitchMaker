# 回写与工程状态记录

本文档记录当前 IniSwitchMaker 对 ini 的解析、工程匹配和回写边界。以后改 `ini_parser.py` / `ini_writer.py` / `project.py` 时优先按本页约束判断。

## 1. 部位身份与工程匹配

- 部位身份使用三元组：`(section, label, raw_args)`。
- 工程是否匹配源 ini，只看 `parts_fingerprint`。
- `parts_fingerprint` 基于每个 section 内的部位内容集合 `(label, raw_args)` 计算，和部位顺序、文件字节 sha256 无关。
- 文件字节 `sha256` 不参与工程匹配，只作为回滚点元信息保存，用于识别历史文件内容。

## 2. 常显成员

- `fixed_members` 表示“常显成员”。
- 常显成员通过 PartsPool 右键 Fluent 菜单加入/移出。
- 常显成员在 UI 中置灰、显示 `✓`、禁止拖入切换组。
- 常显成员不在中栏作为一个真实分组显示。
- 回写时常显成员按普通 `drawindexed` 平铺输出，语义是始终显示。

## 3. ISWM 托管区边界

只使用两类托管区：

```ini
; ISWM BEGIN HEADER
...
; ISWM END HEADER
```

```ini
; ISWM BEGIN SECTION TextureOverrideXXX
...
; ISWM END SECTION TextureOverrideXXX
```

规则：

- 保存前先删除旧的 `ISWM BEGIN/END` 成对区间，再重新生成。
- `HEADER` 包含 IniSwitchMaker 自己生成的 `[Constants]`、`[Key*]`、`[Present]` 和模板分隔注释。
- `SECTION` 包含 IniSwitchMaker 管理的 drawindexed 平铺区和切换组 `if/elif/endif`。
- 工具提示只在 `HEADER` 内写一次，不在每个 section 重复写。

## 4. HEADER 插入策略

- 不接管、不搬运、不删除原文件已有的 `[Constants]` / `[Present]` / `[Key*]`。
- 新的 `ISWM HEADER` 插入到第一个 `; Constants -----` 模板注释行上方。
- 如果找不到 `; Constants -----`，就插入到文件头。
- 保存时只扫描原文件所有 `[Constants]`，用于避免重复声明变量。
- 如果原 `[Constants]` 里已定义和切换组相同的变量，例如 `$switch1`，保存会失败并提示用户改变量名，避免覆盖原 ini 逻辑。
- 如果原文件已有 `$active` 相关逻辑，就不再在 `HEADER` 里生成 `global $active` 和 `[Present] post $active = 0`。

## 5. `$active = 1` 策略

- `$active = 1` 不放入 ISWM 托管区。
- 目标节里已有 `$active = 1` 时不重复写。
- 目标节里没有时，在目标节末尾补一行。
- 游戏模板规则：
  - HSR / ZZZ：优先 `Blend` 节。
  - GI / HI3 / HI3P2：优先 `Position` 节。
  - 兜底：使用模板匹配到的入口节。

## 6. TextureOverride 回写策略

- 只重建被切换组或常显成员涉及的 `TextureOverride` 节。
- 节内原有非 `drawindexed` 逻辑必须保留，包括 `hash`、`match_first_index`、`ib`、`if DRAW_TYPE`、Resource 绑定等。
- 原始 `drawindexed` 行和紧贴它上一行的部位注释会从原位置移除。
- 所有 drawindexed 从解析后的 `DrawCall.raw_args` 重新输出。
- 输出缩进统一为 4 个空格，不使用 tab。
- 未接管和常显成员直接平铺输出。
- 切换组成员按 `if $var == n / elif / endif` 输出。

## 7. 外部已有切换逻辑处理

解析器只识别、去重、打标，不负责删除或还原外部切换逻辑。

当前 writer 的清理边界：

- 原外部 if 块内的 `drawindexed` 被 ISWM 接管后，可能留下空条件块。
- 保存时会保守清理只剩 `if/elif/else/endif/空行` 的空 if 块。
- 对简单同变量 switch 链，例如 `if $switch1 == 0 / elif $switch1 == 1 / ...`，会删除空分支；如果第一个保留分支原本是 `elif`，会提升成 `if`。
- 遇到 `else`、复杂条件、嵌套 if 时不做分支级改写，避免改变用户逻辑。
- `if DRAW_TYPE` 等包含实际命令的原逻辑保留。

## 8. 已追踪与未追踪文件提示

- 已有工程文件且 `parts_fingerprint` 匹配：视为已追踪工程。
- 已追踪工程打开时不弹“检测到切换逻辑”和解析警告。
- 未追踪文件若解析到 `$var` 条件切换逻辑，仍提示用户这是已有切换逻辑。

## 9. 回滚点

- 打开 ini 不创建备份或回滚点。
- 保存覆盖源 ini 前，先创建 `before_save` 回滚点；创建失败则中止保存。
- 恢复历史版本前，先创建 `before_restore` 回滚点，使恢复操作本身可撤销。
- 回滚目录按源 ini 绝对路径隔离：`projects/ini-switch-maker/rollbacks/<ini-stem>-<pathhash6>/`。
- 每个回滚点包含一份 `.ini` 和同名 `.json` 元信息，元信息记录源路径、创建时间、原因、sha256 和大小。
- 初版保留最近 30 个回滚点；旧备份目录不迁移、不兼容。

## 10. 相关文件

- `app/core/ini_parser.py`：解析 section、drawindexed、变量、KeyBinding、切换逻辑警告、parts_fingerprint。
- `app/core/ini_writer.py`：ISWM HEADER/SECTION 删除与重建、变量冲突检查、空 if 清理、完整文件回写。
- `app/core/project.py`：工程文件保存/恢复、parts_fingerprint 匹配、fixed_members。
- `app/core/rollback.py`：保存前/恢复前回滚点创建、列表枚举和原子恢复。
- `app/core/game_template.py`：各游戏 `$active = 1` 目标节规则。
- `app/ui/parts_pool.py`：常显右键菜单、managed/fixed 置灰与禁拖。
