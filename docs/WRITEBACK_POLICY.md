# 回写与工程状态记录

本文档记录当前 IniSwitchMaker 对 ini 的解析、工程匹配和回写边界。以后改 `ini_parser.py` / `ini_writer.py` / `project.py` 时优先按本页约束判断。

## 1. 部位身份与工程匹配

- 部位身份使用三元组：`(section, label, raw_args)`。
- `drawindexed = a, b, c` 的参数语义是 `IndexCount, StartIndexLocation, BaseVertexLocation`；第一项是索引数量，不能直接推出唯一顶点数量。
- 增量迁移使用紧邻注释 `; 名字 (数字)` 的括号数字作为顶点数签名。
- 普通部位工程是否匹配源 ini，只看 `parts_fingerprint`；贴图另按槽身份、来源记录和受管正文校验，不改变该指纹。
- `parts_fingerprint` 基于每个 section 内的部位内容集合 `(label, raw_args)` 计算，和部位顺序、文件字节 sha256 无关。
- 文件字节 `sha256` 不参与工程匹配；解析时记录的源快照 sha256 用于保存前检测外部修改，回滚点元信息也记录 sha256 以识别历史文件内容。

## 1.1 指纹不匹配时的增量迁移

- 指纹不匹配时直接执行迁移，只在旧成员所属的同一 section 内查找：
  - 完整三元组仍存在时直接恢复；
  - 注释名字和括号顶点数相同、仅 `raw_args` 变化时自动更新；
  - 注释名字相同但顶点数变化时，逐项列出新顶点数候选，由用户选择迁移或移除；
  - 未选择、名字变化、标签无法解析、section 改名/移动或候选歧义时移除成员。
- 组成员被移除后，每个挂载点（slot）的 `stages` 各自过滤被删索引并重排剩余索引；`FixedGroup.members` 中的普通成员使用相同迁移规则，简单跳过成员原样保留。
- 迁移递归应用到整棵切换组树：每个节点、每个挂载点独立重排；子组的 `parent_slot` / `parent_stage` / `var` 以及可选 `stage_names` 保持不变（`stage_names` 按迁移后的档位数对齐）。
- 新 ini 多出的部位不自动加入旧组。
- 顶点数映射弹窗关闭时，本次打开终止；加载流程不得覆盖原旧工程文件。
- 迁移完成后才以新 `parts_fingerprint` 和新成员引用保存工程。

## 1.2 保存前磁盘一致性校验

- 点击保存时重新解析磁盘上的源 ini，并比较解析时记录的原始字节 sha256 与内存文档快照。
- 快照不一致时，以磁盘最新文档和当前内存分组直接运行同一套增量迁移流程；迁移取消则终止保存。
- 迁移结果先作为本次写回的临时配置使用；只有完整生成、回滚点创建、原子写入和重新解析都成功后，才更新内存状态与工程文件。
- 生成、回滚点或写入失败时，不应用临时迁移结果，也不覆盖旧工程配置。

## 2. 统一组模型、内置常显组与生效前提

- 部件组通过 `enable_switch`（启用按键切换）与 `enable_condition`（启用生效前提）两个正交开关统一表达：普通切换组、带前提切换组、纯条件联动组、无切换固定组。
- 每个工程始终保留一个置顶且不可删除的内置「常显」组（`is_default_fixed=True`、`enable_switch=False`、`enable_condition=False`），矩阵为单列「显示」勾选：
  - 普通部件与打包件加入时默认勾选（常显平铺输出）；取消勾选即常隐不输出。
  - 简单跳过 IB 加入时默认不勾选（输出无条件 `handling = skip`，实现“始终跳过”）；勾选则始终显示不生成 skip 块。
- 常显成员仍可通过 PartsPool 右键菜单一键加入/移出内置常显组，并在左栏置灰显示 `✓`、禁止拖入其他组；旧工程的 `fixed_members` 与 `link_groups` 加载时无损转换为内置常显组与无切换有前提组。
- 开启 `enable_condition` 后，由 `app/core/condition_solver.py` 沿 DAG 递归求解触发源的真实显示条件并进行布尔化简；存在循环依赖或失效依赖时阻止保存。
  - 有切换 + 有前提：`[Key*]` 的 `condition` 与部件显示条件均叠加前提门控。
  - 无切换 + 有前提：不生成 `[Key*]` 与变量，直接用前提条件控制勾选成员显示或跳过。
