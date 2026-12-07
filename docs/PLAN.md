# GetMedia 开发方案

> **📌 先看这里。** 本文是 2026-10-31 定稿的 v4.1 主规格，写的是**方案与契约**，不是当前进度。
> 想知道**现在是什么版本、基线多少、下一步做什么**，看 [HANDOVER.md](HANDOVER.md)（跟着版本走）。
> 本文之后的所有变更都追加在 **§15-7 发版记录**里（每版的改动、两个包的 SHA-256、服务端 release 与 schema），
> 以及 [DECISIONS.md](DECISIONS.md)（计划之后的新决定）。
>
> **几处术语与数值已经被后续决定改写，读 §2 决定表时注意**：
> 账号等级已从 `free` / `owner` 改为 **`free` / `full`（可有时效）/ `admin`（唯一、永久）**，
> 「owner」此后只作通道名（`/getmedia/owner/`、`owner-app`）；
> 单文件上传上限已从 200 MiB 提到 **1 GiB**（归档池 5 GiB 不变）；
> 服务端 schema 已到 **27**（线上 **27**，release `20261201-main-7`），Android 已到 **0.1.66 / vc 67**。

**方案版本：v4.1（2026-10-31）**　状态：**已生效**（用户 2026-10-31 指示"没有问题就对着这个方案开发"；v3 中未在 v4 变化里列出的部分，用户已确认，保持不变）
**用途**：多个 Agent 接力开发的唯一依据。开工前依次读：本文 → `docs/STATUS.md` → `docs/DECISIONS.md`。方案有改动，必须先改本文并在 §16 登记，再动手。
**v4 相对 v3 的变化**：①GetMedia 取消独立端口 `9443`，改为与 GetAudio、GetVideo 一致，挂在 443 的前缀 `/getmedia/` 下（网页 `/getmedia/`，接口 `/getmedia/api/`），不新增端口、不需要云防火墙规则；②网页会话 Cookie 改为 `__Secure-` 前缀并限定 `Path=/getmedia/api/`，同 IP 上其他项目的请求收不到；③nginx 交付改为"一个 snippet + 一个 http 级配置 + logrotate，用户在 443 块里加一行 include"；④签名密钥不再放生产服务器；⑤证书到期告警改为 24 小时；⑥WP5 拆为 5a（音频）与 5b（视频）；⑦删除方案中关于线上现网弱点的描述。
**v3 相对 v2 的变化**：①澄清"免费版必须注册、开放注册"，把"注册全关"明确为上线前准备期；②澄清免费版 / 完整版 / owner 账号的关系；③修正协议热加载漏洞（同意记录绑定文本哈希）；④Argon2id 用 `cryptography` 自带实现，补上遗漏的 `python-multipart`；⑤登记证书依赖风险；⑥写明"验收通过"的含义；⑦用户确认 v2 其余部分（含 `9443` 端口、音频+视频合并）。

来源标记：**[用户]** 用户明确说过　**[任务书]** 任务书条款　**[提议]** 本方案提出，用户已同意或未异议　**[待定]** 尚需用户决定（不阻塞当前工作包）

---

## 1. 目标、范围与硬约束

**目标**：在 GetMedia 仓库里做一个**同时能提取音频和视频**的新应用。第一期（称"任务一"）出**免费版**：Android 应用 + 网页端，共用同一套服务端账号；**用户必须注册账号才能使用，并且面向公众开放注册**；服务端按账号等级判权，一切付费/重型功能都在服务器上拦截。

**任务一交付物**
1. 服务端（账号与注册、会话、tier 判权骨架、config、心跳、协议、反馈、注销、管理 CLI、备份）。
2. Android 免费版 APK（`free` 风味；本地提取音频+视频、本地播放与管理；占位入口）。
3. 公开网页 `web-public`（介绍、下载、账号、联系作者；**不能提取、不能播放**）。
4. 部署模板与手册、验收报告。

**任务二（不在本期，仅预留接口）**：Android `full` 风味（`com.getmedia.app.full`，给 owner 自己用）、个人网页 `web-owner`（走服务器提取与播放，仅 owner 账号）、博主批量、定时抓取、Agent、AI 视频重建等重型功能，从 GetAudio / GetVideo 移植到 GetMedia 服务端的 owner 专属模块。

**硬约束**
1. **[用户] 一切开发都在 GetMedia 仓库里。GetAudio、GetVideo 只读，不得修改**（不开分支、不提交、不推送）。线上的 `getaudio-api`、GetVideo 服务和两个现有 App 不受影响。
2. **[用户] 免费版包名用 media。**
3. **[任务书] 不部署生产、不强推、不提交凭据/数据库/音频/构建产物**；改云防火墙/开端口必须先问；任务书文件本身不进仓库。
4. **[任务书] 不依赖"源码不公开"保证安全**（三个仓库都是公开的）：权限判定只在服务端；密钥与收件邮箱只在服务器环境变量文件；仓库只放模板和占位值。
5. **[任务书] `free` 构建里不得存在重型功能的真实实现**（编译期保证，不是运行时隐藏）；`web-public` 同理，不得出现任何 owner 页面、路由、接口路径或文案。
6. **[任务书] 范围外**：文件云备份、元数据双向同步、平台绑定、跨用户去重、公共媒体资源池、支付计费、公开网页端的提取/播放/媒体库、云端协助提取。
7. 真机验收不由 Agent 宣称完成：构建通过 ≠ 验收；未做的真机项必须在报告中单列。

## 2. 决定记录（已定）

| # | 决定 | 来源 |
|---|---|---|
| 1 | 全部开发在 GetMedia；Audio/Video 只读 | [用户] |
| 2 | 免费版包名用 media；**free = `com.getmedia.app`，full = `com.getmedia.app.full`**（单一常量处定义，发布前用户可改） | [用户]+[提议] |
| 3 | GetMedia 服务端是**全新独立服务**：独立目录/DB/密钥/env/systemd；回环 `127.0.0.1:8700`；**对外挂在 443 的前缀 `/getmedia/` 下**（与 GetAudio、GetVideo 的方式一致），**不新增端口、不需要云防火墙规则**；443 的 server 块由多个项目共用，GetMedia 只交付一个 snippet 文件，由用户在块内加一行 `include`，Agent 不编辑该块及其他项目的 include 文件 | [提议]；v4 由用户改为前缀方式 |
| 4 | **公开网页端不能提取、不能播放**；**个人网页端（任务二）走服务器提取与播放，仅 owner 账号** | [用户] |
| 5 | **签名密钥：只一把，免费版/完整版/调试版共用**，密钥只放用户的 Mac 与用户自己的离线加密备份（**不放生产服务器**），缺失即构建失败 | [用户] |
| 6 | **协议文本**：产品名由 GetAudio 仅替换为 GetMedia，其余条款不动；**文本与发布信息放服务器、可改、无需重新构建**；APK 内置一份离线兜底 | [用户] |
| 7 | **免费版必须注册、面向公众开放注册。** 首次部署时 `registration_open` 先关，作为上线前准备期（见 §15、§17）；验收后由用户开放。用户也可选择一上线就开放 | [用户]，2026-10-31 澄清 |
| 8 | 接受**不备案**直接以 IP 对外服务，随时可关停 | [用户] |
| 9 | **连续推进**，不再每个工作包都停；只在"必须停下"的情形停（见 §14.3） | [用户] |
| 10 | APK 下载：GitHub Release 为主，服务器限速直链为备用 | [提议]，用户同意 |
| 11 | 登录名仅 ASCII 小写字母/数字/下划线/连字符，3–32 位，NFKC 规范化后唯一，禁止形如手机号；注册勾选语："我已阅读并同意《用户协议》和《隐私说明》"（2026-12-03 已取消年龄勾选与相关协议表述） | [提议]，用户同意 |
| 12 | 邮件配置位置 `/etc/getmedia/feedback.env`，变量名固定为任务书的七个 `FEEDBACK_*`；主题前缀 `[GetMedia 反馈]`；QQ 邮箱 SMTP 已由用户在现有服务器上测通（GetMedia 的 env 文件需用户另建一份） | [用户]+[提议] |
| 13 | 注销冻结期（7 天）内只能由管理 CLI 恢复；Python 包 `server/getmedia`，环境变量前缀 `GETMEDIA_`；Android 版本号从 `0.1.0` 起 | [提议]，用户同意 |
| 14 | 备份：本机每日快照、7 份滚动、不出服务器；注销台账长期保留；可长期保留不含个人信息的每日聚合计数 | [任务书] |
| 15 | Android 构建/单测/lint/反编译检查由用户在 Mac 上执行；Agent 提供命令并读取回传结果；未回传不得声称"构建通过" | [用户] |
| 16 | 飞书同步本任务不做，用户另行处理 | [提议] |
| 17 | 服务端现有账号（2 个）都是用户自己的，不迁移；在 GetMedia 注册新账号，由管理 CLI 设为 owner | [用户]+[提议] |
| 18 | **一个新应用同时做音频和视频**（WP5 合并 Audio+Video 本地功能），不再"先音频后视频" | [用户]，2026-10-31 确认 |
| 19 | **协议同意记录绑定文本哈希**：同意记录存版本号 + 两份文本的 sha256；服务器发现"版本号不变但文本变了"时拒绝加载新文本并告警，必须改版本号 | [提议]，用户同意 |
| 20 | **免费版 / 完整版 / owner 的关系**：owner 是账号等级，不是 App 类型。免费版 APK 里没有重型功能代码，用 owner 账号登录免费版也只有免费功能；重型功能只在任务二的完整版和个人网页里，且服务器按等级判权 | [用户]，2026-10-31 澄清 |
| 21 | **前缀路由**：公开地址 `https://<IP>/getmedia/`（网页）与 `https://<IP>/getmedia/api/`（接口）；nginx 去掉 `/getmedia/api` 后转发到服务端，服务端路由保持 `/account/…`、`/v2/…` 不变 | [用户]，v4 |
| 22 | **证书到期告警阈值 24 小时**（证书总寿命约 6 天 16 小时，48 小时会在续期前误报）；上线后观察一两个续期周期再调 | [提议]，v4 |
| 23 | **WP5 分两步**：5a 以 Audio 为底，音频部分完整跑通、可构建、测试通过，作为可单独验收的节点；5b 再并入视频 | [提议]，v4 |
| 24 | **证书续期任务最终由 GetMedia 维护**，GetAudio、GetVideo 在 GetMedia 开发完成后不久退役；交接分步进行，见 §15 第 8 步 | [用户]，v4 |

## 3. 现状事实（本方案的依据）

| 项目 | GetAudio | GetVideo |
|---|---|---|
| 服务端 | FastAPI + SQLite；127.0.0.1:8800，经 443 的 `/getaudio/` 前缀对外 | 127.0.0.1:8900，经 443 的 `/getvideo/` 前缀对外（8443 已关闭） |
| Android | 80 个 Kotlin 文件；`com.getaudio.app` 0.9.10；Room schema 9 | 85 个文件；`com.getvideo.app` 0.3.10；Room schema 9 |
| 上游基线 | `dc2abeb` | `3dccb1c`（GetVideo 由 GetAudio 分叉） |

- 服务端两边结构同源：差异集中在 `extractors/bilibili.py`、`extractors/douyin.py`、`sharelink.py`、`api.py`。GetVideo 独有：`recreation_*`（AI 重建）、`extractors/video.py`、提示词。
- Android 两边大部分同名文件：差异最大的是库页、剪辑页、`DirectExtractor`、`TrackRepository`、`PlayerHolder`。Audio 独有：`BilibiliBrowserAudio`、`BilibiliWarmup`、`DouyinNoteAudio`、`PlaybackMemory`/`PlaybackSnapshot`。Video 独有：`VideoMuxer`、`VideoSources`、`CoverCache`、`VideoPlaybackPanel`、`VideoSurface`、`ServerProbe`、`Recreation*`。
- 数据模型几乎相同（Track 仅默认格式不同：`m4a` / `mp4`）。
- 文件数、行数、"逐字相同"等统计为前期估算，**WP5 对照表会重新核对**，以对照表为准。
- 旧服务端的游客体系、`legacy` 范围、共享 Basic 口令、旧路由，**GetMedia 不继承**。
- 阶段 0 检查：GetAudio、GetVideo 的仓库与历史中**未发现**凭据、密钥、授权码或邮箱；服务器 IP 已公开（已编译进 APK）。
- 运行环境：服务器 Python 3.12，Pillow 12.x；沙箱为 Python 3.13，测试须在两个版本语义下都通过（不使用 3.13 专有特性）。

## 4. 总体架构

### 4.1 仓库结构（单仓库）

```
GetMedia/
├─ server/                  Python 包 getmedia（FastAPI + SQLite）；测试在 server/tests
├─ android/                 单个 Gradle 工程、单个 app 模块、两个风味 free / full
│  └─ app/src/{main,free,full,test,androidTest}
├─ web/
│  ├─ shared/               认证、反馈表单、协议渲染等公共组件（不得引用 owner 代码）
│  ├─ public-app/           web-public（任务一）
│  └─ owner-app/            web-owner（任务二；任务一不建）
├─ deploy/                  只放模板：nginx、systemd、env 示例（全占位值）
├─ docs/
│  ├─ PLAN.md  STATUS.md  DECISIONS.md
│  ├─ contracts/            接口契约、数据表、错误约定（各端唯一依据）
│  ├─ legal/                协议文本种子（产品名已替换）；构建时内置进 APK
│  ├─ provenance.md         每个从 Audio/Video 带来的文件的来源与上游提交
│  └─ reports/              各工作包小结、验收报告、WP5 对照表
└─ tools/                   泄露扫描、禁用词扫描、密钥与构建脚本
```

### 4.2 复用上游：复制 + 溯源，不用子模块

1. `docs/provenance.md` 固定基线：GetAudio `dc2abeb`、GetVideo `3dccb1c`。
2. 把需要的文件**复制进 GetMedia 并改名**，逐个登记"来源文件、上游提交、改了什么、为什么"。
3. 公共部分以 **GetAudio 为底**（更完整：播放记忆、抖音图文配乐、B 站浏览器兜底），把 GetVideo 的视频能力以 `MediaKind`（`AUDIO` / `VIDEO`）并进来。
4. 上游基线之后的变动**不自动同步**；是否人工合入由用户决定，记入 DECISIONS。

### 4.3 服务端

- 新服务 `getmedia-api`：`server/getmedia`；SQLite（WAL、`busy_timeout`）+ 版本化迁移框架（`schema_version` 表 + 顺序脚本，不引 Alembic；迁移脚本须幂等，如"列不存在才添加"；有待执行迁移时先做一致快照，失败则中止启动）。
- **任务一的服务端很小**：账号与会话、tier 判权骨架、`/v2/config`、`/v2/heartbeat`、`/v2/legal`、`/v2/feedback`、注销、管理 CLI、备份。**不含**提取、博主批量、定时抓取、Agent、AI 重建。
- 所有接口从第一天起都是"账号 + 会话"，没有游客、没有共享口令。
- 单进程部署（uvicorn 1 worker）；后台任务（邮件发送、保留期清理）以进程内线程实现，**不新增长驻服务**；仅"每日快照"用 systemd timer 单独触发（因进程重启会漏跑）。
- **依赖**：FastAPI、SQLAlchemy、`cryptography`（Argon2id、HMAC）、Pillow、**`python-multipart`（反馈 multipart 必需）**、httpx；全部固定版本。**不新增 `argon2-cffi`**。

### 4.4 tier 判权

- 账号表 `tier`（`free` 默认、`owner`、预留 `plus`）+ `tier_expires_at`（可空，过期按 `free` 处理）。
- 路由器级依赖 `require_tier(...)`；**新增路由默认归 owner**，免费白名单显式列出。
- 一条测试遍历 `app.routes`：不在免费白名单、又未挂 owner 依赖的路由 → 测试失败。另有仅测试用的 owner 路由，验证 free 账号 403 且写审计。
- 免费档服务端接口只有：账号（含注册）、`/health`、`/v2/config`、`/v2/heartbeat`、`/v2/legal`、`/v2/feedback`、注销与设备管理。
- 任务一里**没有任何真实的 owner 功能**：owner 账号用于管理和上线前自测；真正的 owner 功能在任务二。

### 4.5 Android

- 包结构：`com.getmedia.app.{core, extract, library, player, edit, ui, account, feedback, placeholder}`。
- `main`：全部本地功能 + 免费版账号/反馈；`src/full`：任务二的重型功能（任务一只留空接口与占位实现）；`src/free`：占位入口与内置协议种子。
- **免费版与完整版是两个独立安装包**（包名不同，可同机并存）；同一份代码、不同风味，重型代码只在 `full` 里。
- `main` 对重型能力只依赖小接口（如 `OwnerFeatures`）；`full` 提供真实实现，`free` 提供"暂未开放"实现；`main` 中**不得出现**重型类名与接口路径（禁用词扫描强制）。
- 包名常量放 `android/app-ids.properties`（发布后不可改，所以只此一处）。
- 数据库：全新 Room 库，schema 从 1 起，实体取 Audio/Video 并集并加 `mediaType`；**不迁移旧应用（GetAudio/GetVideo）的本地数据**，旧应用库里的内容不会进入 GetMedia。
- 网络：只允许 HTTPS，关闭明文（`cleartextTrafficPermitted="false"`）；服务器地址为 `BuildConfig` 编译期常量（形如 `https://<IP>/getmedia/api`，含前缀），设置页不可改；证书校验保持开启，**不做证书固定**（IP 证书约 6 天轮换，固定叶证书会在续期时让全体用户失联）。
- 会话令牌用 Android Keystore 加密保存。
- **首次使用必须注册或登录**；登录后离线可继续使用全部本地功能。

### 4.6 网页端：公开版 vs 个人版

| | `web-public`（任务一） | `web-owner`（任务二） |
|---|---|---|
| 使用者 | 任何人 | 仅 owner 账号 |
| 能力 | 介绍、下载 APK、**注册**/登录/找回、账号与安全、联系作者、维护提示 | 在公开版基础上加：**服务器提取、服务器端媒体库与播放**、博主批量等 |
| 提取/播放 | **没有**（代码里也没有） | 有，走服务器 |
| 构建 | 独立产物，禁用词扫描保证无 owner 内容 | 独立产物 |

- 技术：**Vite + Preact + TypeScript**；预计 gzip 后 30–60 KB；无第三方脚本/字体/统计/CDN；系统字体栈。
- 同源：网页在 `/getmedia/`，接口在 `/getmedia/api/`，同一来源；**不开 CORS**；`/getmedia/api/` 的 nginx **只放行免费路径**。注意：该来源（`https://<IP>`）与 GetAudio、GetVideo 等其他项目**同源**（见 §16 风险）；因此网页不得把任何机密放进 localStorage / sessionStorage，非敏感偏好的键统一加 `getmedia:` 前缀。
- 会话：`__Secure-gm_session` Cookie，`Secure; HttpOnly; SameSite=Strict; Path=/getmedia/api/`（只随接口请求发送，同 IP 上其他项目的请求收不到；`__Host-` 要求 `Path=/`，所以不用）；写操作要求自定义头 + `Origin` 校验；网页会话 14 天滑动、最多 3 个。
- 安全头：CSP `default-src 'self'`、`frame-ancestors 'none'`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`、`X-Robots-Tag: noindex, nofollow`，页面加 `<meta name="robots" content="noindex,nofollow">`（`robots.txt` 只能放在站点根，而根路径归共用的 443 块，GetMedia 不改，所以不依赖它）。
- 输出一律转义，不用 `innerHTML` 渲染用户内容；协议 Markdown 用自带的极小渲染器，**不透传 HTML**。
- **任务二的设计钩子（任务一先预留，不实现）**：`web-owner`（路径 `/getmedia/owner/`）将通过 nginx `auth_request` 校验 owner 身份后才下发（避免任何人下载 owner 页面代码）；服务端需要一个仅限 nginx 内部调用的"是否 owner"检查接口；owner 的服务器提取受 10 Mbps 总带宽限制，需另做并发与限速设计。

### 4.7 服务器侧可改、无需重新构建的内容 [用户]

| 内容 | 位置（服务器） | 生效方式 |
|---|---|---|
| 用户协议、隐私说明 | `GETMEDIA_LEGAL_DIR`（默认 `/etc/getmedia/legal/`）下两个 `.md` 文件 | 改文件即生效（按修改时间热加载）；**必须同时改版本号**，否则拒绝加载（见下） |
| APK 发布信息（版本、sha256、下载地址、更新说明、最低版本） | `GETMEDIA_RELEASE_FILE`（`/etc/getmedia/release.json`） | 改文件即生效；网页下载页与 `/v2/config` 读取同一份 |
| 注册开关、邀请码开关、维护提示 | `GETMEDIA_RUNTIME_FILE`（`/var/lib/getmedia/runtime.json`，放数据目录，因为管理 CLI 要原子改写它）；用管理 CLI 切换 | 即时生效 |

**协议文本机制（v3 含哈希绑定）**
- 文件首部必须含 `版本：vN　生效日期：YYYY 年 M 月 D 日`；服务端解析版本号，**解析失败则拒绝启动并报错**（不静默回退）。
- 服务端为每份文本计算 sha256，并在库表 `legal_versions` 里登记 `(文档, 版本号, sha256, 首次加载时间)`。
- **热加载规则**：新读到的文本若 `版本号相同但 sha256 不同` → **拒绝加载新文本，继续使用上一份已登记的文本**，写日志并发告警邮件（同类每天最多一封）；`版本号不同` → 登记新版本并生效，用户下次登录必须重新同意。
- `GET /v2/legal` 返回两份文本的 `{version, effective_date, sha256, text}`；App 启动时取并缓存；APK 内置的种子副本（来自 `docs/legal/`）仅作离线兜底。
- 注册请求须带客户端**实际展示的**两份版本号（及哈希）；与服务器当前版本不一致 → 409 `legal_outdated`，客户端刷新文本后重新展示并重新勾选。
- 登录响应携带 `consent_required` 与当前版本；版本变更后下次登录必须重新同意。
- 同意记录存：两份文本的**版本号、sha256、同意时间**（不存文本全文）。
- 协议文本**不改条款含义**；产品名替换只发生在 `docs/legal/` 种子文件与服务器文件，记入 DECISIONS；产品名替换后的首个版本沿用 `v1`（尚无任何同意记录），此决定记入 DECISIONS。

### 4.8 签名密钥（一把、任何地方都一样）[用户]

- **只生成一把** Media 密钥库 `getmedia-release.jks`，**免费版、完整版、调试版共用**（包名不同，不冲突）；不再依赖各机器自动生成的临时调试签名，彻底避免"这台能覆盖安装、那台不行"。
- 密钥与属性文件固定位置 `~/.android-keys/getmedia.properties`；**绝不入库**（`.gitignore` 含 `*.jks`、`*.keystore`、`keystore.properties`；泄露扫描也检查）。
- `tools/make-release-key.sh`：在用户的 Mac 上一次性生成密钥（Agent 不接触私钥与口令）。
- `tools/setup-release-key.sh`：在新的构建机（用户自己的电脑）上，从用户**自己指定的本机路径或离线备份**复制同一份密钥，权限 600。**密钥不放生产服务器**：该服务器对外提供网页、接收用户上传，一旦被攻破，攻击者可用这把密钥给所有用户签发恶意更新。
- `build.gradle.kts`：找不到密钥时 **release 与 debug 构建都直接失败**并提示运行 setup 脚本（逃生开关 `-PallowTempSign=true` 仅供明确不发布的本机试验，构建日志会打印警示）；每次构建打印签名证书 SHA-256 指纹，指纹记录在 `docs/`（指纹是公开信息，可入库）。
- 密钥丢失 = 已安装的 App 永远无法覆盖升级；因此用户的 Mac 一份 + 用户自己的离线加密备份一份（两份，均不在服务器上）。

## 5. 免费版功能清单

**真实功能（手机本地）**：单条与多链接批量提取（**音频 + 视频**，B 站/抖音）、本地导入、媒体库（全部/音频/视频）、类别、播放列表、播放与队列（含视频播放）、定时停止、本地剪辑（**音频与视频共用一套剪辑页，视频带画面、导出 MP4**）、背景与壁纸、本地诊断导出。

**账号与服务**：**首次使用必须注册/登录**（Keystore 加密会话）；账号与安全（设备列表、退出其他设备、改密码、注销、查看协议）；联系作者；"测试服务器连接"（只显示成功/失败，不显示地址）。**服务器不可达时不阻断本地功能**：已登录用户离线可用全部本地功能，仅注册/登录/找回/反馈需要联网。

**占位入口**（名称 + 一句话 + "暂未开放"；点开统一弹窗；不跳转、不联网、无业务代码/DTO/接口；静态数据生成；文案不写日期、不承诺、不做预约/投票）：多设备同步与云端备份、云端协助提取、博主主页批量提取、定时抓取与订阅、提取 Agent、AI 视频分析与重建。（占位文案属于 APK 内静态数据，改动需要重新构建。）

**明确不带入免费版**：服务器提取、服务器地址/凭据配置、失败自动上报、平台授权、Agent、博主批量、AI 重建。

## 6. 接口契约（摘要；完整版在 `docs/contracts/`，WP0 先写）

通用约定
- JSON 错误体 `{"detail": "...", "code": "..."}`；未登录 401；等级不足 403（写审计）；**他人资源一律 404**；限流 429 带 `Retry-After`；表单校验失败 422（不回显原始输入）。
- App 用请求头 `X-GetMedia-Session`；网页用 Cookie（写操作另带 CSRF 头）。
- 注册请求携带 `client`：`channel`（`android`/`web`）、`app_version`、`os`、`device`。
- 对外路径映射：客户端访问 `https://<IP>/getmedia/api/<path>`，nginx 去掉 `/getmedia/api` 后转发；本契约里的路径（`/account/…`、`/v2/…`、`/health`）均指服务端内部路径。

