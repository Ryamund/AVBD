# Windows 迅雷桥接 MVP

**L6 历史 MVP 交付与隔离验收。** 下文保留当时的运行方式、地址、版本及下载器状态。Windows 迅雷现在是唯一正式下载器。正式源码与入口见 [工程索引](../PROJECT_INDEX.md)，日常操作见 [控制中心使用说明](../AVBD影视控制中心使用说明.md)。本页的实验初始化、启动和数据配置仅供历史追溯。

最新进展见 [第二阶段真实影片验收](第二阶段真实影片验收.md)。现已通过隔离 AVdb 浏览器页面投递 Sintel、11 文件校验、Completed 硬链接、独立 Amane 的扫描和降级入库，以及 Emby 新条目 37 的本机直接播放和简繁字幕。原生元数据、未完成任务续传与正式无人值守发布仍有缺口，保留 AVBD 1.0.2。下文为第一阶段 MVP 的原验收记录。

2026-11-27 · Windows 迅雷 25.1.50.1751 · AVBD 1.0.2

**隔离样片通过从 AVdb 投递、迅雷任务确认、桥接状态查询到 SHA-512 完成事件。** AVdb 原生适配器只能记录提交结果，无法把桥接完成事件更新为原生下载记录的「已完成」。本轮验收使用正式的手动下载 HTTP 入口，没有从浏览器按钮发起。生产实例、媒体库、下载规则、默认下载器和控制中心未作变更。

## 启动与配对

1. 在现有 PowerShell 7 中，从本目录运行 `./Lab.ps1 -Action Init`，把程序、样片清单和微应用复制到 `D:\AVBD-DownloaderLab\XunleiBridge`。Windows DPAPI 在限定 ACL 的 `Data` 目录保存本机密钥。Python 3.12 无外部依赖。
2. 运行 `./Lab.ps1 -Action Start -AdapterAddress <Windows WSL 网卡 IPv4> -AdapterPeer <Ubuntu eth0 IPv4>`。实测地址分别为 `172.26.176.1` 和 `172.26.184.197`，WSL 地址可能变化，应按本次 `ip -4 route show default`、`ip -4 -o addr show dev eth0` 和 Windows `Get-NetIPAddress` 核对。仅本机排查时省略两个地址参数，适配器会绑定回环。
3. 在迅雷「微应用 → 管理 → 加载本地应用」选择 D 盘的 `miniapp` 目录，再返回微应用主页，从「我的应用」打开「AVBD 迅雷桥接」。运行 `./Lab.ps1 -Action Pair`，将剪贴板中的一次性码粘到微应用。码随两分钟时间段滚动，成功后只能使用一次。保持微应用页面打开，可最小化。现有迅雷会话可用，无需注册或另建账号。
4. 在已有项目 WSL 会话中运行 `docker start avbd-xunlei-bridge-lab` 恢复本次隔离实例。在它的迅雷测试配置中填 `http://<Windows WSL 网卡 IPv4>:18763`，请求头使用 `./Lab.ps1 -Action CopyAdapterAuth` 生成的本机剪贴板值，保存目录 ID 填 `avbd-lab-incomplete`。独立 Docker 网络同名，Windows 回环页面 `http://127.0.0.1:18764/`。默认仍使用生产 qBittorrent。
5. 用 `./Lab.ps1 -Action Status` 查询独立桥接的实时状态和已校验完成记录。`./Lab.ps1 -Action Stop` 只结束经可执行路径和脚本路径识别的桥接进程。停止独立容器用 `docker stop avbd-xunlei-bridge-lab`。二者都不向迅雷宿主发退出或删除命令。

## 实际接口契约

通过现用部署标签 `avbd/avdb:20261126` 启动验证。运行镜像 ID 为 `sha256:e484284ad6abdad6bcac3204700faeac2b7931c2cb0972e4619c9e62e0a5fcdc`，`/app/app/modules/downloadclient/thunder.py` 的 SHA-256 为 `fec7e7bacd10dd74b3464aed4bee8085eaa60670aeb4a8e4962e5cdce1318bfe`。离线归档的镜像配置 ID 不同，验收依据上述运行容器。

AVdb 前缀为 `/webman/3rdparty/pan-xunlei-com/index.cgi/`。所有请求带原样 `Authorization`。除入口页之外，还要带 `pan-auth`。目录查询和创建另带 `Accept: application/json`、CGI 入口 `Referer`，创建用 JSON。桥接检查认证、Host、来源、方法和路径。