- 切换组中的简单跳过成员沿用矩阵“勾选即显示”的语义：只在未勾选该成员的档位生成条件式 `handling = skip`；所有档位均勾选时不生成对应 Section。简单跳过成员在同一条祖先链上的多个挂载点可以重复出现，跨链禁止。

## 3. ISWM 托管区边界

使用普通组头部、部位与简单跳过、贴图三类托管区；贴图恢复与校验先于旧托管区清理执行：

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

```ini
; ISWM TEXTURE SOURCE <接管前原文的 Base64 JSON>
; ISWM BEGIN TEXTURE <槽身份或 RESOURCES> <正文 SHA-256>
...
; ISWM END TEXTURE <槽身份或 RESOURCES>
```

规则：

- 贴图先校验受管正文，再恢复来源；校验不符、缺结束标记或恢复记录损坏时阻止操作，不吞掉外部更改。之后才清理旧普通托管区并重新生成。
- `HEADER` 包含 IniSwitchMaker 自己生成的 `[Constants]`、`[Key*]`、`[Present]` 和模板分隔注释。
- `SECTION` 包含 IniSwitchMaker 管理的 drawindexed 平铺区和切换组 `if/elif/endif`；`SIMPLE SKIP` 承载简单跳过的条件输出。
- `TEXTURE` 承载换色赋值和工具 Resource 声明；来源恢复标记在对应正文之外保留。不能扩大旧清理函数的范围来代替贴图恢复。
- 工具提示只在 `HEADER` 内写一次，不在每个 section 重复写。

## 4. HEADER 插入策略

- 不接管、不搬运、不删除原文件已有的 `[Constants]` / `[Present]` / `[Key*]`。
- 新的 `ISWM HEADER` 插入到第一个 `; Constants -----` 所在的完整连续注释块上方；多行边框、标题和说明不拆开。
- 如果找不到 `; Constants -----`，就插入到文件头。
- 保存时只扫描原文件所有 `[Constants]`，用于避免重复声明变量。
- 如果原 `[Constants]` 里已定义和切换组相同的变量，例如 `$switch1`，保存会失败并提示用户改变量名，避免覆盖原 ini 逻辑。
- 如果原文件已有 `$active` 相关逻辑，就不再在 `HEADER` 里生成 `global $active` 和 `[Present] post $active = 0`。
- 每个有效挂载点（slot）生成一个 `[Key<变量名>]`：Key Section 名由该挂载点变量名生成（`$leg1` → `[Keyleg1]`），不使用组名。
- `condition` 在 `$active == 1` 之后追加从根到该挂载点的路径条件：根挂载点为 `$active == 1`；挂在鞋档 0 下的子组挂载点为 `$active == 1 && $shoes == 0`；更深层继续追加。
- 可选 `back` 按键写在 `key = ...` 的下一行；为空时不生成 `back` 行。`key` / `back` 是 Group 级共享字段，所有挂载点使用同一按键。
- 只对实际会生成 Key Section 的挂载点检查节名冲突：变量名相同导致重名或与原 ini 已有 Section 重名时，界面标红并阻止保存。

## 5. `$active = 1` 策略

- `$active = 1` 不放入 ISWM 托管区。
- 目标节里已有 `$active = 1` 时不重复写。
- 目标节里没有时，在目标节内容末尾补一行；若后面跟着分段标题，写在完整标题之前。旧版本误放到节尾分段标题后的独立 `$active = 1` 同样移回标题前，不重复生成。
- 游戏模板规则：
  - HSR / ZZZ：优先 `Blend` 节。
  - GI / HI3 / HI3P2：优先 `Position` 节。
  - 兜底：使用模板匹配到的入口节。
