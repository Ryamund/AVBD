# AVBD 1.0.19 封存维护工程规范入口

当前真实运行基线为 **1.0.19 / ebc9eea3b6434357ba3c05f69327af89**，见 [BASELINE.md](BASELINE.md)。功能开发暂停，WP10-04 及所有后续工作包继续暂停；等待主控知识库及认知整理。基线封存不代表产品验收全部通过。下文 1.0.18 来源说明保留历史身份。

本文件是以本目录为工作根的 Agent 规范发现入口。[governance/AGENTS.md](governance/AGENTS.md) 是工程执行规则的唯一权威来源，用户明确约束按其中 L0 执行。

任何 Agent 开始任务前都必须依次读取 [governance/AGENTS.md](governance/AGENTS.md)、本维护根的 [PROJECT_INDEX.md](PROJECT_INDEX.md) 和 [AVBD 正式实施规范](governance/AVBD正式实施规范.md)，按任务范围继续读取相关模块规范，最后核对当前任务书。[governance/PROJECT_INDEX.md](governance/PROJECT_INDEX.md) 供追溯原工作区。

- 明确区分 `source/ControlCenter/runtime/` 工程及历史测试视图与 `payload-input/runtime/` 正式发布 Profile。禁止混用两者或以工程视图的运行结果直接证明正式发布 Profile 的行为。
- 不得修改原始 1.0.16 工作区。未经明确授权不得修改正式安装目录。
- 按权威规范把交付物集中到 AVBD 工程根的 [deliveries/](../../deliveries/)，使用独立任务目录并生成一份经 SHA-256 核验的 ZIP。
- 禁止 Computer Use、GUI 自动化、操控用户浏览器、抢占焦点及占用用户前台。检查需要用户桌面时按权威规范标记为人工验收。
