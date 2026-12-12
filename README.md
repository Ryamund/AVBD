开工前必读本仓库根目录 docs/00_通用设计原则.md,与其他文件冲突时以它为准。

# AVBD

Windows 本地影视资产生命周期协调工作台。它是个人使用的软件，不是新的下载器、刮削器或媒体服务器。

**当前状态（2026-12-12，北京时间）**：据 SoL 最新部署回执，1.0.30 已正式部署，影片管理列表核验通过；P2 正常下载到观看已结项（1.0.23）。1.0.26 的 P4 产品验收 FAIL 和 1.0.29 的部署失败及回退保留为历史；P4-R1 当前进入真实用户验收，尚未结项。当前不推进 P3/P5。详见 [阶段复盘与后续规划](knowledge/phase-records/2026-12-12-P2-Closure-P4-R1.md)。原 1.0.19 冻结 commit `85f05a3ba3d16100c684c21a518a9bb2a5fb801b` 与 tag `avbd-baseline-1.0.19-ebc9eea3-20261210` 保留。本仓库是维护源与知识库，不是可以直接部署的安装包。

## 从这里开始

- [统一项目知识库](knowledge/README.md)：产品、系统、七轮研究、现状、治理和认知传承。
- [实际工程基线](BASELINE.md) 与 [源码索引](PROJECT_INDEX.md)：运行构件、维护源、发布身份与历史证据。
- [执行规则](AGENTS.md)：授权、桌面控制权、安全、测试与交付要求。

当前任务：[P4-R1 统一影片管理实施任务书](knowledge/phase-records/2026-12-12-P4-R1-Implementation.md)。第 11 节 A1–A5 据 SoL 回执通过，执行 A6 自然使用验收；不另启开发或重复部署。实际版本以[运行回执](knowledge/02-当前工程事实与验收状态.md)为准。不得自行恢复 WP10-04、推进 P3/P5、改动正式数据或运行历史测试脚本。

> **可选知识导航**：[INDEX.md（nav 分支）](https://github.com/Ryamund/AVBD/blob/nav/INDEX.md) 由 GitHub Actions 自动维护，包含 Markdown 的路径、标题和大小。已知路径直接读取 main 或指定正式 Commit；需要发现未知文件时才按需读取 INDEX（ref=`nav`，path=`INDEX.md`），原有检索及专业导航均保留。INDEX 只用于定位，不是正式证据或授权；大型档案优先原有定位表和分段读取，CSV/JSON 等继续走目录或文件树。实际读取失败 `READ_FAILED`、已知来源 SHA 不一致 `STALE_OR_PENDING`、实际路径失效 `PATH_MISMATCH` 时，在当前对话简报实际异常和回退结果，继续原有检索，不中断任务、不自行维修；正常未命中不是故障。无需为每次检索额外查状态。生成器版本、来源 SHA 见 INDEX 文件头；运行日志见 [INDEX 工作流](https://github.com/Ryamund/AVBD/actions/workflows/build-index.yml)。各岗位无需维护 INDEX 或改变 Commit 方式。
