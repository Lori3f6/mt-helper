
# 刷魔功能实现方案与公式审计

## 1. 文档用途

本文记录当前 M-Team 刷魔功能的计算依据、接口证据、数字参数、候选选择策略、数据库设计、后台调度、页面结构和验收条件，供实现和审计。

当前代码已经实现 M-Team 刷魔的快照读取、公式估算、候选缓存、qBittorrent 添加、目标暂停和恢复、未完成任务清理、空间限制、SQLite 对账和网页看板。本文中的“计划”保留设计决策和验收数字；实现状态以代码和测试为准。

本文中的站点规则、实时观测值和本项目设计参数分开记录。截图或接口直接给出的数值属于站点依据；停止余量、缓存时长、批次上限和冷却时长属于本项目的初始设计值，必须通过只读运行和测试调整。

本次修订采纳 audit_1.md 中关于候选可达性、目标语义、状态机、API 请求和 qBittorrent 对账的有效意见。audit_1.md 中把“密度优先”作为原方案前提的判断与原方案排序顺序不一致，因此本实现保留最小种子大小设置，不额外强制 1 GB 门槛，并按绝对贡献优先选择候选。

已确认的范围如下：

- 当前站点是 M-Team，当前 BT 客户端是 qBittorrent。驱动接口为后续站点和 BT 客户端保留扩展点，但本次功能只注册这两个驱动。
- 刷魔任务和刷流任务共用 qBittorrent 总任务数上限、qBittorrent 所在磁盘的物理剩余空间下限、保存路径、种子文件目录和 M-Team 请求间隔。
- 刷魔和刷流的逻辑任务空间上限分别保存。刷魔使用 magic.max_space_gb，刷流使用 brush.max_space_gb；这两个值不合并。
- qBittorrent 总任务数上限统计全部任务，包括用户手动添加的任务。
- 自动暂停、迁移、删除只作用于 SQLite 中明确标记为本项目自动添加的任务。
- 用户手动添加的 M-Team 任务不纳入本项目的自动管理范围，但网站返回的实际做种数据会参与魔力值判断。
- 刷魔任务优先使用 M-Team 返回的免费种子。
- 刷魔目标滑条范围为 0 到 45，步长为 1，默认值为 42。
- 网站返回的魔力值结果是目标判断依据，本地公式只用于候选排序、目标预估和差异分析。
- 刷魔不使用刷流的上传增量、上传人数/做种人数比例和最低保种时间删除条件。
- 运行时设置文件 tmp/web_settings.json 属于测试运行数据，不在本计划或后续清理操作中删除。

## 2. 截图公式核对结论

截图中的每小时基础魔力值由中间变量 A 和基础值 B 组成：

```text
A = Σ_i [(1 - 10^(-Ti/T0)) × Si × (1 + √2 × 10^(-(Ni-1)/(N0-1)))]
B = B0 × (2/π) × arctan(A/L)
```

截图给出的常量如下：

| 符号 | 含义 | 数值或单位 |
| --- | --- | --- |
| Ti | 第 i 个种子从发布到当前的做种时间 | 周 |
| T0 | 做种时间参数 | 4 周 |
| Si | 第 i 个种子的大小 | GB |
| Ni | 第 i 个种子当前做种者数量 | 人 |
| N0 | 做种人数参数 | 7 |
| A | 中间变量 | 对全部种子贡献求和 |
| B | 每小时基础魔力值 | 魔力值/小时 |
| B0 | 每小时基础魔力值上限 | 50 |
| L | 反正切函数的尺度参数 | 300 |

结论是：截图中的主公式和常量与当前 M-Team 接口返回的计算参数一致。指数中的负号必须保留，做种人数增加时人数因子逐步接近 1，而不是随做种人数增加。

### 2.1 接口字段对应关系

本项目读取的 /tracker/mybonus 返回了以下字段：

| 截图符号或项目 | 接口字段 | 实时样例 | 核对结果 |
| --- | --- | ---: | --- |
| T0 | tzeroBonus | 4 | 一致 |
| N0 | nzeroBonus | 7 | 一致 |
| B0 | bzeroBonus | 50 | 一致 |
| L | lbonus | 300 | 一致 |
| A | a | 93.04233160198471 | 接口返回的中间变量 |
| 网站做种数 | count | 20 | 接口返回的做种数 |
| 每个做种任务奖励 | perseedingBonus | 0.1 | 与截图一致 |
| 网站最终每小时值 | finalBs | 11.573 | 接口返回结果 |
| 做种数奖励上限 | 截图规则 | 50 个 | 当前计划原文遗漏，必须补上 |
| 捐赠加成 | donortimesBonus | 2.0 | 账号状态字段 |
| 持续做种数量 | h24Count | 0 | 接口返回结果 |
| 持续做种加成 | h24UpBs | 0.0 | 接口返回结果 |
| 二级验证加成 | tfaBs | 0.0 | 接口返回结果 |

截图中的做种数奖励应写成：

```text
B_count = 0.1 × min(max(count, 0), 50)
```

实时样例的 count 为 20，未达到上限。按实时返回的 a 和 count 重算：

```text
B_formula
= 50 × 2 / π × arctan(93.04233160198471 / 300)
= 9.572673228756068

B_count
= 0.1 × 20
= 2

B_formula + B_count
= 11.572673228756068

四舍五入到三位小数
= 11.573
```

接口的 finalBs 为 11.573，验证了以下两项：

1. 截图主公式计算出的基础值为 9.572673228756068。
2. 做种数奖励 0.1 × min(count, 50) 加入后，结果为 11.573。

当 count 大于 50 时，本地展示和目标估算必须使用 50 作为做种数奖励计数上限，网站 finalBs 仍是最终判断依据。

formulaParams.caGb、allBonus 等字段是网站内部计算过程中的其它中间值，不能因为名称相似就直接当作截图中的 A 或账号累计余额。实现应保存原始字段，页面明确标注每个字段的含义。

参考资料：