| 接口 | 说明 |
|---|---|
| `GET /health` | 连接测试，返回 `{ok:true}` |
| `GET /v2/config` | 版本、`registration_open`、维护提示、最低版本、最新 APK 信息 |
| `GET /v2/legal` | 两份协议的版本、生效日期、sha256、文本 |
| `POST /account/register` | 登录名、密码、邀请码（开关）、两份协议版本与哈希；返回会话 + **一次性恢复码**。`registration_open` 为假且无有效邀请码时返回 403 `registration_closed` |
| `POST /account/login` · `/logout` · `GET /account/me` | 统一失败文案、恒定耗时；返回 `tier`、`consent_required` |
| `POST /account/consent` | 重新同意 |
| `POST /account/recovery/ack` | 用户确认已保存恢复码（客户端未确认不得继续） |
| `GET /account/devices` · `DELETE /account/devices/{id}` · `POST /account/devices/revoke-others` | App ≤5 台、网页 ≤3 个；超限由用户选一个退出 |
| `POST /account/password` | 改密码（需旧密码） |
| `POST /account/recover` | 登录名 + 恢复码 + 新密码；旧恢复码作废并发新码；吊销全部会话；同账号每小时 5 次 |
| `DELETE /account/me` | 输入密码；停用并吊销会话；7 天后物理删除（含反馈文字与图片）；写删除台账 |
| `POST /v2/heartbeat` | 版本、系统、设备型号、渠道；每端每天最多一次 |
| `POST /v2/feedback` | multipart，规则见 §8 |

## 7. 服务端数据表（概要）

`users`（id `acct_…`、`login_name`、`login_name_norm` 唯一、`password_hash`、`tier`、`tier_expires_at`、`status`、`recovery_confirmed_at`、`created_at`）· `sessions`（token 哈希、user、渠道、设备名、版本、创建/最近使用/过期时间、最近 IP）· `recovery_codes`（HMAC、轮换时间）· `legal_versions`（文档、版本号、sha256、首次加载时间）· `consents`（user、两份版本号、两份 sha256、时间）· `invites`（码哈希、用途、已用）· `audit`（时间、事件、user、IP、路径、结果；**保留 30 天**）· `rate_limits`（键、窗口、计数；落库，重启不丢；**保留 30 天**）· `feedback`（id UUID、user、created_at、text、contact、diagnostics_json、image_paths、status、email_attempts、idempotency_key）· `daily_stats`（日期、注册数、活跃数；只有数字，长期保留）· `deletion_requests`（user、请求时间、执行时间）· `deletion_ledger`（user_id、删除时间；只追加；同时写入快照目录之外的文件）· `schema_version`。

## 8. 关键实现要求

**账号与注册**
- 密码 **Argon2id**，使用 `cryptography` 自带实现（沙箱实测 `cryptography 50.0.1`：内存 64 MiB、迭代 3、并行 1，单次约 126 ms）；并发哈希信号量 2；参数写入哈希串便于日后调整；WP1 在服务器规格上复测并调到单次约 100–200 ms。
- 会话令牌 32 字节随机，库内只存 SHA-256；App 90 天滑动、网页 14 天滑动；撤销即时生效；不做 refresh 轮换。
- 恢复码 16 位 base32（80 位熵），库内存 HMAC（密钥来自服务器环境）；注册后只显示一次。
- 限流（默认值，可配置）：登录每 IP 10 次/5 分钟 + 每登录名 5 次失败/15 分钟；注册每 IP 5 次/小时；恢复每账号 5 次/小时；全部落库；统一失败文案；对不存在用户做等价耗时的假哈希。
- 注册重名必然可被枚举，靠限流缓解；邀请码开关；`registration_open` 与邀请码开关均可由管理 CLI 即时切换。
- 注册开放时，所有人都可注册（可选再加邀请码）；注册关闭时，仅持有效邀请码或由 CLI 直接创建。

**反馈**（按任务书 §1.7）
- 字段、限流（每账号每天 5、每 IP 每天 10、间隔 ≥30 秒）、`idempotency_key`、诊断白名单 + 服务端二次过滤（丢弃含 cookie/token/password/Authorization/带查询串完整 URL 的内容）。
- 图片：校验魔数并 Pillow 真实解码，**限制像素总数（防解压炸弹）**，清除 EXIF/GPS，重新编码，最长边 ≤4096；随机文件名，存放在站点根之外；全站图片总量 ≤2 GB，超限拒绝新图片并告警；图片保留 90 天、文字 180 天。
- **先落库、再异步发信**；发信失败不影响用户看到"已提交"；数据库待发队列 + 退避重试，进程重启后继续。
- 邮件：纯文本；`FEEDBACK_*` 只从环境读取；收件邮箱与授权码只存在服务器环境变量文件；`contact` 只放正文，不作 Reply-To；防邮件头注入；全站每日发信上限，超出只入库不发信。**发信失败只记错误类别与 SMTP 数字码，不记异常原文**（原文可能含收件地址）。
- CLI：`feedback list / show / export / mark-handled`，邮件不可用时仍可查看（含图片路径）。**反馈库才是权威记录**。

**注销**：停用并吊销会话 → 7 天冻结期 → 物理删除账号、设备、反馈文字与图片 → 写台账。冻结期内仅管理 CLI 可恢复。

**保留期必须与隐私说明一致**：活跃信息与安全日志（审计、限流）最长 30 天；反馈文字 180 天、图片 90 天；快照最长 7 天（部署前手工备份同样留在服务器并 7 天内清理）；台账长期保留，只存账号编号与删除时间。

**备份**：每日 SQLite `.backup` 一致快照 → 受限目录（目录 700、文件 600，不在站点目录下）→ 完成后 `integrity_check` → 保留最近 7 份；**不上传任何外部位置**。恢复流程：停服务 → 换库 → `restore --replay-ledger`（重放删除台账，已注销账号不得复活）→ 启动。需实际演练一次，结果写入验收报告。已知并接受：整机丢失时快照一并丢失；平台凭据加密密钥不在快照里（任务二才涉及）。

**告警（复用邮件通道，同类每天最多一封）**：证书剩余有效期 <24 小时、磁盘水位、快照失败、反馈图片总量接近上限、协议文本哈希不符。

**管理 CLI（仅 SSH）**：注册总数、近 1/7/30 天活跃、分渠道与版本分布、按日新增；**直接创建账号并可设为 owner**、停用/启用账号、吊销会话、设为 owner、生成邀请码、开关注册、查看审计、反馈管理、恢复注销账号、执行/校验备份与恢复。

## 9. 配置与环境变量（只列名字）

`GETMEDIA_DATA_DIR`、`GETMEDIA_DATABASE_URL`、`GETMEDIA_SECRET_KEY`（HMAC 用）、`GETMEDIA_LEGAL_DIR`、`GETMEDIA_RELEASE_FILE`、`GETMEDIA_RUNTIME_FILE`、`GETMEDIA_BACKUP_DIR`、`GETMEDIA_LEDGER_PATH`、`GETMEDIA_FEEDBACK_IMAGE_DIR`、`GETMEDIA_BIND`（默认 `127.0.0.1:8700`）；邮件：`FEEDBACK_MAIL_TO`、`FEEDBACK_MAIL_FROM`、`FEEDBACK_SMTP_HOST`、`FEEDBACK_SMTP_PORT`、`FEEDBACK_SMTP_SECURITY`（`ssl`/`starttls`）、`FEEDBACK_SMTP_USER`、`FEEDBACK_SMTP_PASSWORD`；公开前缀 `GETMEDIA_PUBLIC_PREFIX`（部署模板变量，默认 `/getmedia`，仅供 nginx 模板与网页构建使用）。仓库只提供 `*.example`，全占位值（占位邮箱用保留域名 `example.invalid`）。

## 10. nginx 模板要点（`deploy/`，用户手动部署）

**总原则**：443 的 server 块（含 `ssl_certificate`，以及 80 端口的 ACME）由多个项目共用，**GetMedia 不改动它们，也不改动其他项目的 include 文件**。GetMedia 只交付以下文件，并要求用户在 443 块里加**一行** `include`：

1. `deploy/nginx/getmedia-http.conf` → `/etc/nginx/conf.d/getmedia-http.conf`（http 级）：免费路径白名单 `map`（正则键，不调全局 `map_hash_bucket_size`）、`limit_req_zone`、`limit_conn_zone`、专用 `log_format getmedia`（显式不含 `$http_cookie`、`$http_authorization`、`$http_x_getmedia_session`）。
2. `deploy/nginx/getmedia-prefix.conf` → `/etc/nginx/snippets/getmedia-prefix.conf`（放在 server 块内 include）：全部 `/getmedia/` 路由。
3. `deploy/logrotate/getmedia` → `/etc/logrotate.d/getmedia`：GetMedia 访问日志单独成文件，`daily`、`rotate 14`、`compress`（保留 ≤30 天，与隐私说明一致）。
4. 用户在 443 块里、既有 include 之后加入：`include /etc/nginx/snippets/getmedia-prefix.conf;`。**回退：删除这一行并 reload**，GetAudio、GetVideo 不受影响。

**路由（snippet 内）**
- `location = /getmedia { return 308 /getmedia/; }`
- `location ^~ /getmedia/api/`：只放行免费路径白名单（精确列出：`health`、`account/…`（register、login、logout、me、consent、recovery/ack、devices、devices/{id}、devices/revoke-others、password、recover）、`v2/config`、`v2/legal`、`v2/heartbeat`、`v2/feedback`）；白名单之外一律 `return 404`；通过带 URI 的 `proxy_pass http://127.0.0.1:8700/;` 去掉前缀后反向代理（**不用 `rewrite`**：rewrite 阶段早于 `limit_req`，会改掉 `$uri` 使认证限流的键静默失效，已由测试守护）；设置 `Host $host`、`X-Forwarded-For $remote_addr`（覆盖客户端自填）、`X-Forwarded-Proto https`。
  - 独立的精确匹配 `location = /getmedia/api/v2/feedback`（优先于前缀匹配）：`client_max_body_size 14m`；其余沿用 server 块的 `1m`。
  - 对注册、登录、恢复、反馈设 `limit_req`。
- `location ^~ /getmedia/`：静态网页，`alias` 到仓库之外的目录（如 `/var/www/getmedia/public/`），`try_files $uri $uri/ /getmedia/index.html`。`/getmedia/api/` 前缀更长，优先匹配，二者不冲突。
- `location ^~ /getmedia/download/`：APK 直链（网页「下载安装包」按钮指向这里，GitHub Release 是镜像），`limit_conn` 每 IP 3 条、全站同时下载数上限 10、`limit_rate 1m`（总带宽只有 10 Mbps，限的是单连接）。2026-12-01 之前是「每 IP 1 条 / 全站 3 条 / 300k」，300k 让一次 33 MB 下载要挂 110 秒，期间再点必然 429，手机端实测连点 6 次全被挡，故放宽。
- GetMedia 的每个 location 里：安全头同 §4.6（`add_header` 不继承，每个 location 各自声明）；不开 CORS；`access_log /var/log/nginx/getmedia.access.log getmedia;`。

**证书与端口**
- **不新增端口，不需要在云控制台做任何操作**；80 端口的 ACME 与证书续期由现有配置负责。
- **证书归属与交接**：443 块共用同一张 IP 证书，**续期任务最终由 GetMedia 维护**；GetAudio、GetVideo 在 GetMedia 开发完成后不久将退役。现状：续期任务在 GetAudio 名下。交接按 §15 第 8 步进行：**GetMedia 在交接前不得改动、停用或复制现有续期任务**；证书文件路径与 443 块里的 `ssl_certificate` 路径保持不变，交接只改"谁来续期、续期后 reload nginx"。Agent 交付新的续期任务模板（含 80 端口 ACME 验证方式、续期后 `nginx -t && reload`、失败告警）与交接手册，但不自行启用。
- 因 443 块共用：部署前先备份现有配置；`nginx -t` 通过后才 reload；部署手册写明回退步骤。
- 模板测试：配置里不得出现带 `$http_cookie`、`$http_authorization`、`$http_x_getmedia_session` 的 `log_format`；若沙箱有 nginx，用一个模拟 443 块 include 该 snippet 跑 `nginx -t`。

## 11. 工作包（WP）与依赖

三条线在 WP0 后并行：**服务端线**（WP1–4）、**Android 线**（WP5–6）、**网页线**（WP7）。契约由 WP0 冻结，各线按契约开发；改契约先改本文与契约并登记。

| WP | 内容 | 依赖 | 完成标准 |
|---|---|---|---|
| **WP0 脚手架与契约** | 仓库结构；`provenance.md`；`docs/contracts/`；`.gitignore`；`tools/` 的泄露扫描与禁用词扫描；协议种子（产品名替换，记 DECISIONS）；STATUS/DECISIONS 模板；构建与测试命令文档；`make-release-key.sh`/`setup-release-key.sh` | 无 | 扫描在干净树上通过；契约自洽 |
| **WP1 服务端：账号、注册与会话** | 配置与 SQLite 初始化、迁移框架与迁移前快照；登录名；Argon2id；注册（含邀请码、`registration_open`）；会话/设备（App ≤5、网页 ≤3）；恢复码；同意记录（版本+哈希）；协议文件加载、哈希绑定与 `/v2/legal`；落库限流 | WP0 | 单测：恢复码重置后旧码与全部会话失效；设备超限；版本变更触发重新同意；`legal_outdated`；**同版本号文本被改时拒绝加载并告警**；注册关闭时无邀请码被拒、有邀请码可注册；限流重启不丢；恒定耗时 |
| **WP2 服务端：tier、审计、config、心跳** | `require_tier`、默认拒绝路由遍历测试、审计、`/v2/config`、`/v2/heartbeat`、`daily_stats` | WP1 | free 访问测试 owner 路由 403 + 审计；遍历测试通过 |
| **WP3 服务端：反馈** | 接口、图片处理、限流、幂等、保留期清理、后台发信队列、CLI | WP1 | 任务书验收项逐条测试；SMTP 不可用仍落库；仓库内无邮箱字符串（扫描证明）；发信失败日志中无收件地址 |
| **WP4 服务端：运维** | 管理 CLI；注销与冻结期；保留期清理；快照 + 7 份滚动 + 台账重放；告警；`deploy/` 全部模板（nginx snippet、http 级配置、logrotate、systemd）与部署手册（含证书依赖说明与 443 块 include 的加入/回退步骤） | WP1–3 | 恢复演练实测；已注销账号不复活；告警去重测试 |
| **WP5 Android 基座** | **5a** 以 Audio 为底，音频部分完整跑通（含 `MediaKind` 骨架）；**5b** 再并入视频（见 §12） | WP0 | 5a 完成即为可单独验收的节点（JVM 单测通过、Mac 构建通过，回传证据）；5b 同样；真机项单列 |
| **WP6 Android free** | 风味拆分、**注册**/登录/同意、账号与安全、联系作者、占位入口、禁明文、编译期服务器地址（含 `/getmedia/api` 前缀）、统一签名配置、内置协议种子与在线刷新 | WP5 + 契约 | 反编译 free APK 搜不到重型类名/路径/邮箱（Mac 回传）；离线时本地功能不受阻 |
| **WP7 网页 web-public** | 页面（含注册）、协议渲染、下载页（读 release 信息）、Vite `base=/getmedia/` 与 `/getmedia/api/` 调用、Cookie（`Path=/getmedia/api/`）/CSRF/CSP、noindex、产物体积、禁用词扫描 | 契约；联调依赖 WP1–3 | 无头 Chromium 验证 Cookie 属性、CSP、无第三方请求；360 px 可用 |
| **WP8 验收** | `acceptance-report.md`，含义见 §17 | 全部 | 按任务书逐条给证据 |

推荐顺序：WP0 → {WP1→WP2→WP3→WP4} 与 {WP5→WP6} 与 WP7 并行推进（WP7 联调等 WP1–3）。

## 12. WP5 细则：Audio + Video → 一个本地应用

**分两步**：5a 完成下列各项中与音频有关的部分，音频版可单独构建、验收；5b 再并入视频（`VideoMuxer`/`VideoSources`、视频播放与剪辑）。不得为赶 5b 而破坏 5a 已通过的测试。

1. 先写**对照表** `docs/reports/wp5-merge-map.md`：逐文件列 Audio/Video 差异、取舍、归宿（并重新核对 §3 的统计）；以 Audio 为底。
2. **数据层**：`TrackEntity` 增加 `mediaType`；`TrackDao`/仓库按类型过滤；库页提供"全部 / 音频 / 视频"。
3. **提取器**：`DirectExtractor` 重构为"解析 → 候选 → 下载 → 抽轨或封装 → 原子保存"一条流水线；`MediaKind` 决定走抽轨（Audio）还是封装（`VideoMuxer`/`VideoSources`）；并入抖音图文配乐与 B 站浏览器兜底。
4. **播放**：音频沿用 Media3 会话；视频并入 `VideoPlaybackPanel`/`VideoSurface`；队列、播放记忆、定时停止对两种类型统一。
5. **剪辑与背景**：以 Audio 剪辑页为底；核对 Video 版差异是否为视频专有逻辑。
6. **剔除**：全部服务器调用代码、`Recreation*`、`GetVideoApi`/`GetAudioApi`、`ServerAccessStore`（死代码）；重型接口只在 `full`。
7. **测试**：迁移并改名 Audio/Video 的 JVM 单测；拖动判定等纯函数测试必须保留。
8. 版本 `0.1.0`，`versionCode` 从 1 起。

## 13. 验证环境与限制

- **服务端、网页**：沙箱内完整测试（pytest、无头 Chromium、本地模拟 SMTP、备份演练）。
- **Android**：沙箱无法访问 Google/Gradle/Maven。构建、单测、lint、反编译检查由用户在 Mac 上执行；Agent 提供确切命令并读取回传结果。可在 Mac 上执行的部分尽量打包成**一条命令**与一份结果文件。
- **服务器现状 / SMTP**：只能由用户在服务器上实测；Agent 提供只读探测脚本与邮件自检脚本。
- **真机**：全部由用户验收，验收报告中列清单并标注"未做"。

## 14. 协作规则

### 14.1 开工与交接
读 PLAN → STATUS → DECISIONS；在 STATUS 里把自己领取的 WP 标为"进行中 + Agent 标识 + 日期"；完成写 `docs/reports/wp<N>-summary.md`（做了什么、测试结果与数量、未验证项、遗留问题、下一步）并更新 STATUS。

