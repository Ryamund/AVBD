# AVBD 产品级深度调研报告：第三轮——媒体资产数据模型、身份体系与跨组件数据完整性

## 执行摘要

[用户决定] 本轮研究以用户刚刚提供的《第三轮：媒体资产数据模型、身份体系与跨组件数据完整性》为完整任务规范，并继承第一轮、第二轮已经确定的产品边界与状态模型，不把历史研究报告当作当前源码、当前数据库或当前运行环境审计。第三轮规范明确要求从现实对象、身份、关系和数据所有权出发，而不是先设计表结构；同时要求 Windows 迅雷永远退出影片删除事务、Amane 业务数据只能经其原生能力修改、Emby 条目与物理文件分开核验、身份不确定时停止破坏性动作。fileciteturn0file0 第二轮规范则已经把“最后一个已确认事实”“逐项执行结果”“安全保留”“UNKNOWN 不授权破坏动作”等原则建立为恢复与业务终态基线。fileciteturn0file1 第一轮已把 AVBD 定位为 Windows 本地媒体资产生命周期协调工作台，而不是下载器、刮削器或播放服务器本身。fileciteturn0file2

本轮最重要的结论是：[研究者建议] **AVBD 不应把“影片”建模成一个路径，也不应把“文件”建模成一条路径记录。AVBD 至少需要同时管理五种不同的现实身份：逻辑资产、文件对象、路径/目录项、内容、外部对象；业务操作身份是第六个独立维度。** NTFS 官方文档明确说明，`FILE_ID_INFO` 中的 128 位 File ID 与卷序列号组合可用于判断两个打开句柄是否表示同一文件，但文件 ID 并不保证跨时间永久唯一；传统 `BY_HANDLE_FILE_INFORMATION` 的 file ID 同样可能被文件系统复用。citeturn588974search1turn588974search2 因此 `VolumeSerialNumber + FileId` 很适合做**当前文件对象强身份**，却不适合作为无限期、无上下文的永久资产主键。

第二个核心结论是：[研究者建议] **文件对象与路径必须作为不同实体。** NTFS 硬链接本质上是多个目录项指向同一文件；同一文件可以在多个目录以多个名称出现，只有最后一个硬链接被删除后文件才真正从文件系统消失。citeturn588974search4turn588974search7 这意味着“删除媒体库路径”与“删除文件对象”不是同一个动作；AVBD 应记录“某个资产使用某条路径访问某个文件对象”，而不是把路径当文件身份。

第三个核心结论是：[研究者建议] **内容身份不能替代文件对象身份，反之亦然。** File ID 相同只能证明仍是同一文件对象，不证明内容未变化；SHA-256 相同可以强烈证明字节内容相同，但不能证明是同一 NTFS 文件对象。`LastWriteTime`、大小、CreationTime 和属性都只能作为变化信号，不能单独作为删除授权。Microsoft 明确把 `LastWriteTime`、大小、link count 和 file index 作为不同属性返回；NTFS 中同一文件可通过任何硬链接修改，其他链接会看到变化。citeturn588974search2turn588974search8

第四个核心结论是：[公开源码证据][需要后续本地验证] **Amane 已经可以确认是真实公开项目 `sqzw-x/amane`，历史 0.28.0 也是真实发布版本，release commit 为 `391af4f`；但当前公开文档和 `main` 源码已经演进到后续版本，因此不能把当前删除、清理、并发语义自动回推到 0.28.0。** 官方仓库把 Amane 定义为影片元数据服务，并明确一部影片可以关联零个或多个媒体文件。citeturn562713view0turn878332view0 v0.28.0 的公开 release 可验证。citeturn822502search0 当前文档已经明确区分“只删除记录”“删除文件”“删除所在目录”，并称媒体库删除只删记录时不影响磁盘；当前 `main` 删除处理器更明确写明删除媒体文件索引“不触碰 Metadata”。citeturn354957view0turn822133search0 这些是**当前公开版本的强证据**，不是 0.28.0 的自动事实。

第五个核心结论是：[标准/官方资料] **Emby Item 不是文件。** Emby 的 Item 可以包含多个 `MediaSources`，每个 MediaSource 有自己的 `Path`、`Id`、大小、媒体流等信息；官方多版本影片文档允许一个影片条目对应多个版本文件。citeturn522066search3turn522066search4turn522066search6 同时必须特别纠正一个危险假设：Emby 官方 API 的 Item 删除端点明确写的是“Deletes an item from the library and file system”，因此 AVBD 不能把 `DELETE /Items/{Id}` 当成“只移除 Emby 数据库条目”的安全 API。citeturn522066search0turn522066search1

第六个核心结论是：[研究者建议] **AVBD 需要“内部稳定 ID + 外部当前 ID + 历史映射 + 身份快照”四层关联策略。** `asset_id`、`operation_id`、`attempt_id`、`batch_id` 应由 AVBD 自己控制；NTFS File ID、Amane ID、Emby Item ID 则属于外部事实。外部 ID 变化时不得重建 AVBD 资产身份，而应关闭旧映射、建立新映射，并保留证据链。关系模型仍适合作为主存储：AVBD 的核心关系是高度结构化的一对多/多对多关系，关系数据库的外键和唯一约束正适合实施参照完整性；图模型更适合作为删除影响分析的**逻辑视图**而不是额外引入图数据库。citeturn825346search15turn825346search31

本报告最终提出 24 项可测试数据完整性不变量、完整删除影响图、37 项真实场景测试矩阵，以及一个推荐的删除产品语义：[需要用户决策] **采用方案 C：用户主命令保持“删除影片”，自动清理所有“已证明独占且在命令范围内”的数据；共享、未知或外部缓存只解除关系或安全保留；另设非日常的“清理已确认孤立数据”维护动作，而不是向用户暴露一个危险的“彻底删除一切”按钮。**

## 前两轮研究继承

[用户决定] 第一轮已经确定 AVBD 的产品边界：Windows 迅雷负责下载，Amane 负责媒体发现、刮削、Metadata 与整理，Emby 负责媒体库与播放，AVBD 负责协调、文件身份、持久化、状态核验和恢复；A/B 应独立运行，可选模块故障不能拖垮其他正常模块。fileciteturn0file2 本轮不重新比较微服务、工作流引擎或下载器选型。

[用户决定] 第二轮已经确定统一业务状态模型应至少区分 Intent、Lifecycle、Stage、Outcome、Certainty、Retention、错误分类、重试/取消许可、责任主体以及逐项证据。恢复的核心规则是从最后一个已确认事实继续，而不是“重跑上一次函数”。fileciteturn0file1 因此第三轮所有身份关系都必须能提供可持久化的“事实证据”，而不能只是为了 ER 图完整。

[用户决定] 迅雷任务、迅雷历史、下载结果、AVBD Asset 是四种不同概念。影片删除和 AVBD 任务取消永远不得调用迅雷 API、删除迅雷历史、停止迅雷或删除下载器文件。fileciteturn0file0 因而本报告把迅雷只建模为 `Source/Download Evidence` 的事实来源，不进入资产删除级联图。

[研究者建议] 第二轮的状态维度与本轮数据模型应该形成明确接口：`Lifecycle/Stage` 描述“正在做什么”；本轮 `Asset/FileObject/Path/ExternalReference` 描述“正在对什么对象做”；`Outcome/Certainty` 描述“对这些对象确认到了什么程度”。两者不应合并成一个巨大状态枚举。

## 研究方法及证据

本轮采用“现实实体 → 原生系统事实 → 关联关系 → 删除授权 → 可验证不变量”的顺序。Windows 文件语义以 Microsoft Learn 的 Win32/NTFS 文档为主；Amane 以官方 GitHub、官方用户文档、release 和公开源码为主；Emby 以官方开发者 API 和官方支持文档为主；Sonarr/Radarr/Jellyfin/Plex 仅用于比较成熟媒体工具如何处理硬链接、多版本和辅助资源，不作为 AVBD 外部组件事实来源。Microsoft 明确区分 128 位 `FILE_ID_INFO` 与旧式 `BY_HANDLE_FILE_INFORMATION` 的 64 位 file index，并明确 File ID 并非跨时间永久唯一。citeturn588974search1turn588974search2