| AVdb 调用 | 参数、响应与成功条件 |
|---|---|
| `GET` CGI 入口 | HTTP 200 HTML，`uiauth()` 中的字符串作 `pan-auth`，由桥接自己的随机密钥产生。 |
| `GET drive/v1/tasks` | `type=user%23runner&device_space=`，HTTP 200，读取 `tasks[0].params.target`。这是桥接的固定逻辑设备 ID，无下载时也存在。该接口的 `user#download-url` 列表可直接查看桥接任务，当前 AVdb 适配器没有调用它监控下载。 |
| `GET drive/v1/files` | `parent_id`、`page_token`、`space`、`device_space`、`limit`，响应 `files:[{id,name,kind}]`。本轮只有单一隔离目录 ID。 |
| `POST drive/v1/files` | 原生适配器在找不到动态路径时发送 `kind:drive#folder`、`name`、`parent_id` 并读取返回的 `id`。MVP 固定目录，返回 405。 |
| `POST drive/v1/resource/list` | JSON `page_size`、`urls`，响应 `list.resources[0].name/file_size`。MVP 从已登记的单文件样片元数据返回。未登记的磁力和无效哈希返回 422，不调用宿主。原生解析非 200 时不投递。资源多文件索引筛选在此 MVP 范围外。 |
| `POST drive/v1/task` | JSON 外层含 `file_name/file_size/name/type/space`，`params` 含 `parent_folder_id/url/target/total_file_count/sub_file_index`。原生适配器只检查 HTTP 200，不读取任务 ID 或进度。桥接确认 `create` 的真实 ID 出现在 `list`，且 `detail` 的 BT 信息哈希或桥接标签及 D 盘目录匹配后才回 200。 |

桥接认证失败为 401，路径或来源不符为 403/404，请求不支持为 405，参数不合规为 422，已失败或确认不明为 409，离线或确认超时为 503。原生手动下载入口用业务 `code` 和下载历史表示结果。在测试中成功是 `code=0` / `submitted`，失败是 `code=1` / `failed`。AVdb 的同一磁力重提可以有两条投递日志，迅雷始终只有一个桥接任务。

