# IniSwitchMaker

面向 Windows 的 3DMigoto INI 切换组、独立贴图换色与多模组目录合并桌面编辑器，基于 **Python 3.13 + PySide6 + QFluentWidgets** 构建。

## 核心功能

- **多级嵌套切换组与分表**：支持树形嵌套子组、同一父档并列子组、共享按键的多分表（独立变量与档位数）、可选档位显示名、未接管基础部位自动直出（常驻），以及 `生效组合 / 切换部分 / 全文件` 三视图预览。
- **常显与简单跳过 IB**：独立 `FixedGroup` 管理常显部位；支持 `TextureOverride*` 简单跳过 IB（勾选即显示，未勾选档位自动生成条件式 `handling = skip`）。
- **独立贴图换色与资源库**：纳管独立 `hash + this`、`Resource\ZZMI\*`、`Resource\GIMI\*`、`ps-tN`（含注释候选），支持同 hash 去重与默认冲突显式决策、异步只读预览（含 PNG/JPG 及 DDS DXT1/DXT3/DXT5/BC7 与忽略 Alpha RGB 视图）与可逆写回。
- **安全回写、回滚与增量迁移**：
  - 所有写回在 `ISWM BEGIN/END` 托管边界内幂等重建，保留原文件非托管逻辑、注释、编码与行尾；
  - 保存覆盖前自动检测外部修改并创建 `.ini.bak` 回滚点，支持随时预览与可撤销恢复；
  - 源 INI 部位更新后基于 `parts_fingerprint` 进行同 Section 增量迁移，支持源 INI 移动/重命名后的工程跟随。
- **目录模组合并页（Mod Merger v2）**：自动勘察并收敛原子 Mod 单元（锁定残缺压缩合并包防误拆、支持 1D/2D 受控拆包、自动识别子目录附件与共享 `namespace` 及已吸收禁用项、基于资源替换型 Hash 区分主外观与独立伴生组件）；提供第三方合并一键接管与持久化接管快照、三态处置（`切换 / 禁用 / 常驻`）、跨目录多 INI 同档组合与实时磁盘变更/主 INI 预演、Manifest v2 原地增量重应用，以及「回滚接管前快照」与「拆分并恢复独立 Mod」双模式安全恢复。
- **完整中英文 i18n 与设置持久化**：支持运行时切换简体中文 / English 与深浅/跟随系统主题，配置持久化至 `projects/ini-switch-maker/config.json`。

## 开发与验证命令

在仓库根目录执行（需安装 [uv](https://docs.astral.sh/uv/)）：

```powershell
# 启动应用
uv run main.py

# 全量单元测试（推荐无头模式）
$env:QT_QPA_PLATFORM = "offscreen"
uv run python -m unittest discover -s tests -v

# 静态编译检查与空白检查
uv run python -m compileall -q app tests
git diff --check
```

### 国际化（Babel / gettext）

```powershell
# 1. 提取最新翻译模板
uv run pybabel extract -F babel.cfg -k _ -o locales/app.pot app/

# 2. 合并到各语言 .po（注意指定 -D app）
uv run pybabel update -D app -i locales/app.pot -d locales

# 3. 编译生成 .mo
uv run pybabel compile -D app -d locales
```

### 打包（PyInstaller）

打包前请先通过全量单元测试并确认 `locales/*/LC_MESSAGES/app.mo` 已编译：

```powershell
uv run pyinstaller deploy/IniSwitchMaker.spec
```

生成的可执行文件位于 `dist/IniSwitchMaker.exe`，运行时自动在可执行文件同级目录读写 `projects/ini-switch-maker/`（工程、回滚点、合并清单与 `config.json`），不依赖当前工作目录。

## 目录结构

```text
app/
├── core/        # INI 解析/回写/预览、贴图纳管、增量迁移、工程持久化、回滚、模组合并、配置路径
├── i18n/        # gettext 运行时国际化与 RetranslatableMixin
├── models/      # IniDocument / DrawCall / Group / StageSlot / FixedGroup / Texture* 数据模型
├── ui/          # FluentWindow、编辑器三栏、贴图池/换色矩阵/资源管理、模组合并页、设置页与弹窗
└── utils/       # 常用虚拟按键表
locales/         # app.pot 与 zh_CN / en_US 翻译目录（.po / .mo）
deploy/          # PyInstaller 打包配置（IniSwitchMaker.spec）
docs/            # 业务口径、UI 约定与手动验收清单
tests/           # 单元、Qt UI 与真实模组端到端测试
```

## 相关文档

- [回写与工程状态记录](docs/WRITEBACK_POLICY.md)
- [UI 与交互优化记录](docs/UI_OPTIMIZATIONS.md)
- [手动验收与发布检查清单](docs/MANUAL_TEST_CHECKLIST.md)