[公开源码证据] Amane 的项目身份已确认：`sqzw-x/amane`，技术栈公开为 FastAPI、React、SQLite 等；官方说明其核心是本地影片元数据库，并可选管理本地媒体文件。citeturn562713view0 [历史项目记录] v0.28.0 是真实 release，commit `391af4f`。citeturn822502search0turn822502search2 [需要后续本地验证] 当前公开文档与源码已经到后续版本，凡未能在 0.28.0 tag 直接核实的 MediaFile/Metadata/Resource 级联语义，本报告一律不向 0.28.0 推广。

[标准/官方资料] Emby 当前开发者文档确认 Item 信息中存在 `MediaSources`，一个 Item 可以有多个 source；官方影片命名文档确认同一影片支持多个视频版本。citeturn522066search3turn522066search4turn522066search6 但官方文档没有提供“扫描后 Item ID 永久稳定”的保证，因此本报告把 Emby Item ID 的长期稳定性标记为 UNKNOWN，而不是假设稳定。

[研究者建议] DDD 在本轮只用于判断“哪些对象需要独立身份与生命周期”。Microsoft 的 DDD 指南把实体与值对象区分为“是否需要身份跟踪”，并强调 aggregate 应保护内部不变量。citeturn825346search19turn825346search21 AVBD 因此应把路径字符串、哈希摘要等视为值或快照，把 Asset、FileObject、Operation 等需要跨时间追踪的概念视为实体；这并不意味着要引入微服务。

## 媒体资产身份概念模型

[研究者建议] AVBD 应把“影片资产”定义为**用户业务意义上的可管理媒体资产**，而不是某个文件、目录或 TMDB/番号记录。一个资产可拥有一个或多个主媒体文件、不同版本、字幕、NFO、海报等文件角色；同一文件对象也可能因硬链接或特殊复用而被多个关系引用。成熟媒体系统本身就允许一个逻辑影片有多个物理版本：Emby、Jellyfin 与 Plex 都有多版本概念。citeturn522066search6turn226941search2turn226941search4

```mermaid
erDiagram
    ASSET ||--o{ ASSET_FILE_ROLE : contains
    FILE_OBJECT ||--o{ ASSET_FILE_ROLE : participates_in
    FILE_OBJECT ||--o{ FILE_PATH : reachable_by
    FILE_OBJECT ||--o{ CONTENT_SNAPSHOT : observed_as

    INTAKE ||--o{ SOURCE_REF : derived_from
    INTAKE }o--|| ASSET : establishes_or_matches

    ASSET ||--o{ EXTERNAL_REFERENCE : mapped_to
    OPERATION ||--|{ ATTEMPT : executed_as
    BATCH ||--o{ OPERATION : groups
    OPERATION ||--o{ TARGET_REF : targets
    TARGET_REF }o--|| ASSET : may_target
    TARGET_REF }o--o| FILE_OBJECT : may_target
    TARGET_REF }o--o| FILE_PATH : may_target
    TARGET_REF }o--o| EXTERNAL_REFERENCE : may_target
```

实体存在的理由如下。

| 实体 | 是否需要独立身份 | 核心含义 | 生命周期 |
|---|---:|---|---|
| Asset | 是 | 用户管理的一部逻辑媒体资产 | 从接入/识别到删除/归档 |
| Intake | 是 | 一次下载结果或外部来源被 AVBD 接入的事实 | 可结束，但保留审计 |
| FileObject | 是 | 一个现实 NTFS 文件对象的 AVBD 表示 | 从首次观察到确认消失 |
| FilePath | 是 | 文件对象与一个可访问目录项/路径的关系 | 可创建、移动、删除、重建 |
| ContentSnapshot | 否/快照 | 某时点大小、时间、hash 等内容证据 | 追加/版本化 |
| AssetFileRole | 是/关系实体 | 某文件在某资产中的角色与所有权 | 可替换、解除、共享 |
| ExternalReference | 是 | AVBD 与 Amane/Emby 等外部对象的映射 | 可换代、关闭、重建 |
| Operation | 是 | 一次用户业务命令 | 永久审计 |
| Attempt | 是 | Operation 的一次实际执行 | 可多次 |
| Batch | 是 | 一组相互独立或弱关联 Operation | 汇总生命周期 |
| Event | 是 | 外部通知或内部事实事件 | 只作为证据/触发，不直接当终态 |

[研究者建议] 身份类型必须明确分层：

| 身份 | 典型字段 | 能证明什么 | 不能证明什么 |
|---|---|---|---|
| 逻辑资产身份 | `asset_id` | AVBD 中“同一管理对象” | 物理文件是否还是同一对象 |
| 文件对象身份 | volume + FileId | 当前是否同一文件对象 | 内容是否未改变；无限期永久唯一 |
| 路径身份 | normalized path + path_id | 当前目录项位置 | 当前路径是否仍指原对象 |
| 内容身份 | SHA-256/摘要 | 字节内容一致性 | 是否同一文件对象 |
| 下载来源身份 | source_id/intake_id | 来源与接入历史 | 当前资产文件是否仍在下载目录 |
| 外部媒体身份 | Amane/Emby ID | 外部系统当前对象 | 跨重建永久稳定 |
| 操作身份 | operation/attempt | 某次业务意图与尝试 | 目标对象本体身份 |

[研究者建议] 标题、年份、TMDB ID、番号等只能作为**识别与匹配证据**，不能作为 AVBD 资产主键。Emby 自身允许通过 TMDB/IMDb/TVDB 标识辅助匹配，但同一影片仍可有多个版本或 edition。citeturn522066search6turn226941search11 标题也天然会遇到同名、重制版、不同剪辑、多源元数据纠正等情况。

[研究者建议] 文件角色关系不应只有一个枚举。至少需要 `role`、`ownership_scope`、`shareability`、`replaceability`、`verification_policy` 和 `deletion_policy`。例如主视频通常是 `PRIMARY_VIDEO`，字幕是 `SUBTITLE`，NFO 是 `SIDECAR_METADATA`，海报是 `ARTWORK`，额外剪辑可为 `EXTRA`，多个版本则应是 `VIDEO_VERSION`。Jellyfin、Plex 和 Emby 都把辅助资源或多版本作为与主影片相关但不同的媒体对象或文件。citeturn226941search2turn226941search12turn522066search6

资产身份生命周期建议如下：

```mermaid
stateDiagram-v2
    [*] --> Candidate
    Candidate --> Established: source+file facts confirmed
    Established --> Active
    Active --> Rebound: file/path/external IDs changed but asset continuity confirmed
    Rebound --> Active
    Active --> Retained: some relations intentionally retained
    Active --> Deleted: requested scope verified absent
    Active --> Unknown: identity cannot be confirmed
    Unknown --> Active: reconciled
    Unknown --> Retained: destructive action refused
    Deleted --> [*]
```

[研究者建议] 重复文件与多版本的默认策略应是：**不要自动合并逻辑资产，仅因为内容 hash 相同；不要自动拆分逻辑资产，仅因为 File ID 不同。** 是否同一 Asset 应由媒体识别证据、用户业务意图和版本角色共同决定；内容 hash 用于证明字节重复，File ID 用于证明对象相同，两者解决不同问题。

## NTFS 文件身份与硬链接

[标准/官方资料] `FILE_ID_INFO` 通过 `GetFileInformationByHandleEx(..., FileIdInfo, ...)` 返回 `VolumeSerialNumber` 和 128 位 `FILE_ID_128`。Microsoft 明确说明：在一台计算机上，比较“卷序列号 + File ID”可以判断两个打开句柄是否表示同一文件。citeturn588974search0turn588974search1 `BY_HANDLE_FILE_INFORMATION` 则返回 64 位的 `nFileIndexHigh/Low`、卷序列号、大小、时间、属性和 `nNumberOfLinks`；Microsoft 建议需要 128 位标识时改用 `FILE_ID_INFO`。citeturn588974search2