- 有贴图槽时优先保持已有默认 active 检测入口，不能另向其他未纳管节注入；模板回退仅使用实际可注入且有 hash 的 TextureOverride 网格节。
- 赋值识别统一忽略空白、大小写和尾注释；保留原有条件内赋值，不能因 `$active=1` 的写法不同而补成条件外激活。
- 纯换色多档使用唯一已声明、在 hash 匹配节赋为 1 的 `$active` / `$activeN`。来源不唯一且没有合法模板回退时阻止生成。只有 ShaderOverride 中的 vb/ib 不构成默认模板注入入口。
- 纯换色单档不额外注入默认 active。普通组与自定义换色激活共存时各用原激活；删除普通组后仍存于非托管原文的 active 赋值不可擅删，头部必须保留其声明与重置，不能留下未声明变量。

## 6. 嵌套切换组

- 切换组以树组织：`Group` 持有 `name` / `key` / `back` / `slots` / `children`；`StageSlot`（挂载点）持有 `parent_slot` / `parent_stage` / `var` / `members` / `stages` 及可选 `stage_names`（纯界面显示名，不影响 INI 写回）。
- 根组恒有且仅有一个挂载点；子组每挂一个父档就有一个挂载点。子组通过自己的 `slots[].parent_slot/parent_stage` 记录挂载位置，父组不反向记录。
- 同一父挂载档允许并列多个子组；各子分支只能使用该父档尚未被其他分支占用的成员。空档位或已无剩余可用成员的档位不能新建子组；同一子组不能在同一父档挂两次。
- 档位数是挂载点级属性：各挂载点可不同。`Group` 上不存在 `stage_count` 概念。
- 档位增删与重排只作用于当前挂载点，不同步其他挂载点。
- **候选池**：子挂载点的可选成员 = 对应父档已勾选的成员；左栏按当前挂载点过滤显示（隐藏而非置灰）。
- **成员归属**：一个成员可出现在同一条祖先链的多个节点中（父档勾选 + 子组勾选），不得跨链出现；常显与整棵树互斥。
- **联动规则**：
  - 删除挂有子组的父档：子组还有其他挂载点 → 允许，解除该挂载点并丢弃其配置；是最后一个挂载点 → 禁止，提示先删子组。
  - 删除挂有子组的父组本体 → 禁止。
  - 父档位重排 → 同步更新受影响子组的 `parent_stage`。
  - 删除父组成员 → 级联删除同一成员在子挂载点中的引用并提示影响范围。
- 工程 JSON：保存时统一递归写出 `slots` / `children`；保持 `FORMAT_VERSION = 2`。`stage_names` 仅在至少存在一个非空档位名时写入，全空时省略；旧工程缺少 `stage_names` 或字段异常时回退为空列表并按 `stages` 长度对齐。旧格式（顶层 `var` / `members` / `stages`）仍可加载为单挂载点。非法 `parent_slot`（越界、重复挂载）在加载时丢弃。
- 数据根目录与打包路径：工程、回滚点、模组合并记录及 `config.json` 统一由 `app/core/config.py` 的 `default_data_root()` 解析；源码运行时锚定仓库根目录，PyInstaller 打包（`sys.frozen`）时锚定可执行文件同级目录（不依赖 CWD，也不写入临时 `sys._MEIPASS`）。

## 7. TextureOverride 回写策略

