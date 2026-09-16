# M-Team 精灵 (mt-helper) 多 PT 站点与多客户端架构升级方案

> **文档版本**: v1.0.0  
> **审计状态**: 待评审 (Pending Audit)  
> **借鉴参考**: `reference/ptool`  
> **目标项目**: `mt-helper` (M-Team Genie)

---

## 1. 背景与升级目标

### 1.1 现状分析
当前 `mt-helper` 项目定位为一个聚焦于 **M-Team 站点** 和 **单个 qBittorrent 客户端** 的 Python 自动化套件：
- **站点单一**：逻辑硬编码在 `mteam/brush.py`、`mteam/rss_monitor.py` 和 `telegram/mt_helper.py` 中，无法直接扩展到其他 PT 站点（如 KeepFRDS、Audiences、U2、U235 等）。
- **客户端单一**：仅支持连接单一 qBittorrent WebUI，无法将不同站点的任务路由到不同的下载服务器或 Transmission 客户端。
- **配置方式平铺**：主要依赖环境变量（如 `MT_APIKEY`、`QBIT_HOST`），随着功能增加，环境变量显得繁杂且缺乏层次感和组集描述能力。

### 1.2 升级目标
借鉴 `reference/ptool` 的优秀设计，将 `mt-helper` 升级为一个**多 PT 站点、多下载客户端、支持 CookieCloud 自动化同步与灵活调度**的通用 PT 助手系统。
- **解耦站点实现**：引入 `BaseSite` 统一接口与驱动工厂，支持 NexusPHP、Gazelle、Unit3D、MTorrent 等多 CMS 站点架构。
- **解耦客户端实现**：支持配置多个 qBittorrent / Transmission 客户端，具备磁盘空间检测与多端任务分流能力。
- **结构化配置体系**：提供层级清晰的 YAML/TOML 配置文件，保留对现有环境变量的无缝向下兼容。
- **开箱即用与预置模板**：内置主流 PT 站点的预置参数，降低用户配置门槛；结合 CookieCloud 实现免手动抓包更新 Cookie。

---

## 2. 总体架构设计

### 2.1 分层架构视图

```text
┌─────────────────────────────────────────────────────────────────────────────┐
│                            用户交互与触发层                                    │
│   Telegram Bot (mt_helper.py)  │  WebApp (webapp/)  │  CLI / loop_brush.sh  │
└──────────────────────────────────────┬──────────────────────────────────────┘
                                       │
┌──────────────────────────────────────▼──────────────────────────────────────┐
│                            核心业务调度与引擎层                              │
│       BrushEngine (刷流引擎)    │   RSSMonitor (监控)   │   Reclaimer (回收) │
└───────────────────┬─────────────────────────────────────┬───────────────────┘
                    │                                     │
┌───────────────────▼──────────────────┐┌─────────────────▼───────────────────┐
│           站点统一抽象层             ││           客户端统一抽象层            │
│          (sites/base.py)             ││         (clients/base.py)           │
│  - search()     - get_latest()       ││  - add_torrent() - get_torrents()   │
│  - download()   - get_status()       ││  - delete()      - set_speed()      │
└─────────┬────────────────────────────┘└─────────┬───────────────────────────┘
          │                                       │
┌─────────▼────────────────────────────┐┌─────────▼───────────────────────────┐
│            站点驱动工厂              ││            客户端驱动工厂             │
│  MTeamSite / NexusPHPSite / Gazelle  ││  QBittorrentClient / Transmission   │
└──────────────────────────────────────┘└─────────────────────────────────────┘
```

---

## 3. 详细设计规格

### 3.1 配置文件规范设计 (`config.yaml`)

建立统一的配置文件格式（推荐 `config.yaml` 或 `config.toml`），规范如下：