[标准/官方资料] File ID 不是永久 GUID。Microsoft 明确说明 file ID 可能被文件系统重新使用，在某些情况下也可能变化；对 NTFS 来说文件在被删除前保持同一个 file ID，但删除后其 ID 不能被当成永久墓碑标识。citeturn588974search2turn853596search22 因此 [研究者建议] AVBD 的 `file_object_id` 应是**AVBD 自己的稳定记录 ID**，其中保存一个或多个 `FileIdentitySnapshot`；不得直接把 File ID 当 AVBD 主键。

文件对象与路径关系应建模为：

```mermaid
graph LR
    V[NTFS Volume] --> F[File Object]
    F -->|hard link| P1[Path A]
    F -->|hard link| P2[Path B]
    F -->|hard link| P3[Path C]
    F --> C[Current Content State]
    P2 -.rename.-> P2b[New Path B]
```

[标准/官方资料] NTFS 硬链接是同一文件的多个目录项；它们只能位于同一卷，不能指向目录；任一路径都可以修改底层文件，变化会被其他硬链接看到。文件只有在所有硬链接被删除后才真正被删除。citeturn588974search4turn588974search7turn588974search8

[标准/官方资料] `FILE_STANDARD_INFO.NumberOfLinks` 和旧结构中的 `nNumberOfLinks` 给出 link count。citeturn588974search6turn588974search2 [研究者建议] link count 只能证明“至少还有 N 个链接”，不能证明 AVBD 已经知道这些链接分别在哪里，更不能证明其他链接都属于 AVBD。删除授权必须基于 AVBD 已知路径关系和当前对象身份核验；`NumberOfLinks > known_managed_paths` 应触发“存在外部共享可能性”，而不是自动枚举或强删。

文件操作的身份变化分类如下。

| 场景 | 文件对象 | 路径 | 内容 | AVBD 结论 |
|---|---|---|---|---|
| 重命名 | NTFS 下保持同一对象，正常情况下 File ID 不变 | 变 | 不必变 | 更新 Path 关系 |
| 同卷移动 | 本质为同卷 rename/move，File ID 应维持到删除为止 | 变 | 不必变 | 同一 FileObject、新 Path |
| 跨卷 Move | Windows 可用 copy+delete 模拟 | 新对象 | 变 | 新 FileObject，旧对象消失待核验 |
| Copy | 新对象 | 新 | 通常字节相同 | 新 FileObject；可有相同 Content |
| 新建硬链接 | 同对象 | 新增 | 同 | 增加 FilePath |
| 删除一个硬链接 | 对象仍可能存在 | 少一个 | 同 | 只结束一个 Path 关系 |
| 删除最后硬链接 | 对象最终消失 | 全部消失 | 不再可访问 | FileObject observed-deleted |
| 同路径重建 | 新对象 | 路径字符串相同 | 可同可不同 | 必须视为新 generation |
| NFO LastWriteTime 改变 | 可仍是同对象 | 不变 | 可能已变 | 内容变化信号，不等于对象替换 |
| 主视频 File ID 改变 | 对象已换或无法证明连续 | 可同 | 未知 | 破坏性操作阻止，先重建身份 |

跨卷 `MoveFileEx` 在指定跨卷移动时会模拟 CopyFile + DeleteFile，因此不能把它视为同一文件对象的路径变化。citeturn853596search7

[标准/官方资料] `CreateFile` 的 sharing mode 会直接影响能否重新打开、写入或删除文件；现有句柄若没有以 `FILE_SHARE_DELETE` 等兼容模式打开，删除访问可能失败。citeturn853596search0turn853596search2 因此 Windows sharing violation 是**技术执行失败**，不是身份失败；业务层仍应保留原身份快照并允许有界重试。

[标准/官方资料] Reparse point、junction 和 symbolic link 必须与硬链接分开。junction 是 reparse point，不是普通硬链接；Microsoft 特别提醒应用在操作 reparse point 时需要正确处理 `FILE_FLAG_OPEN_REPARSE_POINT`，否则可能操作到目标而不是链接本身。citeturn588974search5turn588974search9 [研究者建议] AVBD 任何递归删除或目录归属判断遇到 reparse point 都应默认**边界停止**，除非该链接类型和目标归属已被明确批准。

不同证据的可靠性建议：

| 证据 | 能证明 | 不能证明 | I/O 成本 | 建议 |
|---|---|---|---:|---|
| 128-bit File ID + volume | 当前对象身份 | 永久唯一、内容未变 | 很低 | 主对象身份 |
| Link Count | 当前链接数量 | 链接位置和所有者 | 很低 | 共享风险信号 |
| Size | 长度相同/变化 | 内容相同 | 很低 | 快速变化信号 |
| LastWriteTime | 发生过写时刻变化 | 对象被替换、内容必然不同 | 很低 | 非授权型信号 |
| CreationTime | 时间属性 | 稳定创建身份 | 很低 | 辅助证据 |
| SHA-256 | 字节内容相同 | 同一对象 | 很高，大文件线性 I/O | 按需强核验 |
| 部分哈希 | 局部内容一致 | 全文件完全相同 | 中 | 可作筛查，不作最终删除授权 |
| 路径 | 可访问位置 | 对象身份 | 很低 | 只作 locator |

[研究者建议] 大视频不应每次操作全量 SHA-256。默认策略应为“File ID + Volume + size + role + known paths”；只有历史身份缺失、路径被重建、跨卷迁移、File ID 冲突/复用疑点或高风险删除时才升级到内容哈希。这样符合项目“不进行无必要全量 I/O”的约束，同时仍保留强验证路径。

误删风险矩阵的最高风险项是：同路径替换、未知硬链接、reparse point 穿透、历史路径记录指向新对象、跨卷复制后把旧/新对象混为一体、辅助文件因名字匹配被错误归属。所有这些都必须让 `Certainty != CONFIRMED` 时拒绝自动删除。

## Amane 数据关系与资源生命周期

[公开源码证据] Amane 项目身份已经确认。官方 README 将其描述为影片元数据服务，核心是以影片条目为单位的本地元数据库，并可选扫描本地媒体文件。官方当前文档明确写道“一部影片可以关联零个或多个媒体文件”。citeturn562713view0turn916251search3

[历史项目记录] v0.28.0 是真实公开 release，commit `391af4f`。citeturn822502search0 [需要后续本地验证] 本轮公开检索没有取得足够的 **v0.28.0 tag 下完整模型定义和删除路由证据** 来证明 MediaFile—Metadata 的精确 FK、级联、Resource 引用表和事务边界。因此以下“当前版本事实”不能直接推广到 0.28.0。

[标准/官方资料][当前公开版本] 当前 Amane 文档的媒体库行为已经非常清楚：扫描会加入新媒体文件并删除磁盘上已不存在的文件记录；删除媒体库本身只删除媒体库及其文件记录，磁盘文件不受影响；文件表提供“只删除记录”“删除文件”“删除所在目录”三种不同范围。citeturn354957view0 这验证了本轮核心建模原则：**MediaFile 记录与磁盘文件不是同一个对象。**

[公开源码证据][当前 `main`] 当前删除处理器的注释明确说，删除文件索引行“不触碰 Metadata”；同时删除流程在执行前重新核验清单，并与同库 ORGANIZE 共用锁。citeturn822133search0 这说明至少在当前代码中 MediaFile 删除和 Metadata 删除已经被故意解耦；但仍不能据此断言 0.28.0 一定相同。

[标准/官方资料][当前版本] Amane 当前任务文档说明扫描、刮削、整理、删除、清理等耗时动作由任务引擎执行；取消运行中任务会立即中断网络请求和数据库写入，但如果正在移动或硬链接文件，则等待当前文件操作完成。当前“清理”任务的说明是“删除磁盘上已不存在的文件索引与无影片引用的资源文件；不删除影片”。citeturn354957view1 这非常重要：**当前 Amane 已出现原生“无影片引用资源清理”的概念**，AVBD 更不应绕过 Amane 自己处理 Resource 数据库。