- 解析器仅从 `[TextureOverride*]` 节收集可切换 `drawindexed`（大小写不敏感匹配前缀），不把无法由 writer 重建的 `[CommandList*]` / `[CustomShader*]` 中的 `drawindexed` 暴露为可切换部位，避免用户建组后保存静默丢失。
- 只重建被切换组或常显成员涉及的 `TextureOverride` 节。
- 连续重复保存具备字节级幂等性：移除旧 `ISWM HEADER` / `SIMPLE SKIP` / `SECTION` / `TEXTURE RESOURCES` 时同步回收工具写入的分隔空行，且目标激活节的 `$active = 1` 固定落在 `ISWM BEGIN SECTION` 之前，重复写回不产生空行漂移。
- 节内原有非 `drawindexed` 逻辑必须保留，包括 `hash`、`match_first_index`、`ib`、`if DRAW_TYPE`、Resource 绑定等。
- 原始 `drawindexed` 行和紧贴它上一行、符合解析器 `; 名字 (数字)` 格式的部位注释会从原位置移除；仅以右括号结尾的其他说明注释不删除。
- 节尾只有注释与空行的区域中，带连续 `---` / `===` / `___` / `***` 的分段标题不归前一个节接管。托管区插在完整标题块之前，多行注释、连续空分段与原有空行保持在一起；普通 collection 标题不据此搬动。标题之后仍有实际命令时保留在节内，不提前截断。
- 所有 drawindexed 从解析后的 `DrawCall.raw_args` 重新输出。
- 输出缩进统一为 4 个空格，不使用 tab。
- 未接管和常显的普通 `drawindexed` 成员直接平铺输出。
- 切换组中的简单跳过成员只在未勾选档位输出 `handling = skip`；常显简单跳过成员不输出跳过块。
- 切换组成员按路径化的 `if $var == n / elif / endif` 输出：根组挂载点条件为 `$shoes == 0`；子组挂载点条件为路径合并式 `$shoes == 0 && $leg1 == 0`。
- **直出成员语义**：父档勾选中未被该父档下任何子组挂载点接管的成员，只在父档条件下直接输出一次（`if $shoes == 0` 块）；被接管的成员只由最深层档位输出，不在父档重复。
- **挂载点分组输出**：挂有子组的挂载点按档位分组渲染——每档先输出直出块，再递归输出挂在该档的子组块；未挂子组的挂载点（叶子）直接输出整条 `if/elif` 链，与旧行为一致。

## 8. 外部已有切换逻辑处理

解析器只识别、去重、打标，不负责删除或还原外部切换逻辑。

当前 writer 的清理边界：

- 原外部 if 块内的 `drawindexed` 被 ISWM 接管后，可能留下空条件块。
- 保存时会保守清理只剩 `if/elif/else/endif/空行` 的空 if 块。
- 对简单同变量 switch 链（同时兼容 `elif` 与 `else if` 写法），例如 `if $switch1 == 0 / else if $switch1 == 1 / ...`，会删除空分支；如果第一个保留分支原本是 `elif` / `else if`，会提升成 `if`。
- 遇到 `else`、复杂条件、嵌套 if 时不做分支级改写，避免改变用户逻辑。
- `if DRAW_TYPE` 等包含实际命令的原逻辑保留。
- 解析器的 `if $var` 切换警告同样兼容 `else if`，并限定在 `[TextureOverride*]` 节内且排除 `ISWM` 托管区间内部行，避免已由本工具托管的 INI 重开或 `[CommandListCreditInfo]` 等工具块产生误报警告。

## 9. 已追踪与未追踪文件提示

- 存在同路径工程文件时视为已有工程：指纹匹配则直接恢复，指纹不匹配则进入增量迁移。
- 已有工程打开时不重复弹“检测到切换逻辑”和解析警告。
- 完全没有工程文件的 ini 若解析到 `$var` 条件切换逻辑，仍提示用户这是已有切换逻辑。

## 10. 回滚点

- 打开 ini 不创建备份或回滚点。
- 保存覆盖源 ini 前，先创建 `before_save` 回滚点；创建失败则中止保存。
- 恢复历史版本前，先创建 `before_restore` 回滚点，使恢复操作本身可撤销。
- 回滚目录按源 ini 绝对路径隔离：`projects/ini-switch-maker/rollbacks/<ini-stem>-<pathhash6>/`。
- 新建回滚点使用 `.ini.bak` 和同名 `.json` 元信息，元信息记录源路径、创建时间、原因、sha256 和大小。已有的 `.ini` 回滚副本仍可列出和恢复。
- 初版保留最近 30 个回滚点；旧备份目录不迁移、不兼容。

## 11. 贴图槽、换色组与资源

### 独立模型与工程兼容