```yaml
# ==============================================================================
# 1. 全局网络与基本配置
# ==============================================================================
global:
  proxy: "http://127.0.0.1:7890"        # 全局代理 (可被站点独立代理覆盖)
  user_agent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/128.0.0.0"
  timeout: 10                           # 请求超时时间 (秒)
  insecure: false                       # 是否忽略 TLS 证书校验
  iyuu_token: "IYUU12345xxxx"           # IYUU 自动辅种 Token

# ==============================================================================
# 2. 下载客户端配置 (支持多客户端)
# ==============================================================================
clients:
  - name: qb-main                       # 客户端唯一标识名
    type: qbittorrent                   # 客户端类型: qbittorrent | transmission
    disabled: false
    url: "http://127.0.0.1:8085"
    username: "admin"
    password: "password"
    brush_min_disk_space: "50GiB"       # 刷流保留最小磁盘空间
    default_category: "MTeam-Auto"
    default_tags: ["PT", "Brush"]

  - name: qb-remote
    type: qbittorrent
    url: "http://192.168.1.100:8080"
    username: "admin"
    password: "remote_password"
    brush_min_disk_space: "100GiB"

# ==============================================================================
# 3. PT 站点配置表 (支持多站点与差异化规则)
# ==============================================================================
sites:
  - name: mteam
    type: mteam                         # 使用 mteam 专有 API 驱动
    disabled: false
    url: "https://api.m-team.cc"
    http_headers:                       # 自定义 Header 鉴权
      x-api-key: "your-mteam-api-key"
    brush:
      enabled: true
      min_size: "1GiB"
      max_size: "60GiB"
      allow_hr: false
      allow_none_free: false            # 是否允许非免费种子

  - name: keepfrds
    type: nexusphp                      # 使用 NexusPHP 驱动
    disabled: false
    url: "https://pt.keepfrds.org"
    cookie: "c_secure_pass=...; nexusphp_u2=..."
    brush:
      enabled: true
      min_size: "500MiB"
      max_size: "100GiB"
      allow_hr: true

  - name: audiences
    type: nexusphp
    url: "https://audiences.me"
    cookie: "nexusphp_u2=..."
    # 支持自定义页面 DOM 选择器覆盖
    selectors:
      torrent_list: ".torrents"
      user_uploaded: "#uploaded_val"

# ==============================================================================
# 4. 站点分组配置 (便于批量检索与刷流)
# ==============================================================================
groups:
  - name: acg_sites
    sites: ["u2", "kamept"]
  - name: main_brush
    sites: ["mteam", "keepfrds"]

# ==============================================================================
# 5. CookieCloud 同步服务配置
# ==============================================================================
cookieclouds:
  - name: default_cloud
    server: "https://cookiecloud.example.com"
    uuid: "your-user-uuid"
    password: "your-decryption-password"
    auto_sync_interval: 3600            # 定时同步间隔 (秒)
```

---

### 3.2 站点抽象类体系架构 (`sites/`)

在 Python 中使用 `abc.ABC` 建立统一接口：

#### `sites/base.py` (抽象基类)
```python
from abc import ABC, abstractmethod
from typing import List, Dict, Optional, Tuple
from dataclasses import dataclass

@dataclass
class TorrentInfo:
    id: str
    name: str
    description: str
    size: int
    download_url: str
    discount: str  # Free, 2X, 50%, 2XFree
    discount_end_time: int
    seeders: int
    leechers: int
    snatched: int
    has_hnr: bool
    site_name: str

@dataclass
class UserStatus:
    username: str
    uploaded_bytes: int
    downloaded_bytes: int
    seeding_count: int
    leeching_count: int

class BaseSite(ABC):
    def __init__(self, config: dict):
        self.config = config
        self.name = config.get("name")
        self.url = config.get("url")

    @abstractmethod
    def search(self, keyword: str) -> List[TorrentInfo]:
        """按关键字搜索种子"""
        pass

    @abstractmethod
    def get_latest_torrents(self) -> List[TorrentInfo]:
        """获取最新发布的种子列表"""
        pass

    @abstractmethod
    def download_torrent(self, torrent_id: str) -> Tuple[bytes, str]:
        """下载 .torrent 文件字节内容及文件名"""
        pass

    @abstractmethod
    def get_user_status(self) -> UserStatus:
        """获取用户数据统计 (上传量/下载量/做种数)"""
        pass
```

#### 驱动实现层示例：
- `sites/mteam.py`: 继承 `BaseSite`，适配 M-Team 的 REST API 与 `x-api-key` 鉴权。
- `sites/nexusphp.py`: 继承 `BaseSite`，结合 `BeautifulSoup` / `lxml` 解析常规 HTML 页面，提取优惠 Tag、做种数、大小及 HTML 标签。
- `sites/gazelle.py`: 继承 `BaseSite`，适配 Gazelle `ajax.php?action=browse` 的 JSON API。

---

### 3.3 客户端抽象类体系架构 (`clients/`)

#### `clients/base.py`
```python
from abc import ABC, abstractmethod
from typing import List, Dict, Any

class BaseClient(ABC):
    @abstractmethod
    def add_torrent(self, torrent_bytes: bytes, category: str = "", tags: List[str] = None) -> bool:
        """添加种子任务"""
        pass

    @abstractmethod
    def get_free_disk_space(self) -> int:
        """获取磁盘剩余可用空间 (字节)"""
        pass

    @abstractmethod
    def get_active_tasks((self) -> List[Dict[str, Any]]:
        """获取当前下载/做种任务状态"""
        pass

    @abstractmethod
    def delete_task(self, task_id: str, delete_files: bool = False) -> bool:
        """删除任务及关联文件"""
        pass
```

#### 客户端驱动实现：
- `clients/qbittorrent.py`: 适配 `qbittorrent-api`。
- `clients/transmission.py`: 适配 `transmission-rpc`。

---

### 3.4 注册工厂模式 (`SiteFactory` & `ClientFactory`)

建立轻量级注册工厂，支持插件式动态加载：

