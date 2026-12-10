# AVBD 最小质量门禁

L4 质量门禁规范，更新于 2026-12-06。执行范围遵守 [AGENTS.md](../AGENTS.md)。工程构建及入口切换已接入各自的门禁。现有正式入口属于旧发布。

Step 02 是最初的基础设施阶段。Step 03 的后续发布闭环已经完成隔离验收。阶段证据见 [Step 03A Closure](../deliveries/QualityGate-Step03A/closure-package/README.md) 与 [Release Closure](../deliveries/QualityGate-Release-Closure/README.md)。工程入口与正式版本状态见 [工程索引](../PROJECT_INDEX.md)。

## 范围和边界

- QualityGate.ps1 → Python 标准库执行器，复用现有 unittest。已审查的真实 Amane 用例只启动临时回环实例，执行范围禁止安装依赖、操作正式服务和使用交互 GUI。
- 注册表 quality-tests.json 是明确白名单。发现只扫描 ControlCenter/tests、XunleiBridge 的 test*、tools 的 test/verify/measure/invoke 脚本及 ControlCenter/GuiSmoke.cs；其他业务文件不当作测试。
- 新发现文件只登记为 DESTRUCTIVE_OR_LEGACY、enabled=false。文件名不能自动赋予安全资格。
- 执行器只接受注册项中的 unittest 适配器，不接受任意命令或任意测试目录。测试及审查依赖的 SHA-256 漂移时 BLOCKED；重新审查后才能更新摘要，不得自动更新来掩盖失败。

### 受发现规则覆盖的辅助夹具

发现阶段用登记项的 `path` 匹配文件。测试入口的 `reviewedHashes` 在执行前验证依赖内容。辅助夹具如果位于发现范围，需要同时有自己的禁用登记和主测试的依赖摘要。

`AmaneRevisionSocketFixture.ps1` 使用现有禁用登记，设 `enabled: false` 并省略 `runner`。`fixtureFor` 记录主测试 ID，供审查和基础设施回归核对。同一路径的 SHA-256 同时保存在夹具登记和 `test_amane_revision_live.py` 登记。默认执行中夹具的 inventory 行为 `NOT_TESTED`，用例总数只累计实际执行的主测试。显式选中夹具会被拒绝。选中主测试时，夹具缺失或漂移会使主测试 `BLOCKED`、门禁退出 1。基础设施用例也核对当前登记与工作区字节。
- 这是一套审查门禁，不是操作系统沙箱。副作用字段来自人工源码审查，NO_BY_REVIEW 不等于系统监测证明。未知项为 null，一律拒绝默认运行。
- 临时 JSON/文本和假服务可用；默认禁止生成测试影片/下载、访问正式数据库/服务、写正式文件、显示窗口、GPU 和停止现有任务。已审查的恢复测试调用 NTFS API 绑定但只通过 Mock/JSON 运行，不打开生产资产。

## 分类

| 类别 | 默认执行 | 说明 |
| --- | --- | --- |
| SAFE_UNIT | 仅 enabled 白名单 | 内存或临时文本/JSON |
| SAFE_INTEGRATION | 仅 enabled 白名单 | 明确隔离数据库/目录/模拟服务；类别安全不代表已批准 |
| FORMAL_ENVIRONMENT | 永不由本入口执行 | 须单独授权、计划和专用入口 |
| GUI_INTERACTION | 永不执行 | 用户当前桌面禁止；必要时人工验收 |
| DESTRUCTIVE_OR_LEGACY | 永不执行 | 删除/清理/退役下载器/未知副作用 |

## 用法

在项目根目录的 PowerShell 7.4+ 中执行：

```powershell
# 仅发现和分类，不运行任何测试；全部结果 NOT_TESTED
./tools/QualityGate.ps1 -Action List
./tools/QualityGate.ps1 -Action List -Category SAFE_UNIT,SAFE_INTEGRATION
# 默认运行已启用的两种安全类别；绝不遍历执行 tests 目录
./tools/QualityGate.ps1
# 单项执行（编号来自 JSON 的 id，含路径分隔符 ::）
./tools/QualityGate.ps1 -Action Run -Id 'ControlCenter::tests::test_main_selection.py'
# 仅验证门禁本身，不运行业务测试
./tools/QualityGate.ps1 -Action Run -Id 'tools::tests::test_quality_infrastructure.py'
```

显式 Category 筛选会选择该类所有登记项，包括禁用项；禁用项为 BLOCKED，适合审查而非默认放行。指定危险类别或编号也不会执行，不存在 Force 开关。输出报告路径可指定，但必须为 tools/quality-reports 下未存在的新文件，禁止覆盖旧证据。自动报告使用时间戳及随机后缀。

