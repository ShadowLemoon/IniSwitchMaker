# 回写与工程状态记录

本文档记录当前 IniSwitchMaker 对 ini 的解析、工程匹配和回写边界。以后改 `ini_parser.py` / `ini_writer.py` / `project.py` 时优先按本页约束判断。

## 1. 部位身份与工程匹配

- 部位身份使用三元组：`(section, label, raw_args)`。
- `drawindexed = a, b, c` 的参数语义是 `IndexCount, StartIndexLocation, BaseVertexLocation`；第一项是索引数量，不能直接推出唯一顶点数量。
- 增量迁移使用紧邻注释 `; 名字 (数字)` 的括号数字作为顶点数签名。
- 工程是否匹配源 ini，只看 `parts_fingerprint`。
- `parts_fingerprint` 基于每个 section 内的部位内容集合 `(label, raw_args)` 计算，和部位顺序、文件字节 sha256 无关。
- 文件字节 `sha256` 不参与工程匹配；解析时记录的源快照 sha256 用于保存前检测外部修改，回滚点元信息也记录 sha256 以识别历史文件内容。

## 1.1 指纹不匹配时的增量迁移

- 指纹不匹配时直接执行迁移，只在旧成员所属的同一 section 内查找：
  - 完整三元组仍存在时直接恢复；
  - 注释名字和括号顶点数相同、仅 `raw_args` 变化时自动更新；
  - 注释名字相同但顶点数变化时，逐项列出新顶点数候选，由用户选择迁移或移除；
  - 未选择、名字变化、标签无法解析、section 改名/移动或候选歧义时移除成员。
- 组成员被移除后，`stages` 过滤被删索引并重排剩余索引；`FixedGroup.members` 中的普通成员使用相同迁移规则，简单跳过成员原样保留。
- 新 ini 多出的部位不自动加入旧组。
- 顶点数映射弹窗关闭时，本次打开终止；加载流程不得覆盖原旧工程文件。
- 迁移完成后才以新 `parts_fingerprint` 和新成员引用保存工程。

## 1.2 保存前磁盘一致性校验

- 点击保存时重新解析磁盘上的源 ini，并比较解析时记录的原始字节 sha256 与内存文档快照。
- 快照不一致时，以磁盘最新文档和当前内存分组直接运行同一套增量迁移流程；迁移取消则终止保存。
- 迁移结果先作为本次写回的临时配置使用；只有完整生成、回滚点创建、原子写入和重新解析都成功后，才更新内存状态与工程文件。
- 生成、回滚点或写入失败时，不应用临时迁移结果，也不覆盖旧工程配置。

## 2. 常显成员

- 内存中由独立的 `FixedGroup` 聚合对象表示“常显成员”；它不是普通切换组，也不对应真实 INI Section。
- 工程 JSON 为兼容继续使用 `fixed_members` 键，加载后包装为 `FixedGroup`。
- 常显成员通过 PartsPool 右键 Fluent 菜单加入/移出。
- 常显成员在 UI 中置灰、显示 `✓`、禁止拖入切换组。
- 常显成员不在中栏作为一个真实分组显示。
- 回写时，`FixedGroup` 中的普通成员按 `drawindexed` 平铺输出；常显简单跳过成员表示始终不跳过，因此不生成对应的 `handling = skip` Section。
- 切换组中的简单跳过成员沿用矩阵“勾选即显示”的语义：只在未勾选该成员的档位生成条件式 `handling = skip`；所有档位均勾选时不生成对应 Section。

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
- 每个有效切换组生成 `[Key<规范化组名>]`；中文等非 ASCII 字符按 writer 现有规则规范化，例如“分组 3”生成 `[Key3]`。
- 可选 `back` 按键写在 `key = ...` 的下一行；为空时不生成 `back` 行。
- 只对实际会生成 Key Section 的组检查节名冲突；规范化后组间重名或与原 ini 已有 Section 重名时，界面标红并阻止保存。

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
- 未接管和常显的普通 `drawindexed` 成员直接平铺输出。
- 切换组中的简单跳过成员只在未勾选档位输出 `handling = skip`；常显简单跳过成员不输出跳过块。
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

- 存在同路径工程文件时视为已有工程：指纹匹配则直接恢复，指纹不匹配则进入增量迁移。
- 已有工程打开时不重复弹“检测到切换逻辑”和解析警告。
- 完全没有工程文件的 ini 若解析到 `$var` 条件切换逻辑，仍提示用户这是已有切换逻辑。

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
- `app/core/project.py`：工程文件保存/恢复、parts_fingerprint 匹配、运行时 `FixedGroup` 与 JSON `fixed_members` 兼容。
- `app/core/migrator.py`：自动迁移候选、顶点数变化项、成员移除和档位索引重排。
- `app/core/rollback.py`：保存前/恢复前回滚点创建、列表枚举和原子恢复。
- `app/core/game_template.py`：各游戏 `$active = 1` 目标节规则。
- `app/ui/migration_dialog.py`：顶点数变化成员的逐项映射弹窗。
- `app/ui/parts_pool.py`：常显右键菜单、managed/fixed 置灰与禁拖。