### 14.2 目录归属与提交
服务端线只改 `server/`、`deploy/`；Android 线只改 `android/`；网页线只改 `web/`；`docs/contracts/` 与 PLAN 的修改先记 DECISIONS。每个 WP 一个分支 `wp<N>-<简述>`，小步提交，提交信息写明 WP；不强推；**合并进主分支由用户决定**。

### 14.3 连续推进与必须停下的情形 [用户]
默认**一直推进**，工作包之间不等确认。仅在以下情形停下并向用户说明：
1. 出现必须由用户决定的事项（写入 DECISIONS"待决"并明确提问）；
2. 需要用户在 Mac 上做事（构建 Android、生成密钥、真机验收），此时其他线继续；
3. 涉及生产/云控制台/防火墙/真实凭据的动作；
4. 发现与契约或本方案冲突、或需要扩大范围；
5. 测试失败且无法在当前范围内修复。

### 14.4 禁止
修改 GetAudio/GetVideo；提交密钥、邮箱、授权码、数据库、音频、构建产物；部署或改线上；把阶段报告里的服务器细节（实例 ID、防火墙规则、SSH 别名）写进仓库；测试夹具里使用真实邮箱（一律占位地址）。

## 15. 部署与上线（均由用户手动执行；Agent 只产出模板与手册）