- [M-Team Swagger UI](https://test2.m-team.cc/api/swagger-ui/index.html)
- [M-Team 官方魔力值相关公告](https://t.me/s/M_Team?before=414)
- [PT 站点魔力计算器实现参考](https://greasyfork.org/zh-CN/scripts/581350-pt%E7%AB%99%E7%82%B9%E9%AD%94%E5%8A%9B%E8%AE%A1%E7%AE%97%E5%99%A8/code)

## 3. 必须区分的数值

### 3.1 每小时魔力值和累计魔力值

formulaParams.finalBs 是网站计算的最终每小时值，不是账号累计魔力值余额。它至少可能包含公式基础值和做种数奖励，等级、持续做种和二级验证等额外项目是否已经包含在该字段中，应以同一响应中的字段和增量测试确认。

账号资料中的 memberCount.bonus 是累计余额。实时读取到的样例为 75.8，不能拿它和 finalBs = 11.573 直接比较。

页面应分别显示：

| 页面字段 | 数据来源 | 用途 |
| --- | --- | --- |
| 当前每小时魔力值 | /tracker/mybonus 的 formulaParams.finalBs | 判断是否达到刷魔目标 |
| 公式中间值 A | /tracker/mybonus 的 formulaParams.a | 判断距离目标还差多少贡献值 |
| 累计魔力值 | /member/profile 的 memberCount.bonus | 账号信息展示 |
| 网站做种数 | /tracker/mybonus 的 formulaParams.count | 显示网站实际计数 |
| qBittorrent 任务总数 | qBittorrent torrents/info | 判断本地任务资源上限 |
| 本项目自动任务数 | SQLite 与 qBittorrent 对账 | 判断本项目管理范围 |

### 3.2 qBittorrent 总任务数和网站做种数

qBittorrent 总任务数包括本项目任务和用户手动添加的任务，决定本地任务数量上限。

M-Team 的 formulaParams.count 是网站参与魔力值计算的做种数。实时样例中 qBittorrent 任务总数为 54，网站做种数为 20，两者不是同一个计数器。网站做种数奖励使用 50 个上限。

新增刷魔任务前，必须同时读取：

```text
qbt_total_tasks = qBittorrent 当前任务总数
site_seed_count = M-Team formulaParams.count
qbt_free_space_bytes = qBittorrent 当前物理剩余空间
magic_used_bytes = SQLite 中仍在 qBittorrent 的刷魔任务种子总大小
```

新增条件为：

```text
qbt_total_tasks < common.max_total_tasks
qbt_free_space_bytes - candidate_size_bytes >= common.min_free_space_bytes
magic_used_bytes + candidate_size_bytes <= magic.max_space_bytes
fresh_site_snapshot = true
magic_controller_state = FILLING
```

site_final_bs 的阈值判断由第 13.2 节状态机统一处理，不能在这里再增加一个独立的 site_final_bs 条件。B_count 只用于公式目标估算，不能作为新增许可条件。

magic.max_space_gb 为 0 时不启用刷魔逻辑空间上限。common.min_free_space_gb 是 qBittorrent 所在磁盘的物理安全下限，magic.max_space_gb 不包含用户手动任务的大小；物理空间检查仍然包含用户任务的实际占用。

用户手动添加的任务不由本项目自动管理，但它们如果出现在网站做种数据中，网站返回的 A 和 finalBs 会反映其实际贡献。因此刷魔程序以网站最终值为控制依据，只补足当前网站值距离目标的差额，不把人工任务写入本项目自动任务集合。

## 4. 本地公式的数值定义

### 4.1 做种时间 Ti

网站公式的时间单位是周。实现时使用网站发布时间，不使用 qBittorrent 本地加入时间：

```text
seconds_per_week = 7 × 24 × 60 × 60 = 604800
Ti = max(0, now_utc - createdDate_utc).total_seconds() / 604800
```

时间字段按 ISO 8601 解析并统一为 UTC。字段缺失或无法解析时，该种子不能进入自动候选，必须记录解析错误和原始字段。

### 4.2 时间衰减因子

```text
time_factor(Ti) = 1 - 10^(-Ti/4)
```

常量查表，数值保留六位小数：

| Ti，周 | time_factor(Ti) |
| ---: | ---: |
| 0 | 0.000000 |
| 1 | 0.437659 |
| 2 | 0.683772 |
| 4 | 0.900000 |
| 8 | 0.990000 |
| 12 | 0.999000 |
| 24 | 0.999999 |
| 趋近无穷 | 1.000000 |

4 周时已经达到 0.9，8 周时达到 0.99，继续等待的边际时间收益迅速降低。

### 4.3 种子大小 Si

接口可能返回字节数或带单位的大小字段。内部统一保存整数 size_bytes，计算时使用：

```text
bytes_per_gib = 1024^3 = 1073741824
Si = size_bytes / 1073741824
```

截图公式写作 GB。实现同时保存原始字节数和换算后的 Si，审计日志也同时输出两者，避免十进制 GB 和二进制 GiB 混用。

0.01 GiB 等于 10737418 字节，约为 10.737 MB，不等于截图规则中的 10 MB。magic.min_torrent_size_gb 只是候选资源过滤的初始值；持续在线做种奖励的资格门槛应单独保存为站点规则边界，不能用 0.01 GiB 代替。

### 4.4 做种人数因子

截图中的人数因子为：

```text
seed_factor(Ni) = 1 + √2 × 10^(-(Ni - 1) / (N0 - 1))
N0 = 7
```

因此：

```text
N_observed = max(0, int(Ni))
N_eff = max(1, N_observed)
seed_factor(Ni) = 1 + √2 × 10^(-(N_eff - 1) / 6)
```

Ni = 0 时按 N_eff = 1 处理，避免统计值为 0 时产生异常。这个 max(1, Ni) 是本地计算的输入保护，最终仍以网站返回的 A 和 finalBs 为准。

对于待添加的新种子，搜索结果中的做种人数是否已经包含当前用户必须先用已知任务对账确认。只有在确认搜索结果不包含当前用户时，才使用：

```text
N_predicted_for_new_torrent = max(1, N_observed + 1)
```

如果字段语义不明，候选使用加 1 的保守估计，并在数据库保存估计方式；不能把加 1 固定写成站点公式。

人数因子查表如下，数值保留六位小数：

| N_eff | 10^(-(N_eff-1)/6) | seed_factor |
| ---: | ---: | ---: |
| 1 | 1.000000 | 2.414214 |
| 2 | 0.681292 | 1.963492 |
| 3 | 0.464159 | 1.656420 |
| 4 | 0.316228 | 1.447214 |
| 5 | 0.215443 | 1.304683 |
| 7 | 0.100000 | 1.141421 |
| 10 | 0.031623 | 1.044721 |
| 20 | 0.000681 | 1.000963 |
| 50 | 0.000000 | 1.000000 |
| 100 | 0.000000 | 1.000000 |

因此，公式不是“做种人数越多收益越高”。在截图公式中，做种人数越少时人数因子越高；实际候选仍需结合下载人数、免费状态和网站返回统计，不能只看人数因子。

### 4.5 单个种子的本地贡献值

```text
a_i = time_factor(Ti) × Si × seed_factor(Ni)
A_local = Σ_i a_i
```

本地 A_local 用于：

- 对候选免费种子排序。
- 估算新增任务距离目标的贡献。
- 显示候选选择原因。
- 对接口返回的 formulaParams.a 做差异监测。

本地 A_local 不替换接口 formulaParams.a，也不作为自动删除现有任务的唯一依据。

## 5. 目标值和反推表

刷魔目标定义为网站最终每小时值 target_final_b，不是累计余额。由于做种数奖励和其它加成可能随账号状态变化，网站 finalBs 是停止和恢复的控制值。

截图主公式对应的是公式基础值 B_formula：

```text
B_formula = 50 × 2/π × arctan(A / 300)
```

做种数奖励使用：

```text
B_count = 0.1 × min(max(site_seed_count, 0), 50)
```

候选阶段可以先估算：

```text
B_formula_target_estimate = max(0, target_final_b - B_count - confirmed_additive_bonus)
A_target_estimate = 300 × tan(π × B_formula_target_estimate / (2 × 50))
```

confirmed_additive_bonus 只允许使用已经通过接口字段或增量测试确认的加成。未确认的等级、持续做种和二级验证叠加方式不能直接从目标中扣除。实际控制仍使用新的 site_final_bs 快照。

因为反正切函数在 A 增大时趋近 π/2，公式基础值 B_formula 只能无限接近 50，不能用有限的 A 达到 50。因此目标上限设为 45。

例如目标最终值为 42 时：

- 当前网站做种数为 20，做种数奖励为 2，若没有其它已确认加成，公式目标估算为 40，A_target_estimate 为 923.305。
- 当前网站做种数达到 50，做种数奖励为 5，若没有其它已确认加成，公式目标估算为 37，A_target_estimate 为 693.259。
- 如果用户明确要求目标是公式基础值 42，则 A=1168.423，但页面必须把它标为公式目标，不能同时拿 finalBs 当作相同目标。

### 5.1 目标 B 到所需 A 查表

| 公式目标 B_formula | 所需 A，约值 |
| ---: | ---: |
| 0 | 0.000 |
| 10 | 97.476 |
| 20 | 217.963 |
| 25 | 300.000 |
| 30 | 412.915 |
| 35 | 588.783 |
| 40 | 923.305 |
| 41 | 1032.607 |
| 42 | 1168.423 |
| 43 | 1342.123 |
| 44 | 1572.655 |
| 45 | 1894.125 |

### 5.2 A 到基础 B 查表

| A | B_formula，约值 |
| ---: | ---: |
| 0 | 0.000 |
| 100 | 10.242 |
| 300 | 25.000 |
| 900 | 39.758 |
| 923.305 | 40.000 |
| 1168.423 | 42.000 |
| 1894.125 | 45.000 |

### 5.3 边际收益

基础公式的导数为：

```text
dB/dA = 2 × B0 / (π × L × (1 + (A/L)^2))
       = 100 / (300π × (1 + (A/300)^2))
```

数值参考：

| A | dB/dA，约值 | 对应含义 |
| ---: | ---: | --- |
| 0 | 0.106103 | 初始阶段每增加 1 点 A 的收益最高 |
| 100 | 0.095493 | 仍处于曲线前段 |
| 300 | 0.053052 | 基础值为 25 |
| 900 | 0.010610 | 约为 A=0 时的十分之一 |
| 923.305 | 0.010132 | 目标 40 附近 |
| 1168.423 | 0.006562 | 目标 42 附近 |
| 1894.125 | 0.002597 | 目标 45 附近 |

因此默认目标 42 比目标 45 更节省磁盘资源。目标滑条允许用户选择更低值，后台按用户目标计算。

## 6. 网站额外奖励

截图还列出官方种子奖励、捐赠奖励、等级奖励、持续在线做种奖励和二级验证加成。

接口返回了 finalBs、userClassBs、h24UpBs、tfaBs 等字段。截图没有给出所有额外奖励的完整叠加顺序，因此本项目不复制一套可能与网站不一致的最终结算逻辑：

- 目标判断使用网站 formulaParams.finalBs。
- 页面分别显示网站返回的各项字段。
- 本地公式只计算基础公式、做种数奖励和候选预估。
- 站点字段缺失时不自动新增任务。

### 6.1 等级奖励查表

以下内容按用户截图转录，最终页面名称和比例以站点接口返回为准：

| 等级 | 加成 |
| --- | ---: |
| 小卒 | 0% |
| 捕头 | 1% |
| 知县 | 2% |
| 通判 | 3% |
| 知州 | 4% |
| 府丞 | 5% |
| 府尹 | 6% |
| 总督 | 7% |
| 大臣 | 8% |
| VIP | 20% |
| 职人 | 10% |
| 巡查 | 10% |
| 绝版 | 10% |
| 总管 | 10% |
| 维护开发员 | 0% |
| 站长 | 0% |
| 候选管理 | 10% |
| 波案管理 | 10% |
| 小组长 | 10% |
| 压制组 | 10% |
| Web | 10% |
| Bot | 1% |

截图中的“波案管理”名称按原图保留；如果接口返回正式名称，页面显示接口值。

### 6.2 持续在线做种奖励

截图给出的规则是：每连续做种超过 24 小时的 100 个种子，获得当前基本奖励的 2% 额外加成；单个种子大小小于 10 MB 不计算。

本地展示和候选解释可以使用：

```text
qualified_h24_count = count(
    seed_time > 24 hours
    and size >= site_rule_boundary
)
h24_bonus_rate = floor(qualified_h24_count / 100) × 0.02
```

截图没有明确站点内部使用十进制 MB 还是二进制 MiB。数据库保存原始字节数；实现以接口返回的 h24Count、h24UpBs 和 finalBs 为权威值，本地结果标记为估算值。

## 7. 候选种子策略

### 7.1 免费种子优先级

候选搜索使用 M-Team /torrent/search，优先请求：

1. FREE。
2. _2X_FREE，仅在用户打开“允许 2 倍免费”时请求。

候选记录必须保存 discount 和 discount_end_time。如果接口没有返回免费结束时间，不能假设免费永久有效；候选缓存到期后必须重新确认折扣状态。

通过 discount=FREE 查询历史页面时，实测仍能查到 2021 年发布的免费种子，说明历史免费候选确实存在。但是老种子的免费状态、做种人数和下载人数会变化，不能长期只缓存发布时间和大小。

### 7.2 候选评分

候选预计贡献值：

```text
candidate_a_i = time_factor(Ti) × Si × seed_factor(N_predicted_for_new_torrent)
density_i = candidate_a_i / max(Si, ε)
```

密度只作为单位磁盘收益指标，不能作为唯一排序键。候选选择必须同时满足任务数量和磁盘约束，并尽量以最少资源达到 A 缺口：

```text
remaining_slots = max(0, common.max_total_tasks - qbt_total_tasks)
remaining_physical_space = max(0, qbt_free_space_bytes - common.min_free_space_bytes)
remaining_magic_space = max(0, magic.max_space_bytes - magic_used_bytes)

选择集合 C，使：
sum(candidate_a_i for i in C) >= estimated_a_gap
len(C) <= remaining_slots
sum(size_bytes_i for i in C) <= remaining_physical_space
sum(size_bytes_i for i in C) <= remaining_magic_space
```

实现初期可以使用带约束的贪心算法，并在选择结束后检查可达性。长期实现应以“达到估算缺口时总占用空间最小”为主目标，以“任务数最少”为次目标，再以免费剩余时间和候选稳定性排序。若候选集合在任务数或磁盘约束下无法达到估算缺口，页面显示“当前资源不足以达到目标”，不能用大量微型种子填满任务上限。

候选过滤条件：

- 当前折扣为 FREE，或用户允许的 _2X_FREE。
- 文件大小在刷魔最小值和最大值之间。
- M-Team 种子 ID 不在现有自动任务中。
- 不在本轮失败冷却列表中。
- 时间字段、大小字段和做种人数可解析。
- 每次选择前重新检查 qBittorrent 总任务数和磁盘空间。

候选排序和选择顺序：

1. 排除不能满足剩余任务数、物理空间和刷魔逻辑空间预算的候选。
2. 优先选择 candidate_a_i 较高的候选，避免小种子占满任务名额后仍无法达到目标。
3. 预计绝对贡献相近时，再比较 density_i。
4. 收益相近时，优先选择免费剩余时间更长的候选。
5. 最后以文件大小和 M-Team ID 稳定排序。

当前代码使用带每轮新增上限的贪心选择，不承诺求出全局最小空间组合。候选不足时先添加已选候选，下一次 M-Team 快照再重新评估。5% 密度差异不作为硬性过滤条件。

### 7.3 是否应大量选择很老的小种子

不建议只选择很多很老的小种子：

- 做种时间达到 4 周后，时间因子已经是 0.9，继续等待的收益变小。
- 小于 10 MB 的种子不计入截图所述的持续在线做种奖励。
- 做种人数、下载人数和免费状态会变化，单看发布时间不能保证实际收益。
- 种子数量增加会消耗 qBittorrent 任务名额、连接资源和 API 对账成本。

更合适的策略是先过滤站点规则要求的最小文件大小，再按资源约束选择能够覆盖 A 缺口的候选。小文件只在绝对收益和可达性接近时优先；如果大文件能显著减少任务数量并使目标可达，则允许选择大文件，但始终受磁盘上限和总任务数上限约束。

## 8. 搜索参数和请求预算

推荐的免费候选搜索请求：

```json
{
  "mode": "all",
  "keyword": "",
  "categories": [],
  "pageNumber": 1,
  "pageSize": 200,
  "discount": "FREE",
  "sortField": "CREATED_DATE",
  "sortDirection": "DESC"
}
```

pageSize 的接口上限为 200。站点搜索结果总数可能显示为 10000 的上限，因此完整遍历至少需要：

```text
ceil(10000 / 200) = 50 页
```

不能只固定读取 CREATED_DATE DESC 的第 1 页，因为最新种子的 Ti 接近 0，时间因子很低。建议采用两级候选池：

- 每个 300 秒周期读取每种折扣的第 1 页，用于发现刚进入免费状态的种子。
- 每个 900 秒周期为每种折扣轮换读取一个历史页。历史页从 1、10、25、50 等页码中按 totalPages 截断后轮换；实际页数不足时回到第 1 页。

上述页码是初始采样点，不是站点规则。若接口返回 lastId 游标，应优先使用游标并保存游标位置。用户手动刷新候选时可以继续分页，但仍受请求间隔限制。

实测站点返回的 SEEDERS 排序可能不完全稳定，因此服务端必须根据详情中的做种人数、下载人数、大小、发布时间和折扣状态重新排序，不能直接使用响应顺序。

读取当前用户做种列表使用 M-Team 的 `UserTorrentSearch` 请求体：

```json
{
  "pageNumber": 1,
  "pageSize": 200,
  "userid": 账号资料中的 id,
  "type": "SEEDING"
}
```

账号资料由 `api/member/profile` 返回，用户编号取 `data.id`。做种列表的每条记录位于 `data.data[].torrent`，种子 ID、大小和发布时间分别取 `torrent.id`、`torrent.size`、`torrent.createdDate`，做种人数和下载人数取 `torrent.status.seeders` 与 `torrent.status.leechers`。

每轮刷魔默认预算：

| 项目 | 单轮上限 |
| --- | ---: |
| FREE 搜索 | 1 页 |
| _2X_FREE 搜索 | 1 页 |
| 搜索页大小 | 200 |
| 候选详情 | 5 个 |
| 新增任务 | 10 个 |
| 请求间隔 | 3 到 5 秒 |
| 候选缓存 | 900 秒 |
| 历史候选缓存 | 86400 秒 |

搜索列表返回的字段只有在经过原始响应验证后才能用于评分。当前客户端需要补充保存发布时间、免费结束时间和完整 status；在这些字段没有确认前，详情请求不能全部取消。推荐只对评分前 5 个候选请求详情，并对最终添加的任务再次确认详情和下载令牌。

## 9. 通用设置

以下设置从原刷流设置移动到“通用设置”，对刷流和刷魔共同生效：

| 设置键 | 默认值 | 单位或范围 | 用途 |
| --- | ---: | --- | --- |
| common.max_total_tasks | 500 | 个，正整数 | qBittorrent 全部任务总数上限 |
| common.min_free_space_gb | 80 | GB，非负数 | 低于该值时停止新增自动任务 |
| common.api_delay_min_seconds | 3 | 秒，非负数 | M-Team 请求最小间隔 |
| common.api_delay_max_seconds | 5 | 秒，且不小于最小值 | M-Team 请求最大间隔 |
| common.save_path | /downloads | 路径 | 自动任务保存目录 |
| common.torrent_dir | 现有项目目录 | 路径 | 种子文件缓存目录 |
| common.free_remaining_hours | 8 | 小时，非负数 | 未完成任务的免费剩余时间保护线 |
| common.incomplete_timeout_hours | 8 | 小时，或引用免费剩余时间 | 未完成任务最长时间 |
| common.stall_dl_timeout_minutes | 0 | 分钟，0 表示关闭 | 下载无有效进展时的删除超时 |
| common.stall_dl_cooldown_hours | 8 | 小时，0 表示关闭 | stallDL 删除后，同一 M-Team 种子再次收录前的冷却时间 |
| common.delete_unfinished_not_free | true | 开关 | 未完成任务失去免费优惠后删除 |
| common.log_retention_days | 30 | 天，0 表示不自动清除 | 刷流日志、刷魔快照、动作和指标的保留时间 |
| common.qbit_healthy_empty_confirmations | 3 | 次 | 健康空任务列表清理已有记录前的确认次数 |

“与免费剩余时间相同”应保存为引用关系，不复制数值。修改 common.free_remaining_hours 后，引用该设置的未完成任务超时会使用新值。

common.max_total_tasks 是新增的全部任务上限，不等同于现有的 brush_max_unfinished_downloads。迁移时应保留旧设置，新增设置默认取 500，并在代码中明确统计 torrents/info 返回的全部任务。common.min_free_space_gb 必须对应自动任务的实际保存路径；如果 qBittorrent 返回的是默认路径的空间值，不能直接用它保护另一块磁盘。

未完成任务的“与免费剩余时间相同”优先使用该任务保存的 free_end_at。任务在 free_end_at 前仍未完成时，按规则删除；free_end_at 缺失时才使用从 qBittorrent added_on 或本项目 added_at 起算的固定超时。候选筛选的“至少剩余 8 小时”与未完成任务的最终截止时间是两个不同条件。

## 10. 刷流设置

| 设置键 | 默认值 | 用途 |
| --- | ---: | --- |
| brush.enabled | true | 刷流后台开关 |
| brush.interval_seconds | 120 | 刷流候选刷新周期 |
| brush.category | 刷流 | 刷流任务分类 |
| brush.tags | 刷流 | 刷流任务标签 |
| brush.min_torrent_size_gb | 0.1 | 刷流候选最小大小 |
| brush.max_torrent_size_gb | 150 | 刷流候选最大大小 |
| brush.publish_before_hours | 24 | 刷流候选发布时间范围 |
| brush.selection_downloaders_to_seeders_ratio | 1 | 添加候选时的下载人数/做种人数最低比例 |
| brush.retention_downloaders_to_seeders_ratio | 0 | 完成任务后的下载人数/做种人数删除条件，0 表示关闭 |
| brush.retention_upload_gb_per_hour | 0 | 上传增量每小时低于该值时满足条件，0 表示关闭 |
| brush.retention_min_seed_hours | 0 | 做种时间不小于该值时满足条件，0 表示关闭 |
| brush.stall_dl_timeout_minutes | 0 | 刷流下载无进展超时，0 表示关闭 |
| brush.incomplete_timeout_hours | 8 | 刷流未完成任务超时，可引用通用免费剩余时间 |

刷流删除条件继续使用已经确认的删除前置条件。已启用的比例、上传增量和最小做种时间条件必须共同满足，才允许删除刷流任务。

完成任务的保种比例应使用独立的 brush.retention_downloaders_to_seeders_ratio，默认 0 表示关闭；不能把添加候选时的比例和完成后的删除比例共用一个设置键。现有代码已经分别使用 brush_downloaders_to_seeders_ratio 和 brush_retention_downloaders_to_seeders_ratio，迁移时必须保持语义。

刷魔不自动套用刷流专用保种删除条件。刷魔使用通用下载超时、stallDL、总任务数和磁盘策略；如果未来需要对刷魔增加保种条件，应在刷魔设置中单独提供。

## 11. 刷魔设置

| 设置键 | 默认值 | 单位或范围 | 用途 |
| --- | ---: | --- | --- |
| magic.enabled | false | 开关 | 刷魔后台开关 |
| magic.target_bonus | 42 | 0 到 45，步长 1；0 表示只观察 | 目标网站最终每小时值 |
| magic.category | 刷魔 | 文本 | 刷魔任务分类 |
| magic.tags | 刷魔 | 文本 | 刷魔任务标签 |
| magic.min_torrent_size_gb | 0.01 | GB | 刷魔候选最小大小，约为 10 MB 级别；不等同于持续做种奖励门槛 |
| magic.max_torrent_size_gb | 150 | GB | 刷魔候选最大大小 |
| magic.allow_2x_free | true | 开关 | 是否允许 _2X_FREE |
| magic.max_add_per_cycle | 10 | 个 | 每轮最多新增刷魔任务，0 表示本轮不新增 |
| magic.max_delete_per_cycle | 5 | 个 | 每轮最多删除或暂停刷魔任务，0 表示不限 |
| magic.max_details_per_cycle | 5 | 个 | 每轮最多读取候选详情 |
| magic.max_site_snapshot_age_seconds | 600 | 秒 | 超过该时间不允许新增 |
| magic.transient_failure_retry_seconds | 300 | 秒 | 临时网络或上游错误的最短重试时间 |
| magic.candidate_failure_cooldown_seconds | 86400 | 秒 | 候选自身失败后的默认冷却时间 |
| magic.stop_margin_bonus | 0.5 | 魔力值/小时 | 达到目标加成后停止新增 |
| magic.resume_gap_bonus | 1.0 | 魔力值/小时 | 低于目标该差值后重新补足 |
| magic.excess_pause_margin_bonus | 1.0 | 魔力值/小时 | 超出目标该余量后进入暂停评估 |
| magic.snapshot_interval_seconds | 300 | 秒 | 读取 M-Team 魔力快照的周期 |
| magic.candidate_refresh_seconds | 300 | 秒 | 读取最新免费候选的周期 |
| magic.history_candidate_interval_seconds | 900 | 秒 | 轮换读取历史免费候选页的周期 |
| magic.max_space_gb | 100 | GB，0 表示不限制 | 刷魔任务逻辑空间上限 |

刷魔没有独立任务数量上限，和刷流共同受 common.max_total_tasks、common.min_free_space_gb、通用请求间隔和保存路径限制。刷魔仍有独立的 magic.max_space_gb 逻辑空间上限。

magic.target_bonus 的推荐工作区间是 40 到 45；0 到 39 是节省资源的低目标区，0 只表示不自动补足，不表示删除已有任务。目标值是网站最终每小时值，页面应同时显示公式基础值和做种数奖励，避免把 A_target 表误解为最终目标。

## 12. 后台调度

### 12.1 周期表

| 工作 | 周期 | 条件 |
| --- | ---: | --- |
| qBittorrent 任务同步 | 60 秒 | 服务运行期间持续执行 |
| 自动任务状态和删除条件检查 | 60 秒 | 仅检查本项目自动任务 |
| 刷魔本地目标、磁盘和超量检查 | 60 秒 | magic.enabled=true |
| 刷流候选刷新 | 120 秒 | brush.enabled=true |
| M-Team 魔力值和候选搜索 | 300 秒 | magic.enabled=true |
| 历史候选页轮换 | 900 秒 | 每种折扣轮换一个历史页 |
| 历史候选缓存保留 | 86400 秒 | 仅用于低频历史候选 |
| 网页 qBittorrent 列表 | 3 秒 | 页面可见时 |
| 网页 M-Team 账号、考核和魔力信息 | 180 秒 | 连接设置有效时 |

M-Team 请求必须在同一个带锁的后台队列中串行执行。网页刷新、手动刷新和后台任务共用请求限流器；每次连续请求前等待 3 到 5 秒之间的随机间隔。该间隔限制连续请求，不是页面中单个请求的网络超时。

60 秒的本地检查不能把重复读取的同一条 M-Team 快照当成新的站点观测。每条快照必须有唯一的获取时间和序号，只有序号变化时才允许推进依赖站点数据的控制状态。

### 12.2 快照过期策略

M-Team 魔力接口成功响应后保存一条快照。用户做种列表完整读取时，快照 source_status 为 success；只拿到魔力接口或做种列表分页中断时，source_status 为 partial。partial 快照可以在页面展示，但刷魔后台不据此新增任务。

M-Team 魔力快照超过 600 秒未更新时，刷魔后台暂停新增。页面显示快照时间和暂停原因。

M-Team 请求失败时：

- 保留上一次成功快照。
- 页面显示错误触发时间、接口名称、追踪编号和错误追踪。
- 不使用过期的 A 或 finalBs 新增任务。
- qBittorrent 本地对账仍按 60 秒周期运行。
- 已有任务不因一次 API 错误自动删除。

## 13. 任务生命周期

### 13.1 添加

添加一条刷魔任务前按以下顺序执行：

1. 读取网站 a、finalBs、count 和 qBittorrent 当前任务总数。
2. 根据目标最终值和当前已知做种数奖励计算 provisional_formula_target，计算 A_gap_estimate；该估算不替代网站 finalBs。
3. 查询 FREE，必要时查询 _2X_FREE。
4. 读取候选详情，计算 candidate_a_i 和密度。
5. 每次新增前重新检查总任务数和磁盘空间。
6. 将任务下载到通用保存路径，设置刷魔分类和标签。
7. qBittorrent 添加成功后写入 magic_torrents。该表记录本项目对刷魔任务的所有权。
8. 保存 M-Team 种子 ID、qBittorrent hash、添加时间、网站发布时间、大小、折扣和添加原因。

### 13.2 达到目标和补足状态机

刷魔控制状态至少包括 FILLING、HOLD、WAIT_SITE 和 EXCESS_PENDING：

- 初次读取时，如果 site_final_bs >= target_bonus + stop_margin_bonus，进入 HOLD。
- 初次读取时，如果 site_final_bs < target_bonus - resume_gap_bonus，进入 FILLING。
- 初次读取时处于两个阈值之间，进入 HOLD，等待值低于恢复阈值后再补足。
- 只有 FILLING 状态允许新增任务。
- 新增任务后立即进入 WAIT_SITE，在新的 M-Team 快照到达前不再次根据同一 site_final_bs 新增。
- 当 site_final_bs >= target_bonus + stop_margin_bonus，进入 HOLD。
- 当 site_final_bs < target_bonus - resume_gap_bonus，进入 FILLING。
- 当 site_final_bs 处于两个阈值之间时保持当前状态；刚启动且处于该区间时按 HOLD 处理。
- target_bonus 为 0 时只保持观察，不自动新增或删除已有刷魔任务。

停止阈值和恢复阈值之间的滞回区间用于减少网站统计波动造成的重复添加。第 3.2 节的新增条件不能单独触发新增，必须服从该状态机。

### 13.3 超量暂停

只有两条不同序号且均为新获取的 M-Team 快照满足：

```text
site_final_bs > target_bonus + excess_pause_margin_bonus
```

才进入 EXCESS_PENDING。进入该状态后，只执行一次暂停评估，并等待新的站点快照确认，不在每个 60 秒本地检查中继续暂停任务。

目标超量和磁盘不足使用不同的选择策略：

- 目标超量时，优先暂停绝对预计贡献较低的刷魔任务，尽量保留对网站值贡献高的任务。
- 磁盘不足时，优先处理占用空间大且预计贡献低的任务，直到恢复磁盘安全余量。
- 暂停前最多生成一批动作，批次应覆盖估算的超量部分并保留安全余量。
- 暂停后记录 action_id、发出的任务集合、估算减少的 A 和等待截止时间。

目标降低时优先暂停，不立即删除。只有磁盘空间不足、未完成超时、stallDL 或刷魔明确设置的删除条件满足时，才允许删除刷魔任务。

### 13.4 用户主动变更

每 60 秒读取 qBittorrent 任务列表，以保存的 qBittorrent hash 对账。qBittorrent 读取结果必须先标记健康状态：

- 请求失败、超时、JSON 格式错误或服务身份未确认时，状态为 unavailable 或 invalid，不执行数据库清理。
- 健康的非空列表中不存在该 hash 时，删除 SQLite 对应记录。
- 健康的空列表不能立即清理已有记录；至少连续 3 次独立且健康的空列表，并再次确认 qBittorrent 版本或登录状态后，才可清理。
- qBittorrent 任务列表为空且 SQLite 本来也没有记录时，直接视为正常。
- 任务仍存在但分类、标签或路径被用户改动时，更新本地快照，不强制恢复用户修改。
- 用户手动暂停本项目任务时记录 pause_source=manual，自动超量逻辑不能覆盖手动状态。
- M-Team 做种列表暂时不返回该种子时，记录网站统计缺失，不因缺失数据自动删除 qBittorrent 任务。

## 14. SQLite 设计

刷流继续使用原有的刷流表和日志表。刷魔使用独立表，表记录本身表示本项目对刷魔任务的所有权；分类、标签和任务名只作为 qBittorrent 参数，不用于推断所有权。两套功能共用同一个 SQLite 文件，互不复用任务状态字段。

### 14.1 magic_torrents

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| mteam_id | TEXT PRIMARY KEY | M-Team 种子 ID |
| qbit_hash | TEXT | qBittorrent hash，优先用于对账 |
| name | TEXT | 添加时使用的任务名 |
| category | TEXT | 当前记录的分类 |
| tags | TEXT | 添加时使用的标签 |
| size_bytes | INTEGER | 种子总大小，按逻辑空间预算统计 |
| discount | TEXT | 添加时记录的优惠类型 |
| free_end_at | TEXT | 免费结束时间，可为空 |
| mteam_created_at | TEXT | 网站发布时间，ISO 8601 UTC |
| seeders | INTEGER | 最近一次 M-Team 做种人数 |
| leechers | INTEGER | 最近一次 M-Team 下载人数 |
| candidate_a | REAL | 添加前的预计 A 贡献 |
| density | REAL | 预计单位 GiB 的 A 贡献 |
| local_a | REAL | 最近一次本地公式计算的 A 贡献 |
| state | TEXT | 最近一次 qBittorrent 状态 |
| progress | REAL | 最近一次 qBittorrent 进度 |
| added_at | TEXT | 本地添加时间 |
| updated_at | TEXT | 本地更新时间 |
| last_seen_at | TEXT | 最近一次在 qBittorrent 中看到的时间 |
| pause_source | TEXT | none、manual 或 target |
| last_site_snapshot_id | INTEGER | 最近一次更新网站统计的快照 ID |
| last_action_id | TEXT | 最近一次自动动作 |
| last_action_reason | TEXT | 最近一次自动动作原因 |
| added_snapshot_seq | INTEGER | 添加时使用的网站快照序号 |

qbit_hash 是任务对账的首要身份。只有刚添加且尚未从 qBittorrent 读回 hash 的记录，才允许用精确任务名和 M-Team ID 前缀作临时恢复线索。

### 14.2 magic_snapshots

每次成功解析 M-Team 魔力接口保存一条快照。做种列表分页失败时也保存远端值，但 source_status 为 partial。

```text
id
fetched_at
snapshot_seq
site_a
site_count
site_final_bs
formula_b
count_b
target_final_b
formula_target_b_estimate
target_a_estimate
a_gap_estimate
pending_a
local_a
local_final_bs
a_delta
final_delta
local_valid_count
local_invalid_count
source_status
formula_params_json
raw_json
```

字段规则：

- site_a 是 formulaParams.a。
- site_count 是 formulaParams.count。
- site_final_bs 是 formulaParams.finalBs。
- formula_b 是按站点 A、B0 和 L 重算的基础公式值。
- count_b 是按接口做种数和 perseedingBonus 计算的做种数奖励，计算数量不得超过 50。
- target_final_b 是用户设置的最终每小时目标。
- formula_target_b_estimate 是扣除当前已知做种数奖励后的公式目标估计，不能扣除未确认的额外加成。
- target_a_estimate 是由 formula_target_b_estimate 反推得到的 A 估计。
- a_gap_estimate 是 max(0, target_a_estimate - site_a) 的估计结果。
- pending_a 是本项目新增但网站尚未确认反映的预计贡献。
- source_status 为 success 时，远端魔力和用户做种列表均完成读取；partial 只用于显示和差异分析，不能允许新增任务。

snapshot_seq 只有在成功取得新的 M-Team 响应时递增。60 秒本地检查可以读取最近快照，但不能把同一 snapshot_seq 当成两个独立样本。

pending_a 只能表示本项目新增但尚未被网站确认的正向预计贡献。暂停动作使用独立的 action 记录，不能用负数覆盖 pending_a。

### 14.3 magic_actions

每次自动新增、暂停、恢复或删除建立一条动作记录：

```text
action_id
created_at
action_type
snapshot_seq
qbit_hashes
estimated_delta_a
wait_until
status
finished_at
message
reason
```

暂停动作完成后，status 设为 pending_site，直到取得新的 M-Team 快照。wait_until 只作为最短等待时间，新的快照仍是解除等待的必要条件。这样 60 秒本地检查不会重复暂停同一批次以外的任务。

### 14.4 magic_candidates

候选缓存字段：

```text
mteam_id
name
created_at
size_bytes
discount
discount_end_at
seeders
leechers
candidate_a_estimate
density
last_checked_at
last_checked_unix
search_kind
cooldown_until
cooldown_until_unix
failure_reason
source_page
predicted_seeders
raw_json
```

search_kind 保存 FREE 或 _2X_FREE。候选缓存过期后重新读取折扣状态和详情。

predicted_seeders 记录候选贡献估算是否采用了“搜索做种人数加一”。failure_reason 用于区分临时网络错误、下载失败、折扣失效和字段不完整，不同原因使用不同冷却时间。

### 14.5 magic_metrics

每 60 秒为仍在 qBittorrent 中的 magic_torrents 记录一条下载过程样本：

```text
id, qbit_hash, observed_at, observed_unix, progress,
downloaded_bytes, uploaded_bytes, download_speed, upload_speed,
amount_left, state, local_a
```

stallDL 的判断只比较连续样本中的 downloaded_bytes。最新样本状态必须是 stalledDL，且向前连续样本的下载量保持不变；遇到状态变化、下载量变化或缺少下载量时，连续时间从零计算。

### 14.6 magic_cooldowns

```text
mteam_id, cooldown_until, cooldown_until_unix, reason, updated_at
```

因 stallDL 删除的 M-Team 种子按 common.stall_dl_cooldown_hours 写入冷却表。候选失败使用 magic.candidate_failure_cooldown_seconds，候选自身的失败字段保存在 magic_candidates。

### 14.7 历史和指标保留

保留规则如下：

- magic_snapshots、magic_actions 和 magic_metrics 按 common.log_retention_days 保留，默认 30 天。
- 为了识别 stallDL，实际指标保留期至少为 8 天；stallDL 超时启用且超过 4 天时，保留期覆盖该超时的两倍观察窗口。
- 刷魔任务记录在删除后移除，删除动作仍保留在 magic_actions。
- magic_candidates 只保留当前缓存和冷却期记录。
- 每个自动删除动作至少保留一条原因记录，不能因为清理候选缓存而丢失。
- 自动任务指标每 60 秒采样一次，不依赖刷流保种条件是否开启。

## 15. 页面结构和接口

右上角设置菜单拆分为：

1. 通用设置。
2. 刷流设置。
3. 刷魔设置。
4. 连接设置。

任务管理页面分为三组：

1. 刷流任务，默认展开。
2. 刷魔任务，默认展开。
3. 其它 qBittorrent 任务，默认折叠，但提供暂停、恢复、删除、分类迁移和刷新功能。

刷魔页面至少显示：

- 功能开关和当前运行状态。
- 目标每小时魔力值滑条，范围 0 到 45，步长 1。
- 当前网站 A、目标 A 和 A 缺口。
- 基础公式值、做种数奖励和网站最终值。
- 累计魔力值，并明确标注“累计”。
- 网站做种数、qBittorrent 总任务数和本项目自动任务数。
- 候选的预计 a_i、文件大小、免费状态、免费剩余时间和选择原因。
- 最近一次后台检查、最近一次新增或暂停动作及时间。
- 最新接口错误、错误触发时间、追踪编号、错误类型和可选中的追踪文本。

建议接口：

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | /api/magic/status | 当前刷魔状态、快照和错误 |
| POST | /api/magic/start | 开启刷魔并执行一次安全检查 |
| POST | /api/magic/stop | 停止刷魔补足，不删除已有任务 |
| POST | /api/magic/trigger | 手动触发一轮候选评估 |
| POST | /api/magic/refresh | 刷新 M-Team 魔力和候选 |
| GET | /api/tasks?group=magic | 刷魔任务 |
| GET | /api/tasks?group=brush | 刷流任务 |
| GET | /api/tasks?group=other | 未由本项目自动添加的任务 |

错误响应至少包含：

```json
{
  "error": "可读错误信息",
  "error_at": "2026-09-16T02:10:09+00:00",
  "trace_id": "12 位或更长的追踪编号",
  "error_type": "WebAppError",
  "traceback": "服务端错误追踪"
}
```

错误追踪区域必须使用可选中的普通文本或 textarea，不能使用禁止选择的 CSS。服务端日志和页面错误信息必须隐藏 qBittorrent 密码、M-Team Token、Cookie、Authorization 头和 RSS 地址中的敏感参数。

## 16. 自动管理安全边界

- magic_torrents 中存在对应记录是自动管理刷魔任务的必要条件。
- brush_torrents 中存在对应记录是自动管理刷流任务的必要条件。
- 数据库记录缺失时，不能通过分类名、标签或文件名猜测任务属于刷魔或刷流。
- 用户手动添加的任务即使分类名为“刷魔”，也不自动纳入删除和暂停逻辑。
- API 返回字段缺失、时间无法解析、免费状态不明或快照过期时，暂停新增。
- 删除前保存任务 hash、M-Team ID、快照时间、磁盘空间和删除原因。
- 所有自动动作记录为 add、pause、resume、delete 或 reconcile。
- 页面和审计日志不得保存连接凭据。

## 17. 已发现的接口数据差异

实时读取到的网站 formulaParams.a 为 93.04233160198471，count 为 20。随后读取 /member/getUserTorrentList 的 20 个 SEEDING 项目时，根据当前列表中的发布时间、大小和做种人数重算的 A_local 约为 7.8，明显低于网站返回值。

公式在输入完全一致时是确定的，但这组数据还不能证明差异一定来自单位错误或分页错误。可能原因包括网站统计缓存、两个接口不是同一时间点、createdDate 或 size 的字段语义不同、搜索结果中的 seeders 是否包含当前用户、做种列表缺少网站参与计算的项目，以及网站内部还有未返回的筛选规则。

实现时必须先排查输入，不得直接乘一个经验系数校准：

1. 保存完整的接口原始响应、请求时间、响应时间和分页信息。
2. 保存每次接口返回的 site_a、site_count、site_final_bs 和本地重算的 A_local。
3. 保存两者的差值，并逐项记录时间、大小、做种人数和数据来源。
4. 验证完整分页、字节到 GB 的换算、发布时间字段、时区和当前用户是否计入 seeders。
5. 以 site_a 和 site_final_bs 判断是否达到目标。
6. 以经过字段验证的 A_local 和候选 candidate_a_estimate 排序和预估。
7. 添加候选后等待新的 M-Team 快照，再比较新增前后的 site_a 和 site_final_bs。
8. 至少使用 3 个代表性任务样本验证输入语义和增量方向；样本用于验证，不用于未经解释的整体乘数校准。

## 18. 实现顺序

### 第一阶段：公式和数据模型

- 抽取纯函数，覆盖时间因子、人数因子、A 汇总、B 计算和公式目标估算。
- 为 T0=4、N0=7、B0=50、L=300 编写查表测试。
- 增加 SQLite schema 迁移，只新增字段和表。
- 为刷流和刷魔任务分别建立明确的 SQLite 所有权记录。
- 增加魔力快照、候选缓存、动作记录和下载指标。
- 增加 qBittorrent 快照健康状态，空列表不能直接触发清理。

### 第二阶段：只读接口和页面

- 接入 mybonus、profile、做种列表和免费搜索。
- 增加 /api/magic/status、快照和候选接口。
- 在任务管理页显示刷流、刷魔和其它任务三个分组。
- 展示网站值、本地估算值和差异。
- 展示目标最终值、当前做种数奖励和公式目标估算，避免混淆两种 B。

### 第三阶段：安全调度

- 实现 60 秒 qBittorrent 对账。
- 实现默认 300 秒魔力快照和候选刷新。
- 实现目标滞回、站点快照等待、磁盘检查、总任务数检查和请求限流。
- 实现目标超量与磁盘不足的两套暂停或删除选择策略。
- 默认保持 magic.enabled=false。启用后由网页服务后台执行自动调度。

### 第四阶段：回归测试

- 验证刷魔开启后按网站目标缺口新增候选。
- 验证新增前后网站 A、finalBs 和任务数变化被记录。
- 验证 count 超过 50 时做种数奖励仍按 50 个计算。
- 验证同一个 M-Team 快照不能触发重复新增或重复暂停。
- 验证用户删除任务后 SQLite 记录在 60 秒内清理。
- 验证用户手动任务不会被暂停、迁移或删除。
- 验证低磁盘、任务上限、免费状态过期、API 错误和快照过期时不会新增。
- 验证 qBittorrent 请求失败、格式错误和空列表不会误删数据库。
- 验证历史候选页能够被轮换读取，且详情请求只针对少量候选。
- 验证错误页面包含错误时间、追踪编号、错误类型和可选中的追踪。
- 验证审计文件、日志和测试输出不包含连接凭据。

## 19. 默认数字参数汇总

| 参数 | 默认值 |
| --- | ---: |
| 刷魔开关 | 关闭 |
| 刷魔目标最终值 | 42 |
| 目标范围 | 0 到 45 |
| 目标步长 | 1 |
| 做种数奖励单种子值 | 0.1 |
| 做种数奖励计数上限 | 50 |
| 目标停止余量 | 0.5 |
| 目标恢复缺口 | 1.0 |
| 超量暂停余量 | 1.0 |
| qBittorrent 总任务上限 | 500 |
| 最低可用磁盘空间 | 80 GB |
| 刷魔任务逻辑空间上限 | 100 GB，0 表示不限制 |
| M-Team 请求间隔 | 3 到 5 秒 |
| M-Team 魔力和候选周期 | 300 秒 |
| 历史候选页轮换周期 | 900 秒 |
| qBittorrent 同步周期 | 60 秒 |
| 刷流候选周期 | 120 秒 |
| 页面 qBittorrent 刷新 | 3 秒 |
| 页面 M-Team 刷新 | 180 秒 |
| 搜索页大小 | 200 |
| 每种折扣每轮最新搜索页数 | 1 页 |
| 每种折扣每轮历史搜索页数 | 1 页，每 900 秒轮换 |
| 每轮候选详情上限 | 5 |
| 每轮新增任务上限 | 10 |
| M-Team 快照最大有效期 | 600 秒 |
| 临时错误重试间隔 | 300 秒 |
| 候选失败默认冷却 | 86400 秒 |
| qBittorrent 健康空列表确认次数 | 3 次 |
| 候选缓存 | 900 秒 |
| 历史候选缓存 | 86400 秒 |
| 免费剩余时间保护线 | 8 小时 |
| 未完成任务超时 | 8 小时，或引用免费剩余时间 |
| stallDL 默认超时 | 0，关闭 |
| 持续做种门槛 | 超过 24 小时且不小于站点规则的 10 MB 边界 |
| 每 100 个合格持续做种任务的奖励 | 当前基本奖励的 2% |

## 20. 验收条件

- 公式函数使用截图中的 T0=4、N0=7、B0=50、L=300。
- 使用实时样例 A=93.04233160198471、count=20 时，计算结果为 11.572673228756068，显示值为 11.573。
- 公式基础值目标 40、42、45 对应的 A 分别约为 923.305、1168.423、1894.125；网站最终值目标必须扣除已确认奖励后再估算。
- 当最终目标为 42 且网站做种数为 20 时，已知做种数奖励为 2，公式目标估算为 40，A 约为 923.305。
- 当最终目标为 42 且网站做种数达到 50 时，已知做种数奖励为 5，公式目标估算为 37，A 约为 693.259。
- 当网站做种数超过 50 时，做种数奖励仍按 5 计算。
- qBittorrent 总任务数达到 500 时，后台不新增自动任务。
- 可用空间低于 80 GB 时，后台不新增刷魔任务。
- 连续 M-Team 请求间隔至少 3 秒，默认不超过 5 秒。
- 刷魔后台每 60 秒检查自动任务，每 300 秒读取 M-Team 魔力值。
- 目标超量控制只使用不同 snapshot_seq 的新快照，不会因同一快照重复暂停任务。
- 自动管理仅针对 SQLite 中 brush_torrents 或 magic_torrents 的记录。
- 用户删除 qBittorrent 任务后，本地对应记录自动清理。
- 页面错误信息包含发生时间、追踪编号、错误类型和可选中的错误追踪文本。
- 审计文件、日志和测试输出不包含任何连接凭据。