建议采用以下逻辑模型，但所有未证实基数均显式标记：

```mermaid
erDiagram
    AMANE_METADATA ||--o{ AMANE_MEDIAFILE : "当前文档支持一影片多文件"
    AMANE_METADATA }o--o{ AMANE_RESOURCE : "UNKNOWN at v0.28.0"
    AMANE_TASK }o--o{ AMANE_METADATA : "may produce/update"
    AMANE_TASK }o--o{ AMANE_MEDIAFILE : "may scan/organize"
```

| 关系 | 当前可验证结论 | 0.28.0 结论 |
|---|---|---|
| 一个影片/Metadata → 多 MediaFile | 官方当前文档明确支持 | [需要后续本地验证] |
| 删除 MediaFile 是否删 Metadata | 当前 `main` 删除索引明确“不触碰 Metadata” | [UNKNOWN] |
| Metadata → Resource 基数 | 当前体系存在图片/资源库及资源清理概念 | [UNKNOWN] |
| Resource 是否可共享 | 业务上高度可能，但未取得 0.28 模型证据 | [UNKNOWN] |
| 删除 Metadata 是否级联 Resource | 未取得 0.28 强证据 | [UNKNOWN] |
| 原生 Resource GC | 当前任务文档存在“无影片引用资源文件”清理 | [UNKNOWN at 0.28] |
| Watcher 与删除并发边界 | 当前代码有同库锁与复验机制 | [UNKNOWN at 0.28] |
| Task 与实体关联键 | 当前任务有 ID、根任务、子任务和结果 | [需要后续本地验证具体 FK] |

[研究者建议] AVBD 对 Amane 清理结果应使用逐项结果，而不是“Amane cleanup = success/fail”：

| 结果 | AVBD 业务含义 |
|---|---|
| MediaFile confirmed absent | 外部媒体文件记录清理完成 |
| Metadata retained_shared | 共享或仍被引用，安全保留 |
| Metadata deleted | 经 Amane 原生能力确认不存在 |
| Metadata unknown | 请求/响应不确定，进入核验 |
| Resource gc_completed | Amane 原生清理确认 |
| Resource retained_referenced | 合法保留，不算失败 |
| Resource cleanup_unavailable | 能力不存在，记录限制 |
| Resource unknown | 不得自行删 DB/磁盘资源 |

[研究者建议] 如果 DELETE 请求超时或响应丢失，AVBD 不应立即重放破坏性请求，而应先 GET/查询真实状态；如果 Amane 原生接口不能证明条件删除安全，则应把 Metadata/Resource 清理设为“安全保留/待原生 GC”，而不是 AVBD 直接改 SQLite。这与用户已批准的“REST/持久化事实核验，WebSocket 只通知”完全一致。fileciteturn0file0

## Emby 数据模型

[标准/官方资料] Emby 的 Item 不是物理文件。官方 Item 文档说明 `LocationType` 可表示 FileSystem、Remote 或 Virtual；`MediaSources` 承载该 Item 的实际可播放来源。citeturn522066search3 官方播放文档进一步说明一个内容 Item 可有多个 `MediaSources`，每个 source 有独立 `Id`、`Path`、`MediaStreams`、size、container 等。citeturn522066search4

```mermaid
erDiagram
    EMBY_LIBRARY ||--o{ EMBY_ITEM : contains
    EMBY_ITEM ||--o{ EMBY_MEDIA_SOURCE : exposes
    EMBY_MEDIA_SOURCE }o--o| FILE_PATH : resolves_to
    EMBY_MEDIA_SOURCE ||--o{ EMBY_MEDIA_STREAM : contains
    EMBY_ITEM ||--o{ EMBY_IMAGE : has
    EMBY_ITEM ||--o{ EMBY_METADATA : presents
```

[标准/官方资料] Emby 官方影片命名指南支持同一影片文件夹中的多版本，例如 1080p、4K、director's cut 等；这些版本仍属于同一影片概念，但底层是多个文件。citeturn522066search5turn522066search6 这直接支持 AVBD 的 `Asset 1:N FileRole` 模型。

[标准/官方资料] Emby API 提供 `/Library/Refresh` 启动媒体库扫描。citeturn522066search2 [UNKNOWN] 官方资料没有承诺“文件移动、库重扫或删除重建后 Item ID 必定不变”，因此 `emby_item_id` 必须视为**外部当前 ID**，不能作为 AVBD 永久资产身份。

[标准/官方资料] Emby 删除语义必须特别保守：官方 `DELETE /Items`、`DELETE /Items/{Id}` 和 POST 删除端点都描述为“Deletes an item from the library and file system”。citeturn522066search0turn522066search1 因而 [研究者建议] AVBD 不应为了“清 Emby 条目”直接调用这些端点，除非用户批准的命令范围明确包含物理文件删除、且 AVBD 已证明 Emby 会删除的就是目标文件。更安全的默认行为是：AVBD 自己完成经核验的本地文件变化，然后触发/等待库刷新，再查询 Item/MediaSource 是否已经收敛。

Emby 核验矩阵：

| 目标事实 | 首选证据 | 成功标准 | UNKNOWN 条件 |
|---|---|---|---|
| Item 是否存在 | Item 查询 | 当前 ID 404/不存在或已无目标匹配 | API 离线/超时 |
| Item 是否仍引用文件 | MediaSources.Path | 不再存在目标 path/file mapping | Item 存在但 source 信息不全 |
| 多版本是否仍有其他版本 | MediaSources | 其他 source 仍存在 | source 枚举失败 |
| 文件删除后库是否收敛 | Refresh + 查询 | 目标 source 消失 | 扫描未完成/服务器离线 |
| Item ID 是否变化 | 当前查询 + 历史 external refs | 新 ID 与同一资产证据重建映射 | 仅凭标题无法确定 |
| Emby 离线删除 | 本地事实 + pending projection | 本地可完成；Emby 标记待对账 | 不应阻塞本地已授权动作 |

[研究者建议] Emby 图片缓存和内部 Metadata 属于 Emby 自身管理域。AVBD 可以记录“Item 已不再引用资产”，但不应直接清 Emby 内部数据库或缓存目录。

## AVdb 数据所有权分析

[UNKNOWN] 本轮没有可靠公开证据能够把 AVBD 项目内部“AVdb”唯一映射到某个公共项目。按照任务要求，任何同名公开产品都不能代替本地 AVdb。因此不能断言它是主数据库、元数据服务、检索层或媒体识别组件。

[历史项目记录] 第一轮只确认 AVdb 曾位于 A 侧历史架构中，但其正式职责、数据所有权和接口没有得到权威验证。fileciteturn0file2

[需要后续本地验证] 第四轮或专门审计前，应只读取而不修改以下权威证据：当前实际运行版本对应的源码模块、服务入口、配置文件、HTTP 路由/OpenAPI、数据库迁移或 schema、服务到 Amane/AVBD 的调用关系、真实持久化目录、启动参数与版本标识。只有这些证据才能回答 AVdb 是否拥有独立资产 ID、路径、下载历史或 Metadata。

[研究者建议] 在未知阶段，AVBD 的统一模型应只给 AVdb 一个抽象 `ExternalReference(system=AVDB, external_id=?, evidence=UNKNOWN)` 槽位，不建立任何删除级联，也不把 AVdb 设置成 Asset 的权威身份来源。这符合“记录事实，不记录幻想”。

## AVBD 跨组件身份模型

[研究者建议] ID 所有权和稳定性建议如下：

