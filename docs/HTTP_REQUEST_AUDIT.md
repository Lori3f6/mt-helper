# HTTP 请求、重试与审计

0.4.0 的 `drivers/http.py` 统一处理文本与二进制请求；`http_cancel.py` 负责连接和读响应取消；`http_audit.py` 负责实际请求计数与域名日志设置。

## 重试的责任

| 调用 | 规则 |
| --- | --- |
| GET / HEAD / OPTIONS | 遇到瞬时连接、TLS、超时等传输失败，最多额外重试 1 次；证书验证失败不重试。 |
| POST 等写请求 | 默认不重试，防止添加、删除等副作用重复执行。明确只读且安全的调用可显式指定 `retry_transient=True`。 |
| 账号信息 | 应用层首次失败后最多重试 3 次；完成所有尝试后才记录失败通知。 |
| RSS 候选详情 | 应用层最多重试 3 次，仍失败则跳过并在周期结果中汇总。 |

M-Team 的 POST 默认不在传输层重试，避免与账号及 RSS 重试叠加。中文“请求过于频繁”“請求過於頻繁”和受支持的英文限流信息均触发 M-Team 冷却；该冷却不影响 qBittorrent。

## 日志

服务入口将日志级别设为 INFO。每次真实网络尝试记录 `http_request`，包含 scope、方法、域名、固定操作名、状态和秒数。不会记录完整 URL、路径、查询参数、请求体或认证头；Bark 的 key 可能位于路径中，因此路径也不进入审计日志。

刷流周期、优惠复查、刷魔网站快照和候选刷新使用独立 scope，退出时记录 `http_scope_summary`，包含实际尝试总数、失败次数和耗时。数据库或缓存命中不增加网络计数。

域名开关位于设置文件同目录的 `http_domains.json`，新域名默认开启。`HttpDomainRegistry.update()` 支持修改；目前没有网页开关。关闭域名只隐藏逐请求日志，不影响 scope 计数。持久化失败不会中断已完成的网络操作。

```text
http_request scope=brush.cycle method=POST domain=api.example operation=mteam:api/torrent/detail status=200 elapsed=0.184
http_scope_summary scope=brush.cycle total=8 failed=0 elapsed=12.342
```

## 调用来源

- 刷流：RSS、通过本地条件的候选详情、下载 token 和种子文件；已管理或命中不合格缓存的候选跳过详情。
- 优惠复查：独立周期分批读取已管理种子的详情。
- 刷魔：网站魔力快照、用户做种列表、候选搜索/详情、需要时生成下载 token。
- 网页：任务页轮询 qBittorrent（短期缓存复用），账号由后台刷新并优先返回缓存；状态与通知通过 SSE 从内存和 SQLite 读取。
- 手动操作：在用户请求时重新核对必要信息，避免以过期数据执行添加或替换。

实际请求量以日志为准，受候选数量、分页、缓存、失败重试和手动操作影响。独立 Telegram/RSS/运维脚本使用各自的网络层，不计入此日志；旧刷流脚本已停用。