Windows 微应用使用公开 `xunlei.tasks.create/list/detail`，按任务指定 `opts.path` 并读取 `meta.opts.path`。`detail` 提供 `progress`、`meta.res.files`、任务及子文件状态。`tasks.update` 仅改标签，暂停或恢复需要在迅雷界面操作。官方有不可逆的 `tasks.delete`，本桥接未请求该权限，未暴露删除操作。上一轮原生宿主实测明确支持磁力 BT，本地 `.torrent` 路径未通过。 [迅雷任务 API](https://open.xunlei.com/doc/miniapp/task-api) · [迅雷微应用清单](https://open.xunlei.com/doc/miniapp/manifest) · [AVdb 下载工具](https://github.com/li-peifeng/AVdb-Only/wiki/设置-下载工具)

## 状态、重试与完成事件

`Data/tasks.sqlite` 使用 WAL。日常备份应使用 SQLite Backup API 或停桥接后复制数据库与当前日志文件组。存储桥接 ID（即桥接返回给 AVdb 的任务 ID）、唯一 infohash、真实迅雷任务 ID、路径、创建时间、最近观测、字节进度、状态与完成证明。现用 AVdb 日志不保存远端返回的 ID。

| 状态 | 含义 |
|---|---|
| `QUEUED` / `SUBMITTING` | 已持久化 / 已发给微应用。两者均不能返回投递成功。 |
| `ACCEPTED` | `ready` 或 `wait` 已确认，或宿主报 `done` 而文件仍待核验。 |
| `DOWNLOADING` / `PAUSED` | 宿主真实 `running` / `pause`。 |
| `COMPLETED` | `done`、选中文件 `done`、实际字节及文件名匹配、目录无未知残留、文件稳定、Windows 拒绝写入共享下读取且 SHA-512 匹配。允许宿主产生的精确 infohash 名 `.torrent` 旁文件。 |
| `FAILED` | 宿主明确 `error`、校验错误或确证尚未发给宿主时逾期。 |
| `UNKNOWN` | 已下发但无法确认、微应用失联、真实状态过期。保留原映射，只查证既有任务，不重新创建。 |
| `CANCELLED` | 预留状态，当前微应用官方查询字段没有稳定的取消信号，本轮不写入取消成功。 |

桥接受理等待上限 14 秒，心跳有效期 12 秒。微应用重新打开需配对，已有未知任务通过最近列表、标签或哈希和隔离路径恢复。桥接重启后之前仍在打开的页面可自动复连，已经核验的完成事件可脱离宿主读取。如果需要人工核查不明任务，先从迅雷列队和隔离目录确认。DB 回滚前备份，不要清除单条映射来盲目重发。

完成文件保留在其唯一 D 盘任务目录中，`Completed` 本轮未投放文件。Amane 后续可消费 `completion`，并在消费时复查文件、用 ID 去重，确认是受支持的视频后做硬链接。ISO 传输样片不适用于 Amane 及 Emby 媒体链路。本轮未做候选下载器的 Amane 实际自动整理。

## 网络与凭据

- AVdb 接口只绑定 Windows 的 WSL 专用网卡，实际只接受指定 Ubuntu `eth0` 来源。Docker NAT 后 Windows 看到 Linux guest IP，无法仅靠源 IP 区分同一 guest 的各容器，因此还必须验证独立 `Authorization` 和 `pan-auth`。本机回环起的 worker 端点不对 Docker 或局域网监听。
- 微应用通过清单限定目的地到本机 `/worker/*`。配对应答使用单独高熵 worker token，仅在页面内存。Windows 的长期凭据以当前用户 DPAPI 加密，样例代码和普通日志均无凭据。AVdb 测试配置通过独立数据库保存自己使用的授权头。无全局代理、防火墙、路由或公网改动。
- 文件路由接受固定目录 ID。微应用的实际保存路径由桥接生成，沿 D 盘隔离根目录下发。无通用转发、任意读文件或命令执行接口。

## 验收记录

| 项目 | 结果 |
|---|---|
| 现用镜像、专用网络、数据备份 | 隔离容器使用现行镜像，独立 D 盘数据库，目录浏览返回预期 ID。生产 SQLite 备份 `quick_check=ok`，原 Compose 与备份 SHA-256 一致。 |
| 官方宿主配对与实际投递 | 用户加载微应用，本机短期配对成功。真实 AVdb 手动下载入口用时 1.87 秒回 `任务已提交`，桥接确认迅雷 ID `316723644`。 |
| 实际进度与结果 | 观察从 `DOWNLOADING` 的 0 字节到迅雷 `done` 的 794,820,608 字节，未采集到连续速度曲线。完成记录 SHA-512 与 Debian 官方相符。 |
| 重复及无效 | 原样重提仍只有一个桥接 ID 和迅雷 ID。无效磁力在隔离 AVdb 显示失败。 |
| 真实重启和掉线 | 桥接重启保留任务且原页面自动重连，完成校验成功。关闭微应用后 `online=false`，已核验结果仍可查询。隔离 AVdb 重启后仍看到目录与 `failed/submitted/submitted` 记录。 |
| 自动化回归 | 8 项通过，覆盖认证和 Host 范围、一次性配对、离线不入队、无效输入、等待真实列表、重复输入和真实字节、创建结果不明、恢复和宿主失败。 |
| 待验 | 未在下载中关闭真实迅雷进程，也未退出用户账号。真实下载中断、宿主重新启动后的续传、多文件下载、实际媒体入库和生产切换待验。宿主退出时桥接不再有实时监控能力，不能替宿主继续下载。 |

原始记录位于 `D:\AVBD-DownloaderLab\XunleiBridge\Logs`。收尾时关闭了隔离 AVdb 和桥接，三个实验端口均未监听，Ubuntu 恢复到测试前的停止状态，ToDesk 进程仍在。保留样片、完工记录、独立数据库及备份。 [Debian 校验说明](https://www.debian.org/CD/verify)

## 控制中心后续方案

维持 AVBD 1.0.2。待一部授权视频完成真实下载、桥接完成事件去重、Amane 硬链接和 Emby 测试库验收，再给 A 增加可选的桥接启动与停止状态。A 关闭仅停止它管理的桥接，发现迅雷任务运行或状态不明应提示，B 独立。迅雷由用户启动时控制中心不负责结束该进程。先独立验收和确认，再升级控制中心。