| ID | 创建者 | 稳定性 | 唯一约束 | 历史保留 |
|---|---|---|---|---|
| `asset_id` | AVBD | 高，业务永久 | 全局唯一 | 是 |
| `source_id` | AVBD | 高 | source-type + native-ref 可唯一 | 是 |
| `file_object_id` | AVBD | 高 | AVBD 内唯一 | 是 |
| `path_id` | AVBD | 高，路径关系实体 ID | 内部唯一 | 是 |
| `sidecar_id` | AVBD | 高 | 内部唯一 | 是 |
| NTFS File ID snapshot | Windows | 当前对象稳定、跨时间非永久 | volume+fileid+generation | 是 |
| `amane_mediafile_id` | Amane | 外部稳定性未知 | system+external-id+validity | 是 |
| `amane_metadata_id` | Amane | 外部稳定性未知 | 同上 | 是 |
| `amane_resource_id` | Amane | [UNKNOWN] | 同上 | 是 |
| `amane_task_id` | Amane | 任务范围稳定 | system+id | 是 |
| `emby_item_id` | Emby | 长期稳定性未保证 | server+id+validity | 是 |
| `operation_id` | AVBD | 永久 | 全局唯一 | 是 |
| `attempt_id` | AVBD | 永久 | operation+attempt-no 唯一 | 是 |
| `batch_id` | AVBD | 永久 | 全局唯一 | 是 |
| `event_id` | 来源或 AVBD | 来源依赖 | source+event-id | 是 |
| `generation` | AVBD | 单调增加 | entity+generation | 是 |
| `idempotency_key` | AVBD | 命令窗口内稳定 | intent+scope 唯一 | 是 |

[研究者建议] `generation` 很重要但不应成为另一个“对象 ID”。它表示同一业务实体的一代观察/绑定。例如同一路径发现新的 File ID 时，`path_id` 可以继续代表同一个被管理路径概念，但 `binding_generation` 必须增加，旧 `FileObject` 关系关闭。这样历史事务不会把新文件误当成旧文件。

统一跨组件关系：

```mermaid
erDiagram
    ASSET ||--o{ ASSET_FILE_ROLE : owns_or_uses
    FILE_OBJECT ||--o{ ASSET_FILE_ROLE : fulfills
    FILE_OBJECT ||--o{ FILE_PATH : has
    ASSET ||--o{ EXTERNAL_REF : maps
    FILE_OBJECT ||--o{ EXTERNAL_REF : may_map
    OPERATION ||--o{ OP_TARGET : targets
    OPERATION ||--|{ ATTEMPT : retries
    BATCH ||--o{ OPERATION : contains
    EVENT }o--|| ATTEMPT : correlates

    AMANE_METADATA ||--o{ AMANE_MEDIAFILE : current-docs
    AMANE_METADATA }o--o{ AMANE_RESOURCE : UNKNOWN_v028
    EMBY_ITEM ||--o{ EMBY_MEDIA_SOURCE : has
```

[研究者建议] External Reference 应至少带 `system`, `external_type`, `external_id`, `first_seen_at`, `last_confirmed_at`, `valid_from`, `valid_to`, `certainty`, `evidence_source`, `generation`。旧 ID 不删除，而是结束有效期。这样当 Emby 重扫得到新 Item ID、Amane Metadata 重建、或历史事务中断后重新关联时，AVBD 能知道“旧引用曾经正确，但现在已失效”。

[研究者建议] Operation 与 Attempt 的关系必须是一对多。Operation 表示用户意图，Attempt 是技术尝试。若 API 超时后查询发现实际已成功，原 Attempt 结果应更新为“效果已确认”，而不是创建一个新的用户 Operation。Batch 只聚合 Operation，不直接拥有外部副作用；这延续第二轮“父批次不能伪造子事务事实”的原则。fileciteturn0file1

[研究者建议] 关系模型仍优于图数据库作为主存储。关系数据库提供强主键、外键和唯一约束，适合 AVBD 这种结构化资产关系；删除影响图可以在查询层构建。Microsoft 的参照完整性文档明确指出外键用于防止父对象删除后留下无关联子记录。citeturn825346search15turn825346search22 不需要为了“关系很多”引入图数据库。

## 数据所有权矩阵

| 数据/对象 | 创建者 | 事实所有者 | AVBD 可写？ | 删除授权 | 查询/核验责任 |
|---|---|---|---|---|---|
| 迅雷任务/历史 | 迅雷 | 迅雷 | 否 | 迅雷/用户，不属于影片删除 | 只读取来源事实 |
| Intake/SourceRef | AVBD | AVBD | 是 | AVBD | AVBD |
| Asset | AVBD | AVBD | 是 | 用户意图经 AVBD | AVBD |
| NTFS FileObject | Windows FS | NTFS | 通过文件操作间接 | 仅经已核验路径/对象关系 | AVBD 读取 Win32 事实 |
| FilePath | NTFS | NTFS | 可移动/删目录项 | 需身份和范围授权 | AVBD |
| Content hash | AVBD 计算 | 文件字节事实 | 只追加快照 | 不适用 | AVBD |
| Amane MediaFile | Amane | Amane | 仅原生 API | Amane API 语义 | AVBD 查询确认 |
| Amane Metadata | Amane | Amane | 仅原生 API | 仅在原生能力与引用安全允许时 | AVBD 查询确认 |
| Amane Resource | Amane | Amane | 不直接改 DB/文件 | 原生 GC/原生 API | Amane + AVBD 核验 |
| Amane Task | Amane | Amane | 原生接口 | 原生接口 | AVBD 观察 |
| Emby Item | Emby | Emby | API/扫描投影 | 必须注意 API 可删物理文件 | AVBD 查询确认 |
| Emby MediaSource | Emby | Emby | 不直接写 DB | 随库扫描/Emby API | AVBD 查询确认 |
| Emby cache/metadata | Emby | Emby | 否 | Emby | Emby |
| AVdb 对象 | [UNKNOWN] | [UNKNOWN] | 暂不允许 | 暂不允许 | 后续本地验证 |
| Operation/Attempt | AVBD | AVBD | 是 | 不物理删除，保留审计 | AVBD |
| Identity Snapshot | AVBD | AVBD | 追加式 | 不应覆盖历史 | AVBD |
| External Reference | AVBD 投影 | 外部 ID 事实由外部系统拥有 | 是，作为映射 | 只结束映射，不删除外部对象 | AVBD |

[研究者建议] 所有权的关键区分是：“AVBD 可以保存某个外部对象 ID”不等于“AVBD 拥有该外部对象”。DDD 的 bounded context 思想强调不同模型有自己的边界；AVBD 的 ExternalReference 是投影，不是取得 Amane/Emby 数据主权。citeturn825346search4turn825346search16

## 数据完整性不变量

下列 24 项应成为未来可自动验证的质量门。它们是本轮最重要的工程基线之一。

