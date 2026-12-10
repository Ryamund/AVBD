# 当前封存基线：AVBD 1.0.19

2026-12-10（北京时间）：正式发布 Build ID `ebc9eea3b6434357ba3c05f69327af89`。本维护工程已通过与实际封存源码、正式 Runtime 的逐文件比较。Git 范围、发布身份和证据见 [BASELINE.md](BASELINE.md) 及 [baseline/](baseline/)。

本次仅建立 Git 基线；未修复 BUG、未部署或改写运行环境。WP10-04 及所有后续功能开发暂停。产品整体仍未完成用户验收。以下索引保留为维护工程的继承来源，其中 1.0.18、候选待部署等状态属于历史时点，不覆盖本节实际 1.0.19 身份。

---

# AVBD 1.0.18 维护工程索引

状态为维护基线，交付后待主控独立审查。从根级 [AGENTS.md](AGENTS.md) 进入，先读唯一权威工程执行规则 [governance/AGENTS.md](governance/AGENTS.md)，再使用本索引定位维护源和模块规范。[历史索引](governance/PROJECT_INDEX.md) 与状态文件保存在 governance/，提供来源和旧时点说明。

| 工程职责 | 路径 |
| --- | --- |
| 1.0.18 项目及 UI 源码 | source/ControlCenter/AVBD.ControlCenter.csproj 与同目录 C# |
| 1.0.18 正式 Runtime 维护源 | payload-input/runtime/ |
| 历史工程和门禁测试视图 | source/ControlCenter/runtime/、source/XunleiBridge/、source/ControlCenter/tests/ |
| 正式 Profile 与发布身份 | D1-Release-Scope.json。source/tools/release_trace.py 对兄弟目录 payload-input/ 逐文件严格验证 |
| 历史构建及门禁入口 | source/ControlCenter/Build.ps1、source/tools/QualityGate.ps1 和 source/tools/ReleaseTrace.ps1 |
| 质量规范及现行夹具 | source/tools/QUALITY_GATE.md、source/tools/quality-tests.json |
| 04C-1A 候选 | 原工作区仍保留全部成果；本目录 source/ 是 D1 封存的工程与测试视图，候选功能未进入正式 Profile |

正式 Runtime 改动应以 payload-input/runtime/ 中的发布源为准。source/ 内为构建和历史门禁视图。后续获批变更若影响两者，应分别更新来源、白名单与测试摘要并验证。历史入口默认目标指向正式发布库，任何调用须获相应授权。维护快照的 SourceSnapshot ID 与历史编译 Source Digest 分别记录，不使用项目版本号重新赋予发布身份。

## WP10-Checkpoint-01-Fix-01

2026-12-09：主片最大预期视频、任务目录重新确认、下载实例级取消归档候选已实施。未部署，待主控独立发布审查。正式 Runtime Profile：`sha256:884d1f3c08de42f6c58dfefba1423bd69b8d7d2de9aaa3697ffc2bac3e9f7036`。本轮交付位于工程根 `deliveries/WP10-Checkpoint-01-Fix-01/`；具名映射在 `runtime-tests/Runtime-Test-Mapping.WP10-Checkpoint-01-Fix-01.csv`。保留历史 BLOCKED / NOT_TESTED；真实 GUI 与正式使用仍未验收。