1. 建运行用户/目录；放代码、建虚拟环境、装依赖。
2. 在 `/etc/getmedia/` 放 `feedback.env`（`root:root 600`，内容由用户填，**需另建一份，不复用 GetAudio 的**）、`legal/`（协议文件）、`release.json`（`runtime.json` 在数据目录 `/var/lib/getmedia/`，由管理 CLI 改写，无需手工创建）。
3. 安装 `getmedia-api.service`（`EnvironmentFile=` 注入）与每日快照 timer。
4. 部署 nginx：先备份现有配置；放入 `getmedia-http.conf`、`getmedia-prefix.conf` 与 logrotate 文件；在 443 块里既有 include 之后加一行 `include /etc/nginx/snippets/getmedia-prefix.conf;`；`nginx -t` 通过后再 reload；确认 GetAudio、GetVideo 的入口照常（回退：删除那一行并 reload）。**不需要**新增端口，也不需要改云控制台。
5. **上线前准备期（注册暂关）**：`registration_open` 默认关。用管理 CLI 直接创建 owner 账号并生成邀请码；用免费版 App / 网页在真实服务器上走一遍注册（凭邀请码）、登录、改密码、联系作者、注销，确认整套在真实环境里可用。陌生人此时进不来。
6. 跑验收清单（§17）；**通过后由用户用 CLI 开放注册**（可先仅邀请码，再全面开放；随时可再关）。用户也可以选择跳过准备期、一上线就开放。
7. 在 Mac 上用统一密钥构建 free APK，真机验收；发布到 GitHub Release，把版本与 sha256 写入 `release.json`。
   - 2026-12-06 网页与 API 更新，数据库 schema v32。共享解析器支持抖音分享短链。Agent 的音频归档默认抽出 M4A 音轨。会话可重命名，标题按所属账号持久化。管理台精简了完全访问模式的提示。
   - 2026-12-06 Agent 网页与 API 复验更新。增加媒体浏览器操作卡及转换、邀请码原页面入口，批量提取等后台任务先返回编号。数据库 schema 仍为 v32。
   - 2026-12-06 管理台 Agent 对话布局调整，静态发布。消息区域独立滚动，输入框从两行起，Markdown 表格与代码在 Agent 按需分块渲染。
   - **构建前先递增 `versionCode`**：发给别人的包必须比上一版大（`versionCode` 相同或更小的包会被系统拒绝覆盖升级）。已打包发出：`free` = `0.1.0 / 1`（仅本地 `adb install -r` 自测）；`full` = `0.1.1 / 2`（2026-11-19 打包，sha256 `56e47e3d53460d5f0be9ee13bbfda994031369357ce0302e92529997d36b2a41`，真机覆盖安装）；`full` = `0.1.5 / 6`（2026-11-19 打包，sha256 `10b33f950b9811d8e33756f3107305f6428822a8d46086e64646d8d8253d8a24`，装手机 2 做阶段 3 负向验证，**未发布**；对应线上仍是 release `20261119-1`，`POST /v2/tracks` 与隐私 v3 都没部署）。`full` = `0.1.6 / 7`（2026-11-19 签名构建并归档，SHA-256 `94c0558468bfcc5be6cc04f6a95996b05f929f907bb6e793dbe9581984b059fc`，待阶段 1 接口和隐私 v3 部署后再装手机 2）。`full` = `0.1.7 / 8`（2026-11-20 签名构建并归档，SHA-256 `ab92743039a8507c56af1ff3f0b77a1dcc3b93445112f2d6073b0f29f6b058b7`）。`full` = `0.1.8 / 9`（2026-11-20 签名构建并归档，SHA-256 `c25e07511ad675bafb403763b8829628cc0babb7de8ed11466e0034ebec4399d`）。`full` = `0.1.9 / 10`（2026-11-20 签名构建并归档，SHA-256 `f41fe821333e704e9a50908769b518cad238bdd1c0fd742afd5ef0477a8cdd50`，待配套 API 部署后再装）。`full` = `0.1.10 / 11`（2026-11-20 阶段 4 签名构建并归档，SHA-256 `27205bddbdac4459946ad41ee17bec947d856af3310d305b9f151b8298c72575`）。`full` = `0.1.11 / 12`（2026-11-20 阶段 5 签名构建并归档，SHA-256 `07fcbbbcbc9f33a385c6d9a6fe0edc696763276048d747b4b8df6daa2108996f`，**未安装、未发布**）。`full` = `0.1.12 / 13`（2026-11-20 归档同步与状态可见性修正，签名构建并归档，SHA-256 `682316db6a009ce29c257d560227d9c0c6685f87fad53eb6f96b60ed04e94d75`）。`full` = `0.1.13 / 14`（2026-11-20 播放不启动与恢复决策触发点修正，签名构建并归档，SHA-256 `84245d74cce7aef4573fd76c42dbf34c9454fee0bf0d8d88c2ae4a9103f17dd4`；预览包 `com.getmedia.app.full.preview` 同版本 SHA-256 `866ff8c44d600833d7b2d7e58bea9799534ecba0d9cd9d95ce35e2e749236f79`）。`full` = `0.1.14 / 15`（2026-11-20 阶段 6：统一下载入口、空壳移除、墓碑弹窗主按钮分级，签名构建并归档，SHA-256 `d64e9895fa780824e4c131cd8f020dd8648148b87f4c2d75b02f396147d7bc61`；预览包同版本 SHA-256 `a51f2aa995e51b5e19aeb2d8adcd76327f8e6041f3bf06eb3f887ed45c69dfdc`）。`full` = `0.1.15 / 16`（2026-11-20 把「重置云端恢复决策」诊断入口移出正式包：新增 `preview` 构建类型与 `src/preview` 源码集，正式包 APK 内该入口的代码与文案全部为 0；提示文案改为「下次登录或回到前台会重新询问」，签名构建并归档，SHA-256 `7c263f49fa305c8f72cccbc7a41ddd98be87fb5cbbcd547b64a325dec483f81e`；预览包同版本 SHA-256 `ecbbbbb059f0af2946dc609f3aea0c520c952b1ccfa4d7d8d4926bf4ce225e9b`）。`full` = `0.1.16 / 17`（2026-11-20 阶段 6 三处整改：批量补下载计数改为"回读确认落地才算成功"并按 id 去重、列表「云端未下载」判定与菜单同口径且回填即刷新、断网提示人话化且原始异常只进诊断日志，签名构建并归档，SHA-256 `2ebcf52c3442fc46e05ced558ac6cc000248738f3a7a2e3319e5f0b53350d2d8`；预览包同版本 SHA-256 `d64b95e8f6cb416e9fa8a4bdd6ee85326d4def78ad3e6d01ded4ff8c26491bc9`）。`full` = `0.1.17 / 18`（2026-11-20 恢复决策与「自动备份开关」解耦：关闭自动备份只是不再自动传新快照，不等于放弃恢复云端已有备份，登录后即使 `enabled=false` 也照常询问「云端有备份要不要恢复」，签名构建并归档）。`full` = `0.1.18 / 19`（2026-11-21 抖音直连提取复用访客凭证：`cookies`/`client` 提升到 companion object、已有 ttwid 复用、详情 403 先 1.5–2.7s 退避换凭证重试一次再退 WebView，签名构建并归档，SHA-256 `b90c43db3e171c8f13cc00139e8e6f2321d4ee4e035baf0eaaf92dd6bf992ae7`，**未装机**）。`full` = `0.1.19 / 20`（2026-11-21 导出页补下载口径与 `RepairRules` 对齐：`refillable` 不再把没有来源链接的 RESTORED 空壳算作可下载，本机导入的空壳单列提示「需要从原设备重新导入」，签名构建并归档，SHA-256 `6c04deeab6fab9899a64272ae930117f0c5c6e439db08bd4bf942035929588bc`，已装机）。`full` = `0.1.20 / 21`（2026-11-22 导入视频 + 视频画面全局显示开关，签名构建并归档，已发布 GitHub Release）。`full` = `0.1.21 / 22`（2026-11-22 媒体库工具栏改版：类型合并为下拉、排序/导入右对齐且导入贴最右、显示画面插在排序左侧、提示条右上角加「×」，签名构建并归档，SHA-256 `a729196fd371a50c842a9ae28136e33cc642395191d9af70a254d9a8114a6a01`；`free` 同版本 SHA-256 `9cb927a12c7bf04a7d612a0a94902ba0c23d815baa7cf000445baf6649787753`；两个包已发布 Release 并装手机 2）。`full` = `0.1.22 / 23`（2026-11-22 类型与排序下拉去掉「（当前）」文字，只用右侧勾表示选中；SHA-256 `4fc00ade0f9d73c669e113d4f96cf5f3e2c76ad5693a7bb05596852896f743aa`；`free` 同版本 SHA-256 `635ad4bb55f3017548ef2efefe24379d18eff1d70e2ec607b7a3659bb98c719a`）。`full` = `0.1.23 / 24`（2026-11-22 下拉菜单的勾紧跟文字：勾从 `trailingIcon` 挪进文字行、固定隔 6dp，菜单宽度随之收窄，SHA-256 `999e12537986cb8a5470d3380dae4b3e6cb237ef3ce911c15aea2a9690d0dbe2`；`free` 同版本 SHA-256 `60b82deb5a543a16b2a77c162deb92001a041f0a5b64eb4fb92228ad20cb996b`；两个包已发布 Release 并装手机 2）。`full` = `0.1.24 / 25`（2026-11-22 下拉菜单改成自绘行：丢掉 Material 菜单项写死的 112dp 最小宽度，菜单宽度由内容决定，勾到右边缘只剩 12dp（「手动」项宽 112→79.5dp，实测勾右留白 6→12dp、勾左留白 6dp），SHA-256 `9027b3753e2948cc5d8c0fef3d09331a5acf6eab7826de6fcc70e2d735813c53`；`free` 同版本 SHA-256 `0f0f7d7068a8696bd467b5d7fd1807e1bb758eed86e8b796a06d17c12ceb1399`；同时把 `main` 里两处注释中的 full 专属词换掉，`scan_forbidden heavy` 源码扫描首次全绿）。`full` = `0.1.25 / 26`（2026-11-22 归档行直取服务器文件：`RepairRules` 对非 B 站的 `archive` 行新增 `SERVER_ARCHIVE`，走 `ServerExtractClient.refillArchived`（只核 id 与平台/作品/分集/类型四列，不看链接），解决本机导入作品在其他设备上「云端未下载却取不下来」；SHA-256 `ce42240864e93cd840d3c3266237acb39ebe9a5b4303d4419156f655c22961fb`；`free` 同版本 SHA-256 `69056917aa579ec32d6823638416f681252c964d8d58b92c6bf836c2022a73eb`；两个包已发布 Release 并装手机 2）。`full` = `0.1.26 / 27`（2026-11-22 同键补绑定：拉取时若同键的本地行还没有 `serverId`，就补上绑定（只写服务器 id/序号/存储类型/状态，标题、文件、收藏、顺序一律不动），解决本机导入条目在服务器上有同键行却永远"改不动"的问题；另加一次性全量回填（`LibrarySyncPrefs.bindingBackfillDone`），保证升级前已推过水位也能补；SHA-256 `88729c1f443e4bcbf279c5c9311a6996ecd10255ea3dde5b216e7068c751243c`；`free` 同版本 SHA-256 `f2167b92ecf51ef5b9b4f99aab6242a2208b8a1714d4246eec3a245092a675cb`；两个包已发布 Release 并装手机 2）。`full` = `0.1.27 / 28`（2026-11-22 ①新版本提醒：免费版与完整版共用 `/v2/config` 的 `latest` / `min_version`，进前台 6 小时最多查一次，同版本只发一次系统通知，App 内弹窗可"稍后/不再提示"，`min_version` 更高时为强制更新；②自动同步触发：本机改名/云端删除后 1.5 秒防抖立即推一轮，App 在前台时每 60 秒静默拉一次，退后台即停；③内置隐私说明升级到 v3 定稿（含整理信息同步条款），**但线上仍为 v2、未部署**，`MIN_PRIVACY_FOR_SYNC = 3` 保持不变，因此本版仍不会发出任何同步写请求；SHA-256 `fb3406f790b53001c399bad3b6756e0387acb4161a6aa20e0faf5ffd0a05d539`；`free` 同版本 SHA-256 `8a10b45a18c4594b3066b7bd5f59910271123673110d43966d82b9c022ff2951`；两个包已发布 Release 并装手机 2）。`full` = `0.1.28 / 29`（2026-11-22 修复免费版更新下载错包：`/v2/config` 原先只有一组 `apk`/`sha256`（完整版），免费版点"去下载"拿到的是另一个包名的完整版安装包，装出来是另一个 App。服务端 `release.py` 的 `latest` 支持可选 `free: {apk, sha256}` 并按同样规则校验（非 https / 哈希不合法整组丢弃）；客户端新增 `UpdateTarget`，完整版取主链接、免费版只认 `free`，拿不到就本次不提示、绝不退回主链接，`UpdateChecker` 按 `BuildConfig.FLAVOR` 选择；SHA-256 `19524954cb83186f2076ed70ee62884673aaae73cd598c84dd957c3d2aff995c`；`free` 同版本 SHA-256 `e30251297828eb2f687a290e744a46680d3971143ee38a07f548823f140ab4f7`；两个包已发布 Release 并装手机 2）。`full` = `0.1.29 / 30`（2026-11-22 整理信息跨设备同步：①收藏与类别——`tracks.favorite` / `tracks.category`（存类别**路径**，如 `音乐/古风`，跨设备按路径对齐，本地自增 id 不作身份），拉取时未标脏就以云端为准并自动补齐缺失的类别层级，本机改动先落 `metaDirty=1`、推成功才清；②播放列表——`playlists` / `playlist_items` 两张表，列表按**名称**、成员按 `(platform, video_id, page)` 三元组作跨设备身份，`PUT /v2/sync/playlists` 整体替换、`DELETE ?name=` 写墓碑（复活即清墓碑），本机改名/删除把旧名称记进 `playlist_removals` 队列重放，防另一台设备把空列表又推回来；③客户端 Room 迁移 v4→v5（加 `metaDirty`、`dirty`、`syncedAt`、`playlist_removals`，旧列表统一标脏推一轮）；④服务端 schema v19 迁移并部署 release `20261122-7`，线上隐私说明同步升到 **v4**（`MIN_PRIVACY_FOR_SYNC = 3` 放行，本文一上线即可发写请求）；SHA-256 `842aa51e934238a39cf9dbf2e9230e6185c0a427c5293f419861c592afc2c84f`；`free` 同版本 SHA-256 `507d293d74bf832fedf474ac7288ccce2c79ca81f86b78e62a530fdc51333de7`；两个包已发布 Release 并装手机 2）。`full` = `0.1.30 / 31`（2026-11-22 修「作者显示成 null」：`org.json` 的 `optString` 在值为 JSON `null` 时返回字符串 `"null"`，`ifBlank` 拦不住，于是服务器上 `uploader` 为 NULL 的作品在列表里显示成 `null · 1:17`。新增 `JSONObject.text()`——键缺失 / 值为 `null` / 空串一律当"没有"，同步页、播放列表、服务端媒体三处解析统一改用；Room v5→v6 把已经落库的 `uploader='null'` 清成 NULL，因为同步是增量的、这些行不会再被拉一次，不清就永远显示 null；SHA-256 `fc5abeeb88feb3f6fdcfcba6d4f5fe879a8558dc93d662431a8c5a456ccc7bfb`；`free` 同版本 SHA-256 `4d134407b36cbc0e9b9765b2185b78e198f06c208bd0114e92f53efb3c09d750`；两个包已发布 Release 并装手机 1）。`full` = `0.1.31 / 32`（2026-11-22 删作品后列表不标脏：`removeAll` 清 `playlist_items` 时没有把受影响的列表标成"有本机改动"，于是本机列表少了几条、云端那份仍留着指向已删作品的成员，另一台设备上这个列表的项数就对不上，还要等下一次别的改动整表覆盖才谈得上以谁为准。`PlaylistDao` 新增 `idsContaining`（必须**在删成员之前**查，删完就查不到归属）与 `markDirtyAll`；`removeAll` 标脏受影响列表，并把 `onLocalChange` 触发条件从"有云端删除"扩到"列表也被动到了"；新增 `TrackDeleteListDirtyTest` 3 例（Robolectric 里 `runBlocking` 占着主线程，`removeAll` 末尾的 `withContext(Dispatchers.Main)` 会死锁，测试需 `Dispatchers.setMain(UnconfinedTestDispatcher())`）。SHA-256 `4b599e88db2fe7b0da03711af1bbaab9943229a35b7df2c0afc40334434b342c`；`free` 同版本 SHA-256 `56974df5aa4af7c5258a7471a9aca374d7fcb2b07118c6c2ab4fac674a3c1e97`；两个包已发布 Release 并装手机 2）。`full` = `0.1.32 / 33`（2026-11-23 修「装完新版就查不到更新」：进前台的自动检查同一版本内 6 小时最多一次，而装完 0.1.30 那次启动已把计时器点亮，之后每次进前台都在第一行 return，于是 0.1.31 发布后 0.1.30 的机器迟迟收不到提示。新增 `UpdateGate.shouldCheck`——查成功时连同 App 版本号一起记，版本号与记录不同（刚升级）直接放行，同版本才等 6 小时，时钟回拨按未到点处理；`UpdateChecker` 改走它，新增 `ManualCheck`（正在查 / 已是最新 / 失败），`checkNow()` 不受节流、忽略「不再提示这个版本」；「我的 → 关于」加一行「检查更新」，副标题显示结果、4 秒后复位；`UpdateGateTest` 5 例。SHA-256 `ce5b503a7eb8b6840f5b8476ff0c7aad7d32243c61a8be5dfe6afb6f030470d0`；`free` 同版本 SHA-256 `4223bd663a96f4cc938aa6dec887a759a6664bc2e24369a3907ab160072ed0e3`；两个包已发布 Release 并更新线上 `release.json`，手机待连上后装）。`full` = `0.1.33 / 34`（2026-11-23 列表成员不再静默丢失：①`writeItems` 对不上曲库行的成员不再跳过，按 `LocalIds` 确定性 id 补一条 `CLOUD_ONLY` 占位行（无文件、无 `serverId`），列表照样占位、界面标「未下载」，将来曲库行到达后被 `bindSameKey` 绑上即转正、不产生重复；本机删除队列里的键**不补**，避免复活用户刚删的作品。②`healMissing` 存量修复：历史成员指向的行可能已被删，界面按 id 找不到就整条不渲染（卡片写 6 项、点进去只有 2 条），这里借云端三元组把行补回来，只补行、不动成员与顺序。③`LibrarySyncEngine.unboundByKey` 不再排除 `CLOUD_ONLY`，否则占位行永远绑不上云端行。④列表详情未下载成员标「未下载」，面板加「下载缺的 N 项」——点了才串行下载，没有可下载来源时如实提示，不做隐式联网。⑤`MusicSheet` 新增 `tall`：Dialog 里 `fillMaxHeight` 拿不到屏幕高度，改为按 `LocalConfiguration.screenHeightDp * 0.86` 定高，内容区 `weight(1f, fill = tall)` 才滚得动（此前 6 条就溢出，且溢出部分连手势都够不到）。新增用例 3 例。SHA-256 `4d1115ddea5c197df39b635df27177a6fc55ef9baa610cce9d0760a86095819c`；`free` 同版本 SHA-256 `34dce6ceab1b6b9c50cecbcb18fe2c9b3d11376fde121ae1d85d575a5a406239`；两个包已发布 Release 并更新线上 `release.json`，手机 1 已装机验证）。`full` = `0.1.34 / 35`（2026-11-23 播放队列跟随列表：①队列不再是一次性快照——`observeSourcePlaylist` 跟随来源列表增量对齐，另一台设备加/删曲目、列表内重排都实时反映到「正在播放」的队列，当前曲目、进度与播放状态不被打断；②本机未下载的曲目照常入队（`QueueItem.playable=false`，用静音源占位），播放条提示「N 首本机未下载，播放时会跳过」，队列行内播放按钮置为禁用的下载图标；③`QueueRules.nextPlayableIndex` 在 AUTO/REPEAT 切换时跳到下一个可播项，支持绕回，全为占位则返回 null 由播放器自然停；④`jump()` 不再回写下标，避免覆盖跳过后的实际位置；⑤`playAll`/`restore` 去掉 `getOrThrow()`，缺文件的条目不再让整队崩。新增用例 4 例（跳一个 / 跳多个 / 绕回 / 全占位）。SHA-256 `4229358305616a43bf3f854f25276e8581c3a0c90e9e319bc147ba63ae3aeaa4`；`free` 同版本 SHA-256 `c2064ceeab82eef1d4409ffa786b57d69e5c12867b0e3a15b3591719eb8aa8d4`；两个包已发布 Release 并更新线上 `release.json`，手机 1 已装机验证）。`full` = `0.1.36 / 37`（2026-11-27 本机导入文件上传归档 + 媒体库改版：①**本机导入（`platform=local`）的文件真的传到服务器**——新增 `POST /v2/tracks/{id}/file`（multipart，边读边写临时文件、`ensure_room` 腾地方后原子改名），存进 `archive` 并计入全站配额；已归档的重复上传幂等。②客户端 `videoId` 改用 `loc_<uuid>` 稳定身份（不再用标题，改名不会换身份）；Room v6→v7 加 `archiveState` / `archiveTries` / `archiveNextAt` / `archiveNote`；新增 `LocalArchiveBackup`——导入即排队、网络类失败按 2/5/15/60/300 秒退避、一轮 5 次后冷却（10 分钟起、逐轮翻倍、最长 6 小时），文件超大/云端空间不足这类直接标「无法备份」不再重试；传完**不删本机副本**，播放永远读本地；云端被淘汰时标 `EVICTED`。③删除语义按平台分叉：`local` 行删除即**真删云端文件**并清 `media_path`/`bytes`/`sha256`（手机端删除也允许，不再被 `archive_protected` 挡住），平台行仍只写墓碑；墓碑同步到手机时 `local` 行静默删记录与私有副本、不弹窗。④三处统计/淘汰 SQL 去掉 `deleted=0`（墓碑行只要还挂着文件就占盘、也能被淘汰）。⑤网页媒体库重做：去掉行内全部按钮与「全部」筛选，只留音频/视频两个类型按钮 + 总数；加序号、双击标题就地改名、搜索/平台/时间范围筛选、按时长/时间/标题/大小排序、多选后批量下载与删除（删除只有一次确认）。⑥同时补上 0.1.35 未发布的通知栏修复：`seekToPrevious()` 自带「播过 3 秒先回本曲开头」，用 `ForwardingPlayer` 把它换成 `seekToPreviousMediaItem()`。`full` = `0.1.37 / 38`（2026-11-27 隐私说明 v5 + 网页媒体库改版：①隐私说明升到 v5（用户协议 v2），新增 §1.8「本机导入文件的云端备份」——把 `platform=local` 的文件上传、占用配额、按存入时间淘汰、删除即真删、注销即删这几件事写实；§1.5 原来那句「音频视频只保存在你自己设备上，不会上传」与新功能直接冲突，已改成按来源分述；§2/§3/§4/§5 同步补条目。②`LibrarySyncGate.MIN_PRIVACY_FOR_SYNC` 3 → 5：v5 是同步第一次上传文件本体，没同意过这一版的人不能替他传。③服务端 `ops.run_deletions` 之前只级联删记录、盘上的文件留着——记录一删就再也对不上文件名，永久占盘；现在注销前先收文件名、删完记录再删盘（`media.user_file_names` / `drop_names`）。④网页媒体库：恢复每行的「播放/暂停、下载、删文件、删除」四个按钮（上一版删得太狠），单击播放与双击改名保留；平台/排序改用自绘下拉（原生 `<select>` 的弹出层会盖住控件本身），筛选器拆成两行（第一行搜索/平台/排序，第二行起止日期/只看有文件），去掉页脚那段操作说明，勾选框与序号间距收紧。SHA-256 `7c97376ce3953edb29a6cfe406a5d9fc531cce56c63d76a3463d07ab539048ed`；`free` 同版本 SHA-256 `2d4471323e07262681616c7602a73b50c68cb6390226019a12813cac2b50a201`；服务端无 DDL（schema 仍 19），协议文本热加载，线上隐私 v5 / 用户协议 v2 已生效；两个包已放 `/var/www/getmedia/download/` 并更新 `release.json`。）`full` = `0.1.38 / 39`（2026-11-27 等级体系与管理员后台：①tier 从 free/owner 改成 **free/full/admin**，`full` 即原 owner 并支持到期时间，`admin` 全站唯一且永久；迁移 v20 把 owner→full、`luckyrichor`→admin，并加部分唯一索引 `idx_users_one_admin` 兜底。②完整版接口统一改成 `require_tier(*FULL_TIERS)`（full 或 admin）；`add_months` 按 UTC+8 自然月 +6、月末收敛，ops 每小时把过期的 full 刷回 free。③邀请码只有一种用途：free 升 full 6 个月（已到期的从现在算、未到期的在原到期日上叠加），码固定 1 天有效、一码一人；未使用就过期的码与已使用超过 1 天的码都被物理删除，不做追溯。④管理台新增「权限管理」「邀请码」两页（仅 admin）：账号列表带统计/筛选/排序/分页，可改等级（6 个月或永久）、重置任意账号密码、停用/恢复、撤销冻结期内的注销；改等级、改密码、停用都会吊销目标账号的全部会话。⑤admin 页头加绿色标识，非 admin 直接输地址只渲染「无权访问」。⑥登录：密码对但账号停用回 403「该账号已被停用」，密码错仍是统一文案。⑦会话 Cookie 路径改由 `GETMEDIA_COOKIE_PATH` 决定（默认 `/getmedia/`），删掉 nginx 两处 `proxy_cookie_path`，上线后浏览器需重登一次。⑧B 站 `b23.tv` / `bili2233.cn` 短链展开并保留 `?p=N`（白名单主机、仅 http/https 80/443、最多 5 跳）。⑨网页媒体库顶部加「上传本地文件」（建 `platform=local` 条目再传原件，串行、上限 200 MiB）；运维页「只记清单」→「元数据」。⑩客户端 `LibrarySyncGate.ALLOWED_TIERS = {full, admin}`，`tierExpiresAt` 持久化并参与判定（NULL 视为永久），到期本地立刻关同步入口、手动同步按钮禁用；「我的」页显示等级与有效期，free/full 可就地填邀请码兑换。SHA-256 `40e81ddc56edd7549155754ec422a54775714b852418be04b089616a3f07dc46`；`free` 同版本 SHA-256 `a05b4ed6d190c1e4f38ff35c35efc9787625d16b79299e655564d6dc6c23d9cd`；服务端 release `20261127-3`、schema **19 → 20**；两个包已放 `/var/www/getmedia/download/`，`release.json` 指向 0.1.38。）`full` = `0.1.39 / 40`（2026-11-27 永久完整版不再出现邀请码入口：①服务端 `redeem_invite` 先查库，`tier=full` 且 `tier_expires_at IS NULL` 直接回 `409 already_permanent`，**不消耗邀请码**（码还能给别人），审计记 `permanent`；此前这类账号会被算成 `base=now`，兑一次就从「永久」缩水成「6 个月后到期」。②客户端新增 `AccountRules.canRedeemInvite(tier, expiresAt)`：free 与**有时限的** full 才显示入口（前者升级、后者续期），永久 full、admin、旧 `owner` 一律不显示；永久版被管理员改成 free 或有时限 full 后入口自然回来（不另存状态）。③文案由「填一个邀请码可升级为完整版（6 个月）」改为「填写邀请码延长有效期 6 个月。」，网页成功提示改「兑换成功」。④网页 `web/shared/api.ts` 加同语义函数，公开站账号页改用；新增 4 例。⑤日期筛选框：空值未聚焦仍然全透明，聚焦且为空时叠一行自己的「年/月/日」（不透明底盖住原生字段的选中底色、右侧 32px 让开日历图标、窄框溢出裁切），一按数字键就撤掉把原生字段交回来，退格/方向键不算；新增 6 例。SHA-256 `64b27db4420ecab3ed1de810f225f10eb1f94314837aec56b8522b1355d93ef6`；`free` 同版本 SHA-256 `c0ecd4f1a5251a9af46192d4a76bfbc13aa8b4737e1c9410c820d31c30f49ee9`；服务端 release `20261127-4`（只换 `server/getmedia/service.py`，无 DDL、schema 仍 **20**）；两个包已放 `/var/www/getmedia/download/`，`release.json` 指向 0.1.39。）`full` = `0.1.40 / 41`（2026-11-28 「本地曲库为空」点「立即备份」的确认框按云端真实份数说话：`BackupManager.UiState` 新增 `cloudCount`（`-1` = 没查到），`backupNow()` 拦下空库时用 `withTimeoutOrNull(1500)` 查一次真实份数；`BackupCard.emptyBackupMessage()` 分三档——查不到份数只说规则「云端最多保留 3 份备份。备份满时上传会移除最久的备份。」，0–2 份只报「云端现有 N 份备份（上限 3 份）。」，满 3 份才加「上传会移除最久的备份。」。SHA-256 `aa521da9d9bb2df82d74b59dcdffc42f01de93643a6862f66548575fed90a508`；`free` 同版本 SHA-256 `d05f074121176295c0d3fbc2c2d838e6d6654337bffeb2f8ca1f81958c875874`；服务端无 DDL（release 仍 `20261127-9`、schema **21**）；两个包已放 `/var/www/getmedia/download/`，`release.json` 指向 0.1.40，GitHub Release `v0.1.40` 只挂免费版。）`full` = `0.1.41 / 42`（2026-11-28 三件真机故障一起修，根因都不在"显示"层：①**视频条目跑到「音频」分类**——播放列表成员对不上曲库行时补的占位行把 `mediaType` 硬编码成 `AUDIO`，而云端播放列表只存 `platform/video_id/page`，本来就没有类型。改成 `MediaKind.UNKNOWN_NAME`（空串）：媒体库两个类型页签都用 `mediaType == kind.name` 严格比较，占位条不再冒充音频，措辞退化成「项」。②**猜错了纠不回来**——补绑定的候选按 `mediaType` 相等筛，占位行 `AUDIO` vs 云端 `video` 永远选不中。抽 `TrackEntity.isPlaylistPlaceholder()`（`serverId==null && CLOUD_ONLY && confirmedTitle==null`），改成"先按类型相等找，找不到再放行占位行"，绑定时按云端把类型与标题都改回来；存量行由 `LibrarySyncRunner.repairPlaceholderTypes()` 每轮抹成"未知"（幂等，只改一列）。③**另一台收不到改名/新增**——`applyPage` 的 `.coerceAtLeast(since)` 把服务端重置后的水位钉死在旧值，服务端已从 0 重发全量、客户端却每轮都拿一个永远高于全库最大序号的值去问，只得到空页；去掉 clamp。④**孤儿行卡死上传**——`serverId` 指向已被硬删（无墓碑）的云端行时，`eligible()` 第一句就返回 false，既不上传也不进「上传本机新增」计数，界面显示「0 条，点不了」；`pull()` 新增 `reconcileOrphans()`：从 0 拉到尾且完整收完时用云端 id 全集（含墓碑）比对，查无此行的清掉 `serverId` 那组列——有文件 → `LOCAL_ONLY` 重新排队，没文件 → `RESTORED` 交给 `RestoredMatcher`；触发用每账号一次的 `cloudReconcileDone`，增量拉取一律不对账。⑤`SnapshotReader` 用 `optString` 读可空字符串，JSON `null` 会变成字面量 `"null"`（恢复出来的本机导入条目带假来源链接），改 `optStringOrNull(...).orEmpty()`，上传时也把存量 `"null"` 当空串。SHA-256 `1869d008be9f23dd0691f3de58f296a2709366a5186b3d9aac79d64eb753c95e`；`free` 同版本 SHA-256 `d159ab27b6bcd1aed2403615fee6332814bec69698888ff19e5e9591eee554c0`；服务端无 DDL（release 仍 `20261128-2`、schema **21**）；两个包已放 `/var/www/getmedia/download/`，`release.json` 指向 0.1.41，GitHub Release `v0.1.41` 只挂免费版；`full` = `0.1.44 / 45`（2026-11-28 本机原件的上传与下载闭环（0.1.42 / 0.1.43 是同一批修复的中间构建，只装在这两台手机上、从未发布：0.1.42 的放回只覆盖 `UNABLE`，0.1.43 改成按 versionCode 判、每版一次）：①**上传必然失败的服务端配置**——同机其他项目在 443 的 server 块里留了 `client_max_body_size 1m`，而 `location = /_getmedia_owner_check` 没写这一项就继承了它：子请求本身不读 body（`proxy_pass_request_body off`），但大小检查发生在 location 匹配之后、与是否转发 body 无关，于是**主请求**超过 1m 就被这个子请求判 413，`auth_request` 拿到 413 后只回 500（手机侧看到「服务器暂时不可用」；nginx error.log 里是 `client intended to send too large body` + `auth request unexpected status: 413`）。子请求显式 `client_max_body_size 0`，owner 接口 210m → 1024m（归档池 5 GiB，210m 只够 200 MiB 以内的素材）。②**一次断网就把原件判成永久失败**——边缘在请求体传到一半时回的是**空 body 的 400**，`LibrarySyncJson.error` 把它映射成 `INPUT`，而 `LocalArchiveBackup.permanent()` 对 `INPUT` 直接判「重试也没用」，那份原件从此不再备份（`archiveNote` 界面上又不显示，用户以为备份好了）。改成「没有业务码的 400 一律按可重试处理」——应用自己的错误一定带 `code`（`errors.ApiError` 构造时必填），能回裸 400 的只有边缘。③**存量放回**：`LibrarySyncRunner.retryBackupsOnce()` 用 versionCode 判「每个版本一次」，把本账号 `UNABLE` 与「`PENDING` 但 `archiveNextAt` 还在很远未来」的本机导入行清零次数与退避，升级后立刻重试一次；`DONE` / `EVICTED` 不动。④**下载进度**：`ServerDownload.fetch` 早就有 `onProgress`，是 `fetchStored` 一路丢掉了；现在从 `CloudSyncFull.download` 经 `DownloadCenter`、`ServerExtractClient` 全部透传，新增 `DownloadProgress`（唯一 StateFlow，只记当前一条、不猜总长度）与 `DownloadLine`——进度条长在**正在下载的那一条**自己的下半部分（「正在下载 45% · 68.2 / 162.4 MB」+ 细条），不挂在页面底部（那里是正在播放）；下载中该行的「云端未下载」标签暂时让位，导出页在自己的缺文件提示下也画一条。⑤顺手修掉 0.1.41 在 `SnapshotReader` 注释里带进 main 的 full 专属类名，免费版禁用词扫描重新全绿。真机结果：手机 A 上传 162,446,384 B 成功（`tracks.id=79` → `storage=archive`、`bytes` 一致、`media_path` 有值、`updated_seq=8`），手机 B 拉到后归在「视频」并下载完成（首次 200 + 续传 206 补齐）。SHA-256 `ec4ab429179e43998782dc0a5b1ddbbbec97cb8641055cc234f52e7e4c4c2811`；`free` 同版本 SHA-256 `1ce920cafdacd61d269ce3d3b7a07497d78828a081738966f89a1aba1e828348`；服务端无 DDL（release 仍 `20261128-2`、schema **21**），nginx 片段已部署并 reload；两个包已放 `/var/www/getmedia/download/`，`release.json` 指向 0.1.44，GitHub Release `v0.1.44` 只挂免费版；两台手机已用 `adb install -r` 覆盖安装。`full` = `0.1.45 / 46`（2026-11-29 改名跨设备同步与「无法备份」可见性）：①**改名只在一个设备上生效**——真机现象：手机 B 把《出山》改成《出山3》，服务端 `tracks.id=77` 的 `title` 与 `updated_seq=9` 都已经变了，手机 A 却一直显示《出山》。根因在 `LibrarySyncEngine.mergeServer` 的标题规则：`localTitleOverride` 被当成**永久**的「本机改名优先」，只要一台设备上曾经改过名（哪怕是在还没绑定云端、根本推不上去的时候改的），这一行就再也收不到别的设备改的名字；更糟的是它在挡掉标题的**同时**把 `serverSeq` 写成了新版本号，此后「版本前进才合并」也不再成立，增量拉取连这一行都不会再送——两边都够不着，永久卡死。改成「服务器这一行确实没变才保留本机改名」：`serverMoved`（版本前进 **或** 标题与 `confirmedTitle` 不一致）时服务器赢，并**清掉** `localTitleOverride`；`applyPage` 的合并触发条件也补上「标题漂移」，让版本号已经追上的行仍能被纠正。②**存量对齐**：`LibrarySyncRunner.alignTitles()` 处理「`confirmedTitle` 早就是服务器新名、`title` 还停在旧名、`localTitleOverride` 有值、没有待推送草稿」的行（正是旧规则留下的分叉），就地改成服务器已确认的名字并清 override；`LibrarySyncPrefs.fullResyncVersion()` 让**每个版本升级后全量拉一次**（增量水位不会重发已记错的行），全量拉完再跑对齐，然后才记版本。新规则下本机改名必须走草稿队列（`LibraryLocalEdits.markTitleEdited` → `LibraryTitlePush`），不再靠一个永不失效的本机标记。③**「无法备份的原因」有界面了**——`tracks.archive_note` 一直只写不显示，同步摘要还说「可到条目详情看原因」而条目详情根本没有这一项。现在曲库条目行内在 `UNABLE` / `EVICTED` 时直接挂一行红字（`未备份 · 请求被服务器拒绝` 之类），「设置 → 曲库同步」下方新增「本机文件备份」区块逐条列出条目与原因，并注明这些文件换机后取不回来；摘要文案同步改指向该区块。④用例：`serverRenameWinsOverStaleLocalOverride`、`serverRenameIsAdoptedEvenWhenSeqAlreadyCaughtUp`（复现 `serverSeq` 已追上的死结）、`localRenameSurvivesPullWhenServerRowDidNotChange`、`staleLocalRenameIsAlignedToConfirmedTitle`、`pendingDraftIsNeverAligned`。真机结果：两台手机装 0.1.45 后打开应用，升级触发的全量对账把手机 A 的《出山》改成《出山3》，与手机 B 一致。SHA-256 `df99cd899808214df344142cc9a2e86df643ea61daaa6eeff6d5fd92774e4395`；`free` 同版本 SHA-256 `838cca09fabc785786dd1745fc9f46713a881ce5b79182dfb911e8b7f661e598`；服务端无 DDL（release 仍 `20261128-2`、schema **21**）；两个包已放 `/var/www/getmedia/download/`，`release.json` 指向 0.1.45，GitHub Release `v0.1.45` 只挂免费版；两台手机已用 `adb install -r -d` 覆盖安装。`full` = `0.1.46 / 47`（2026-11-28 下载可取消 + 草稿基线修正）：①**下载可以取消**——进度条右侧多了「取消」。取消挂在发起这次下载的 Job 上（`DownloadProgress.start(trackId, title, onCancel)`），但**光 cancel 协程停不下来**：读流是阻塞 IO，取消只在挂起点生效，一条 200 MB 的下载要等整条传完才"取消成功"。真正生效靠 `ServerDownload` 写盘循环里每 64 KB 一次的 `cancelled()` 检查（抛 `CancellationException`，`catch (IOException)` 不会误吞，`response.use` 照常关连接）；已落盘的 `.part` 保留，下次点下载按 Range 续传。取消只对正在传的那一条生效（`cancel(trackId)` 比对 trackId），回调取走即置空，连点两下不会重复取消；发起方拿不到 Job 时 `cancellable=false`，界面不画一个点了没反应的按钮。调用链一路透传：`CloudSyncFull` → `DownloadCenter` → `ServerExtractClient`（`refillOriginal` / `refillArchived` / `fetchStored`）→ `ServerDownload`。取消不是失败：`operate` 只说「已取消下载」不弹红色错误，`RefillBatch` 整批停下并保留已下好的几项（以前 `runCatching` 会把它算成"这一项失败"然后接着下下一项），导出页与同步设置页同理。②**顺带修掉一个会覆盖别人改名的隐患**——`LibraryTitlePush` 在草稿没有 `pendingTitleBaseSeq` 时拿**当前** `serverSeq` 兜底当基线，于是 base 永远等于服务器版本、每轮同步都判定"我改完之后没人动过"，把旧名字 PATCH 回去；另一台设备刚改的名下一分钟就被覆盖。现在没有基线一律按服务器为准收尾（先 `GET` 核对，名字恰好一样就静默采纳，否则计入 `conflicts` 提示「已改用云端标题」），一次 PATCH 都不发。③用例：`cancelOnlyFiresOnceAndOnlyForTheActiveTrack`、`cancelWithoutCallbackDoesNothing`、`finishDropsTheCancelCallback`、`cancelIsOfferedOnlyWhenTheDownloadCanActuallyBeStopped`、`cancelIsVisibleAndFiresTheRegisteredCallback`、`cancelStopsMidwayAndKeepsThePartForResume`（MockWebServer 512 KB 正文，验证提前停且 `.part` 留着）、`cancelStopsTheBatchAndKeepsWhatAlreadyLanded`、`draftWithoutBaselineAdoptsServerTitleInsteadOfPushing`、`draftWithoutBaselineThatAlreadyMatchesIsAdoptedQuietly`。真机结果：手机 B 把《出山3》改成「3」，服务端 `updated_seq` 9→11，手机 A 在一分钟内跟着变成「3」且没有反向推送；随后把标题恢复成《出山》。SHA-256 `1fa7e355aee6c042c5b13ccd74ce20c57cbc4e78f95fd76c4a7ef3bcbb03be21`；`free` 同版本 SHA-256 `fd0a6594eaab67e073a791c20f977d45a3e34ef61f75e2543927851f66815c5e`；服务端无 DDL（release 仍 `20261128-2`、schema **21**）；两个包已放 `/var/www/getmedia/download/`，`release.json` 指向 0.1.46，GitHub Release `v0.1.46` 只挂免费版；两台手机已用 `adb install -r -d` 覆盖安装。`full` = `0.1.47 / 48`（2026-11-28 本机导入的自动上传有了进度条）：①**用户看不到上传**——导入音频/视频后会自动传原件，但 `LocalArchiveBackup` 只往 `tracks.archive_state` 写状态、从不回报字节，界面上一个字都没有；而且导入到真正开始传之间还有一段空档（要先由 `LibraryUploader` 推元数据拿到 `serverId`，`CloudSyncFull` 的 `writeBack` 才会把 `archiveState` 置成 `PENDING`），这段时间看起来完全像「什么都没发生」。②**新增 `UploadProgress`**（与 `DownloadProgress` 分开的两个槽位，不共用一个）：下载是用户点的、随时可能和后台自动上传撞在一起，共用一个槽位会让两条进度互相覆盖；上传在同步轮次里串行，所以「同一时刻只有一条」各自成立。`update()` 只认当前 `trackId`，批处理换下一条时上一条晚到的收尾回调不会把新一条改乱。③**进度只在真写给 socket 时回调**——`LibrarySyncClient.uploadFile` 用 `ForwardingSink` 包住文件那一段 `RequestBody`，`write()` 里累加并回调；包在**文件那部分**而不是整个 multipart，分母才是文件长度（multipart 的 `contentLength` 含边界与表单头，百分比会从个位数起步）；也不是「从内存读出来」就算，否则进度会先跑满再卡住等网络。④**界面**：`DownloadBar.kt` 抽出 `TransferLine`（图标 + 文案 + `45% · 68.2 / 154.9 MB` + 3 dp 细条），`DownloadLine` 与新的 `UploadLine` 共用同一套画法，只有图标与文案不同；条目行内在 `ArchiveState.PENDING` 且不在上传时显示「等待备份到云端」（带上 `archiveNote`），上传一开始就换成进度行，「未备份」红字在上传期间让位，`finally { finish() }` 保证成功/失败/取消都不会把进度留在界面上。⑤顺手修掉一个显示瑕疵：`formatSize(0)` 是 `-`（列表里表示「未知」），而上传第一帧必然是 0 字节，会显示成「0% · - / 154.9 MB」；`trailing()` 改用 `sizeText()`，0 字节显示「0 B」。⑥**`onLocalChange` 撞锁重试**：`LibrarySyncRunner.run()` 用 `mutex.tryLock()` 单飞，撞上另一轮直接返回，而导入后只排一次 1.5 秒防抖的 `onLocalChange`——撞锁就白等最多 5 分钟（前台轮询 `pullOnly` 只拉不传）。`run()` 改返回 `Boolean`（撞锁 false），`onLocalChange` 最多重试 4 次、间隔 5 秒。⑦用例：`uploadProgressIsVisibleWhileUploadingAndGoneAfterwards`（进上传前已点亮、分母是文件长度、两帧 50%/100%、结束后为 null）、`failedUploadAlsoClearsTheProgressLine`、`eachTrackInTheBatchLightsItsOwnLine`、`UploadProgressTest` 5 例、`UploadLineRenderTest` 5 例（含「下载与上传同时各占一行」与「0 字节不显示成 -」）、`uploadFileReportsBytesAsTheyReachTheSocket`（MockWebServer + 256 KB 文件，钉住 okio 真写出去才回调、分母是文件长度、请求体没把文件包两遍）。基线 full 669 → **683**、free 401 → **411**。SHA-256 `fb38f0f5a02b5f95860f057634e4bc081512e563e059b9bd76db4006ebea97b2`；`free` 同版本 SHA-256 `7db477155b98c234e2e9c2f8d0a29b9be57b745433a8c7ab782ff44ca417a27a`；服务端无 DDL（release 仍 `20261128-2`、schema **21**）；两个包已放 `/var/www/getmedia/download/`，`release.json` 指向 0.1.47，GitHub Release `v0.1.47` 只挂免费版。）`full` = `0.1.48 / 49`（2026-11-28 删本机导入条目连带删云端、量词统一「个」、网页端放到 1 GB、413 说人话）：①**手机上删掉「本机导入」的条目，云端那份没删**——`TrackRepository.removeAll` 的意图写得很清楚（`local` 行一删就连云端备份一起删，否则留下「看不见、删不掉、还占配额」的孤儿），也确实把 `local` 行并进 `wanted` 交给 `cloudSync.queueRemovals`；但 `LibraryLocalEdits.queue` 用 `canQueueCloudDelete` 过滤，而它最后一句是 `restoredKey() != null`——`restoredIdentity` 只解析 bilibili（BV 号）与 douyin（作品号），`local` 落到 `else -> null`，于是**本机导入的条目一条都进不了删除队列**，云端行与归档文件原地不动（另一台手机还能看到、还能下回来）。讽刺的是 `LibraryRemovalReplay` 真正发请求用的是 `op.remoteId`（= `serverId`）+ `op.expectedSeq`（`If-Match`），`videoKey` 只用来做「删完又加回来就取消这次删除」。修法：新增 `localIdentity(track)`——`platform == local` 且 `videoId` 非空且 `mediaType` 可认（audio/video）时返回 `RestoredIdentity("local", videoId, 1, kind)`；`identityOf(track) = track.restoredKey() ?: localIdentity(track)`，`canQueueCloudDelete` 与 `queue()` 都改走它。**不按 `loc_` 前缀筛**：0.1.36 起新导入的行是 `loc_<uuid>`，更早的行 `videoId` 还是导入时标题算出来的旧身份（`AppDatabase` v6→v7 迁移注释里明说「不猜、不迁移」），按前缀筛会让老行的删除继续漏。**不改 `restoredIdentity`**：它同时被 `RestoredMatcher`（从清单恢复的匹配）与 `ServerExtractClient`（取回文件后核对身份）使用，给 `local` 加分支会改变那两处语义。服务端不用改——`delete_for_sync` 里 `local = (platform or "").lower() == "local"`，只有 `storage == "archive" and not local` 才回 409 `archive_protected`；`if local and media_path: self._unlink(...)` 即时清盘，SQL 里 `clear = ", media_path=NULL, bytes=0, sha256=NULL, storage='metadata', cache_expires_at=NULL" if local else ""` 把四个字段清回默认；重复重放幂等（`if current["deleted"]: return current`）。②**量词统一用「个」**（用户要求：不用「首」、也不写「文件」）：`MediaWording.counted(kinds, count)` 去掉 `music` 分支（原来音频走「N 首」、其他走「N 个音频/视频」两套口径），`categoryCount` 不再传 `music = true`，`deleteOneQuestion` 的音频分支「删除这首音频？」→「删除这个音频？」；`CloudBackupsDialog`（「管理云端备份」列表）、`BackupCard`（「上次备份：N 个」）、`RestoreDialogs`（「本地新增 N 个，跳过 N 个」）、`RestoreDecisionSheet`（两处「云端有备份（N 个）」）、`QueueBar`（「N 个本机未下载」「1 个」）、`LibraryScreenV2`（三处）一并改，共 10 处。③**网页端上传上限 200 MiB → 1 GB**：`UP_LIMIT = 1024 * 1024 ** 2`、`FILE_LIMIT = UP_LIMIT - 1 MiB`（multipart 还有边界与表单头几百字节，文件本身要略小于请求体上限）。原来那个 200 MiB 是**前端自己挡的**（注释还停在「nginx 只有 210m」的年代），0.1.44 把 `location ^~ /getmedia/owner/api/` 提到 `client_max_body_size 1024m` 之后这道限制就没必要了；手机端本来一个检查都没有（`importAudio` 只看 `length() > 0`），真正的边界是 nginx 1024 MiB 与归档池 5 GiB（`ensure_room` 只有单个文件比整个配额大才回 409 `quota_exceeded`）。④**413 说人话**：`LibrarySyncJson.error` 原来把 `status in 400..499` 一律映射成 `INPUT`（「请求被服务器拒绝」），而 `LocalArchiveBackup.permanent()` 把 `INPUT` 判成「重试也没用」，于是「文件太大」被当成永久失败、那份原件从此不再备份。应用自己的配额错误回的是 409 `quota_exceeded`，**413 只可能来自边缘**，新增独立分支：`INPUT` + 「文件太大，服务器不接受这么大的上传（单个上限 1 GB）」、`code = too_large`。⑤用例：`LibraryLocalEditsTest` +5（`localImportedArchiveRowCanBeRemovedFromCloud`、`platformArchiveRowIsStillProtected`、`localRowWithoutStableIdStaysLocalOnly`、`localRowWithoutKnownTypeStaysLocalOnly`、`otherAccountLocalRowIsIgnored`）、`LibraryRemovalReplayTest` +2（`localImportedRowQueuesARealCloudDelete` 断言 `op.platform == "local"` / `op.videoKey == "loc_6f1c"` / `remoteId=82` / `expectedSeq=23` 且队列清空、`localArchiveIsNotTreatedAsProtected`）、`LibrarySyncClientTest` +1（`tooLargeUploadSaysTheFileIsTooBig`，MockWebServer 回 413 + HTML）；`BackupCardRenderTest` / `MediaWordingTest` 跟着改口径。基线 full **691**、free **411**、网页 vitest **259**，全 0 failed；`scan_forbidden heavy` / `legacy` / `scan_leaks --all`（626 个文件）全绿。SHA-256 `60ff02d07dbcad4068c207f264fbd7e15816b63a62b65d52ac948fbbc42cb6e3`；`free` 同版本 SHA-256 `c10dbe5404891cfd0488b3ca6b13e21a3d532cf4def7601b89d74843503663a7`；服务端无 DDL（release 仍 `20261128-2`、schema **21**）；两个包已放 `/var/www/getmedia/download/`，`release.json` 指向 0.1.48，GitHub Release `v0.1.48` 只挂免费版；两台手机已用 `adb install -r -d` 覆盖安装。）