| 不变量 | 原因 | 影响业务 | 违反后果 | 验证方法 |
|---|---|---|---|---|
| I-01 任何 Asset 都有 AVBD 内部稳定 `asset_id` | 外部 ID 会变化 | 全部 | 历史关系断裂 | 唯一约束+迁移检查 |
| I-02 路径不能作为 FileObject 主键 | 同路径可重建 | 删除/恢复 | 删除新文件 | path binding generation + File ID |
| I-03 FileObject 与 FilePath 必须分离 | 硬链接一对象多路径 | 入库/删除 | 误删共享文件 | 同 File ID 多 path 测试 |
| I-04 `Volume+FileId` 未确认时不得破坏性删除 | 路径不证明对象 | 删除 | 数据损失 | 删除前 handle recheck |
| I-05 File ID 相同不等于内容未变 | 同对象可被写入 | 变化检测 | 把改写当未变化 | size/time/hash policy |
| I-06 hash 相同不等于同一 FileObject | copy 可字节相同 | 去重 | 错误合并身份 | File ID 对比 |
| I-07 LastWriteTime 变化不能单独判定 File Identity Changed | 属性与身份不同 | NFO/sidecar | 假失败或误删 | File ID 复核 |
| I-08 UNKNOWN 永远不授权破坏性动作 | 事实不足 | 删除 | 不可逆损失 | 状态机 guard |
| I-09 link count 大于已知 AVBD 路径数时不得假设独占 | 未知硬链接 | 删除 | 外部共享损失 | NumberOfLinks 对比 |
| I-10 reparse point 未识别时递归删除停止 | 可能跨边界 | 清理 | 删除目标外文件 | attributes/reparse check |
| I-11 主视频和 sidecar 身份分别核验 | sidecar 可独立变化 | 删除/更新 | 主视频被错误判定 | role-level snapshots |
| I-12 Sidecar 不能因文件名“像属于影片”就自动删除 | 名称不是所有权 | 删除 | 删除共享/手工文件 | explicit role relation |
| I-13 Asset 可有多个视频版本 | 现实多版本 | Emby/管理 | 丢版本 | 1:N role tests |
| I-14 同一 FileObject 可被多 Asset/关系引用时必须共享保护 | 硬链接/特殊复用 | 删除 | 另一资产失效 | reverse-reference query |
| I-15 迅雷永不属于影片删除事务 | 用户决定 | 删除 | 修改下载历史 | adapter-call assertion |
| I-16 Amane 业务记录不得直接改其 DB | 数据主权 | 删除/恢复 | 破坏内部一致性 | DB write prohibition |
| I-17 Amane Metadata 删除不能由 MediaFile 删除成功推断 | 生命周期不同 | 删除 | 虚假完成 | 独立 GET/状态证据 |
| I-18 Resource 删除必须证明无引用或由 Amane 原生 GC 完成 | 共享风险 | 清理 | 破坏其他影片图片 | native GC/query evidence |
| I-19 Emby Item 与文件状态必须分别核验 | Item ≠ File | 删除/播放 | 虚假完成 | Item + NTFS dual checks |
| I-20 不得把 Emby Item Delete 当“只删库记录” | 官方 API 会删文件 | 删除 | 双重/越权删除 | endpoint policy test |
| I-21 外部 ID 变化只关闭旧映射，不改 `asset_id` | 外部重建正常 | 恢复 | 资产身份漂移 | external ref history |
| I-22 Operation 与 Attempt 必须分离 | 重试不等于新意图 | 重试 | 审计失真 | 1:N constraint |
| I-23 API 200 不等于业务成功 | 第二轮原则 | 全部 | 虚假完成 | postcondition check |
| I-24 完成的 Operation 必须保留目标对象与逐项证据 | 可追溯 | 审计/恢复 | 无法证明做了什么 | immutable result/evidence audit |

[标准/官方资料] I-02、I-03、I-05、I-09 的文件系统依据来自 Microsoft 对 File ID、hard link 和 link count 的定义。citeturn588974search1turn588974search2turn588974search7 I-20 的依据是 Emby 官方删除 API 明确包含文件系统删除。citeturn522066search0turn522066search1

## 删除影响分析

[研究者建议] “删除影片”必须先构建**影响图**，再授权副作用。影响图中的边必须来自已经持久化或实时核验的关系，不能用同目录、同文件名或相似标题临时猜测。

```mermaid
flowchart TD
    U[User: Delete Asset] --> A[Asset]
    A --> R[Asset-File Roles]
    R --> P[Managed Paths]
    P --> F[NTFS File Objects]
    F --> H{Other known/unknown links?}
    H -->|shared/unknown| KEEP[Retain object; maybe remove only managed path]
    H -->|exclusive confirmed| DELPATH[Delete authorized path/object]

    A --> AMF[Amane MediaFile refs]
    AMF --> AMM[Metadata refs]
    AMM --> RES[Resource refs]
    RES --> SHR{Shared or native GC proven?}
    SHR -->|shared/unknown| KEEP2[Safe retained]
    SHR -->|native cleanup proven| CLEAN[Cleaned]

    A --> EI[Emby Item refs]
    EI --> EMS[MediaSources]
    EMS --> VERIFY[Verify target source no longer referenced]

    A -. no edge .-> XL[Thunder/Xunlei history]
```

删除顺序本身不应写死成“先 Emby/先 Amane/先文件”的全局常量，而应由依赖关系决定。破坏性 NTFS 删除前必须先取得当前对象身份和共享关系证据；Amane 和 Emby 的清理应使用各自原生能力并独立核验。Emby 特别需要避免调用其会同时删除物理文件的 Item Delete API。citeturn522066search0

删除命令三个方案比较：

| 方案 | 用户理解 | 数据安全 | 共享数据 | 批量删除 | 维护成本 |
|---|---|---|---|---|---|
| A 一个删除命令，自动清所有明确独占数据 | 最简单 | 高，前提是“明确独占”定义严格 | 自动保留 | 好 | 中 |
| B “删除影片”+“彻底清理全部关联”两个日常命令 | 较难理解 | 第二命令高风险 | 用户可能误以为可强删共享数据 | 较复杂 | 高 |
| C 一个日常“删除影片”+ 后台/维护级“清理已确认孤立数据” | 简单 | 最高 | 共享自动保留，孤立后再清 | 好 | 中 |

[研究者建议][需要用户决策] 推荐方案 C。原因不是追求“删得最干净”，而是把**用户的影片删除意图**与**数据库/资源垃圾回收**分离。当前 Amane 本身已经存在“清理无影片引用资源”的原生任务概念，这进一步支持让 Resource GC 留在 Amane 侧，而不是做成用户每次删除影片时必须承担的同步强清理。citeturn354957view1

推荐用户终态不是一个 COMPLETED，而是类似：

`影片主体：已删除`  
`本地文件：已确认删除 / 共享链接保留 / UNKNOWN`  
`Amane MediaFile：已清理`  
`Metadata：共享保留 / 已清理 / UNKNOWN`  
`Resource：由 Amane GC 处理 / 共享保留 / UNKNOWN`  
`Emby：已不再引用 / 待扫描 / 离线待对账`  
`迅雷：不在操作范围`

这正是第二轮“主业务结果 + 逐项数据保留/证据”的落地。fileciteturn0file1

## 历史数据迁移及兼容性

[研究者建议] 不应要求“一次性重建全部历史数据库”。迁移应渐进式、按风险升级证据。

旧事务只有路径、没有 File ID 时：首次再次接触该资产时读取当前 `FILE_ID_INFO`，建立 `FileIdentitySnapshot`，但标记“历史连续性未证明”。只有当其他证据足够时才能把当前对象绑定为旧对象；否则生成新的 `binding_generation`。Microsoft 明确指出相同路径不提供对象连续性，File ID 也可能在删除后复用。citeturn588974search1turn588974search2

旧数据已有 File ID 但缺 Volume：不能视为强身份。必须补 volume；跨卷移动本身就会形成新对象，Windows 的跨卷 move 可以是 copy+delete。citeturn853596search7

旧数据只有 Emby Item ID：保留为历史 ExternalReference，重新查询当前 Item/MediaSources；若原 ID 不存在，通过路径、媒体版本信息和 AVBD 文件身份重建映射，而不是靠标题匹配。Emby 官方支持一 Item 多 MediaSource，使得单一 Item ID 本来就不足以代表具体文件。citeturn522066search4

旧 Amane ID：先记录为“历史项目记录”；只有当前 Amane API 能查询并确认的 ID 才晋升为 current mapping。对 v0.28.0 未确认的级联语义不做历史推断。v0.28.0 的确存在于官方 releases，但当前公开文档已发生后续演进。citeturn822502search0turn878332view2

Metadata/Resource 历史残留：不要为了清理而批量猜测引用。先交给 Amane 原生孤立资源清理能力（如果当前安装版本证实具有），无法证明引用安全则保留。当前公开版本文档确有无影片引用资源清理。citeturn354957view1

[研究者建议] 可以保存“事实有效期”而不是改写历史，例如 ExternalReference 采用 `valid_from/valid_to`。数据库的 temporal-data 思想证明“当前值 + 历史值”是成熟的数据建模方式，虽然 AVBD 不需要因此引入 SQL Server Temporal Table。citeturn825346search1

## 三十七项数据完整性测试矩阵

以下矩阵严格覆盖第三轮规范第十一节的全部 37 个场景。每项的“证据”均指未来测试需保存的可审计事实，而不是仅检查 HTTP 状态。

