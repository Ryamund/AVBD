# AVBD 权威工程索引

2026-12-06（北京时间）更新。工程根目录为 `C:\Users\Administrator\Desktop\AVBD`。工程执行规则见 [AGENTS.md](AGENTS.md)，正式架构与服务关系见 [AVBD 正式实施规范](AVBD正式实施规范.md)。表中的源码路径属于这一工程根目录。实际运行使用发布目录中的对应载荷。

## 正式工程文档

| 文件 | 权威职责 |
| --- | --- |
| [AGENTS.md](AGENTS.md) | AVBD 工程执行规则及权限、门禁和交付约束。 |
| [AI工程协作规范.md](AI工程协作规范.md) | 跨项目通用 AI 工程协作流程，覆盖规划、执行、审查、用户验收、决策依赖、任务拆分、测试证据、偏离、回滚和交付。 |
| `PROJECT_INDEX.md` | 唯一工程结构和权威源码索引，定位运行入口与历史证据。 |
| [AVBD正式实施规范.md](AVBD正式实施规范.md) | 当前正式架构及运行规范。 |
| [STATE.md](STATE.md) | 当前动态项目状态，记录里程碑、冻结、待用户验收、未决事项、最近三个任务、风险与最新交付。 |
| 当前任务书 | 本轮授权目标、修改范围与验收标准。 |