## 报告及退出码

JSON 记录编号、名称、模块、类别、开始/结束 UTC 时间、源码版本、测试本体摘要、目录清单摘要、结果、退出码、原因、隔离范围及外部状态修改声明。UTC 时间用 ISO 8601，可转换为北京时间。

- PASS：实际执行有用例，退出 0 且没有失败、错误和跳过。
- FAIL：实际执行失败、超时或空套件；保留退出码及异常详情。
- SKIP：执行套件含跳过项，保留每项原因，整项不计通过。
- BLOCKED：策略拒绝、哈希漂移、权限/环境错误，不当作测试失败或通过。
- NOT_TESTED：List 模式或未选择项目，没有执行。

仅列出时门禁退出 0。执行时至少要选中一项，且所选项全部 PASS、`unreviewed` 为空，门禁才退出 0。存在 FAIL、SKIP、BLOCKED、未登记发现项或未选到项目时退出 1。参数或基础设施异常时退出 2。报告分别记录测试与门禁退出码。子进程只终止本门禁创建的测试进程。

## 当前可运行项

| 编号 | 类别 | 隔离范围 |
| --- | --- | --- |
| ControlCenter::tests::test_main_selection.py | SAFE_UNIT | 内存文件名/属性判定，不调用媒体探测 |
| ControlCenter::tests::test_recovery_checkpoint.py | SAFE_INTEGRATION | 临时 JSON、从未创建的 .asset 路径、Mock 服务 |
| ControlCenter::tests::test_intake_pipeline.py | SAFE_INTEGRATION | 临时文本、SQLite 和实际文件事件，Mock 迅雷证明入口、硬链接写入及下游服务 |
| ControlCenter::tests::test_deletion_ui_contract.py | SAFE_INTEGRATION | 临时副本内离线编译隐藏控件测试，模拟 IControl、临时 JSON 和合成 PNG |
| tools::tests::test_quality_infrastructure.py | SAFE_UNIT | 临时文本/JSON及模拟 unittest 子进程；无业务测试调用 |
| EmbyGestures::tests::test_emby_gestures.py | SAFE_INTEGRATION | 隔离目录中的 Node 事件夹具与清单入口；无需打开浏览器或实际播放 |
| ControlCenter::tests::test_amane_native_ntfs.py | SAFE_INTEGRATION | 已安装固定版本 Amane、独立回环端口及临时 NTFS 文本硬链接 |
| ControlCenter::tests::test_amane_revision_live.py | SAFE_INTEGRATION | 同一安装版的隔离握手、重连、REST 和扩展名测试 |

恢复检查点测试依赖 Windows ctypes，删除交互测试需要本机 Windows 和 .NET 10 SDK。默认安全门禁以注册表启用项为准。入库候选夹具需要 Windows 和 PowerShell 7.4+，真实 Amane 测试需要固定摘要的 0.28.0 安装版以及隔离 NTFS 硬链接权限，EmbyGestures 隔离夹具需要本机 Node。外部依赖缺失导致的阻塞或失败不计为通过。

## 不进入默认入口的资产

- test_manual_intake/manual_recovery/reconciliation/film_deletion、test_collection 等：生成带媒体后缀的夹具或临时库；本轮不执行、不扩大授权。
- test_local_management：读取正式 settings 并调用已安装 ffmpeg 生成视频；test_completion_event 会创建媒体夹具和后台监控进程。
- Test-Controls：大量 mock，但读取配置/状态的隔离边界未完整复审，保持禁用。
- test_bridge：使用临时队列、本机模拟 HTTP 和下载模拟数据，尚未完成全部副作用闭包审查。
- BatchUiTest/FilmIdentityUiTest/RecoverySelectionTest：由已审查的 test_deletion_ui_contract.py 在隔离目录统一编译并执行，登记项本身仍禁用。GuiSmoke/LiveGui/LegacyWindowReplay 属于 GUI_INTERACTION。
- Test-WorkbenchCycle、播放及正式入库证据工具：可能操作真实服务或媒体，单独授权。
- cleanup、retire、seed、旧下载器 WebUI/吞吐工具：危险或历史资产，不运行。
- test_task_view 仍包含退役下载器标签断言；独立字幕测试不纳入本轮范围。
- 完整逐文件分类见 quality-tests.json；新文件默认拒绝，不能仅根据上述简称运行。

## 构建与发布