| 场景 | 实体/关系变化与所有权 | 允许 / 禁止 | 预期、验证与恢复 | 测试证据 |
|---|---|---|---|---|
| 1 下载目录与媒体库硬链接 | 1 FileObject → 2 Paths；NTFS 拥有对象 | 可删一个已授权路径；禁把另一链接当副本 | File ID 相同、link count≥2；删除库路径后下载路径仍可访问 | 两路径 File ID、link count、删除后复验 |
| 2 文件重命名 | FileObject 不变，Path 变 | 更新路径；禁建新 Asset | 同 volume/File ID 保持 | rename 前后身份快照 |
| 3 同卷移动 | FileObject 不变，Path 变 | 迁移 Path binding | 仍同 File ID | before/after handle facts |
| 4 跨卷复制 | 新 FileObject、新 Path，可同内容 | 建新对象关系；禁沿用旧 File ID | 新 volume/FileId；必要时 hash 一致 | 两卷身份+size/hash |
| 5 同路径删后重建 | Path 文本复用，新 FileObject | 必须新 generation；禁历史删除命中新文件 | File ID 变化 | old/new snapshots |
| 6 同内容两个不同文件 | 2 FileObject，1 content identity | 可标 duplicate；禁自动合并对象 | File ID 不同、SHA-256 同 | 双 File ID + hash |
| 7 一个文件多个硬链接 | 1 FileObject:N Paths | 删除路径级动作 | link count 与已知路径核验 | link list/count |
| 8 删除一个硬链接 | Path 消失，FileObject 仍在 | 可结束路径关系 | 其他路径仍同 File ID | post-delete handles |
| 9 NFO 内容修改 File ID 不变 | 同对象、内容状态变 | 更新 sidecar snapshot；禁判 identity replaced | File ID 同、mtime/hash 变 | 前后快照 |
| 10 辅助文件 File ID 变化 | sidecar 对象替换 | 主视频不受影响；旧删除授权失效 | role 关系重新绑定 | role-level identity |
| 11 主视频 File ID 变化 | 核心对象替换/未知 | 自动破坏动作阻止 | 重新确认资产关联 | new ID + media match evidence |
| 12 硬链接关系变化 | link count/path 集变化 | 重新做共享判定 | 未知链接→安全保留 | link count/history |
| 13 一个 Metadata 多 MediaFile | Amane 共享关系 | 删除一 MediaFile 不推断 Metadata 可删 | 查询剩余引用 | API response + post-query |
| 14 Resource 多 Metadata | Amane 共享 Resource | 禁 AVBD 直接删 | 仅原生 GC/无引用证据后清理 | resource reference evidence |
| 15 删除一个 MediaFile | Amane 所有记录 | 只能原生 API | MediaFile absent，Metadata 单独核验 | request+GET |
| 16 删除共享 Metadata | 多引用 | 应阻止或安全保留 | 所有引用仍完整 | reference query |
| 17 删除孤立 Metadata | 无 MediaFile 引用 | 仅原生能力 | absent，再独立检查 Resource | API + postcondition |
| 18 Metadata 删除与 Watcher 并发 | 引用图可能变化 | 条件不再成立时停止 | 重新查询或原生事务保证 | race log + final graph |
| 19 Metadata 删除成功 Resource 仍在 | 生命周期分离 | 不报完整资源清理 | Resource retained/GC pending | independent resource check |
| 20 Resource DB 与磁盘不一致 | Amane 内部完整性异常 | AVBD 不直改 | 标 UNKNOWN，交原生修复/核验 | API+filesystem observation |
| 21 Amane 重建 Metadata | old external ref 失效、新 ref | 更新映射不改 asset_id | 历史 ref 关闭，新 ref 当前 | mapping history |
| 22 Task 完成但整理未完成 | Task 状态≠业务后置条件 | 禁宣称入库完成 | 核验最终 path/FileObject | task result + NTFS facts |
| 23 Emby Item 单文件 | Item→1 MediaSource | 可映射到文件 | source path 与目标 FileObject 对齐 | Item JSON + NTFS |
| 24 Emby Item 多版本 | Item→N MediaSources | 删除一版本不删整个 Asset | 其他 source 仍可用 | source list |
| 25 文件移动 Item 仍存在 | 路径变、Item 投影滞后 | 可本地完成并等待扫描 | 刷新后 source 重绑定/消失 | pre/post scan JSON |
| 26 文件删了 Item 仍存在 | NTFS 已无，Emby 投影滞后 | 禁把 Emby 存在解释成文件存在 | 标 pending reconciliation | NTFS + Item query |
| 27 刷新后 Item ID 变化 | external ID generation 变化 | 更新 ExternalRef | `asset_id` 不变 | old/new ID mapping |
| 28 Emby 离线本地删除 | Emby不可核验 | 若本地删除授权完整，可继续；Emby pending | 依赖恢复后对账 | local proof + later Item query |
| 29 迅雷→最终 Emby | Source→Intake→Asset→Files→Amane→Emby | 迅雷仅来源 | 每阶段独立事实 | 全链 correlation IDs |
| 30 同一影片重复发现 | 新 Intake 可能映射已有 Asset | 禁仅按标题新建 | identity/match 后去重或版本化 | source+file+metadata evidence |
| 31 Amane 与 AVBD 同时操作 | 共享文件/路径事实变化 | 破坏动作前重验 | 冲突则重核验/等待 | generation + timestamps |
| 32 文件已删 API 响应丢失 | effect 已发生，response未知 | 禁盲目重复副作用 | 先查询目标不存在 | before/after fact |
| 33 Metadata 已删 AVBD 未更新 | 外部事实领先 | 对账修正 AVBD | outcome 收敛为 confirmed | GET absent + audit update |
| 34 外部 ID 变化后历史恢复 | 历史 ref 失效 | 通过 current mapping 重建 | 不重用错误 ID | reference history |
| 35 共享资源一影片删除 | 资源仍有引用 | 保留 | 删除目标关系，资源不删 | reverse refs |
| 36 下载来源仍在，资产已独立 | Source 与 Asset 生命周期分离 | 删除 Asset 不碰迅雷 | SourceRef 历史保留 | no downloader calls |
| 37 历史缺身份快照 | certainty 不足 | 禁自动高风险删除 | 渐进补证，无法补则人工/安全保留 | migration classification |

[标准/官方资料] 场景 1、7、8 的硬链接预期来自 Microsoft：硬链接是同一文件的多个目录项，文件只在最后链接消失后删除。citeturn588974search7 场景 4 的跨卷行为由 `MoveFileEx` 文档支持。citeturn853596search7 场景 24 的多版本结构由 Emby 官方资料支持。citeturn522066search4turn522066search6

成熟媒体工具也支持这种建模：Sonarr/Radarr 在可用时通过 hardlink 把下载文件导入媒体库，而不是把下载目录和媒体库简单视为两个独立文件副本；Jellyfin/Plex 也区分多版本。citeturn226941search0turn226941search9turn226941search2turn226941search4 这些是设计参照，不改变 AVBD“迅雷不参与删除”的用户决定。

## 研究者建议及用户决策事项

[研究者建议] 第一优先级是建立**概念模型和持久化证据模型**，但不要立即扩张为几十张表。最小必要能力是：AVBD 稳定 Asset ID、文件对象快照、路径绑定、文件角色、ExternalReference 历史、Operation/Attempt 目标证据。先让系统能回答“这个操作针对的是哪个现实对象、为什么认为它是同一个对象、现在还能否证明”，再讨论物理 schema。

[研究者建议] `FileObject` 与 `FilePath` 必须拆分。这个复杂度是必要成本，因为硬链接和同路径替换都是真实 Windows 语义，不拆分就无法同时安全支持下载目录与媒体库硬链接。Microsoft 的 hardlink 语义直接证明一个文件对象对应多个目录项。citeturn588974search4turn588974search7

[研究者建议] 不要默认全量 SHA-256。大文件只在“旧身份缺失/同路径重建/跨卷重建/强冲突”时按需计算；普通 rename、同卷 move、日常查询都用 handle identity 和轻量属性。这样既满足数据安全，也避免无意义磁盘 I/O。