状态格式采用 [Phase 03 正式交付模板](deliveries/WorkspaceGovernance-Phase03/templates/STATE.md)。维护依据见 [通用规范第 6 节](AI工程协作规范.md#6-项目状态) 和 [项目状态维护规则](STATE.md#状态维护)。

## 阶段与版本

| 对象 | 当前状态与依据 |
| --- | --- |
| 工程阶段 | 工程当前里程碑见 [STATE.md](STATE.md)。Phase 02A 为索引正式化阶段。 |
| ControlCenter 正式入口 | 桌面「AVBD 影视控制中心」指向 `D:\Applications\AVBD-ControlCenter\releases\20261205-000207-563\AVBD.ControlCenter.exe`。2026-12-05 只读读取快捷方式及 EXE 版本资源，产品版本为 **1.0.16**。运行进程与运行健康未在本轮核验。 |
| ControlCenter 工程与候选 | 工作区 [工程文件](ControlCenter/AVBD.ControlCenter.csproj) 为 **1.0.16**。发布门禁收尾曾隔离验收 1.0.16 候选构件，Build ID 为 `476bbc689a11415a8a85929af3a6e14a`。当前入库候选及实施阶段见 [STATE.md](STATE.md)。 |
| ControlCenter 历史追溯异常 | 上述正式入口 EXE 为 **1.0.16**，该发布清单关联的工程快照为 **1.0.15**。保留旧载荷与原始记录。既有版本的兼容回滚证据受其历史范围限制，后续放行按发布门禁核验。 |
| EmbyGestures | **1.0.5 已经用户实际体验验收并冻结**。工作区清单和脚本入口标为 1.0.5。安装副本字节同一性 **NOT_TESTED**。历史候选 1.0.2 至 1.0.4 属于各自交付时点。 |
| 发布门禁 | Quality Gate Step 03 已完成隔离验收。Step 03A Closure 与 Release Closure 提供证据。早期 Step 03 包保留未完成核查，现有 1.0.16 正式入口属于旧发布。 |
| 其他冻结和退役项 | 删除模块冻结。Windows 迅雷是唯一正式下载器。qBittorrent 永久退役；旧接口、文档与试验保留历史证据身份。 |

版本及后续查证依据见 [Release Closure](deliveries/QualityGate-Release-Closure/README.md)、[Step 03A Closure](deliveries/QualityGate-Step03A/closure-package/README.md) 和 [手势隔离候选记录](deliveries/QualityGate-Step04B/AVBD-QualityGate-Step04B-ImmersiveMouse-20261205/README.md)。

## 模块索引

| 模块 | 职责及唯一维护源 | 运行入口或调用方 |
| --- | --- | --- |
| ControlCenter | [WinForms 工程](ControlCenter/AVBD.ControlCenter.csproj)及同目录 C#。参阅 [UI 交互契约](tools/UI_CONTRACT.md)。 | 桌面快捷方式启动已发布的 EXE。根源码 [Program.cs](ControlCenter/Program.cs) 装配窗体，由 [ControlClient.cs](ControlCenter/ControlClient.cs) 调用同一发布目录下的运行层。 |
| Runtime | [ControlCenter/runtime](ControlCenter/runtime) 内的 PowerShell 与 Python，管理生命周期、对账、入库、任务与删除事务。 | [Control.ps1](ControlCenter/runtime/Control.ps1) 分派给 [Workbench.ps1](ControlCenter/runtime/Workbench.ps1)、[Viewing.ps1](ControlCenter/runtime/Viewing.ps1)、[Intake.ps1](ControlCenter/runtime/Intake.ps1) 与 [Thunder.ps1](ControlCenter/runtime/Thunder.ps1)。[Watch-Library.ps1](ControlCenter/runtime/Watch-Library.ps1) 是 A 的后台监控。 |
| XunleiBridge | [XunleiBridge](XunleiBridge) 内的 [桥接服务](XunleiBridge/bridge.py)、[任务运行脚本](XunleiBridge/Lab.ps1) 和 [微应用清单](XunleiBridge/miniapp/manifest.json)。 | 构建将桥接运行件置于发布目录 `runtime/thunder/`。A 的 Thunder 适配调用发布件的 `Lab.ps1 -Production`。Windows 迅雷宿主的实际任务由用户管理。 |
| EmbyGestures | [扩展清单](EmbyGestures/manifest.json) 与 [播放手势脚本](EmbyGestures/emby-gestures.user.js)。[测试目录](EmbyGestures/tests) 是隔离证据入口。 | 扩展清单声明手势脚本。工程索引记录冻结源码，用户当前安装加载路径 **UNKNOWN**。 |
| Amane 适配工具 | [Amane → AVdb 可选插件](tools/amane-avdb-download/plugin.py) 和 [集成说明](<Amane API 集成说明.md>)。 | A 的 [Workbench.ps1](ControlCenter/runtime/Workbench.ps1) 和 [Intake.ps1](ControlCenter/runtime/Intake.ps1) 调用已配置实例的本机接口。可选插件实际装载状态 **UNKNOWN**。 |
| QualityGate | [策略执行器](tools/quality_gate.py)、[白名单](tools/quality-tests.json)、[unittest 适配器](tools/unittest_adapter.py) 和 [门禁规范](tools/QUALITY_GATE.md)。 | [QualityGate.ps1](tools/QualityGate.ps1) 是登记和受控执行入口，由 Build 前置调用。 |
| ReleaseTrace | [发布追溯](tools/release_trace.py) 与 [发布身份](tools/release_identity.py)。 | [ReleaseTrace.ps1](tools/ReleaseTrace.ps1) 是静态验证、封存和入库相关入口，由 Build 和 InstallShortcut 调用。 |
| SubtitleLab | [独立字幕研究目录](SubtitleLab) 与 [历史交接](SubtitleLab/HANDOFF.md)。部分脚本在 `tools/`，按专项任务核定。 | 生产启动入口 **UNKNOWN**。研究命令只在经授权的独立环境内使用。 |

## A/B 运行架构

- **A 影视工作台。** 工程控制专用 Ubuntu-24.04 和其中的 Docker Engine、AVdb、项目迅雷桥接、Amane 与入库监控。Windows 迅雷为独立宿主。关闭 A 后保留原生下载和持久恢复记录。AVdb 服务到迅雷的投递需要桥接，手动下载完成以宿主记录和文件核验取证。
- **B 观影模式。** 独立管理既有 Windows Emby 实例。A 经文件与持久化刷新队列同 B 交接。B 停止期间 A 可继续发布已验证的媒体和附属资料。B 恢复后核对实际条目和预期字幕。
- **依赖边界。** 字幕研究、手势与 Amane 的可选插件独立于平台启动。A/B 独立保持，单组件失败的影响应限制到需要它的功能。现行 A 启动顺序存在已确认的耦合，Amane 启动异常可使入口在启动入库监控前失败。架构目标和实现现状详见 [正式实施规范](AVBD正式实施规范.md)。

## 工程入口

| 用途 | 已核实入口与边界 |
| --- | --- |
| 日常操作 | 桌面快捷方式与已发布目录下的 `runtime/Control.ps1`。操作流程见 [控制中心使用说明](AVBD影视控制中心使用说明.md)。 |
| 构建和发布入库 | [Build.ps1](ControlCenter/Build.ps1) 先过门禁，再调用追溯流程构建、封存、验证及入库。 |
| 测试 | [QualityGate.ps1](tools/QualityGate.ps1) 按 [注册表](tools/quality-tests.json) 限定用例、类别和摘要。产品测试路径主要在 `ControlCenter/tests/`、`EmbyGestures/tests/` 及 `tools/tests/`。 |
| 发布验证 | [ReleaseTrace.ps1](tools/ReleaseTrace.ps1) 的 `-Mode Verify`。上下文及参数见 [门禁说明](tools/QUALITY_GATE.md#构建与发布)。 |
| 正式入口切换 | [InstallShortcut.ps1](ControlCenter/InstallShortcut.ps1) 的 `-Program`。源码已核实入口需检查发布凭据、上一稳定版及停止条件。版本切换属于另行授权的操作。 |
| 回滚 | [ReleaseTrace.ps1](tools/ReleaseTrace.ps1) 的发布态验证会核对上一稳定目录和 `.avbd/rollback.zip`；[InstallShortcut.ps1](ControlCenter/InstallShortcut.ps1) 可在本次切换失败时恢复原快捷方式。独立的一键手工回滚入口 **UNKNOWN**。 |
| 本地显式导入 | [Import-AVBDLocalVideo.ps1](tools/Import-AVBDLocalVideo.ps1) 使用当前快捷方式定位发布目录，再调用 `import-local`。 |

## 已知问题与历史入口

- 当前正式入口存在历史 1.0.16/1.0.15 源码追溯差异。未证实手机仅断 WAN 并恢复后的实播，以及旧会话和凭据后续状态，见 [历史验收和待办](用户最终验收与待办清单.md)。
- [阶段架构计划](技术架构与部署计划.md) 是历史资料。[外部依赖清单](AVBD外部依赖与账号需求清单.md) 用于当前集成。旧的发布热修脚本已退役，归档候选保留原位。
- [Step 01](deliveries/WorkspaceGovernance-Step01/README.md) 保存审计、权威逐文件索引和历史资产清单。[deliveries](deliveries) 保存阶段交付，[ControlCenter/artifacts](ControlCenter/artifacts) 保存历史构件，[tools/quality-reports](tools/quality-reports) 保存门禁证据。需要追溯时按任务或版本打开对应记录。

## Phase 02B 退役历史脚本归档

上文的归档候选状态对应 Phase 02A 交付时点。本轮五个候选脚本已经退役，逐项去向见下表和 [归档清单](archive/retired/20261205/archive-manifest.json)。

| 脚本 | Phase 02B 状态 |
| --- | --- |
| `production_qb_ui.cjs` | [已归档](archive/retired/20261205/ControlCenter/tests/production_qb_ui.cjs) |
| `intake_fixture.py` | [已归档](archive/retired/20261205/ControlCenter/tests/intake_fixture.py) |
| `Test-QbThroughput.ps1` | [已归档](archive/retired/20261205/tools/Test-QbThroughput.ps1) |
| `cleanup_20261128.py` | [已归档](archive/retired/20261205/ControlCenter/tests/cleanup_20261128.py) |
| `retire_20261128_media.py` | [已归档](archive/retired/20261205/ControlCenter/tests/retire_20261128_media.py) |

日常任务禁止加载或执行这些脚本。历史故障追溯按 [恢复说明](archive/retired/20261205/README.md) 核验并恢复原路径。QualityGate 历史登记保持禁用。Windows 迅雷是唯一正式下载器，qBittorrent 永久退役。
