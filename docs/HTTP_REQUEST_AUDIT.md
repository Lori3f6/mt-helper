# Web 服务外部请求审计

审计范围是 `webapp/`。网页服务中的 qBittorrent 和 M-Team 请求都经过 `UrlSession`。项目中的 Telegram、旧版刷流脚本和独立 qBittorrent 脚本仍使用各自的请求代码，不属于网页服务的后台周期。

## 已发现并处理的问题

### 请求间隔有多个控制点

原来的请求间隔来自三处：

1. `MTeamsDriver` 的类级两秒间隔。
2. 刷流在读取详情和生成下载链接前的随机等待。
3. 刷魔 `_api_call` 在高层调用之间的随机等待。

这三处无法准确表示一次真实请求的间隔。刷流和刷魔还运行在不同线程，两个客户端之间只有两秒级的共享控制。

现在由 `MTeamsDriver.request_slot()` 统一控制。它同时完成以下工作：

- 使用通用设置中的最小和最大请求间隔。
- 保留两秒的最低间隔。
- 在真实网络请求期间持有共享锁，刷流和刷魔不会并发访问 M-Team。
- RSS、API JSON、种子文件下载都使用同一套控制。

刷流和刷魔原有的额外等待已经删除。当前设置文件中的通用间隔为 5 到 10 秒，运行时所有 M-Team 请求都按这个范围排队。

### 频率错误没有触发冷却

M-Team 以 HTTP 200 返回 `请求过于频繁` 或 `請求過於頻繁` 时，旧代码只抛出错误，不会进入冷却状态，下一次周期还会继续请求。

现在这些消息会触发 900 秒的全局 M-Team 冷却。冷却期间不会发送新的 M-Team 请求，刷流、刷魔和网页测试都会收到冷却提示。

### 请求缺少统一审计日志

`UrlSession.request()` 和 `request_bytes()` 现在每次真实网络尝试都会记录一行日志。日志包含：

- HTTP 方法。
- 去掉查询参数和片段后的 URL。
- 固定的接口名称。
- 调用范围，例如 `brush.cycle:123`。
- 尝试次数、HTTP 状态和耗时。

日志不记录 API key、密码、请求体和下载链接中的查询参数。GET、HEAD、OPTIONS 的连接错误会重试一次，因此一次高层调用最多对应两条实际请求日志。M-Team API 的只读 POST 请求在 TLS、连接重置和超时错误下也会重试一次，重试等待时间不小于通用最小请求间隔。qBittorrent 的 POST 请求不自动重试。

通用设置的“调试日志”会按域名控制逐请求日志。域名只取 URL 的 hostname，不包含端口、路径、查询参数和片段。新域名首次出现时默认开启，开关保存在 `data/http_log_domains.json`。关闭某个域名只隐藏该域名的 `http_request` 行，`http_scope_summary` 仍统计实际请求。

刷流周期、刷流优惠复查、刷魔网站快照和刷魔候选刷新结束时，还会输出汇总，例如：

```text
http_request method=POST url=https://example/api/torrent/detail operation=mteam:api/torrent/detail scope=brush.cycle:123 attempt=1 status=200 elapsed_ms=184
http_scope_summary scope=brush.cycle:123 total=8 breakdown=mteam:api/torrent/detail=3,mteam:rss=1,mteam:torrent_file=2,qbit:torrents/info=1,qbit:sync/maindata=1
```

## 刷流周期的调用逻辑

下面的 `D` 表示通过 RSS 本地过滤后，实际进入详情读取的种子数。`A` 表示进入下载流程的候选数。`A` 不一定等于最终新增数，因为 qBittorrent 添加可能失败。

### M-Team 请求

| 步骤 | 接口 | 次数 |
| --- | --- | ---: |
| 读取 RSS | `mteam:rss` | 1 |
| 读取候选详情 | `api/torrent/detail` | `D` |
| 生成种子下载链接 | `api/torrent/genDlToken` | `A` |
| 下载种子文件 | `mteam:torrent_file` | `A` |

一次主刷流周期的 M-Team 请求数为：

```text
1 + D + 2A
```

详情请求只发生在这些条件通过之后：种子不在冷却记录中、数据库没有追踪记录、发布时间符合设置、RSS 大小符合设置、空间预算允许读取详情。详情接口返回后还会再次检查实际大小、优惠、免费剩余时间、下载人数与做种人数比例和空间预算。

### qBittorrent 请求

主周期通常包含：

1. `app/version`，连接测试失败时还会增加 `auth/login` 和一次 `app/version`。
2. 一次 `torrents/info`。
3. 一次 `sync/maindata`。
4. 每个下载尝试一次 `torrents/add`。
5. 每个新增任务轮询 `torrents/info`，最多 8 次，任务及时出现时少于 8 次。

刷流保种检查独立运行，每分钟读取 qBittorrent 连接状态和任务列表，不访问 M-Team。磁盘淘汰、分类迁移和删除操作只访问 qBittorrent。

### 优惠复查

刷流线程每 30 分钟检查一批需要更新优惠状态的追踪任务，每批最多 15 个。每个任务调用一次 `api/torrent/detail`。这批请求使用单独的日志范围 `brush.discount_refresh`，不计入某个主刷流周期的汇总。

