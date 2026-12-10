# AVBD 真实部署工程基线 1.0.19

基线标识：`avbd-baseline-1.0.19-ebc9eea3-20261210`（annotated Git tag）。仓库位于 `C:\Users\Administrator\Desktop\AVBD\workspaces\AVBD-P1-Processing-List-20261210`，分支 `main`。本次此前无 Git 仓库或父仓库，未覆盖历史；不设置远端、不推送、不公开。Git 未预配置用户身份，本次提交使用仅命令生效的 `Codex Baseline Automation <codex-baseline@localhost>`，不冒用用户身份。

这是 2026-12-10 已部署 1.0.19 的维护源码封存，不代表产品全部验收通过。WP10-04 及所有后续功能开发继续暂停；基线完成后停止，等待主控开展项目知识库及认知整理。

## 结构与版本控制范围

| 路径 | 身份 |
| --- | --- |
| source/ControlCenter/ | WinForms 源码、构建及入口切换工具、历史工程 Runtime 与测试视图 |
| payload-input/runtime/ | 正式 Runtime 发布维护源；不同于历史测试视图 |
| source/tools/ | QualityGate、ReleaseTrace、测试白名单与工具 |
| source/XunleiBridge/、source/EmbyGestures/ | 继承的桥接与手势源码、测试及必要说明；不扩展功能 |
| runtime-tests/ | 正式 Runtime 测试登记、映射与摘要 |
| governance/ | 继承的治理规范和历史索引状态，按其原日期理解 |
| baseline/ | 本轮发布身份、逐文件关系、历史交付索引和当前规范快照 |
| config-templates/ | 两个 Runtime 视图的无凭据示例；需显式本地配置 |

旧根工作区 `../../ControlCenter` 仍为 1.0.16；兄弟 `AVBD-Maintenance-1.0.18` 保留原位，均不纳入本仓库，避免混淆维护权威。独立 SubtitleLab 不属于该正式发布 Profile，仍原位保留。

## 实际发布身份与追溯

- 发布目录：`D:\Applications\AVBD-ControlCenter\releases\ebc9eea3b6434357ba3c05f69327af89`；产品版本 1.0.19。
- Build ID：`ebc9eea3b6434357ba3c05f69327af89`。
- 编译 Source Digest：`8aceffa417b9904c0e04538f19b1a61d066a4114eaa5cd75449ced3a74d1d6a9`；仅对应封存的 11 项编译输入，不是整个 Git 树的摘要。
- Payload Digest：`fd6acfcbcff4ba5558d0988bf87ea59e63ceae03e3ef48ac975f8aa2bdd77b26`。
- 正式配置 SHA-256：`785f4793023bfa6528031d7444bb468bde4b5ef0f75a75bda5ea465cc2ecd193`。
- 本轮原生 ReleaseTrace Verify PASS：含二进制资源及 CLR 元数据、56 项载荷、编译快照、配置、构建证据和回滚关系。维护工程 11 项编译输入、42 项非依赖 Runtime（含仅本机保留的 settings.json）逐项一致。外部依赖 9 项仅留路径及摘要，不纳入 Git。
- 历史部署包记录用户正常启动后的实际运行身份；本轮只读 CIM 未观察到控制中心进程，未启动 GUI 或后台。因此不把历史 PID 当作当前进程或健康证明。
- 历史构件与交付仍原位保留；路径、摘要及目录索引见 baseline/，未复制无关压缩包。原生回滚包仍在正式目录 `.avbd/rollback.zip`，本轮不执行回滚。

## 排除与恢复边界

不跟踪真实 settings.json、数据库、业务状态、媒体、凭据、模型、依赖包、bin/obj、日志、缓存、构建产物及压缩包。真实配置无密钥字段，但属于本机正式配置，留在原位，仅提交配置模板和摘要。本仓库不是可直接部署的完整安装包。

`.gitattributes` 禁用自动换行转换，避免已有测试审查哈希发生漂移。Git ignore 只是默认范围，后续不得用强制添加绕过敏感检查。历史测试脚本的保留不等于授权执行；仍只通过现行白名单入口。

新克隆需先由主控核对本地 settings.json（模板不具备正式配置身份），再从历史发布清单所指外部路径提供并校验依赖。不得用模板冒充当前配置，不得直接执行默认指向正式发布库的 Build/InstallShortcut。工程文件未在本轮更改，未重建或重跑业务测试；QualityGate 为 NOT_TESTED（无产品代码改动）。

## 审查与回滚

本轮只做仓库配置、配置模板与封存文档，自核结果随根目录 deliveries/Git-Baseline-1.0.19-20261210/ ZIP 交付；独立审查由主控另开会话完成，当前 NOT_TESTED。产品用户实际验收未全部通过。当前约束快照见 baseline/Current-Project-Rules.md 与 baseline/Current-Collaboration-Rules.md；继承规范中的旧状态不得覆盖本次用户指令。

本轮没有生产部署变化，运行环境无需回滚。撤销本轮文档变更应使用交付包中的 rollback-originals 并核对清单；不要删除媒体、业务数据或改写既有历史。后续 Git 变更优先用新提交撤销，保留基线 tag，不执行 reset --hard、强制推送或删除本仓库。

配置模板独立放在 config-templates/，不增加正式 payload-input/ 的文件，避免改变严格 Profile 的输入集合。

本机目录归属触发 Git dubious ownership 时，仅在命令中传入 `-c safe.directory=C:/Users/Administrator/Desktop/AVBD/workspaces/AVBD-P1-Processing-List-20261210`。本轮未写全局 safe.directory。