`full` = `0.1.49 / 50`（2026-11-29 账号隔离 + 五处界面修正）：①**换账号还能看到上一个账号的条目**——根因是三层：老行的 `accountKey` 全是 NULL（从来没有「这条归谁」这回事）、行 id 只由 `platform:key` 决定（两个账号的同一作品会撞主键，后插入的那条被 `insertIgnore` 静默丢掉）、文件全在 `filesDir/audio|video` 一个公共目录。三层一起补：新增 `AccountScope`（`current()` 取会话里的登录名、`norm()` 去空格转小写、`dirName()` 转成安全目录名，未登录是 `local`）；所有读入口一律 `accountKey IS :account`（用 `IS` 不用 `=`，差别只在 NULL，正好表示"未登录"）；`LocalIds.localId(account, platform, key, page)` 把账号拌进 SHA-256 的 seed（未登录时退化成老公式，老行 id 因此不变）；文件按账号分目录 `filesDir/accounts/a_<账号>/audio|video`。②**迁移** `AccountScopeMigration`：认领（`UPDATE tracks SET accountKey=:a WHERE accountKey IS NULL`）→ 重算 id（`rewriteId` + `remapPlaylistItems`，目标 id 已被占用就保留旧 id、不合并）→ 搬文件（`renameTo`，跨卷退回复制+删源；文件不在则 `localPath` 原样不动，界面继续显示「文件缺失」）。幂等靠 SharedPreferences `account-scope/migrated-v1`，但有新认领行时会重跑；在 `GetMediaApp.onCreate`、`AccountService.login`/`register` 里触发。**升级时登录的是哪个账号，历史行就归谁**——老行没有任何账号痕迹，这是唯一能做的选择。③**读口径三种**：`allOf(account)` 严格本账号（界面列表）、`allVisible(account)` = 本账号 + `accountKey IS NULL`（同步判重/上传/归档/改名草稿，升级后还没认领的老行与未登录时导入的条目都得算进来）、`allNow()` 全库（只给迁移与测试）。**别的账号的行一个都不包含**。④**播放列表成员**：列表本身仍全设备共用，成员要过滤——`PlaylistDao.itemsVisible(playlistId, account)` 用 `LEFT JOIN tracks` + `(t.id IS NULL OR t.accountKey IS :account)`，保留"行真的不存在"的占位（界面显示「条目缺失」），只隐藏"属于别人"的。⑤**`upsertLocal` 必须显式带 `accountKey`**：`REPLACE` 是整行替换，不带上就会把已有行的账号清空、该行随即从当前账号列表消失。⑥**切账号时播放队列要清**：内存里的队列是上一个账号的行 id 与文件路径，新增 `PlayerHolder.onAccountChanged()`——停播、清队列、清 `PlaybackMemory`，再按新账号 `restore()` 重建；登录/注册/退出/注销/找回/401 失效六个入口都接上（`AccountService.deleteAccount()` 顺带把注销流程里 UI 直接调的 `SessionStore.clear()` 收回到 service 层）。⑦**界面五处**：账号页四个动作（退出登录 / 注销账号 / 让其他设备全部退出 / 让某一台设备单独退出）都先弹 `ConfirmAsk` 确认窗（注销原本就有密码确认，保持不变）；「我的 → 关于」把版本号并到「检查更新」行右侧的值里；「本机存储」改成纯展示行（`SettingRow` 的 `onClick` 可空，null 即无点击涟漪、无箭头），行内直接写「N 个条目保存在本机 + 占用容量」，不再弹一个只有关闭按钮的空窗；提取页与服务器提取页在「粘贴剪贴板」与「清空」之间加「文件命名」输入框（`NameField`，占位文字点一下就消失、粘贴新内容清空、文件生成后立刻清空、批量按「名字 1 / 名字 2」加序号，`localTitleOverride` 一并写入，免得下一轮同步被服务器标题盖掉）。⑧`formatCapacity` 与 `formatSize` 分开：前者只在「本机存储」用、去掉 `.0`（`1 GB`），后者被下载/上传进度共用、必须保留一位小数（`77.5 MB`）。⑨用例：`LocalIdsTest` 改写 +3（账号进 key、大小写与空格归一、未登录独立命名空间）、新增 `AccountScopeMigrationTest` 14 例（认领/未登录不认领/内容不变/id 重算/列表成员跟着改/不碰别人行/音视频分目录/文件缺失保留 null/二次跑 0 变更/事后新行仍认领/`observeAll` 按账号/同作品两行/`dirName` 安全性）、`LibrarySyncEngineTest.anotherAccountsRowsAreNotAdopted` 改成「前一个账号那行不动 + 当前账号新建自己一行」、`ServerExtractViewModelTest` +3（命名带序号、空名保留服务器标题、粘贴新内容清空名字）。基线 full **712** / free **428**、网页 vitest **260**，全 0 failed；`scan_forbidden heavy` / `legacy` / `scan_leaks --all`（626 个文件）全绿。SHA-256 `119c0caf5e03f27e04ea016815a4094bc4621d488a4a7e37289d335d92e10b5f`；`free` 同版本 SHA-256 `ef1e30694411d1db0b8048a88c2172040ac6881ce9c5451c9f8ae68a9ce2cf32`；服务端无改动（release 仍 `20261128-2`、schema **21**）；两个包已放 `/var/www/getmedia/download/`，`release.json` 指向 0.1.49，GitHub Release `v0.1.49` 只挂免费版；两台手机待 `adb install -r -d` 覆盖安装。

`full` = `0.1.50 / 51`（2026-11-29 新版本提示只留两个按钮）：用户要求「检查更新出现新版本时，只要『更新』和『忽略』两个按钮」。原来三个（稍后 / 去下载 / 不再提示这个版本）里，「稍后」与「不再提示」的差别只在"下次启动要不要再问一遍"，用户看不出来，只觉得选项多。`UpdateDialog` 改成 `confirmButton = 更新`、`dismissButton = 忽略`，删掉 `onLater` 参数；点空白/返回键与「忽略」同义（界面上只有这一个退出口，手势就该一致）。**「忽略」不等于放弃更新**：`UpdateChecker.checkNow` 本来就不看忽略标记，设置页「检查更新」照常能查、下次出更新的版本也会重新提示。服务端把 `min_version` 抬到当前之上时（`mandatory`）仍然只给「更新」——这类版本带服务端不兼容改动，留着旧版只会一直报错。新增 `UpdateDialogRenderTest` 4 例（普通版正好两个按钮且旧文案一个都不在、忽略回调、更新回调、强制版没有忽略）。基线 full **716** / free **432**、网页 vitest **260**，全 0 failed。SHA-256 `cd1e0c1c8617996d8def5eb2c75c590d74e0ed3ea7e60b7ea60d530b1fe88d2f`；`free` 同版本 SHA-256 `460af1c1d6425819fc998afd44f42fe18222f1219485bbc7c400389bd995d0fc`；服务端无改动（release 仍 `20261128-2`、schema **21**）；两个包已放 `/var/www/getmedia/download/`，`release.json` 指向 0.1.50，GitHub Release `v0.1.50` 只挂免费版；两台手机待 `adb install -r -d` 覆盖安装。

`full` = `0.1.51 / 52`（2026-11-29 备份与类别不再跨账号，真机验收 0.1.49 时发现）：①**备份快照装进了别的账号的条目**——`MetadataSnapshot.build(tracks = db.trackDao().allNow())` 是"一台手机一个库"年代的写法，0.1.49 按账号隔离之后它变成"整台设备的库"。真机实测：两台手机都登录着 luckyrichor、库里躺着 owner1 的 4 条（诺言 / 出山 / pretty boy / 老友记），自动备份把这份清单传成了 **luckyrichor 的云端备份**（`bkp_717a36ddb9196591`、`bkp_489c5d261f026cb4`，解压 payload 的 `tracks` 就是那 4 条）。拿这份备份在新设备上恢复，owner1 的条目会以 luckyrichor 的身份重建一遍，等于把隔离又抹平。修法：快照与"本机有几个条目"（`localContentCount`，空库确认要用）都改走 `allVisible(account)`（本账号 + 还没归属的老行，与同步判重同一口径）。②**类别跨账号**——`CategoryRepository.recursiveTracks` / `delete` 也在用 `allNow()`：A 账号点"播放整个类别"会把 B 的条目一起播，删类别更糟，B 的文件会被真删。改成 `allOf(当前账号)`；类别本身仍全设备共用，删除时**别的账号的行不删**，只把它们放回「未分类」（`moveDirty` 到 `DEFAULT_CATEGORY_ID`），文件与其它字段一个都不动。③`RedownloadRunner.pendingIds()`（恢复后统计"待下载"）同样改按账号。④用例：新增 `BackupAccountScopeTest` 2 例（快照只装当前账号的条目、别人的条目不算"我有内容"——两条在改回 `allNow()` 时都会红，已反向验证）、`CategoryAccountScopeTest` 2 例（播放类别只看自己、删类别不动别人的行且把对方放回未分类）；`SessionStore.setForTest()` 是给这类测试的会话入口（Robolectric 没有 Keystore，落不了盘）。基线 full **720** / free **436**、网页 vitest **260**，全 0 failed。SHA-256 `a8a886ac64dba63e68169bbcd751e168320b962c599374cf30c4f7a9cb54fa08`；`free` 同版本 SHA-256 `3b8413d7a675abdf816bbdc26e83cb7a9c51f7677bbb3f588b2c321561040223`；服务端无改动（release 仍 `20261128-2`、schema **21**）；两个包已放 `/var/www/getmedia/download/`，`release.json` 指向 0.1.51，GitHub Release `v0.1.51` 只挂免费版；两台手机已 `adb install -r -d` 覆盖安装（0.1.49 的隔离结果见下一条）。

`full` = `0.1.52 / 53`（2026-11-29 「上次备份」不再显示一份已经不存在的备份）：luckyrichor 名下三份被污染的备份在服务端删掉之后，卡片仍写着「上次备份：4 个 · 11月29日 14:11」，而「管理云端备份」里空空如也——用户会以为备份还在。这行字来自 `BackupPrefs` 的本机历史，云端没了它不会自己消失（本机没内容也就不会再传一次来刷新）。修法：新增 `reconcileLastBackup(login, items)`，在 `listCloud()`（「从云端备份恢复」「管理云端备份」两个入口）与 `resolveRestoreDecision` 的 `api.list()` 之后对账；`deleteOne` / `deleteCloud` 原本只清 `lastId`，现在连 `lastTracks` / `lastAtMs` 一起清。**`lastHash` 一律不动**（同 `deleteOne` 的理由：刚删掉的东西不该在下一个窗口被自动传回来）。新增 `BackupStaleRecordTest` 4 例（云端没有了就清、还有别的备份也算过期、还在就别动、应用内删除清同一批字段）。基线 full **724** / free **440**、网页 vitest **260**，全 0 failed。SHA-256 `0707f8a28221579c54cbde536f0ba5734a35e0f04eec93219e3796fc91325f98`；`free` 同版本 SHA-256 `56450aafc125c01ef10fb40df4e415301fad563953e784bc9b7cbcda707d3bc6`；两个包已放 `/var/www/getmedia/download/`、`release.json` 曾指向 0.1.52、两台手机已装。**这一版没有打 tag**：装到真机上一看那行字还在——对账只挂在两个手动入口上，而用户不会去点「管理云端备份」；同日的 0.1.53 把核对挂到卡片本身，`release.json` 直接跳到 0.1.53，`v0.1.52` 不再单独发布。

`full` = `0.1.53 / 54`（2026-11-29 一进「我的」页就核对「上次备份」）：0.1.52 的缺口是"对账点挂错了地方"。这一版把核对挂到卡片本身：`BackupManager.verifyLastBackup()` 由 `BackupCard` 的 `LaunchedEffect(Unit)` 调用，只在本机记着 `lastId` 时才发一次 `list()`，`账号|id` 在**一个进程内只核一次**（先记标记再发请求，失败把标记撤回——等请求回来才记，界面重进时两次调用挨得近就会各发一次，这条是 `theSameRecordIsCheckedOnlyOnce` 抓出来的真实缺陷），成功则 `reconcileLastBackup` + `publish()`，卡片立刻回落到「还没备份过」。失败不算查过，下次进页面再试。**真机验证**：两台手机装 0.1.53 后重启 App 进「我的」，`luckyrichor` 的「上次备份：4 个 · 11月29日 14:11」变成「还没备份过」；owner1 的 prefs 是另一个账号键，一行没动。`BackupStaleRecordTest` 补到 6 例（新增"卡片出现就清、不需要用户任何操作"与"同一条记录只查一次"），并做反向验证：把 `verifyLastBackup` 的函数体掐掉后这两例全红；把 `stale` 的 `restoreDecision` 留在 `UNKNOWN` 时测试会绿得莫名其妙——登录检查的 `resolveRestoreDecision` 顺带查了云端，测的不是 `verifyLastBackup`。基线 full **726** / free **442**、网页 vitest **260**，全 0 failed。SHA-256 `a3bc7e5a2346ad40491b14b3e893dfe8d75524f6aab5ef6c5dd6f5ca3175893d`；`free` 同版本 SHA-256 `762723c19656f48baf4b57a4e3a644b74dd9899073139075f1b5eba2b00ca8cc`；服务端无改动（release 仍 `20261128-2`、schema **21**）；两个包已放 `/var/www/getmedia/download/`（双端 md5+sha256 与本地一致），`release.json` 指向 0.1.53（`/v2/config` 已核对，两条直链 206），GitHub Release `v0.1.53` 只挂免费版；两台手机已 `adb install -r -d` 覆盖安装并复核。