在有上一稳定版本的发布库中，Build.ps1 先执行完整的默认 QualityGate。通过后才建立同卷的 staging，生成唯一 Build ID，用隔离的 .NET SDK 环境编译实际项目，并从 EXE 版本资源和 DLL 的 CLR 元数据读取身份。构建保留 SDK、Restore 和 Build 的真实退出码、stdout 和 stderr。StageBuild 负责编译和封存，Build.ps1 调用独立 Verify 通过后才把完整目录原子移到 releases 下。目标目录存在时拒绝覆盖。

构建和切换命令供另行授权的操作使用。验证命令可用于单独检查或移动后留存的候选目录。

~~~powershell
# 已授权构建和入库，默认以当前快捷方式指向的版本作为上一稳定版本
./ControlCenter/Build.ps1

# 单独验证一个目录，无需依赖目录的原位置
./tools/ReleaseTrace.ps1 -Mode Verify -ReleaseRoot $release

# 核验已入库身份、上一稳定目录和回滚包
./tools/ReleaseTrace.ps1 -Mode Verify -ReleaseRoot $release -ReleaseStore $store -RequirePublished

# 已授权切换且项目进程已退出时
./ControlCenter/InstallShortcut.ps1 -Program (Join-Path $release 'AVBD.ControlCenter.exe')
~~~

对于隔离发布库或尚无入口的环境，Build.ps1 要求显式传入 -Destination 和 -StableProgram。后者必须指向该发布库 releases 下的上一稳定版本。-ThunderDependencies 可指定既有的本地依赖目录。构建缺少有效的上一稳定载荷时会停止。SDK 只从已安装的组件和隔离空源还原，测试与构建沿用现有 Job Object 清理。

~~~mermaid
flowchart LR
    Q[QualityGate] --> S[同卷 staging]
    S --> C[捕获源码并编译]
    C --> T[读取真实身份并封存]
    T --> V[ReleaseTrace Verify]
    V --> R[原子移至 releases]
    R --> I[InstallShortcut 复验目标和回滚]
    I --> L[原子替换快捷方式]
~~~

- release-manifest.json 逐项覆盖实际 EXE、DLL、运行脚本、资源和配置模板。新增、删除或修改载荷均拒绝。build-trace.json 绑定真实程序集身份、源码快照、测试报告、编译日志和两个 ZIP 的摘要。
- .avbd/source 保存实际项目快照。SourceDigest 从这组输入计算，PayloadDigest 从实际发布载荷独立计算。构建证据与载荷分开校验。迁移目录时保持完整目录结构，凭据中使用相对位置。原始诊断输出可以保留执行时的路径。
- .avbd/archive.zip 保存本次构建的载荷和身份。.avbd/rollback.zip 保存上一稳定版本的载荷和身份。两个 ZIP 的 SHA-256 记录在外部 build-trace.json。发布或切换时还核对上一稳定版本原目录与回滚包一致。
- 旧版只允许作为回滚载荷来源。保留原始目录和历史清单，核验其载荷字节并标记 legacy-payload-only。旧版 1.0.16 与源码快照 1.0.15 不一致的记录仍然有效。单独的旧版源根和凭据参数保留给历史诊断。
- InstallShortcut.ps1 的写入路径在复验后锁住 A/B 状态，并检查控制中心、入库监控及桥接运行情况。已存在的入口必须对应本构建记录的上一稳定版本或已指向目标。快捷方式先写同目录临时文件，再原子替换，复核失败会恢复备份。-VerifyOnly 是旧入口运行诊断，只读取入口和状态。
- 历史 Deploy-DeletionRecovery-1.0.16.ps1 入口已停用。授权升级通过正常发布目录完成。

## 故障和回滚

QualityGate 失败时不会创建本次 staging。后续失败的原始记录保存在 staging/<Build ID>/package/.avbd/evidence，可从 Build.ps1 输出找到目录。已有发布目录不受影响。

InstallShortcut 对本次替换后复核失败提供原快捷方式恢复。恢复上一稳定版本须先核验原目录与回滚 ZIP 的载荷摘要，再按另行授权的回滚流程处理。独立的一键手工回滚入口状态为 UNKNOWN。现有 1.0.16 属于历史追溯例外。新构建归档与上一稳定版本回滚包各有用途。

Step 03A 的 Job Object 保障从子进程成功加入 Job 开始。创建挂起进程与分配 Job 之间的既有极短窗口仍存在。发布门禁用于验证正常工程入口和检测文件漂移，运行权限仍由 Windows 管理。