- `TextureSlot` 是贴图替换入口；`TextureResource` 是图片声明；`ColorGroup` 单独保存组名、key/back、变量、槽身份、资源档位以及可选生效前提（`enable_condition` / `condition_mode` / `condition_triggers`）。它们不进入普通 `SwitchMember`、`StageSlot` 或常显模型；未开启生效前提时不读取普通部件档变量，开启时用前提条件门控 `[Key*]` 与贴图替换块。
- 槽身份：hash 槽为 `hash:<小写 hash>`；具名槽和 ps-t 槽为 `<小写来源节>:<小写赋值目标>`。命名空间、ps-t 序号均参与身份，不使用 UI 行号。
- 工程仍为 FORMAT_VERSION 2，原加载接口仍返回五项。可选 `color_groups`、`texture_resources`、`group_order`、`texture_sources` 独立加载；格式错误明确报错，不静默清空。
- 默认档为第 0 档，明确记录每个已入组槽的 Resource；后续档缺键表示动态沿用当前默认，不表示恢复游戏原图。一个槽最多属于一个换色组。
- 两种组共享 `$switchN`、key/back 和 Key 节占用空间；普通子组合法同键及多挂载点不变。混合根顺序以类型和索引保存，迁移替换普通组对象后仍保持顺序与当前选择。

### 识别、只读与去重

- 支持 `hash + this`、`Resource\ZZMI\<槽>`、`Resource\GIMI\<槽>`、`ps-tN`；可识别注释候选，接管并保存才启用，解除接管恢复原注释。
- 只将已识别图片 Resource 引用纳入贴图；Buffer、StructuredBuffer、stride 资源及 ib/vb 不当作贴图槽。资源名识别兼容非 ASCII 字符及常见标点（如 `☆`、`·`、`'` 等），忽略大小写并规范到实际声明名，同时排除空白、注释分号、节括号与 `copy` / `unless_null` 修饰符。
- 相同 hash 合为一个逻辑槽，保留全部来源与默认候选。默认冲突由用户选择，绝不静默取第一项。不同 hash 共用资源仍是不同槽，不合并部件、IB、Blend、Position。
- 只有纯 hash/this、无匹配限定和其他命令的来源允许物理合并为一套覆盖；含额外命令的 hash 来源只读。
- 同槽多次赋值（包括 null、copy 等非 Resource 右值）或条件赋值均按外部逻辑只读。Phoenix/face 的手写换色可查看，不能宣称自动导入已有档位。

### 可逆输出与来源改变

- 每次生成前验证旧贴图正文 SHA-256 并恢复接管前原文，再生成本次输出。解除接管后恢复原多个来源、赋值与注释，不依赖仅内存缓存。
- 具名槽保持命名空间与 ref，ps-t 保持序号；赋值在原执行位置重建，不越过 SetTextures，不为独立换色而搬出原节或外层环境。
- 工程记录接管时来源。保存前来源不一致时阻止写入，不应用临时部件迁移；贴图池「重新读取来源」经确认读取磁盘并迁移普通部件，保留换色配置。变化槽显示待处理，移出重加才确认新来源；失效槽可修复或移出。
- 资源缺声明、默认缺项、重复归属、Key/变量冲突均阻止保存；文件暂缺或不能预览只影响状态，不擅自清除引用。

### Resource 登记与恢复

- 源图片声明只读，始终保留原文。新登记填写名称和相对 INI 路径，不复制、转换、移动或删除图片。
- 新资源名与源所有节及登记项忽略大小写查重；路径拒绝盘符、UNC、绝对路径、上级目录和 INI 控制字符。文件可暂缺。
- 新登记项保留在工程，只有有效引用时才输出 Resource 声明；编辑同步更新工程所有显式引用。未引用项经确认可移除登记，不删图片。
- 已输出工具资源后来出现非托管引用时，保护其声明并阻止改名、改路径或撤销；引用按完整 Resource 标识匹配，不把 ResourceNewer、ResourceNew.extra 当作 ResourceNew。
- 工程缺失时，INI 中已输出的工具资源作为只读资源恢复、去重展示。即使暂未引用也保留声明，不能在下一次保存时悄悄消失。

## 12. 目录模组合并（Mod Merger v2）