`full` = `0.1.54 / 55`（2026-11-29 内容没变就不备份、空库也不备份）：用户原话「如果本次备份和上次完全一样，就不用备份了，空备份也不用备份」。①**内容一样**——`BackupRules.shouldUpload` 原来 `force = true`（用户点「立即备份」）会跳过指纹判断，于是同一个曲库被反复传上去；服务端每账号只留 3 份，多传几份相同的就把更早的、可能有内容的备份挤掉了。改成**指纹相同且 `lastId != null` 一律不传**（手动也一样），`force` 现在只跳过 10 分钟窗口。`lastId` 必须一起看：云端那份被删掉后 `reconcileLastBackup` 只清 `lastId`、保留 `lastHash`，这时"一样"并不代表有备份可用，必须重传——否则用户删完备份再点「立即备份」会什么都不发生。②**空库**——删掉「本地曲库为空 / 仍要上传」确认框整条链路（`emptyConfirmPending`、`cloudCount`、`confirmEmptyBackup`、`cancelEmptyConfirm`、`emptyBackupMessage`），`runCheck` 的 `allowEmpty` 参数一并删除：空清单没有恢复价值，任何路径都不传。③点了要有回应：`UiState.hint` 是一次性提示（空库「本机没有内容，不用备份」、内容没变「内容和上次一样，不用备份」），卡片用 `LaunchedEffect` 弹 Toast 后 `clearHint()`；自动触发时静默（用户没在看这一页）。`publish()` 要带上 `hint`，否则 `runCheck` 的 `finally` 会把刚说的话清掉。④用例：`BackupUnchangedTest` 3 例（一样就不传 + 提示、自动触发静默、云端那份删了要重传）、`BackupRulesTest` 补"云端没了要重传"并把 `forceOnlyBypassesTheWindow` 改准、`BackupEmptyLibraryTest` 重写空库三条、`BackupCardRenderTest` 换成"界面里不该再有『仍要上传』"。反向验证：把 `shouldUpload` 退回旧顺序 → `BackupUnchangedTest.identicalContentIsNotUploadedTwice` 与 `BackupRulesTest` 两例全红。基线 full **727** / free **443**、网页 vitest **260**，全 0 failed。SHA-256 `3f7ece09f291b268b28a1e301ce071360e010de281f646cc74a1220ebed91194`；`free` 同版本 SHA-256 `fca0148123d5e248cf2457a4e3b2ba5f499d6fcfd807ed729f017a936b06f682`；服务端无改动（release 仍 `20261128-2`、schema **21**）；两个包已放 `/var/www/getmedia/download/`（双端 md5+sha256 与本地一致），`release.json` 指向 0.1.54（`/v2/config` 已核对，两条直链 206），GitHub Release `v0.1.54` 只挂免费版；两台手机已 `adb install -r -d` 覆盖安装，手机 `17ead82e` 上点「立即备份」（luckyrichor 本机 0 条）弹的是「本机没有内容，不用备份」，一次上传都没有。

`full` = `0.1.55 / 56`（2026-11-29 登录页记住这台设备用过的账号）：用户要「记住登录过的账号名以及密码（加一个记住密码的框），点登录名时列出记住的账户，输入时前缀匹配、点一下自动填充」。①**存储**：新增 `CredentialStore`——`filesDir/saved-accounts.enc`，与 `SessionStore` 同一套 Android Keystore AES-GCM（别名 `getmedia.account.credentials`），**密码不存明文**；Keystore 不可用/文件写坏一律当作"什么都没记住"，绝不让登录流程崩。②**记住什么**：登录成功后记登录名；勾了「记住密码」才连密码一起记，取消勾选再登录会把旧密码一并清掉（用户的意思就是"别再替我记着了"）。注册成功只记登录名（不替用户存刚设的密码）；找回密码清掉旧密码；改密码走新增的 `AccountService.changePassword` 顺手换掉记住的那份；注销账号 `forget()` 整条删。最多 10 条，最近用过的在前，超了丢最旧的；同名不区分大小写只留一条。③**界面**：`AuthPage` 的登录名输入框换成 `AccountNameField`——获得焦点就弹 `DropdownMenu`，输入时按**前缀**（不分大小写）筛，点一条填登录名 + 密码（只记了名字的那条不清空已输入的密码），宽度跟随输入框；密码框下方加「记住密码（下次点登录名就能自动填充）」勾选。④**测试**：`CredentialStoreTest` 10 例（重启后还在、取消勾选清密码、最近优先、大小写归一、前缀筛选、只清密码/整条忘掉、改密码同步、上限 10、坏文件不崩）、`AccountNameFieldTest` 5 例（点一下列出全部、打字按前缀筛、无匹配不弹、点一条回调带密码、只记名字那条不带密码），全部跑在 Robolectric 上，密码存取的加解密用测试专用的"原样返回" codec（真机密钥造不出来，同 `SessionStore.setForTest` 的处境）。**反向验证**：把 `startsWith` 改成 `contains` → `prefixFilterIgnoresCase` 红；把下拉渲染的 `matches` 换回原始列表 → `typingFiltersByPrefix` 红。基线 full **742** / free **458**、网页 vitest **260**，全 0 failed。SHA-256 `0c82143d6677f282cd236f45254b5f4513788e4a6061b27e727a5333df98f75e`；`free` 同版本 SHA-256 `2dbc67f8566cf8ed9dadc47724a82ba3d011c21794b161fc385b80f65adb833f`；服务端无改动（release 仍 `20261128-2`、schema **21**）；两个包已放 `/var/www/getmedia/download/`（双端 md5+sha256 与本地一致），`release.json` 指向 0.1.55（`/v2/config` 已核对，两条直链 206），GitHub Release `v0.1.55` 只挂免费版；两台手机已 `adb install -r -d` 覆盖安装（启动正常，媒体库与「我的」页无回归）。**下拉的最终观感要用户自己看一眼**：两台手机都已是登录态、Agent 没有密码，登录页进不去；组件级渲染测试与截图脚本都在（`build/reports/account-shots/`）。

`full` = `0.1.56 / 57`（2026-11-29 播放列表"点了几首就显示几条"）：用户在另一台手机上通过链接下载约 6 个音频，逐个点播放时底部「正在播放」条右侧三横线打开的播放列表，条目数与点过的曲目数对不上（点第 4 首只显示 2~3 条），偶发；要求以读源码定位、不要靠点页面。①**根因是入队顺序**：`PlayerHolder.appendLocked()` 先 `lists.addTracks()` 写 Room，再 `addMediaItems()`，最后才更新 `queueState`——中间这段窗口里库里有、内存队列没有；`QueueBar` 挂在 `bottomBar` 上，切页重组合会触发 `LaunchedEffect(sourceId)` → `follow()`，而 `follow()` 没有"已经在跟随这个列表"的前置判断，每次都新起一个收集协程 → `align()` 按库重建队列并把新成员补进来，随后第三步又追加一遍，同一个 id 在队列里出现两份、`skipMissing()` 依赖的下标全部错位。改成**内存先行**：先 `addMediaItems` + 更新 `queueState`，再 `addTracks`，写库失败则回滚媒体项与队列。②`align()` 加 `trackIds.distinct()`：列表被清空重写时带进来的重复 member 不再照抄进队列。③`QueueRules` 新增纯函数 `splitQueueRepeats(ids)`（去重 + 返回重复项）；`QueueBar` 的面板拆成可测的 `QueueSheet`——无重复走原拖动列表，有重复时正常行只显示一份、重复项单独一段标红提示"移除后就与播放列表一致了"、可逐条删。④顺手修 `PlayerHolder.get()` 的重连监听泄漏：原来断线后直接新建 controller 并再挂一个匿名 listener，旧 listener 闭包握着旧 controller，release 后回调会打到已释放的 Player 上；现在 `controllerListener` 记住当前监听，重连前 `detachController()` 先 `removeListener` 再 `release`，并用 `connectMutex` 挡住并发重连（两个协程同时发现断线会各建一个 controller，多出来的那个永远不会被 release）。⑤测试：`QueueRulesTest` 新增 3 例（无重复 / 单次重复 / 多次重复），基线 full **745** / free **461**，全 0 failed；lint 两风味 0 error。SHA-256 `40f667f7b7648624b7e62d2ee6a4ce91af39a2c11c7ff09822b3de8d59b9d220`；`free` 同版本 SHA-256 `bc5764debadcf9b248f265f4c3b7364050e9a24cbcfb3ed7778b37fb9c9b8696`；服务端 release `20261129-3`、schema **22**；两个包已放 `/var/www/getmedia/download/`（双端 md5+sha256 与本地一致），`release.json` 指向 0.1.56（`/v2/config` 已核对，两条直链 206），GitHub Release `v0.1.56` 只挂免费版。**没有 debug 包、也没装手机**：用户明确要求永远只出正式包，真机验收由他自己装。

`full` = `0.1.57 / 58`（2026-11-29 启动自检清重复队列 + 排序按钮写当前字段）：①**启动自检**：0.1.56 修的是入队顺序，只对之后新入队的有效；手机上已经被写坏的旧队列，冷启动时 `restore()` 会按列表 `distinctBy` 重建，所以重启一次就干净——可进程一直活着（`hasLiveQueue()` 为 true）时那段内存队列原样留着，脏数据不会自己消失。新增 `dedupeQueue()`：`repeatQueueIndices()` 交出重复份的下标（每个 id 保留第一次出现的位置），从后往前 `player.removeMediaItem()` 并同步 `queueState`，正在播的那首按 id 找回位置、进度与播放状态不变；挂在 `restore()` 的 `hasLiveQueue()` 分支上，进 App 就清一次。②**排序按钮**：用户原话「不管改哪一个显示的都是排序两个字……改成手动的是没有上下箭头的，其他会有上下箭头」。`SortChip` 原来固定写「排序」，现在直接写当前字段（手动 / 文件 / 时间 / 时长 / 名称）——字段名都是两个字，与「排序」同宽，不会把视频模式那一行挤到第二行；方向箭头仍只在非手动时出现。③测试：`QueueRulesTest` 新增 `repeatQueueIndices` 3 例（干净队列、重复保留首份、三份只留第一份），`LibraryToolbarLayoutTest` 新增 3 例（按钮写「名称」且全页不再出现「排序」、手动无箭头、时间显示向下箭头），基线 full **751** / free **467**，0 failed；lint 两风味 0 error / 26 warning。SHA-256 `1c542efb07e4a4957eaa804f6a3bc74889fd5466f7dfee8e2b0c824e4bed89e3`；`free` 同版本 SHA-256 `2d363c1ff0daef4b8cfbd261428bb0bdede208ca2ca719e44967b58759dd08b1`；服务端无改动（release 仍 `20261129-3`、schema **22**）；两个包已放 `/var/www/getmedia/download/`（双端 md5+sha256 与本地一致），`release.json` 指向 0.1.57（备份 `.bak-20261129-0742`，`/v2/config` 已核对，两条直链 206），GitHub Release `v0.1.57` 只挂免费版。**同样没有 debug 包、没装手机。**

`full` / `free` = `0.1.60 / 61`（2026-11-30 抖音取流收尾 + 诊断补记 + 媒体库重置筛选；连同 0.1.58 / 0.1.59 一直没发版的内容一起出）：①**服务端兜底**（0.1.59）：个别抖音作品在本机稳定 403、同一地址从别处请求却 200（平台按客户端返回不同内容，本机这条路无解），本机提取失败后不再原地重试，改让服务器用独立浏览器链路取同一条；取消 / 无 serverId / 身份不匹配三种情况不换路由。②**诊断补记**（0.1.60）：`download()` 每轮请求记「HTTP 码 + 落地 <域名>/<路径> + 跳转次数 + 关键响应头（`X-Tt-Logid`/`X-Server-Time`/`Server`/`Via`/`X-Cache`/`Content-Type`/`Content-Length`）」，失败时再记一行失败响应体（JSON = 业务层、nginx 错误页 = CDN 边缘，一眼分得出是谁拒的；只读前 512 字节，读前先把敏感词换成 `***`，否则 `sanitize()` 会把整行抹掉），另记「地址到手→发起请求 ms」与候选域名分布。落地地址一律走 `RequestDigest`，只留域名与路径、不带签名与参数值。③**两处小修**：0.1.58 的「云端已移除」弹窗不再反复弹（按钮改成 保留 / 删除）、媒体库长按按排序分工（手动=拖动，其余=多选）。④**管理台**：媒体库新增「重置筛选」——`filtering` 与 `filtered` 的过滤条件逐条对齐（多算一条会莫名露按钮、少算一条会「明明筛过却清不掉」，类型标签与排序不算），一用上筛选就在行尾出现，一次清空搜索 / 平台 / 存放方式 / 只看有文件 / 起止日期，空状态里也给同一个出口。⑤测试：Android full **780** / free **477**、网页 vitest **283**（+14 语音合成、+1 重置筛选），全 0 failed；`scan_leaks` 645 文件通过。SHA-256 `full` = `1baecc6af2944f96eeb9140dec8a6d86e9add023df0cf20a3430b46301888c02`、`free` = `c5ea6206b20b7d508f199453bca4c2ea9d95d338fa3e99b7d36a7ba7b53f1bee`；服务端代码无改动（release 仍 `20261130-main-1`、schema **23**），两个包已放 `/var/www/getmedia/download/`（双端 md5+sha256 与本地一致），`release.json` 指向 0.1.60（备份 `.bak-20261130-0016`，`/v2/config` 已核对），管理台重新部署为 `index-4EdSze_b.js` / `style-CNHCAISM.css`（备份 `_owner-bak-20261130-0016`；这次是**先同步 main 上的语音合成再重建**，否则会把 TTS 页覆盖掉），GitHub Release `v0.1.60` 只挂免费版；**同样没有 debug 包**，当天晚些用 `adb install -r` 装了两台手机（`17ead82e` / `6c3619c`，均为 full，账号与曲库未动）。
`full` / `free` = `0.1.61 / 62`（2026-11-30 媒体库类型切换改成一键切换）：用户原话「音频和视频目前要通过右侧下拉箭头来展开，之后切换，改掉，不用下拉，改成点击那个按钮就切换，比如当前是音频，点击音频按钮就切换为视频，反过来也一样」。①`KindPicker` 去掉 `DropdownMenu`：按钮上写当前类型，点一次直接回调「另一个」，没有菜单、没有选中态、不存在「都不选」；右侧图标从 `ArrowDropDown` 换成 `SwapHoriz`（箭头会让人以为还有一层菜单要点），外观不变（32dp 高、outline 描边、12dp 圆角、48dp 热区），宽度只差 2dp。②用例：`kindDropdownListsBothAndPicks` 换成两个方向各一条（音频→视频、视频→音频）并断言下拉项不存在；随下拉一起失效的「类型菜单勾贴文字」用例删除，`LibraryToolbarTags` 只留 `kind()`（留给用例断言菜单不存在）。③测试：full **780** / free **477** 全 0 failed（free 首跑有 1 条与本次无关的 `BackupAccountScopeTest` / `TrackDownloadWordingTest` 偶发失败，连跑两次全绿、stash 掉本次改动重跑同样通过 → 既有用例对共享库状态顺序敏感）。SHA-256 `full` = `712a1eeae478065d7bd4a16d4f19423bbdaccd4779abd8dfd85beafaad779408`、`free` = `e3f21ae0c31c5be2f197d8e5f4482ef0b46610eb7547d44af14dbec7b196b781`；服务端与网页零改动（release 仍 `20261130-main-1`、schema **23**、管理台仍 `index-DM9UahzM.js`）；两个包已放 `/var/www/getmedia/download/`（双端 md5+sha256 一致），`release.json` 指向 0.1.61（备份 `.bak-20261130-0107`，`/v2/config` 已核对，两条直链 200），GitHub Release `v0.1.61` 只挂免费版。**没有 debug 包。**
`full` / `free` = `0.1.62 / 63`（2026-11-30 单测隔离修复，**功能与 0.1.61 完全一致**）：①现象：free 全量单测每次挂的用例都不一样（`TrackDownloadWordingTest` 两条 refill 用例、`BackupAccountScopeTest.snapshotCarriesOnlyTheSignedInAccountsRows` 轮着挂），报错都是「刚 seed 的行读不回来」。②原因：`AppDatabase.get()` 的 `instance` 是进程级单例，Robolectric 每条用例换一个新 files 目录，上一条用例的 `getmedia.db` 已不存在、单例却还握着那条连接 → 后面读到「已被删掉的库」，与执行顺序有关。③改法：`AppDatabase.resetForTest()`（`@VisibleForTesting`，关掉并丢掉单例）+ 新增 `FreshLibraryDatabase` 规则（`ExternalResource`，每例重置并重建库，`onCreate` 补回「未分类」）；用 Rule 而非 `@Before` 是因为 JUnit 保证 Rule 先于所有 `@Before`，而两个 `@Before` 之间没有先后保证。9 个直接用库单例的测试类挂上规则；`TrackDownloadWordingTest` 的 `repo`/`db` 由字段改成属性访问器（字段初始化在 Rule 之前，会拿到上一条用例的库）。④验证：free **477** / full **780** 全 0 failed，free 连跑 **4 次**全绿（改前两次连跑各挂 1 条不同用例，stash 掉改动重跑也能复现）。SHA-256 `full` = `971628f1304e24abdfdff811ffccd07b6f5c98e46a242bab265ba22d4151e6c6`、`free` = `fb455ab9360a78842c9311979142a5f49b342eaa5482b121be91f2753d964900`；服务端与网页零改动（release 仍 `20261130-main-1`、schema **23**、管理台仍 `index-DM9UahzM.js`）；两个包已放 `/var/www/getmedia/download/`（双端 md5+sha256 一致），`release.json` 指向 0.1.62（备份 `.bak-20261130-0125`），GitHub Release `v0.1.62` 只挂免费版。**没有 debug 包。**



`full` / `free` = `0.1.63 / 64`（2026-11-30 新版本提醒的时机重做）：用户原话「目前只有点击我的页面、检查更新按钮之后，有新版本才会在手机任务栏下拉有提示，否则没有……只要有新版本就能在任务栏下拉有提示……如果用户没有设置自启动，那就让用户打开这个软件的时候就自动去检查更新，有新版本就在任务栏和这个软件弹窗提示……如果有新版本的时候，此时软件已经打开，那也需要能提示，技术上可以通过定时任务，每隔 1 小时自己去检测一下」。①**查得太懒**：自动检查原来只有「进前台」一条路，而且节流 **6 小时**，所以装完新版点亮计时器之后，当天再怎么打开 App 都不会再查——这是「只有点检查更新才看得到提示」的主因。改成三条路：进前台用 5 分钟短闸门（`UpdateGate.shouldCheckOnForeground`，锁屏解锁、切出去再回来不会连打接口）、App 一直开着由界面上的 1 小时定时器调 `periodicTick`（`AUTO_INTERVAL_MS` 6 h → 1 h）、App 没打开时由系统闹钟 `UpdateScheduler` 每 6 小时醒一次（`AlarmManager.setInexactRepeating`，不申请 `SCHEDULE_EXACT_ALARM`，省电模式下会被系统往后挪；重启与覆盖安装由 `UpdateBootReceiver` 收 `BOOT_COMPLETED` / `MY_PACKAGE_REPLACED` 补排——声明照抄 WorkManager 的 `RescheduleReceiver`，`exported="false"` 收系统广播是可行的）。②**通知只发一次**：原来 `KEY_NOTIFIED == latest.version` 就再也不发，用户手一滑把通知划掉，这个版本就永远不在任务栏出现。改成 `UpdateGate.shouldNotify`：换版本立刻发，同版本 **24 小时**最多一条（划掉了不烦人，第二天还在；老记录只有版本号没有时间戳时按"该再提醒一次"处理）。③**权限根本没要过**：`POST_NOTIFICATIONS` 只在「导出」流程里请求，没导出过的手机压根收不到这条提醒，于是"有新版本"只出现在 App 内弹窗里。新增 `AskUpdateNotificationPermission()`，在**查到新版本、弹窗出现的那一刻**顺手要一次（理由对用户清楚：给权限才收得到更新提醒），整个安装期只问一次，拒了就不再纠缠。④后台那条路补上之后，「服务端推给所有设备」不做了：那要 FCM（国内基本不通）或厂商推送通道，还得给每台设备发 token 并维护，为"提醒更新"不值当。⑤测试：`UpdateGateTest` 5 → 10 例（1 小时闸门、5 分钟前台闸门、24 小时通知窗口、老记录无时间戳、换版本立即通知），基线 full **785** / free **482**，全 0 failed；`scan_leaks` 676 文件通过。SHA-256 `full` = `538e91b8bce5c818bdc33b8fffb83f77b28cf96c0bee060b88a0c03f054af337`、`free` = `25232dae52f448ee7db2e6e553ee3f86e9c97aac175f0f75c676558eb78bbc09`；服务端与网页零改动（release 仍 `20261130-main-1`、schema **23**、管理台仍 `index-DM9UahzM.js`）；两个包已放 `/var/www/getmedia/download/`（双端 md5+sha256 一致），`release.json` 指向 0.1.63（备份 `.bak-20261130-0149`），GitHub Release `v0.1.63` 只挂免费版。**没有 debug 包，也没装手机**（真机验收由用户自己装；后台提醒是否准时，要看他有没有给这个 App 关掉省电限制）。

