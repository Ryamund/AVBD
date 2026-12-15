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

<!-- engineering-selection:start -->
## 成熟方案先查（所有参与本项目的 AI）

遵守以上阅读顺序、设计原则、权限、冻结范围及原有执行规范。提出方案、下发任务、编码或审查前先做以下判断，已在本任务核实的同版证据可复用。纯文案微调沿用现有做法。

1. 先说清用户看到什么、点什么、得到什么。核对当前目标模块、平台、版本和已有实现。已接入通用工程选型库的执行端，须先读其 engineering/INDEX.md 及相关专题。入口未接入、不可读或规则冲突时明确报告，继续可独立核实的部分，不得假称已读或直接转为自研。
2. 新功能和缺陷处理先查原生能力、已有服务、官方接口及成熟开源实现。按适用性比较完整业务流程、成品组件、专业库、基础控件。Windows 桌面先查匹配版本的 [WinForms 控件](https://learn.microsoft.com/en-us/dotnet/desktop/winforms/controls/controls-to-use-on-windows-forms)，Web 先查现有框架与组件。不得为套用候选而迁移技术栈。用过基础框架不能证明已复用完整交互。
3. 实施前在原方案或任务书内简列代码位置、候选官方链接、覆盖范围、验证办法；若仍自写，明确现成方案不足与最小自写范围。仅称减少依赖或方便定制不够。缺少必要依据时暂停相关决定。审查端核实真实证据。
4. 界面使用用户语言。明确写入权威、错误处理和模块边界。新增存储、同步、缓存、服务或抽象前说明实际缺口及简单方案为何不足。复发缺陷追查共享状态与耦合，验证相邻功能和失败路径，未测项如实标注。不得据此安装依赖、改动冻结模块或扩大授权。
<!-- engineering-selection:end -->

<!-- selection-discovery:v1 -->
### 选型库定位与核验（补充上文第 1、3 条）

涉及功能方案、缺陷、技术选型、委派或相关审查时，所有 AI 在给建议前主动核实接入情况，不等用户点名。按原顺序读完必读规则，乱码先解决，关键词摘录不能替代必读正文。纯文案微调除外。

- 优先使用项目私有指令指定的工程选型库。无明确地址时，仅在已获项目知识库读取授权的 GitHub 连接器内用仓库搜索 `user:Ryamund knowledge in:name is:private`。仅限唯一且确认为本项目获授权的知识基础设施中心时读取，禁止遍历候选库。不要将私库名称、路径详情或正文写入公开交付物。
- 从该库 main 实读 `engineering/INDEX.md` 和相关专题。前端看 `engineering/01-ui.md` 与 `engineering/ui-guide.md`，架构后端看 `engineering/02-backend.md`，存储设施看 `engineering/03-data.md`。入口不明、无权限或调用失败时，明示缺口，继续安全独立调查，暂缓受影响的选型定论及自研实施。
- 在原回复中简列实际查阅的专题和可复核版本、现有实现、具名成熟候选及官方依据、未覆盖的用户动作。已有实现已完整覆盖时说明证据即可。找不到候选时写明实际查找范围。数据源调查不能代替交互组件调查。无比较依据不打分、不判优，未调用不能报已读。
<!-- /selection-discovery:v1 -->
