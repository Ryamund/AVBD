# AVBD 项目状态

更新时间　2026-12-06（北京时间）  
维护依据　Workspace Governance Phase 03-Landing Closure 授权、统筹审查及在途任务记录。采用 [Phase 03 状态模板](deliveries/WorkspaceGovernance-Phase03/templates/STATE.md)。工程入口见 [PROJECT_INDEX.md](PROJECT_INDEX.md)。

## 当前版本与里程碑

| 对象 | 版本或里程碑 | 当前状态及依据 |
| --- | --- | --- |
| ControlCenter 正式版 | **1.0.16** | 2026-12-06 只读复核索引所列正式发布 EXE 的产品版本为 1.0.16。当前进程、快捷方式重读和运行健康 `NOT_TESTED`。[工程索引](PROJECT_INDEX.md#阶段与版本) · [发布门禁记录](deliveries/QualityGate-Release-Closure/README.md) |
| ControlCenter 工作区与 Step 04C-1 候选 | **1.0.16** | 工作区工程文件与候选记录均为 1.0.16。候选已交付，独立审查部分通过，部署未获批准。最终记录 6 个安全套件、53 个用例通过，含 24 个入库隔离用例。此为 04C-1 的早期候选与测试结果。后续批准及实施状态见下方 04C-1A 条目。[工程文件](ControlCenter/AVBD.ControlCenter.csproj) · [候选验收](deliveries/QualityGate-Step04C-1/TEST-REPORT.md) · [Decision Gate](deliveries/QualityGate-Step04C-1/DecisionGate/README.md) |
| EmbyGestures | **1.0.5** | 已通过用户实际体验并冻结。工作区清单为 1.0.5，安装副本字节同一性 `NOT_TESTED`。[工程索引](PROJECT_INDEX.md#阶段与版本) · [用户验收记录](用户最终验收与待办清单.md) · [扩展清单](EmbyGestures/manifest.json) |
| AI 工程协作规范 | **v1.1 已完成** | Phase 03 独立审查通过。Phase 03-Landing 已完成初次接入，初次独立审查为有条件通过。本次关闭修订进入最终验收，交付待独立复核。[规范正文](AI工程协作规范.md) · [Phase 03 ZIP](deliveries/WorkspaceGovernance-Phase03/AVBD-WorkspaceGovernance-Phase03-20261205.zip) |
| Workspace Governance | **Step 01、Phase 02A、02B、02C、03 已完成** | Step 01 完成资产盘点，Phase 02A 完成权威规范正式化，Phase 02B 完成历史资产归档，Phase 02C 完成重复及临时资产只读审计，Phase 03 完成通用协作规范建设。Phase 02C 独立审查通过，未执行实际清理。审查结论记录于统筹对话，尚未单独归档独立审查报告。[Step 01](deliveries/WorkspaceGovernance-Step01/AVBD-WorkspaceGovernance-Step01-20261205.zip) · [Phase 02A](deliveries/WorkspaceGovernance-Phase02A/AVBD-WorkspaceGovernance-Phase02A-20261205.zip) · [Phase 02B](deliveries/WorkspaceGovernance-Phase02B/AVBD-WorkspaceGovernance-Phase02B-20261205.zip) · [Phase 02C](deliveries/WorkspaceGovernance-Phase02C/AVBD-WorkspaceGovernance-Phase02C-20261205.zip) |

## Step 04C-1A 已批准架构与实施状态

**架构决策：已确定方案 A。** 保留 Amane 原生 `NATIVE` 文件监听、`SCRAPE` 自动刮削、`auto_organize` 自动整理及 `HARDLINK` 模式。Amane 是唯一整理责任方。AVBD 负责文件身份、暂存、状态协调、恢复及 Emby 同步。

Amane WebSocket 负责主动事件通知，REST API 负责核验任务真实状态及父子关系，AVBD 持久化状态负责恢复，周期对账负责补偿漏事件。

**方案 A 已批准，Step 04C-1A 候选实施待交付及独立审查。** 当前可见执行计划、基线和实施会话，无候选交付或验收结论可据。候选隔离测试、真实 Windows 文件事件、NTFS 硬链接及正式 API 联调的验收仍待取证。 [实施计划](deliveries/QualityGate-Step04C-1A/PLAN.md) · [批准与审查出处](deliveries/WorkspaceGovernance-Phase03-Landing/Closure/evidence/sources.md)

## 已冻结模块与基线

| 模块或基线 | 冻结范围 | 依据 |
| --- | --- | --- |
| EmbyGestures 1.0.5 | 已验收版本及对应基线。后续维护按新任务授权和重新验收办理。 | [工程索引](PROJECT_INDEX.md#阶段与版本) |
| 删除模块 | 现行删除能力冻结，扩展或修复需新任务明确授权。 | [AGENTS.md](AGENTS.md) |
| qBittorrent | 永久退役。代码、配置、启动依赖和正式测试链路禁止重新引入，历史证据按原归档管理。 | [AGENTS.md](AGENTS.md) |
| 已验收治理规范 | v1.1 验收字节及治理阶段交付为追溯基线。现行规则后续调整须有单独授权和变更记录。 | [Phase 03 ZIP](deliveries/WorkspaceGovernance-Phase03/AVBD-WorkspaceGovernance-Phase03-20261205.zip) |

## 等待用户验收

| 项目 | 用户能确认的结果 | 当前依据 |
| --- | --- | --- |
| 手机仅断 WAN 及恢复后的 Emby 实播 | 在保留 LAN 的现场实际观看，确认能播放、定位和切换字幕。验收结果 `UNKNOWN`，需按现时授权安排。 | [历史实际体验待办](用户最终验收与待办清单.md) |

Step 04C-1A 的实际硬链接、正式接口及任务归属取证由工程侧负责。候选的真实播放和界面体验尚未排期，当前 `NOT_TESTED`。

## 未决问题

| 待定事项 | 当前状态及受影响范围 | 决策或所需证据 |
| --- | --- | --- |
| Step 04C-1A 方案 A 候选实现 | 实施中，待交付及独立审查。 | 按已批准的任务书验证原生首发、任务所有权、恢复与漏事件补偿。[实施计划](deliveries/QualityGate-Step04C-1A/PLAN.md) |
| 正式环境稳定性验收 | Step 04C-1A 的真实 Windows 文件事件、NTFS 硬链接、正式 API 联调及应覆盖的生产链路 `NOT_TESTED`，待实际验收证据。04C-1 旧候选的物理创建曾 `BLOCKED`。 | 工程侧按对应授权验证真实创建、恢复和接口结果。[当前验证计划](deliveries/QualityGate-Step04C-1A/PLAN.md) · [旧候选边界](deliveries/QualityGate-Step04C-1/TEST-REPORT.md) |
| ControlCenter 窗口布局修复 | 本轮登记的待查问题，现场复现、涉及窗口及缩放条件 `UNKNOWN`。 | 获单独授权后核定复现条件与实际体验条目。[UI 契约](tools/UI_CONTRACT.md) |
| 外部迅雷路径复制按钮 | 本轮登记的功能待办，目标路径、可用条件及实现验收 `UNKNOWN`。 | 先确认业务目标，现有下载和入库结果另行取证。 |
| 本地导入体验优化 | 本轮登记的体验待办，待定义具体操作与通过条件。当前索引记录既有导入入口。 | 后续按授权核对入口与用户体验。[工程索引](PROJECT_INDEX.md#工程入口) |
| A/B 生命周期故障隔离 | 正式规范记录 Amane 启动异常可使 A 尚未启动入库监控。当前正式环境独立恢复能力 `NOT_TESTED`。 | 按依赖验证异常隔离、实际退出和独立恢复。[正式实施规范](AVBD正式实施规范.md) |

## 最近三个任务

| 日期（北京时间） | 任务 | 状态 | 交付位置 |
| --- | --- | --- | --- |
| 2026-12-06 | QualityGate Step 04C-1A | 方案 A 已批准。候选实施待交付及独立审查。 | [实施计划](deliveries/QualityGate-Step04C-1A/PLAN.md) |
| 2026-12-06 | Workspace Governance Phase 03-Landing | 已初次接入，独立审查有条件通过。关闭修订待独立复核。 | [初次交付 ZIP](deliveries/WorkspaceGovernance-Phase03-Landing/AVBD-WorkspaceGovernance-Phase03-Landing-20261206.zip) |
| 2026-12-06 | QualityGate Step 04C-1 | 早期候选独立审查部分通过，未部署。Decision Gate 已审阅并据其批准方案 A。 | [决策 ZIP](deliveries/QualityGate-Step04C-1/AVBD-QualityGate-Step04C-1-DecisionGate-20261205.zip) · [旧候选 ZIP](deliveries/AVBD-QualityGate-Step04C-1-20261205.zip) |

## 已知风险

| 风险 | 当前影响与证据 |
| --- | --- |
| ControlCenter 历史发布追溯差异 | 旧正式 EXE 为 1.0.16，关联源码快照为 1.0.15。新候选发布仍需按发布门禁验证。[工程索引](PROJECT_INDEX.md#阶段与版本) · [Release Closure](deliveries/QualityGate-Release-Closure/README.md) |
| Amane 重复整理历史链路 | 决策包中六个历史样本存在双刮削根及旧 AVBD 额外整理。额外刮削根高置信关联批量 API，客户端身份 `UNKNOWN`。仍待方案 A 正式实施及验收。早期候选的隔离回归按原范围留存。[归属记录](deliveries/QualityGate-Step04C-1/DecisionGate/PROVENANCE.md) |
| 真实环境证据缺口 | Step 04C-1A 的真实 Windows 文件事件、物理 NTFS 硬链接、正式 API 联调及后续实播仍待验证。历史样本与 Mock 覆盖按各自范围保存。[决策验收界限](deliveries/QualityGate-Step04C-1/DecisionGate/README.md) |

## 最近交付位置

初次接入以 [原始 Landing ZIP](deliveries/WorkspaceGovernance-Phase03-Landing/AVBD-WorkspaceGovernance-Phase03-Landing-20261206.zip) 存档。关闭修订见 [验收](deliveries/WorkspaceGovernance-Phase03-Landing/Closure/ACCEPTANCE.md)。Step 04C-1A 目前以实施计划追踪，待候选归档。

## 状态维护

本文件记录当前动态状态，详尽过程留在任务交付包和审查记录。按 [协作规范第 6 节](AI工程协作规范.md#6-项目状态) 和当前任务授权更新。每次任务结束先核对授权，缺少状态写入授权时，将结果记入任务交付包。

- 执行端在获授权时可将完成的交付记为「待独立审查」。不得自行将待审查状态改为正式验收通过。
- 独立审查完成后，获授权的状态维护人记录审查结论和证据。用户实际体验完成后，按用户确认的范围和结果登记用户验收。
- 每次更新保留仍有效的风险及其证据。未知事项标 `UNKNOWN`，写明缺少的证据。状态维护的写入范围以任务授权为准。