因此，某段时间内 `api/torrent/detail` 的总请求量还包括：

```text
刷流主周期的 D
+ 优惠复查的 R，0 <= R <= 15
+ 刷魔候选详情请求
+ 用户手动预览或添加时的详情复核
+ 网页普通添加任务时的详情读取
```

## 刷魔请求逻辑

### 网站快照

一次网站快照依次调用：

1. `api/tracker/mybonus` 一次。
2. `api/member/profile` 一次，用于取得用户 ID。
3. `api/member/getUserTorrentList` 每个分页一次。

如果用户种子列表有 `N` 页，快照请求数为：

```text
2 + N
```

`getUserTorrentList` 当前发送的字段是：

```text
pageNumber: 当前页，从 1 开始
pageSize: 200
userid: profile 返回的用户 ID
type: SEEDING
```

同一个 `MTeamsDriver` 实例内，profile 只读取一次。接口返回参数错误时，当前快照会记录为部分成功，下一次网站快照到期后会再次尝试。

### 候选刷新

候选刷新会按设置读取免费和 2X 免费种子：

- 只允许免费时，基础搜索为 1 次。
- 允许 2X 免费时，基础搜索为 2 次。
- `_2X_FREE` 被站点拒绝时，会再用 `FREE_2X` 重试 1 次。
- 历史候选页到期时，每个优惠档位最多增加 1 次搜索。
- 详情最多读取 `magic_max_details_per_cycle` 个，当前设置为 5。

设 `C` 为基础搜索次数，`F` 为优惠名称兼容重试次数，`H` 为历史页搜索次数，`E` 为详情次数，则候选刷新请求数为：

```text
C + F + H + E
```

当前设置下，正常情况下 `C=2`、`E<=5`，没有历史页和兼容重试时最多 7 次。若两项历史页都触发且站点拒绝 `_2X_FREE`，最多为 10 次。

刷魔每 60 秒检查一次调度状态。网站快照和候选刷新默认每 300 秒到期。两个后台线程共享 M-Team 请求槽，因此到期时间相同也会逐个等待。

### 刷魔新增和手动操作

- 自动新增使用候选刷新已经读取的详情，每个新增尝试调用一次 `api/torrent/genDlToken`，不再重复读取详情。
- 手动预览需要读取一次详情。
- 用户确认后，添加接口会重新读取一次详情并校验 qBittorrent 状态和容量指纹。这是确认阶段的状态复核，不是后台周期调用。
- 普通网页添加任务会读取一次详情，再调用一次 `api/torrent/genDlToken`。

## 网页自动刷新产生的请求

任务列表每 3 秒刷新一次，只访问 qBittorrent。刷流状态、刷魔状态和日志读取 SQLite 或内存状态。

账号信息和新手考核每 3 分钟刷新一次：

- 账号信息：`api/member/profile` 一次，`api/tracker/myPeerStatus` 一次。
- 新手考核：`api/examine/getMyActiveList` 一次。

页面首次加载也会执行一次这组请求。

## 当前运行配置下的频率边界

本次审计读取 `data/web_settings.json` 得到：

| 设置 | 值 |
| --- | ---: |
| 刷流周期 | 240 秒 |
| M-Team 通用最小间隔 | 5 秒 |
| M-Team 通用最大间隔 | 10 秒 |
| 刷魔网站快照间隔 | 300 秒 |
| 刷魔候选刷新间隔 | 300 秒 |
| 刷魔每轮详情上限 | 5 |
| 允许 2X 免费 | 是 |

5 到 10 秒是连续 M-Team 请求开始之间的间隔，不能直接由它推导周期总时长。若一个刷流周期读取很多详情，周期会变长；下一轮会在本轮结束后再等待 240 秒。

旧版本没有保存逐请求日志，因此无法从历史数据库恢复之前每轮的实际 HTTP 用量。更新后的服务会用 `http_scope_summary` 输出实际数量，可以按 `scope=brush.cycle:<run_id>` 统计某一轮。

## 复查结论

当前 webapp 中没有发现绕过驱动访问 M-Team 的生产调用。刷流的两个直接 `session` 兼容分支只在传入测试替身不具备标准驱动方法时使用，标准 `MTeamsDriver` 路径不会进入这两个分支。

需要继续观察的项目是优惠复查、刷魔候选详情和网页账号刷新。它们都是已有功能，但都可能与刷流主周期访问同一个 M-Team 站点。现在它们已经共享请求槽，并且各自有日志范围，可以按日志确认是否仍接近站点限制。

## 独立旧入口

`start_brush.sh` 启动的是 `mteam/brush.py`，不是网页服务。这个脚本使用 `requests`，默认 API 间隔为 1.5 到 3.5 秒，调用记录不会出现在 `webapp.http` 日志中，也不会使用网页服务的共享请求槽。

如果旧脚本与网页服务同时运行，旧脚本的请求会计入同一个 M-Team 账号的站点频率，但网页服务无法统计它。排查频率限制时，应先确认只有一个刷流入口在运行。
