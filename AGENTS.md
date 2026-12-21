# AGENTS.md

## 项目概述

IniSwitchMaker 是面向 Windows 的 3DMigoto INI 切换组桌面编辑器，使用 Python 3.13、PySide6 与 QFluentWidgets。程序从 `main.py` 启动，解析、迁移、工程持久化和完整回写位于 `app/core/`，数据模型位于 `app/models/`，Qt 界面与共享状态位于 `app/ui/`。

业务口径以 `docs/WRITEBACK_POLICY.md` 为准，既有界面约定以 `docs/UI_OPTIMIZATIONS.md` 为准。修改实现时不要另造与这两份文档冲突的规则。

## 开发与验证命令

在仓库根目录执行：

- 启动：`uv run main.py`
- 全量单元测试：`uv run python -m unittest discover -s tests -v`
- 静态编译检查：`uv run python -m compileall -q app tests`
- 更新翻译模板：`uv run pybabel extract -F babel.cfg -k _ -o locales/app.pot app/`
- 合并翻译：`uv run pybabel update -i locales/app.pot -d locales`
- 编译翻译：`uv run pybabel compile -d locales`
- 打包：`uv run pyinstaller deploy/IniSwitchMaker.spec`

修改过程中先运行与改动直接相关的定向测试，完成后运行全量单元测试、`compileall` 和 `git diff --check`。Qt 界面测试优先使用 `QT_QPA_PLATFORM=offscreen`，但不能把无头测试等同于真实桌面动画和布局验证。

## 架构与数据流

- `app/core/ini_parser.py`：源 INI → `IniDocument`，负责编码、行尾、Section、KeyBinding、部位、`parts_fingerprint` 和源文件字节快照。
- `app/core/ini_writer.py`：`IniDocument` + 切换组树 → 完整 INI；写回前移除旧 ISWM 托管区并重建。嵌套组按挂载点生成 Key Section 与路径化条件，父档未接管成员直出。
- `app/core/project.py`：`.iswm.json` 工程的兼容加载与原子保存（`slots`/`children` 递归、旧格式兼容）。
- `app/core/migrator.py`：源部位变化后的同 Section 增量迁移与各挂载点档位索引重排（递归整棵树）。
- 工程跟随 ini 移动：`project.find_relocation_candidates()` 按“源 ini 已不存在且 `parts_fingerprint` 一致”找旧工程，`relocate_project()` 改写 `source_ini_path` 写到新路径工程文件、迁移回滚点并删除旧工程，目标已有工程时拒绝覆盖。打开 ini 时由 `editor_page` 询问，工程历史对话框提供手动“重新指向…”；不做指纹不一致的宽松匹配。
- `app/core/rollback.py`：保存前、恢复前回滚点的创建与恢复。
- `app/ui/editor_page.py`：打开、保存、回滚、工程恢复与迁移流程入口。
- `app/ui/state.py`：界面共享状态与信号；当前挂载点、候选池、跨链互斥与联动规则；各面板通过 `AppState` 通信，不直接互相操作。
- `app/ui/parts_pool.py`：普通部位和简单跳过成员的池展示、折叠、候选池过滤、右键常显操作及拖放入口。
- `app/ui/stage_matrix.py`：切换组成员和档位矩阵展示（当前挂载点）。

## 成员模型与归属

- 普通 `drawindexed`、简单跳过 IB 与部件打包使用独立类型：`DrawIndexedMember`、`SimpleSkipMember` 和 `BundleMember`（对应 `PartBundle`）。
- 部件组采用统一 2×2 模型：`Group` 持有 `name` / `key` / `back` / `slots` / `children`，并通过 `enable_switch`（启用按键切换）与 `enable_condition`（启用生效前提，`condition_mode` / `condition_triggers`）两个正交开关覆盖普通切换组、带前提切换组、纯条件联动组与无切换固定组；`StageSlot`（挂载点）持有 `parent_slot` / `parent_stage` / `var` / `members` / `stages`。成员和档位归挂载点，不归 Group 层；Group 上不存在 `stage_count`。
- 每个工程始终内置一个不可删、置顶的默认常显组（`Group(is_default_fixed=True, enable_switch=False, enable_condition=False)`），矩阵为单列「显示」勾选：普通部件与打包件加入时默认勾选（常显），取消勾选即常隐；简单跳过 IB 加入时默认不勾选（输出无条件 `handling = skip`），勾选则始终显示。`FixedGroup` 仅保留为旧工程 `fixed_members` 加载与底层接口的兼容容器，恢复工程时无损合入内置常显组。
- `ColorGroup` 同样支持可选生效前提（`enable_condition` / `condition_mode` / `condition_triggers`），开启时用条件求解器门控其 `[Key*]` 与贴图替换块。
- 一个成员可以出现在同一条祖先链的多个节点中（父档勾选 + 子组勾选），但不得跨链出现；内置常显组与其他顶层组互斥。归属查询和变更统一经过 `AppState.member_owner()`、`member_position()`、`toggle_fixed_member()`、`add_member_to_current_group()` 等状态 API，不要在面板中各自拼接列表判断。
- 同一父挂载档允许并列多个子组；新子组只能使用该父档尚未被其他子分支占用的成员，同级子组之间继续遵守跨链互斥。
- 生效前提通过 `app/core/condition_solver.py` 做 DAG 递归求解与布尔化简，检测循环依赖（`has_cycle`）与失效依赖（`missing_triggers`），保存前阻断非法前提。

## 工程 JSON 兼容