`full` / `free` = `0.1.65 / 66`（2026-11-30 **备份反复多出一份**；同时并入未单独发布的 0.1.64 三项）：①**现象与实证**：用户「每次备份，如果发现和上次内容完全一样，就不用备份，可是我发现，现在 34 首的备份刚刚又有了 3 个备份（被我删了前 2 个）」。服务器 11-29 快照里找到一对**同机、间隔 10 分钟、条数完全一样**的备份（`bkp_6b709d…` 07:53:32 / 2348 B、`bkp_1a0d60…` 08:03:32 / 2539 B），解压后逐字段比：611 个字段里 57 个不同，**只差三类**——`generated_at`、`tracks[i].bytes`（`null` → 实际字节数，29 条）、`tracks[i].format`（`""` → `"m4a"`，同样 29 条）；`rate_limits` 里 02:10 / 02:20 / 02:30 / 02:50 各一次，正好卡在客户端 10 分钟窗口上。②**根因三条**：(a) 指纹把文件属性当内容——`LibrarySyncEngine` 建云端行时按设计写 `audioBytes = null, audioFormat = ""`，文件真下完后 `TrackDao.markFilePresent()` / `RedownloadRunner` 才回填，而 `MetadataSnapshot.fingerprint()` 把这两个字段算进去了，于是「下完一批文件 = 清单变了」；(b) 服务端去重从没生效——`create()` 的去重键是 `sha256(gzip 字节)`，gzip 里装着秒级 `generated_at`，同一份清单每次字节都不同，那条 `SELECT … WHERE sha256=:h` 一次都没命中过；(c) 429 没被尊重——`BackupRules.shouldUpload()` 不看 `throttleUntilMs`，同一窗口里重试出过「7 次」（1 放行 + 6 次 429）。③**改法**：(a) 指纹去掉 `audioBytes` / `audioFormat`（payload 照旧带着，恢复端要用 `format` 定后缀；`durationSec` 保留，它在建行时就定）；(b) schema **24** 给 `metadata_backups` 加 `content_hash` + 索引，`content_hash(data)` 剔掉 `generated_at` / `app_version`（顶层）与 `bytes` / `format`（每首）后按 `sort_keys` 规范化再 sha256，老行 `IS NULL` 在下次上传时懒补齐（每账号最多 3 行）；(c) `shouldUpload` 在 `force` 之前拦 `throttleUntilMs`，`runCheck` 被限频拦住时手动点也提示「备份太频繁，请稍后再试」，`pendingMs` 取 `max(窗口到点, 限频到点)`，成功后清 `throttle`。④**并入的 0.1.64 三项**（该版构建出来但用户决定不单独发布，APK 已从 `/var/www/getmedia/download/` 清掉）：抖音分享页候选 `< 2` 时再进 WebView 让页面自签 detail 补候选（失败返回 null 绝不抛）；批量产物新增 `POST /v2/creators/jobs/{id}/items/{video_id}/restore`（配额余量判断 `restore_reserve()`，余量不够 409 `quota_low`）+ 网页端「已清理」标签与「存回服务器」按钮；剪辑页改成 `MediaEditScreen` 按 `mediaType` 分支，视频多一块画面（宽高比实读）+ 导出 MP4（`MediaEditor.export(keepVideo=)`）。⑤**测试**：Android 新增 `MetadataSnapshotTest.fingerprintIgnoresDownloadedFileAttributes`、`BackupRulesTest.serverThrottleBlocksEvenManualUpload`，基线 full **788** / free **485** 全 0 failed（注意：Compose UI 测试要靠 `debugImplementation` 的 `ui-test-manifest`，必须跑 `testFullDebugUnitTest` / `testFreeDebugUnitTest`，跑 `…ReleaseUnitTest` 会因 `Unable to resolve activity … ComponentActivity` 全红）；服务端新增 3 例（换时间戳去重、bytes/format 回填不去重、老行懒补齐），全量 **684 passed / 56 skipped**（740 项，2026-11-30 复核；此前记录的 533 是漏跑 `tools/tests` 的数）。SHA-256 `full` = `2dd5fa899294908cf721a02fe2258e920bf16ad1c4a62585eca6331c4efddd1a`、`free` = `b770fee3c00cf51d1796673397b9cdc02245ac3d1dd3fdd374f2c948ab3d927e`；两个包已放 `/var/www/getmedia/download/`（双端 md5+sha256 一致），`release.json` 指向 0.1.65，GitHub Release `v0.1.65` 只挂免费版。**服务端代码已于 2026-11-30 补部署**：release `20261130-main-2`（源提交 `09492f0`），线上 schema 24；回退把 `current` 指回 `20261130-main-1` 再重启 `getmedia-api`。**没有 debug 包，也没装手机。**
`full` / `free` = `0.1.66 / 67`（2026-12-01 **提取失败自动上报 + 服务端按日期落盘；管理台拆包**）：①用户问「以前手机端提取失败会自动把日志发给服务器，怎么没了」——查下来**从来没有过**（`git log -S"diagnostics/extractions" -- android` 为空，`DiagnosticsStore` 只写本机档案）。现在补上：单条与批量提取的失败分支都走 `AccountService.reportFailure(...)`，把平台、作品号、阶段、归一后的错误码（`FailureReport.codeOf`：`HTTP 403` → `http_403`、网络类 → `network`、其余退回异常类名）、一行摘要与**这次**的诊断全文（`DiagnosticsStore.snapshot()`，不是 `exportFailures()` 那份历史归档）POST 到 `/v2/diagnostics/extractions`；没登录不发、失败静默。②服务端：`ReportBody` 多一个 `log`（≤20000 字），全文不进库，落成 `<数据目录>/diagnostics/<日期>/<HHMMSS>-<平台>-<作品>-r<上报号>-<随机8位>.log`（日期目录 + 上报号 + 随机后缀，同一秒同一作品连报也不重名），行里只存相对路径 `log_file`（schema **27**）；写入侧每账号每天 40 条；上报从「完整版」放宽到**任何登录账号**（免费版也会提取失败），同步登记 `FREE_ROUTES` 与 nginx 白名单，读侧仍只给管理员。③保留期按用户要求改成 **7 天**：`diagnostics_retention_days` 默认 7，记录与日志文件同一口径，`ops.cleanup()`（API 进程内每小时一次）按天目录整删。④管理台：库维护页每条带日志的上报可展开「查看日志」；剪辑弹窗的假空行修掉（`.trim-body > p { margin: 0 }`，原来 15+10+15=40px）。⑤**管理台拆包**：`trim.tsx` 改成动态 chunk（`trim-host.tsx` 二十行 loader，没用 `preact/compat` 的 lazy+Suspense——那层自己就要几 KB，拆了等于白拆），首包 gzip **89.7 → 83.8 KB**、按需 chunk 7.7 KB；`size.mjs` 改成只算首包（index.html 直接引用的 js/css），按需 chunk 单列打印。⑥测试：vitest **356**（剪辑弹窗用例要先 `prefetchTrim()` 预热，否则第一条会把 2s 超时耗在 Vite 现场编译 chunk 上）、pytest **770**（+5：免费账号可上报、日志文件名唯一且带日期、无日志 404、每账号限流、7 天边界清理）。⑦`tools/forbidden-heavy.txt` 去掉裸 `v2/diagnostics`（免费版现在合法调用写接口）。SHA-256 `full` = `91ca7e99f6391ba00c3cb9bee9985c5c96070fa30da94ea26c3256b301cc7859`、`free` = `c9f133c78c106d5aaa0c5e5ed2cec86dd7f5f7f4527dfc499c9a448325335da7`。

服务端 + 网页（2026-11-29，**无 Android 版本**：改动全在 `server/` 与 `web/owner-app`，APK 不动、`release.json` 不动）

用户三条原话：「改吧，连接口也只认管理员。另外反馈邮件箱，不是收件箱。还有，网页端的平台授权，貌似只能用cookie授权的方式，手机网页登录授权按钮我没看出有什么用，应该是加个扫码登录的，b站应该可以实现，抖音不知道能不能，不能就算了」「平台授权页，每个平台卡片右上方不要显示bilibili和douyin了」。

①**接口只认管理员**：上一轮只收紧了"看得见/进得去"（nav 的 `adminOnly` + 手输地址渲染「页面不存在」），接口仍对完整版开着。这一轮补齐：`/v2/feedback*` 从 `require_tier(*FULL_TIERS)` 改成 `require_tier("admin")`；`/v2/maintenance/{storage,prune-cache,orphans}` 与 `/v2/diagnostics/*` 的 **GET** 单独挂 admin 依赖（`register(app, guard, ..., admin_guard=require_tier("admin"))`，`guard` 继续管曲库/提取/取流），失败上报的 **POST 仍给完整版**——手机端要能回传，那是客户端功能不是运营功能。**顺带修了一个真缺陷**：诊断读原本按 `ctx.user_id` 过滤，改成 admin-only 后管理员打开「库维护」只看得到自己上报的那几条、等于永远空白；`DiagnosticsService.list/get/summary` 的 `user_id` 改成可选，`None` = 跨账号（只有管理员能走到这里，所以不存在越权读）。②**改名**：「反馈收件箱」→「反馈邮件箱」（`sections.tsx`、`pages/feedback.tsx`、`api.ts`、`icons.tsx`、`styles.css`、两处测试，服务端 `feedback_admin.py` 注释同步），`grep -rn "反馈收件箱" src tests` 为空。③**平台卡片**去掉右上角的 `bilibili` / `douyin`，只留中文名。④**B 站扫码登录**（原来那个「手机网页登录授权」按钮确实没用：它只建了个 `pending` 会话，服务端没有任何"登录完把 Cookie 交回来"的实现）：新增 `server/getmedia/platform_qr.py`——`qrcode/generate` 拿 `qrcode_key` + 扫码地址、`qrcode/poll` 轮询（86101 未扫码 / 86090 已扫码未确认 / 86038 已失效 / 0 成功），成功时 `data.url` 的查询串**就是**登录 Cookie，**不做 URL 解码**（B 站 Cookie 值自带 `%2C`，解码后登录态反而失效），只剔掉非 Cookie 的 `gourl`；二维码用 `segno`（纯 Python，新依赖，`requirements.txt` 已加）画成 PNG data URI 直接给 `<img src>`，不额外要静态资源。落库复用原来那条路径：`complete_cookie` 里的保存逻辑抽成 `_save(user_id, session, jar)`，扫码与粘贴走同一段（加密入库 + 600 的 Netscape 文件 + 绑定来源记 `qr`）。会话表加 `qr_key`（**schema 22**），`start(method='qr')` 先问平台要二维码再落会话（拿不到就不留半截记录），`POST /account/platform-auth/qr/poll` 一次轮询一步：pending(waiting/scanned) → done（顺手完成绑定）/ expired；已完成或已过期的会话再轮询不再打平台。前端 `pages/platforms.tsx` 加「扫码登录授权」按钮（只给 `methods` 里带 `qr` 的平台，抖音没有）、二维码面板与 2 秒一次的静默轮询（`check(true)`，不抢按钮、不闪错误）。**抖音不做**：它的登录接口要 Argus 签名（`a_bogus`），硬凑只会拿到"看起来成功、实际立刻失效"的 Cookie，所以 `SUPPORTED` 只有 `bilibili`，抖音点了回 `qr_unsupported`。⑤**测试**：`test_platform_qr.py` 11 例（二维码下发、waiting→scanned→done 并落盘、过期不再打平台、会话超时、抖音不支持、上游失败 502 不 500、别人的会话 404 且状态不被改、cookie 会话不能 poll、methods 声明）、`test_feedback_admin` 补"完整版也 403"、`test_media` 新增 `test_maintenance_routes_are_admin_only`（匿名 401 / 完整版 403 / 管理员 200 三条逐个走）、`test_diagnostics` 重写为"上报给完整版 + 读只给管理员且跨账号"；前端 platforms 测试 3 例（扫码按钮只在支持的平台出现、二维码渲染 + 轮询到 done 后来源变「扫码登录」、过期如实说过期）+ 首例补"页面里不出现 bilibili/douyin"。基线 pytest **556 passed / 52 skipped**、网页 vitest **263**，全 0 failed，`tsc --noEmit` 干净；owner 产物 `index-U-mGffFo.js` / `style-4cLZUjcu.css`，JS+CSS gzip **66.6 KB**（上限 80）。⑥**部署**：服务端 release **`20261129-1`**（`cp -a 20261128-2` 后换 10 份文件 + 新 venv 装 `segno`，`chown getmedia` → 切 `current` → restart），迁移前手工备份库到 `/root/gmdb-pre-v22.db*`，schema **21 → 22**；管理台 rsync 到 `/var/www/getmedia/owner/`（备份 `_owner-bak-2026-11-29-0309`），四份文件 md5 双端一致。**服务器上实测**（`current/server` 里跑 release 代码）：`generate` 拿到 `qrcode_key` 与 1102 B 的 PNG、`poll` 回 `waiting`——VPS 的 IP 没被 B 站风控拦，这条路在真机上能走通。⑦**CSP**：线上是 `default-src 'self'`、没有单独的 `img-src`，`data:` 图片会被浏览器挡掉，而二维码就是 data URI。在 owner 页的 location 里改成 `default-src 'self'; img-src 'self' data:; …`（只放行图片），`deploy/nginx/getmedia-prefix.conf` 与服务器同步、`nginx -t` 通过后 reload。**不改这条，二维码是块空白。**
⑧**扫码的坑（真机才发现）**：用户扫两次都是「确认登录后显示已过期、没绑定」。nginx 日志里两条 400、98 字节，正好是 `{"detail":"B 站 Cookie 里没有 SESSDATA…","code":"missing_cookie"}`——**B 站扫码成功的凭据新版放在 `Set-Cookie` 响应头，不一定在 `data.url` 的查询串里**，只解析 url 就会"拿到成功却没有 SESSDATA"，而这次二维码已被消费，下一次轮询只剩 86038 已失效。修法：`_http_get` 返回 `(json, cookies)`、`poll` 合并两处来源（url 优先）并记 `cookie_source`；拿不到凭据时报 502 `qr_no_cookie` 并把会话置 `failed`（不是 400，不是"已过期"），日志记来源与键名；`_set_status` 只在 pending 时迁移；前端 3 秒轮询 + in-flight 锁 + 失败写进提示行 + 「重新生成二维码」；二维码会话 TTL 改 180 秒与平台对齐。服务端 release `20261129-2`。
⑨**媒体库存放方式筛选**：`library.tsx` 加「全部存放方式 / 仅元数据 / 服务器缓存 / 服务器存储」下拉（纯前端过滤，与平台、日期、搜索同一套逻辑）；选了具体方式后「只看有文件」自动取消并置灰，避免两个条件打架筛出空列表。前端 vitest **266**、pytest **560**。
⑩**已知边界**：扫码拿到的 Cookie 不续期（B 站的 `refresh_token` 没接），SESSDATA 到期后要重新扫一次；扫码的凭据是**服务器**去问平台要的，浏览器全程不接触 Cookie 明文。

**语音合成生产更新（2026-11-30）**：Codex 直接部署 `main@a8fbdfa` 至 `20261130-main-3`，schema **24**。管理台为 `index-DLyEbGm3.js` / `style-CuZziKWY.css`。API、TTS transport 与 Windows Worker 新心跳通过核验。

**语音合成任务管理页改版（2026-11-30）**：管理台独立产物 `index-e3A-C5HV.js` / `style-B_S_G92X.css`，加入独立展开卡、全部收起、统一状态、就绪提示及窄屏布局。接口、Worker 与 Android 发版流程未发生变更。

**语音合成任务页微调（2026-11-30）**：空文件区和「上传素材」共用同一文件选择器，展开卡片四边加粗。管理台产物 `index-Cgbt5ujT.js` / `style-D8y5Ehxh.css`。

**网页端剪辑（2026-11-30，服务端 + 管理台，APK 未动）**：手机端 0.1.65 已能在本机剪视频，这一轮把同一件事搬到网页端，需求是用户逐条提的六点：多段拼接、另存/覆盖由用户选（仅元数据的条目**只能另存**）、视频默认快速（关键帧、`-c copy`）但可选精确（重编码）、音频也能剪、**凡是列文件的地方都要有**（媒体库 / 单个提取 / 批量提取，有 ⋯ 就进 ⋯，没有就直接一个「剪辑」按钮，类型按所选文件自动判断，支持改名）、批量剪辑按视频/音频分开、一套段应用到同类型的每个文件但可逐个改名。
①**服务端分两层**：`server/getmedia/trim.py` 只管 ffmpeg、不碰库（`normalize_segments` 校验+排序+合并重叠+丢掉短于 200 ms 的段+上限 20 段、`probe_duration`、`run`、`waveform_peaks`、`thumbs_sprite`），`server/getmedia/trim_api.py` 管 HTTP 与后台执行（`TrimStore` + `register(app, guard, engine, clock, store=, items=, resolver=)`，`threading.BoundedSemaphore(2)` 限并发，任务状态落在 **schema 25** 的新表 `trim_jobs`：`source_kind` / `source_ref` / `segments_json` / `precise` / `mode` / `status` / `stage` / `error_code`）。②**切法**：单段 + 快速 = 一次 `-ss/-t … -c copy`；多段 = 逐段切完再走 concat demuxer 拼（列表文件做引号转义），快速拼接因此要求各段编码参数一致——同一源文件切出来的天然一致；**音频一律重编码 AAC**（`-c copy` 对 m4a 的边界段不可靠，秒级收益换不来坏文件），视频只有勾了「精确到帧」才走 x264。**快速模式必须先把切点吸附到关键帧**（`keyframe_times` 用 `ffprobe -skip_frame nokey` 读一遍、`snap_to_keyframes` 按下面的规则对齐），这是部署当天真机冒烟才发现的问题：`-c copy` 配输入侧 `-ss` 时 ffmpeg 会从前一个关键帧开始拷、`-t` 却按请求起点算，请求 4 秒能切出 10 秒（每段被拉长成"前一个关键帧 → 请求终点"），而接口还照着请求值报时长。对齐规则是：起点退到前一个关键帧；**最后一段**的终点推到后一个关键帧（宁可多留画面，不切掉用户要的尾巴）；**中间段**的终点收到前一个关键帧（往后推会把后面那段要剪掉的间隔吃掉）。两种"其实没剪成"的情况直接报 409 `need_precise` 让用户勾精确，而不是默默返回一个错的结果：某一段吸附后不足 200 ms、相邻两段吸附后贴上（说明要剪掉的间隔里一个关键帧都没有）。另外**不加** `-avoid_negative_ts make_zero`——带 B 帧的视频首包 DTS 是负的，make_zero 会把整段 PTS 往后推，文件开头多出一段空白、时长虚长（实测 1 秒的段变成 1.2 秒）；返回的时长改成**量出来的**（`probe_duration`），库里的时长要跟文件对得上。③**只动文件、不动配额**：`_materialize` 优先用已有文件，没有就经 `resolver` / `items.fetch_source_to` 把原件取到临时目录（复用直链过期的重扫回退），**不**走 `ensure_room`——剪辑既不新增占用也不该挤掉别人的缓存；临时目录在任务结束后清。④**另存 vs 覆盖**：另存 = `create_metadata(platform='local', video_id='local-…')` + 移入 + `attach_file`，是一条全新的本地条目；覆盖 = 换掉源文件并**同时更新 `duration_sec`**（`attach_file` / `_attach` 加了可选 `duration_sec`，不更新的话库里还是老时长，时间轴与统计全错）；元数据条目覆盖返回 409 `overwrite_needs_file`，前端那一项直接置灰并说明原因。⑤**时间轴数据**：`GET /v2/trim/waveform`（8 kHz 单声道 s16le 流式读、100 ms 一块、重采样到 1200 桶并归一化到 0–1000）与 `GET /v2/trim/thumbs`（单次 `fps + tile` 出雪碧图），都按「文件大小 + mtime」缓存在 `<data_dir>/derived/{wave,thumbs}`；**仅元数据的条目返回 `available:false`**，前端画一条等宽虚线轨道，拖拽与时间输入照常可用——不为了画波形去把 1 GB 原件取一遍。路由注册顺序有讲究：字面量路径 `/v2/trim/waveform`、`/v2/trim/thumbs` 必须排在 `/v2/trim/{job_id}` 前面，否则被当成 job_id 吃成 422（踩过一次）。⑥**前端**：`owner-app/src/trim.tsx` 一个弹窗三处共用（`TrimDialog` 只收 `TrimTarget`：来源、标题、媒体类型、时长、有没有文件），画布时间轴（拖两端/整段平移、1×–64× 缩放、遮罩要丢掉的区间）、段列表（增/删/从播放头断开）、`mm:ss.mmm` 输入框、只放保留段的试听（一个 `<audio>`，`onTimeUpdate` 跳过空档）、模式单选 + 精确勾选、逐个改名、按文件的进度行；「后台执行，关掉」与「取消剩下的」分开——任务已经在服务器上跑，关窗不该掐掉它。三处入口：媒体库行内按钮 + 批量条「剪辑 N 个音频 / N 个视频」（按类型分开）、单个提取的行内按钮（已入库才有）、批量提取的条目按钮 + 任务级「批量剪辑（N 条）」。⑦**测试**：`server/tests/test_trim.py` 24 例（段合并/校验/上限、关键帧吸附（含间隔里有关键帧时真的剪掉）与"吸附后没剪成"的两种拒绝、免费档 403、快速切→新 `local` 条目、多段拼接（连产物时长一起量）、音频→m4a、精确、覆盖换文件且 id 不变、时长跟着更新、元数据条目可剪但覆盖 409、临时目录清干净、波形与缓存、缩略图拒绝音频、`available:false`、批量条目剪与覆盖、跨用户 404、坏段 400），全量 **746 passed / 56 skipped**；前端新增 `owner-app/tests/trim.test.tsx` 10 例（默认整段、视频的精确与覆盖、元数据只能另存、音频没有精确项、改终点、时间轴点一下再断开成两段、批量逐个改名、空名称拦截、提取页与批量页两个入口），vitest **334**。⑧**产物体积**：管理台 JS+CSS gzip 从 78.4 KB 涨到 84.4 KB（`index-CiJAIUgg.js` / `style-BpSs94F8.css`），剪辑弹窗占 5.9 KB，`scripts/size.mjs` 的 owner 上限因此从 80 调到 88 KB（再涨就该拆包，不再抬上限）。⑨**部署**：同一个部署窗口里连上三版——`20261130-main-4`（首版）→ 冒烟发现上面那条"时长翻倍" → `20261130-main-5`（加吸附）→ 发现"终点一律往后推"会把间隔吃掉、只能整单拒绝 → `20261130-main-6`（中间段终点收到前一个关键帧，间隔里有关键帧就真能剪掉）。`main-4` / `main-5` 各只活了十几分钟，留作回退对照；`main-6` 是现在的生产版本。线上 schema **25**，管理台产物见下一条；回退把 `current` 指回 `20261130-main-3` 再重启 `getmedia-api`（旧代码不认 `trim_jobs` 表，留着无害）。**冒烟怎么做的**：在服务器上用发布版解释器生成一段 10 秒、每 2 秒一个关键帧的测试视频，直接调 `trim.run` 跑快速/精确/窄区间三条路径，量产物时长——正是这一步把"请求 4 秒切出 8–10 秒"抓了出来，光看单测（夹具是关键帧密集的 3 秒小视频）发现不了。