```python
class SiteFactory:
    _registry = {}

    @classmethod
    def register(cls, site_type: str):
        def decorator(subclass):
            cls._registry[site_type] = subclass
            return subclass
        return decorator

    @classmethod
    def create(cls, site_config: dict) -> BaseSite:
        site_type = site_config.get("type")
        if site_type not in cls._registry:
            raise ValueError(f"Unsupported site type: {site_type}")
        return cls._registry[site_type](site_config)
```

驱动定义时通过装饰器自动注册：
```python
@SiteFactory.register("nexusphp")
class NexusPHPSite(BaseSite):
    ...
```

---

## 4. 关键组件改造实施方案

### 4.1 刷流引擎升级 (`mteam/brush.py` -> `core/brush_engine.py`)
- **多站点轮询**：可配置遍历 `groups.main_brush` 中的全部站点。
- **并发检索**：使用 `ThreadPoolExecutor` 并行获取各站点的免费/促销种子。
- **规则评估引擎**：
  1. 校验种子体积区间 (`min_size` <= size <= `max_size`)。
  2. 校验 HnR 限制 (`allow_hr`)。
  3. 校验客户端剩余可用磁盘空间 (`client.get_free_disk_space() > min_disk_space`)。
- **客户端分流**：根据站点配置或负载均衡算法，将 `.torrent` 导入指定的下载客户端。

### 4.2 Telegram Bot 助手升级 (`telegram/mt_helper.py`)
- **多站点交互**：
  - 发送 `/search` 命令时，交互菜单展示 [所有站点 / 站点分组 / 指定站点] 选择按钮。
  - 搜索结果卡片标注数据来源（例如 `[M-Team]`、`[KeepFRDS]`）。
- **多客户端管理**：
  - 查看任务时可切换显示 `qb-main` 或 `qb-remote` 的下载进度。

### 4.3 CookieCloud 自动同步组件 (`core/cookiecloud.py`)
- 周期性调用 CookieCloud 接口，对返回的站点 Cookie 进行域名匹配（支持主域名及备用域名 `domains`）。
- 动态替换内存中 `SiteConfig` 的 `cookie` 凭据，并回写更新 `config.yaml` 配置文件。

---

## 5. 迁移路线图与任务拆解

| 阶段 | 核心任务 | 预计目标 |
| --- | --- | --- |
| **Phase 1: 配置与基类** | 1. 编写 `config_loader.py`，实现 `config.yaml` 读取与环境变量回退机制。<br>2. 创建 `sites/base.py` 与 `clients/base.py` 抽象基类。<br>3. 建立 `SiteFactory` 与 `ClientFactory`。 | 完成架构基础，保持旧版功能100%兼容。 |
| **Phase 2: 驱动拆分** | 1. 迁移原有 M-Team 逻辑至 `sites/mteam.py`。<br>2. 编写 `sites/nexusphp.py` 驱动，支持常规 NexusPHP 站点。<br>3. 扩展 `clients/qbittorrent.py` 支持多实例。 | 实现 M-Team 与 NexusPHP 站点的统一调度。 |
| **Phase 3: 业务引擎重构**| 1. 重构刷流逻辑为 `core/brush_engine.py`，支持多站轮询与磁盘空间校验。<br>2. 实现 CookieCloud 同步模块 `core/cookiecloud.py`。 | 支持多站刷流与 Cookie 自动更新。 |
| **Phase 4: Bot & WebApp 适配** | 1. 更新 Telegram 机器人，增加站点/分组选择菜单。<br>2. 更新 WebApp 页面，提供多站点与多客户端的在线配置界面。 | 完成全套 UI 与交互升级。 |

---

## 6. 风险评估与应对策略

1. **站点防封与请求频率管制**
   - **风险**：并发频繁请求多个 PT 站点可能触发站点 IP 封禁或 Cloudflare 拦截。
   - **应对**：为每个站点引入独立的请求间隔 `flow_control_interval`，并在 `BaseSite` 中加入重试退避机制与自定义 `User-Agent` / `Proxy` 配置。

2. **环境变量兼容性**
   - **风险**：旧用户依赖 Docker 环境变量启动，突然要求使用 YAML 可能导致升级后破防破坏。
   - **应对**：`config_loader.py` 中实行“环境变量优先覆盖”策略：未找到 `config.yaml` 时自动由 `MT_APIKEY` / `QBIT_HOST` 组装出一个默认的单站点配置对象。

3. **HTML 解析失效**
   - **风险**：NexusPHP 站点前端样式改动导致 DOM 解析失败。
   - **应对**：在 `SiteConfig` 中开放 `selectors` 配置字段；解析异常时记录详细日志并优雅跳过，不影响其他站点的正常刷流与监控。

---

> **结语与审计建议**：  
> 本升级方案在完全保持原有 M-Team 功能的基础上，汲取了 `ptool` 模块化、多驱动和解耦配置的优点。建议按阶段分步推进，优先完成 Phase 1 与 Phase 2 审计及单元测试，确保系统平滑升级。