- 成员 JSON 使用显式 `kind` 判别：`drawindexed`、`simple_skip` 或 `bundle`；旧工程中无 `kind` 的普通成员及已有兼容格式仍须可加载。
- 兼容加载旧版 `fixed_members`（合入内置常显组）与旧版 `link_groups`（无损转换为 `Group(enable_switch=False, enable_condition=True)`）；`part_bundles` 独立加载并在格式损坏时抛 `ProjectFileError`。
- 新字段必须保持旧工程可加载。除非存在真实不兼容变化，不要随意提升 `FORMAT_VERSION`。
- 工程保存使用临时文件加 `os.replace` 原子覆盖；不要改成直接覆盖目标 JSON。

## 简单跳过 IB 业务口径

- 简单跳过使用 `SimpleSkipMember`，Section 必须以固定前缀 `TextureOverride` 开头；界面名称取 Section 去掉该前缀后的后缀。
- 简单跳过在档位矩阵中统一聚类显示，不要按成员重复拆出多个同名分类标题。
- 档位复选框语义固定为“勾选即显示”：
  - 勾选：该档位不输出 `handling = skip`。
  - 未勾选：该档位输出条件式 `handling = skip`（无切换组未勾选时输出无条件 `handling = skip`）。
  - 所有档位均勾选：不生成该简单跳过 Section。
- 简单跳过支持在部位池右键加入或移出内置常显组（默认不勾选以支持“始终跳过”）；已属于其他组时不能加入常显，已常显时禁止拖入其他组。
- 左侧简单跳过成员作为独立可折叠组显示，标题包含成员数量；没有成员时标题和列表都隐藏，并纳入“全部展开/全部收起”。

## INI 解析、迁移与回写边界

- 普通部位身份使用 `(section, label, raw_args)`；不要改用 UI 行号或 `index_in_section` 持久化。
- 增量迁移只能在旧成员所属的同一 Section 内匹配；未映射成员移除后必须过滤并重排 `stages` 索引。
- `FixedGroup` 中的普通成员参与同一迁移规则，简单跳过成员原样保留。
- 保存前重新解析磁盘文件并比较 `source_sha256`。检测到外部修改时，先针对磁盘最新文档迁移当前配置；迁移取消或写回失败时不得覆盖工程状态。
- 保存覆盖源 INI 前必须成功创建回滚点，并使用临时文件加 `os.replace` 原子覆盖。写回成功后重新解析文件，刷新内存中的精确源快照。
- 原 INI 的非 ISWM 托管逻辑必须保留；不要扩大 `_strip_iswm_ranges()` 的删除范围，也不要修改用户已有的 `[Constants]`、`[Present]` 或 `[Key*]`。
- 只重建受切换组或常显成员影响的 `TextureOverride` 内容，节内的 hash、资源绑定、`if DRAW_TYPE` 等非 `drawindexed` 逻辑必须保留。
- 每个有效挂载点生成规范化后的 `[Key<变量名>]`。可选 `back` 紧跟 `key` 写出；Key Section 名与变量一一对应，与其他挂载点或原 INI 冲突时必须阻止保存。
- `condition` 在 `$active == 1` 后追加根到叶路径条件（如 `$active == 1 && $shoes == 0`）；根挂载点为 `$active == 1`。

## UI 与 Qt 约定

- 各面板只通过 `AppState` 和信号通信，不直接操作其他面板控件。
- 新界面文案使用 `app.i18n.core._` 包裹；`.po` 可编辑，`.mo` 只通过 Babel 编译生成。
- 应用提示统一导入 `app.ui.info_bar.InfoBar`，不要直接使用 qfluentwidgets 的 `InfoBar`。同一父窗口的新提示应替换旧提示，避免堆叠动画警告。
- 不修改 `.venv` 中 qfluentwidgets 等第三方源码；依赖缺陷在应用层封装或规避。
- 刷新动态子控件时先 `hide()` 再 `deleteLater()`，不要先 `setParent(None)`，否则控件会短暂晋升为顶层空白窗口。
- 普通 Section 与简单跳过组的折叠状态在同一路径 INI 刷新时保留，切换到其他 INI 时恢复默认展开。

## 测试要求

- 成员模型、JSON 兼容、Writer 和迁移变更优先补单元测试；不要只依赖手动打开应用验证。
- 简单跳过至少覆盖：部分未勾选、全部勾选、常显、混合成员、连续写回及预览与完整 Writer 一致性。
- 归属变更至少覆盖普通成员和简单跳过成员在 `Group`/`FixedGroup` 间的双向互斥。
- 保存流程至少覆盖：磁盘快照变化后迁移、失败不持久化、成功后刷新源快照。
- Qt 控件生命周期或折叠改动至少覆盖：空组隐藏、数量标题、批量展开/收起、同路径状态保留、刷新后无额外顶层窗口。
- 修改 Writer 时同时核对 `app/core/preview.py`，避免界面预览与完整 INI 输出语义不一致。

## 修改、提交与发布

- 保持修改范围聚焦，不顺手重构无关模块，不改动无关样例 INI。
- 工作树已有未提交改动时先调查归属，不覆盖、不回退。多个业务混在同一文件时按 hunk 拆分提交，不使用 `git add .` 草率合并。
- 提交信息沿用仓库现有中文 Conventional Commits 风格，如 `feat:`、`fix:`、`refactor:`。
- 未经用户要求不要自动提交、推送、切换分支、删除工程文件或回滚文件。
- 打包前至少通过全量单元测试，并确认翻译目录已编译。