[研究者建议] Amane Resource 清理应优先委托原生 GC。当前公开 Amane 已明确存在“无影片引用的资源文件”清理任务。citeturn354957view1 对 0.28.0 是否存在同样能力仍需本地验证，因此不能立刻设计 AVBD 自己的 Resource 删除器。

[研究者建议] Emby 默认不应由 AVBD 调用 Item Delete 做“库清理”，因为官方 API 明确会同时删除文件系统对象。citeturn522066search0 更符合 AVBD 边界的方式是本地文件经 AVBD 授权删除后，让 Emby 扫描收敛，并查询 MediaSources 验证不再引用。

[需要用户决策] 建议批准删除产品语义方案 C：日常只有“删除影片”，自动删除已证明属于目标且无共享引用的数据；共享/未知对象安全保留；另有一个面向维护和诊断的“清理已确认孤立数据”，但不能叫“彻底删除全部关联数据”，以免暗示共享 Metadata/Resource 可以强制删除。

[需要用户决策] 多版本 Asset 的用户语义还需确定：删除某个版本是否作为“删除影片”的子范围，还是界面明确提供“删除此版本”。从数据模型看两者必须能区分；Emby、Plex 等都支持多版本/edition，这不是边缘情况。citeturn522066search6turn226941search3

## UNKNOWN 清单

| UNKNOWN | 为什么不能现在下结论 | 后续所需证据 |
|---|---|---|
| 当前 AVBD 安装的 Amane 实际版本 | 历史 0.28.0 不是当前事实 | 当前服务 `/health`/版本信息、包 manifest |
| v0.28.0 MediaFile—Metadata 精确 FK/基数 | 未取得 tag 模型强证据 | v0.28.0 源码 `db/models`、migration |
| v0.28.0 Metadata 删除级联 | 当前 `main` 不能回推 | v0.28.0 删除 API/Repository 源码+测试 |
| v0.28.0 Resource 引用关系 | 当前 docs 只证明后续版本存在资源清理 | tag schema + repository queries |
| v0.28.0 是否有原生 Resource GC | 当前版本有，不代表历史版有 | v0.28.0 Task handlers/API |
| v0.28.0 Watcher 与删除事务锁 | 当前 `main` 有同库锁，不代表历史 | tag source |
| 当前 Amane REST 精确路径 | 当前文档公开功能，但本轮未锁定安装版 OpenAPI | 本地 OpenAPI/真实 API |
| Emby Item ID 扫描后的稳定保证 | 官方未给永久保证 | 当前安装版实测+官方版本说明 |
| Emby 是否存在安全的“只移除库条目、不删文件”正式 API |已查到 Delete API 会删文件；未查到受支持的 remove-only API | 当前安装版 API browser/官方支持确认 |
| Emby 内部缓存清理时序 | 不属于稳定公开数据模型 | 当前安装版官方行为/实测 |
| AVdb 项目身份 | 无可靠公开映射 | 本地源码、配置、API、DB |
| 现有 AVBD 历史数据有哪些 File ID/Volume 信息 | 本轮禁止本地审计 | 后续只读数据审计 |
| 现有硬链接是否有 AVBD 管理范围之外的路径 | 本轮禁止系统扫描 | 后续 NTFS 只读核验 |
| 迅雷具体 source ID/完成证明格式 | 本轮不审计运行适配器 | 后续适配器契约审计 |

[研究者建议] 上述 UNKNOWN 不应阻止无关业务，但每一个涉及破坏性删除的 UNKNOWN 都必须降低 `Certainty`，并阻止该对象的自动删除。这正是第二轮“UNKNOWN 不阻塞无依赖任务，但不能授权危险副作用”的自然延伸。fileciteturn0file1

## 第四轮研究建议

[研究者建议] 第四轮仍应按第一轮规划进入“系统运行架构与可靠性”，但优先级应调整为：**先研究进程/Worker/操作代次和 A/B 故障隔离，再研究 WSL/Docker 生命周期，最后研究性能与资源管理。** 原因是第三轮已经说明资产一致性依赖持久化 Operation/Attempt/ExternalReference；如果 Runtime 的 Worker 重启、并发代次和服务停止语义不可靠，再好的数据模型也可能被旧任务覆盖。

具体优先顺序应是：Operation generation 与并发命令隔离 → Worker 生命周期/进程树真实退出 → A/B 独立 desired/observed state → WSL/Docker 依赖边界 → 外部组件健康与 circuit isolation → 低频 reconciliation 调度 → CPU/磁盘 I/O 限流。第二轮已把 A/B 启停和恢复留给后续技术研究，本轮又确认低频核验和按需 hash 都需要可靠后台调度。fileciteturn0file1

[研究者建议] 第四轮不应提前实现第三轮 schema。更合理的是先验证当前运行架构能否可靠承载 `operation_id / attempt_id / generation / reconciliation` 这些已经明确的数据语义，再进入第六轮统一测试和发布体系。

## 完整参考资料

本轮任务规范与历史研究基线来自用户提供的第三轮、第二轮和第一轮 AVBD 研究文档。第三轮定义了六个专题、37 个场景、证据分类和 18 节交付结构。fileciteturn0file0 第二轮定义了统一状态模型、业务后置条件、幂等与恢复原则。fileciteturn0file1 第一轮定义了 AVBD 产品边界、组件职责和总体架构基线。fileciteturn0file2

Microsoft Windows/NTFS 一手资料包括 `FILE_ID_INFO`、`GetFileInformationByHandleEx`、`BY_HANDLE_FILE_INFORMATION`、`FILE_STANDARD_INFO`、Hard Links/Junctions、Reparse Points、CreateFile sharing modes 和 MoveFileEx。`FILE_ID_INFO` 定义了 volume serial + 128-bit FileId；旧结构明确说明 file ID 不保证跨时间唯一；硬链接资料明确了同卷、多目录项和最后一个链接删除后对象才真正消失。citeturn588974search0turn588974search1turn588974search2turn588974search4turn588974search6turn588974search7turn588974search5turn853596search2turn853596search7

Amane 一手资料包括官方 GitHub、官方文档、release、changelog 和当前公开源码。官方仓库确认项目身份与技术栈；v0.28.0 release commit 为 `391af4f`；当前媒体库文档区分媒体文件记录与磁盘文件、提供三种删除范围；当前任务文档存在无影片引用资源清理；当前 `main` 删除处理器明确删除 MediaFile 索引时“不触碰 Metadata”。citeturn562713view0turn822502search0turn878332view2turn354957view0turn354957view1turn822133search0 本报告没有把这些当前版本行为不加验证地推广到 0.28.0。

Emby 一手资料包括官方 REST API、Item Information、Playback Guidelines 和 Movie Naming。Item 可包含多个 MediaSources；MediaSource 有自己的 Path/Id/MediaStreams；官方支持多版本影片；Library Refresh 启动扫描；Item 删除 API 明确同时删除库条目和文件系统内容。citeturn522066search0turn522066search1turn522066search2turn522066search3turn522066search4turn522066search6

媒体工具比较参考了 Servarr 官方 Wiki、Jellyfin 官方文档和 Plex 官方支持资料。Sonarr/Radarr 支持在下载完成后用 hardlink 或 copy 导入媒体库；Jellyfin、Plex 都公开支持一个逻辑影片的多个版本；这些资料用于验证“下载源路径、媒体库路径、逻辑影片、物理文件不是同一个概念”。citeturn226941search0turn226941search9turn226941search16turn226941search2turn226941search3turn226941search4

数据模型方法参考了 Microsoft 关于 DDD entity/value object/aggregate、关系数据库 referential integrity 和 temporal data 的官方资料。实体需要稳定身份、值对象不需要独立身份；外键用于保持关系完整；temporal data 展示了保留当前与历史事实的成熟方法。citeturn825346search19turn825346search21turn825346search15turn825346search31turn825346search1

本轮结论停止于研究和设计基线。未修改 AVBD 源码、数据库、配置、部署、服务、Amane、Emby、迅雷或任何媒体文件；未执行 PowerShell、系统命令或桌面操作；未开展第四轮工程实施。