- **原子单元收敛与安全拆包守卫**：目录勘察按 `[Resource*]` `filename =` 资产存在性与内联主控结构收敛原子 `ModUnit`；`--compress` 去重导致子变体缺失资源或无子变体源文件的包标记为 `compressed` 并禁止拆包（`can_unpack = False`）；含多快捷键、`[Present]` 算术或自定义 `namespace` 的复合包标记为 `multi2d`，仅在显式确认后允许拆包；普通 1D 完整包为 `unpackable1d`。
- **非合并 `namespace =` 隔离与 Hash 聚类**：带有自定义 `namespace =` 的独立 Mod / 预设菜单 / 辅助脚本绝不误判为合并侧车；仅追踪资源替换型命令（含文件内本地 `[CommandList*]` 间接调用，排除外部纯 FX 钩子）的 Override Hash 聚类区分竞争外观与独立伴生组件。
- **零重复多 INI 编译与共享 Namespace 保留**：支持跨目录单槽多 INI 组合与同一源文件跨槽复用（每个参与源 INI 只编译一次 `.namespace.ini`，在 master 各 `$swapvar == k` 分支按需调用）；已有顶层 `namespace =` 原地替换而不重复叠加；与主单元共享同一自定义 `namespace` 的随档附件复用相同目标 `ns_idx`，并对同 namespace 内的同名 Override 节自动加 `__addonN` 后缀消除碰撞。
- **持久化接管快照与 Manifest v2 原地重应用**：首次接管第三方合并产物或拆包启用态内联主控时，先将旧主控与侧车原字节归档至持久化接管快照目录，再原子写入新主控、侧车、三态源文件重命名（`switch` / `disable` / `standalone`）与 `format_version = 2` 清单（向后兼容 v1 读取）。后续调整档位、按键、输出名或三态处置支持直接原地增量重应用，保留初始接管快照与每个源文件的 `originally_disabled` 记录；若已受管 `.namespace.ini` 的 SHA-256 遭外部篡改则阻止覆盖与恢复，中途任何异常全量回滚。
- **双模式安全恢复**：
  - `回滚接管前快照`（`rollback_takeover_snapshot`）：校验并删除当前 ISWM 主控与侧车，按 `originally_disabled` 精确还原全部源文件启用/禁用状态，并原字节恢复接管快照中的旧合并文件，最后清理清单与快照。
  - `拆分并恢复独立 Mod`（`split_and_enable_all`）：校验并删除 ISWM 主控与侧车，仅重新启用参与切换及由 ISWM 禁用的独立源 INI，原本已禁用（`originally_disabled = True` 且 `role = "disable"`）、已吸收附件及压缩包残缺子 INI 始终保持禁用。

## 13. 相关文件

- `app/core/ini_parser.py`：解析 section、drawindexed、变量、KeyBinding、切换逻辑警告、parts_fingerprint。
- `app/core/ini_writer.py`：ISWM HEADER/SECTION 删除与重建、挂载点路径条件、直出成员、变量冲突检查、空 if 清理、完整文件回写。
- `app/core/preview.py`：嵌套挂载点预览片段、换色组预览片段与人类可读的 `生效组合` 摘要（与 writer 同语义）。
- `app/core/project.py`：工程文件保存/恢复、parts_fingerprint 匹配、`slots`/`children` 及可选 `stage_names` 递归读写、旧格式兼容、运行时 `FixedGroup` 与 JSON `fixed_members` 兼容。
- `app/core/migrator.py`：自动迁移候选、顶点数变化项、成员移除、挂载点档位索引重排与 `stage_names` 保留（递归）。
- `app/core/rollback.py`：保存前/恢复前回滚点创建、列表枚举和原子恢复。
- `app/core/config.py`：打包安全数据根目录 `default_data_root()` 与 `config.json`（语言/主题）原子读写。
- `app/core/mod_merger.py`：目录模组合并 v2 引擎（资产完整性校验、原子单元/附件收敛、Hash 聚类、零重复多 INI 与共享 namespace 编译、干跑预演、接管快照、Manifest v2 原地重应用与双模式恢复，同时兼容 v1 接口）。
- `app/core/game_template.py`：各游戏 `$active = 1` 目标节规则与自动识别。
- `app/ui/migration_dialog.py`：顶点数变化成员的逐项映射弹窗。
- `app/ui/parts_pool.py`：常显右键菜单、候选池过滤、managed/fixed 置灰与禁拖。
- `app/ui/state.py`：当前挂载点、候选池、跨链互斥、联动规则。
- `app/ui/group_list.py`：树形层级、新建子组、挂载点管理。
- `app/ui/merge_page.py`：目录模组合并 v2 双栏工作台（接管/托管条、原子单元与附件卡片、跨目录多 INI 队列与实时预演/日志）。
