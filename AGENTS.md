开工前必读本仓库根目录 docs/00_通用设计原则.md,与其他文件冲突时以它为准。

# AVBD 1.0.19 封存维护工程规范入口

原始冻结维护基线为 **1.0.19 / ebc9eea3b6434357ba3c05f69327af89**，见 [BASELINE.md](BASELINE.md)，不等同于当前运行版本。2026-12-12 据最新 SoL 部署回执正式运行 1.0.30；P2 已结项，P4-R1 已进入真实用户验收（历史 1.0.26 产品 FAIL、1.0.29 部署失败及回退仍保留）。当前执行任务书第 11 节 A6，部署回执见第 12 节，P3/P5 暂缓。最新事实及暂停点见 [knowledge/README.md](knowledge/README.md) 与 [阶段记录](knowledge/phase-records/2026-12-12-P2-Closure-P4-R1.md)。当前唯一在途验收任务：[P4-R1 统一影片管理](knowledge/phase-records/2026-12-12-P4-R1-Implementation.md)；禁止超出本任务范围。原 WP10-04 及后续历史工作包仍暂停；下文 1.0.18 来源说明保留历史身份。

本文件是以本目录为工作根的 Agent 规范发现入口。[governance/AGENTS.md](governance/AGENTS.md) 是工程执行规则的唯一权威来源，用户明确约束按其中 L0 执行。

任何 Agent 开始任务前都必须依次读取 [governance/AGENTS.md](governance/AGENTS.md)、本维护根的 [PROJECT_INDEX.md](PROJECT_INDEX.md) 和 [AVBD 正式实施规范](governance/AVBD正式实施规范.md)，按任务范围继续读取相关模块规范，最后核对当前任务书。[governance/PROJECT_INDEX.md](governance/PROJECT_INDEX.md) 供追溯原工作区。

- 明确区分 `source/ControlCenter/runtime/` 工程及历史测试视图与 `payload-input/runtime/` 正式发布 Profile。禁止混用两者或以工程视图的运行结果直接证明正式发布 Profile 的行为。
- 不得修改原始 1.0.16 工作区。未经明确授权不得修改正式安装目录。
- 按权威规范把交付物集中到 AVBD 工程根的 [deliveries/](../../deliveries/)，使用独立任务目录并生成一份经 SHA-256 核验的 ZIP。
- 禁止 Computer Use、GUI 自动化、操控用户浏览器、抢占焦点及占用用户前台。检查需要用户桌面时按权威规范标记为人工验收。

## 统一项目知识基线（2026-12-10）

在上述权威执行规范之后、开始任何任务之前，先阅读 [knowledge/README.md](knowledge/README.md)，并按任务范围阅读产品与系统基线、当前工程事实、治理和历史认知。七轮原始研究/需求登记用于追溯，不是自动授权或已实现的事实。知识库不替代 governance/AGENTS.md；当前仅 P4-R1 按本轮授权进行真实使用验收，其他功能开发仍暂停；知识文档不自动扩大授权，部署另需明确授权。