**批量提取管理台更新（2026-12-01）**：预览表格与分页、多任务展开、标题横滚和复制、批量操作栏，以及只存元数据任务进度显示。管理台独立产物 `index-B-6JlKsF.js` / `style-BGarWjX0.css`。

**批量与定时任务置顶规则（2026-12-01）**：两者共用普通条目与置顶分别计数的规则。补充分组条目接口，修复右键复制菜单定位和定时任务过时提示。生产 release `20261201-main-1`（schema **25**），管理台 `index-CkqD7t9e.js` / `style-DbeP51tD.css`。

**剪辑弹窗交互补齐 + 快捷剪辑（2026-12-01）**：三个毛病的根因都不是"没做"，而是分支只覆盖了一半。
① 点时间轴只有红线动、画面不动——`onDown` 只在"点在空档里"那条分支给播放器设了 `currentTime`，点在保留段里
（最常见的情况）直接去起拖拽了；改成按下先 `seekMedia(ms)` 再判手柄/段体，播放中改 `currentTime` 会从新位置
接着放。"只放保留片段"时点到空档会切回"播放原文件"，否则 `onTimeUpdate` 立刻把播放头拽到下一段开头。
② 视频预览一直黑——`preload="metadata"` 下浏览器常常一帧都不解，改 `auto`。③ 名称输入框焦点环上下左右被切——
环画在盒子外面（outline 3px + offset 1px），`.trim-titles` 为批量时不被撑长用了 `overflow-y: auto`，正好裁掉；
留 5px 内边距再负外边距抵消。新功能**快捷剪辑**：开头、结尾各一个秒数（片头 2 秒、片尾 3 秒可以不同）→ 剪掉开头 / 结尾 / 两头，作用在保留段的首尾
（第一段起点、最后一段终点）而不是重置整条，多段拼接不会被冲掉，连点累加；剪不动时给出具体剩余秒数。
顺手给拖拽加 4px 抖动阈值，点一下不会把整段挪走几毫秒。管理台产物 `index-C9upAM9y.js` / `style-C7OreNXv.css`
（gzip 87.7 KB，上限 88→90）；vitest 337→342（点时间轴 seek、三种剪法、秒数填错）。

**剪辑输出格式多选 + 快捷剪辑改两个参数（2026-12-01）**：上一版的快捷剪辑被用户否了——「剪掉开头 / 剪掉结尾 /
两头都剪」三个按钮 + 连点累加不是他要的形态。他要的是**两个数值参数**：开头剪 x 秒、结尾剪 y 秒，都可以是 0
或小数、上下步进 0.5、**填完立刻生效**、不累加，然后直接「另存 / 覆盖 → 开始剪辑」；三个按钮全部删掉。
文案照他的原话：「快捷剪辑 · 按秒裁剪开头和结尾」「覆盖原文件」「另存为新文件」（音频、视频一致）。
①**参数怎么落到段上**：`headText` / `tailText` 两个受控输入，`onInput` 就调 `applyQuick`——
`withBound(prev, 0, 'start', ms, total)` 和 `withBound(prev, prev.length-1, 'end', total - ms, total)`，
即只动第一段起点和最后一段终点，多段拼接的中间边界原样保留；夹取交给 `withBound`（剩不足 0.2 秒就停在那儿），
`onBlur` 再把夹过的真实值回填到输入框，用户能立刻看见"填 999 变成了 203.8"。任何别的编辑（拖手柄、改时间框、
删段、加段）之后都 `syncQuick(out)` 回填，两个框始终等于"现在剪了多少"。
②**多格式**：`POST /v2/trim` 加 `formats`（最多 6 个）。`_normalize_formats` 按源类型校验——音频只认
`m4a/mp3/flac/wav`，给视频容器抛 400 `bad_format`；空列表按 `["source"]` 走老路径（沿用源容器）。
`_produce_outputs` 先看切出来的容器跟请求格式是否同一个：是就直接复用那个文件（不白跑 ffmpeg），不是才
`creator_formats.convert`（先 `-c copy`，失败再重编码），同类型那份排在清单最前。默认格式由
`GET /v2/trim/waveform` 新返回的 `format`（源文件实际容器，`path.suffix`）决定，拿不到才退回 mp4 / m4a；
用户动过胶囊之后 `fmtTouched` 置位，波形晚到也不会把他选的覆盖掉。
③**多份怎么落**：schema **26** 给 `trim_jobs` 加 `results_json`（`[{track_id, format, media_type, bytes}]`），
`result_track_id` 仍留同类型那份当主产物（覆盖批量条目时可能为空，前端只当提示用）。另存 = 每份一条 `local`
条目，多份时第 2 份起叫「名称（mp3）」；覆盖 = **同类型那份写回原条目**（id 不变、`duration_sec` 跟着更新），
其余另存——曲库条目只能放一个文件，"覆盖"落不到第二份上。曲库条目勾了却没有同类型格式时，提交前就
409 `no_matching_format`，前端直接禁用「开始剪辑」并写一句「覆盖只替换同类型的文件；其它格式（比如 mp3）会
另存为新条目」。批量条目（一次剪 N 个）覆盖时走 `_save_overwrite_creator`，多份都写进去，旧文件没人引用才删。
④**测试**：`test_trim.py` 24→30 例（mp4+mp3 出两条条目、默认沿用源容器、覆盖写回同类型 + 其余另存、
没有同类型格式被拒、音频给视频格式 400、波形报源容器）；前端 `trim.test.tsx` 10→18 例（快剪辑三条改写：
两个数立刻生效、0 与小数、填超夹到 0.2 秒后失焦回填；另加默认跟源一致 + 勾 mp3、音频无视频格式、
覆盖只剩音频格式时提交禁用），vitest **352**。⑤**产物体积**：管理台 gzip 87.7 → **89.2 KB**，上限 90 只剩
0.8 KB —— 记在 `scripts/size.mjs` 注释里：下次再涨就按路由懒加载 `trim`，不再抬上限。⑥**部署**：release
`20261201-main-4`（`cp -a` 自 `main-3`，只换 `db.py` / `trim_api.py` / `test_trim.py`），线上 schema **26**。
切 `current` 前先做了两件事：用新 release 的 venv 把线上库拷到 `/tmp` 干跑迁移（25 → 26，原有 1 条任务
不受影响）；再用 ffmpeg 生成 6 秒、每 1 秒一个关键帧的测试视频冒烟多格式链路——1–4 秒快速切出 3.08 秒
（关键帧外扩，符合预期）、转 mp3 3.06 秒、音频 0.5–2.5 秒切出 2.0 秒转 wav 2.02 秒。

**网页端剪辑弹窗改版（2026-12-01）**：弹窗版式照手机端 `AudioEditScreen.kt`（`MediaEditScreen`）重排——视频画面 → 时间轴卡片（缩小/放大 + 视窗范围）→ 当前位置淡蓝条 → 播放原文件/播放保留片段/暂停 → 片段卡片 → 起终点输入 + 应用时间/当前位置为起点终点 → 添加一段 + 最终时长 → 保存卡片 → 通栏「开始剪辑」；宽度 920→760。`Modal` 新增 `subtitle` / `maskClose` / `closeIcon`，剪辑弹窗**只有右上角的叉能关**（点遮罩不再关闭，Esc 仍等于手机端返回键）。同一轮修掉单个提取表格最右侧「剪辑」被裁：操作列 92→124、其余列各让几像素（合计仍 1028），宽屏吸顶断点 1272→1280。管理台产物 `index-BI-S4g3H.js` / `style-C78TVI7W.css`，**只换静态文件**，release 与服务端未动。

**语音合成 MP4 输入（2026-12-01）**：已就绪的 MP4 可选作分离或转换的输入，Windows Worker 用 FFmpeg 提取音轨。任务按创建时间从新到旧。生产 release `20261201-main-2`（schema **25**），管理台 `index-Cl-uCPOA.js` / `style-C78TVI7W.css`。

**2026-12-03 · Android 0.1.69 / 70**。两包使用固定发布证书，核对与 0.1.68 一致。Android 构建源码为 `357e64c`。

- 免费版 `GetMedia-free-0.1.69-20261203.apk` · SHA-256 `2e49572843413a06e793e941d628a81ecf48c971a58aafbfc6c894a91e0d167e`
- 完整版 `GetMedia-full-0.1.69-20261203.apk` · SHA-256 `049ca7ef66af81d358cf209f41a63a84651fde716d84039a28eeb6e395406615`
- 两包归档于 `local-artifacts/getmedia-apk/`。GitHub Release 仅挂免费版。下次构建使用 `versionCode >= 71`。

**2026-12-07 · Android 0.1.70 / 71**。发布源码为 `7773535`。与 0.1.69 的应用 ID、固定签名一致。下一版的 `versionCode` 至少为 72。

- 免费版 `GetMedia-free-0.1.70-20261207.apk` · SHA-256 `f206fa362337fef32de70dde8d150f7ea37a3a0f500d47cfe2983c857bf5e306`
- 完整版 `GetMedia-full-0.1.70-20261207.apk` · SHA-256 `c0735e28b8ed3e5f5ef3c30de0bfd07da28eecbdf1e63c29bb3afc83de1589f9`
- 两包均通过线上完整下载校验和 HTTP Range 检查，公开配置已返回 0.1.70。最低支持版本沿用 0.1.0。

**2026-12-07 · Android 0.1.71 / 72**。APK 源码 `c64cdb4`，服务端和管理台源码 `a853019`。两个包的应用 ID 与固定签名均和上一版一致。下一版 `versionCode` 至少为 73。

- 免费版 `GetMedia-free-0.1.71-20261207.apk` · SHA-256 `e52c46b30584f17b811c74481cdbc0b014b6a677266445240385cc088fcee56b`
- 完整版 `GetMedia-full-0.1.71-20261207.apk` · SHA-256 `9a6f5148a4e760492d1ee568152a991b350ef75416839b2752d7317dea75c7f8`

**2026-12-07 · Android 0.1.72 / 73**。APK 源码 `8da2a03`。两包应用 ID 和签名与上一版一致，线上下载的 SHA-256 与 HTTP Range 校验通过。下一版 `versionCode` 至少为 74。

- 免费版 `GetMedia-free-0.1.72-20261207.apk` · SHA-256 `a100a84a59949333581db9ab52d6215ea01efad30be83fd0159b18c6a8bdf5b2`
- 完整版 `GetMedia-full-0.1.72-20261207.apk` · SHA-256 `dd452c3513d6a6f9adff7a4df37d06636163cb3b300e2ca77c4c4d16ff5a489e`

**2026-12-07 · Android 0.1.73 / 74**。APK 源码 `39aedff`。两包应用 ID 和签名与上一版一致。下一版 `versionCode` 至少为 75。

- 免费版 `GetMedia-free-0.1.73-20261207.apk` · SHA-256 `076a6e261c20617d5ecb34ea6786cade8f9639d6a5fa7538d4fa442481c6dd6b`
- 完整版 `GetMedia-full-0.1.73-20261207.apk` · SHA-256 `6f49a7302e58e3027739f809da2c8349a854cc322b10ec7737eff2502620783e`

   - **两个包怎么打**：正式包 `./gradlew :app:assembleFullRelease`；预览包 `./gradlew :app:assembleFullPreview`。`preview` 是独立构建类型（同名源集 `src/preview`），自带 `.preview` 包名与「GetMedia 新版」桌面名，同签名可覆盖安装、与正式包并存。只在预览包出现的代码（如「重置云端恢复决策」诊断入口）必须放 `src/preview`，`main` 里只能留一个由 debug/release 空实现占位的调用点——正式包 APK 里不得出现它的代码或文案。
8. **续期任务交接（GetMedia 上线后，由用户手动执行）**：
   - 前置：GetMedia 已在真实环境正常运行；新续期任务已安装但**未启用**；用其 dry-run / 测试模式验证通过（不消耗正式额度）。
   - 切换：先停用 GetAudio 名下的旧续期任务，**同一操作窗口内**启用新任务，并立即手动触发一次真实续期，确认证书更新、nginx 已 reload、三个入口（`/getaudio/`、`/getvideo/`、`/getmedia/`）均正常、到期告警读到新有效期。**任何时刻只能有一个续期任务处于启用状态。**
   - 观察：新任务自然续期一次成功后，才可退役 GetAudio、GetVideo（证书只有约 6 天 16 小时，所以这一次自然续期约需 3–6 天内发生）。
   - 回退：新任务失败时，重新启用旧任务，并保留旧任务的备份直到退役完成。
   - GetAudio、GetVideo 退役前，先在 443 块删除它们的 include 与前缀，再停服务；退役不得先于续期交接。
- 证书续期若失败的处置手册随部署手册交付；上线前确认到期告警已生效。

## 16. 风险与变更记录

| 风险 | 缓解 |
|---|---|
| WP5 合并两个应用体量最大、易回归 | 先写对照表；以 Audio 为底增量并入视频；纯函数测试全迁移；真机验收单列 |
| 沙箱无法构建 Android | Mac 构建 + 回传；契约先行，服务端/网页独立推进 |
| IP 证书约 6 天有效，续期连续失败时 App 与网页同时连不上 | 到期前 24 小时告警；续期手册；80 端口长期保留 ACME |
| **证书续期任务由 GetAudio 交接给 GetMedia 的过程中，可能出现无人续期或双任务互相覆盖，导致证书过期** | 交接步骤见 §15 第 8 步：新任务先 dry-run、同一窗口内切换、任何时刻只有一个启用、切换后立即手动续期并检查三个入口；退役 GetAudio、GetVideo 必须在交接且自然续期成功之后；告警覆盖 |
| 无备案以 IP 对外服务可能被阻断 | 用户已接受；随时可关停；无域名依赖；不使用非标端口 |
| QQ 邮箱限频/授权码失效 | 反馈库为权威；发信日上限；CLI 可查 |
| 公开仓库 + 已知 IP → 扫描、撞库 | 默认拒绝、限流、审计、注册先关 |
| **协议文本在服务器上被改而版本号不变** | 同意记录绑定 sha256；同版本号文本变化则拒绝加载并告警 |
| 上游 Audio/Video 后续演进，GetMedia 与之分叉 | provenance 记录基线；合入由用户决定 |
| 签名密钥丢失 → 已安装 App 无法升级 | 用户的 Mac + 离线加密备份（均不在服务器上） |
| **443 的 server 块由多个项目共用**，配置出错会同时影响 GetAudio、GetVideo 等 | GetMedia 只交付 snippet 与 http 级文件，块内仅加一行 include；部署前备份；`nginx -t` 通过才 reload；回退即删一行 |
| **GetMedia 网页与同 IP 的其他项目同源**（同一个 `https://<IP>`）：其他项目若出现脚本注入，可对 GetMedia 页面发起同源请求 | Cookie 为 HttpOnly 且 `Path=/getmedia/api/`；网页不在 localStorage 存机密；CSP `default-src 'self'`；写操作要求自定义头；同 IP 上其他项目的页面（如有）也应保持严格 CSP，由用户自行负责 |
| **待办（技术债）：服务端曲库唯一键不含 `media_type`** | `tracks` 的唯一键是 `UNIQUE(user_id, platform, video_id, page)`（`server/getmedia/db.py`），客户端匹配键与本地 id 同样只按 `(platform, video_id, page)`（`LibrarySyncEngine`/`LocalIds`），**都不带 `media_type`**。后果：同一作品若本机同时存了一条音频、一条视频，两条上传会命中同一个云端行（第二条 `create_metadata` 返回 `created=false`），两条本机行被挂上**同一个 `serverId`**，云端只剩一行、媒体类型被第一条占据，"同一作品两种类型"的区分丢失。手机 1 是纯音频曲库（0.1.1），本次升级不受影响，但这是结构性缺陷，需评估是否把 `media_type` 加入唯一键（要连带评估对既有数据、网页端、删除/墓碑匹配键的影响），暂不处理 |
| **待办（下次必须出 v4 时一并修的隐私措辞，共 4 处）** | 均属"文案比实际宽松/更宽"方向，**无实际行为超出承诺的风险**，故维持 v3 不出 v4。下次因别的原因必须出 v4 时一并修：①§1.3 诊断内容：文案说"最近若干步骤的状态码、耗时和阶段"，客户端实际只发 `app_version`/`os`/`device`/`channel`/`locale` 5 个字段（`AccountScreens.kt` 诊断 JSON、网页 `clientinfo.ts` 只取粗粒度），文案比实际宽；②§1.2/§4 最近登录 IP 保留期限：文案未单独写 IP 保留期，实际 `sessions.last_ip` 随会话保留（90 天会话 + 30 天宽限清理），比"活跃信息/安全日志最长 30 天"更长，需在 v4 明确；③§1.2 活跃信息措辞：实际按 `(day, session_id)` 每天每设备一次（heartbeats 主键），文案"每天最多一次"可更精确；④（本轮补查新增）§1.7 说同步保存"网页端置顶状态 `pinned`"，但手机端写通道（`POST /v2/tracks` 8 字段、`PATCH /v2/sync/tracks/{id}` 仅 `title`）**写不进 `pinned`**，`pinned` 仅网页端 `PATCH /v2/tracks/{id}` 写入——文案比实际宽，非隐私风险，v4 时把"置顶状态"的写入方限定为网页端即可。详见 `docs/legal/privacy-v3-audit.md`（本地忽略，不入库） |

| 版本 | 日期 | 变更 |
|---|---|---|
| v1 | 2026-10-31 | 首版 |
| v2 | 2026-10-31 | 完整重写：并入用户全部答复；新增网页公开/个人划分、协议与发布信息服务器侧可改、统一签名密钥、数据表/配置/限流/nginx/备份细则、连续推进规则 |
| v3 | 2026-10-31 | 澄清免费版必须注册并开放注册（"注册全关"仅为上线前准备期）；澄清免费版/完整版/owner 关系；协议同意绑定文本哈希；Argon2id 改用 `cryptography`、补 `python-multipart`；登记证书依赖风险；写明"验收通过"含义（§17）；用户确认 `9443` 与音频+视频合并；用户确认生效 |
| v4 | 2026-10-31 | GetMedia 改为挂在 443 的 `/getmedia/` 前缀（网页 `/getmedia/`，接口 `/getmedia/api/`），取消 `9443` 端口与防火墙步骤；Cookie 改为 `__Secure-` 前缀并限定路径；nginx 交付改为 snippet + http 级配置 + logrotate；签名密钥不放生产服务器；证书告警 24 小时；WP5 拆 5a/5b；删除关于线上现网弱点的描述；证书续期任务最终由 GetMedia 维护，增加交接步骤（§15-8），GetAudio、GetVideo 将退役；用户确认生效 |
| v4.1 | 2026-10-31 | WP4 实现中的修订（均不改变对外行为与安全目标）：①nginx 去前缀改用带 URI 的 `proxy_pass`，因 `rewrite` 会让认证限流失效；②免费路径白名单放进 http 级 `map`（正则键）；③反馈用独立的精确 location；④`runtime.json` 移到数据目录；⑤管理 CLI 增加 `invite-required on/off`（补齐 §8 要求）、`alert`、`mail-test` |
| v4.2 | 2026-11-20 | 仅登记技术债，不改对外行为：§16 风险表新增一行——服务端曲库唯一键 `(user_id, platform, video_id, page)` 不含 `media_type`，同一作品存音频+视频两条会上传命中同一云端行、两条本机行共享同一 `serverId`（见风险表待办） |
| v4.3 | 2026-11-20 | 隐私说明 v3 审计补查两处（客户端主动写服务器的字段 vs §1.7、墓碑保留期限与注销清理），均无"实际行为超出文案承诺"的新差异，维持 v3 不出 v4；§16 风险表新增"下次必须出 v4 时一并修的隐私措辞（共 4 处）"待办行 |

## 17. "验收通过"的含义

WP8 产出 `acceptance-report.md`，按任务书逐条给证据；以下全部满足、且用户阅读后认可，才算"验收通过"，之后由用户决定开放注册：

1. **越权**：账号 A 用 B 的 id 访问每个接口（设备、反馈编号、网页会话等），全部 404；匿名同样不可访问。
2. **tier**：免费账号直接构造请求访问重型/owner 接口，全部 403 且有审计；路由遍历测试通过。
3. **会话**：撤销设备/网页会话、停用用户、注销后，下一次请求即 401；本地库与本地播放不受影响。
4. **恢复**：恢复码重置后旧码作废、所有设备登出。
5. **注册与同意**：注册开关与邀请码行为；未勾选不能注册；同意记录含版本与哈希；版本变更后重新同意；同版本号文本被改时拒绝加载并告警。
6. **反馈**：文字/图片/诊断三种组合；超限、非图片、伪造扩展名、超大图/像素炸弹、含 EXIF GPS 的图（落盘后无 GPS）、邮件头注入、限流、重复提交；SMTP 不可用仍落库且可由 CLI 查看；邮件内容正确；日志与响应中无收件地址。
7. **反编译与产物检查**：反编译 free APK、检查 `web-public` 产物，搜索重型功能类名、接口路径、模型调用代码与邮箱字符串，均应没有（给出命令与结果，Android 部分由用户在 Mac 回传）。
8. **网页安全**：Cookie 属性（含 `Path=/getmedia/api/`，不会随其他项目的请求发送）、CSRF、CSP、无 CORS、无第三方请求、noindex、仅 HTTPS；**不新增任何端口**（监听端口集合与部署前一致）；443 块内只新增一行 include；部署前后 GetAudio、GetVideo 入口行为一致。
9. **备份**：每日快照、7 份滚动、恢复演练与台账重放的执行证据；已注销账号不复活；确认没有任何备份流出服务器。
10. **保留期**：审计/限流 ≤30 天、反馈文字 180 天、图片 90 天、快照 7 天的清理证据，与隐私说明一致。
11. **自动测试**与手工流程记录。
12. **真机项**：由用户在手机上验证（提取、播放、联系作者、离线可用、覆盖安装等），报告中单列，未做的明确标注"未做"，Agent 不代替宣称通过。
