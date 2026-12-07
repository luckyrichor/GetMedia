# 状态

最后更新：2026-12-07

## 2026-12-07 · Android 0.1.73

- 修复剪辑条目在云端登记后误判内容冲突，以及条件上传队列没有正确读取内容版本的问题。旧版误报且云端只有元数据的条目会在升级后条件重试。
- 完整版 811 项、免费版 501 项单测通过，双风味 Lint 和签名构建通过。安卓测试验证了上传请求里的文件字节，服务端媒体测试 56 项通过。待真机验证存量剪辑补传。

## 2026-12-07 · Android 0.1.72

- 曲库条目的「剪辑文件」中，支持上传的本机剪辑可直接另存为本机副本，即使缺少云端文件摘要或关联。覆盖云端仍要求明确的版本基线。
- 免费版和完整版单元测试、Lint、签名及线上安装包校验通过。发布配置已返回 0.1.72。待真机验证覆盖安装及菜单操作。

## 2026-12-07 · 多端曲库同步

- 服务端迁移至 v34，Android Room 升至 v8。按能力兼容旧客户端，同源音视频支持独立身份，内容修订和账号水位参与对账。
- 手机支持新版下载校验、保留本机文件和冲突另存。管理台支持文件历史、设备副本与冲突剪辑恢复。清单以会话区分设备并保护各设备最新一份。
- schema 34、管理台及 Android 0.1.70 已上线。服务端/工具 1,097 项、Android 完整版 807 项、免费版 500 项、网页 412 项通过。管理台首包 gzip 87.9 KB。迁移、回退边界和验收见 [HANDOVER](HANDOVER.md) §6.12。

## 2026-12-06 · Agent 对话布局

聊天区充满可用视口，支持可折叠会话列表、自动增高输入框、历史阅读定位和安全的 Markdown 表格与围栏代码。网页 409 项测试通过。Chromium 五个视口通过，无页面滚动溢出，首包 gzip 86.6 KB。

## 2026-12-06 · Android 媒体库搜索清空

媒体库共享搜索框增加右侧清空按钮。触摸测试覆盖显示、隐藏和焦点保留。本轮未签名发布 APK。

## 2026-12-06 · Agent 功能复验

管理员和完整版的隔离用例覆盖 B 站、抖音单条与批量、媒体库改名与播放下载、三种模式、FFmpeg 转换、TTS Worker 协议、权限与概览设置。Agent 增加媒体播放器与授权下载按钮。格式转换上传与邀请码生成沿用原页面，Agent 提供入口。批量任务改为先返回任务编号。

## 2026-12-06 · 网页 Agent 工具调用

- Agent 接入既有媒体库、提取、批量、定时和管理功能。模式、确认、运行审计与按模型用量持久化到 schema v32，旧手机端动作协议沿用。
- 验收覆盖跨会话权限、账号目标来源、确认恢复、工具超时和模型连接地址固定。发布与复核步骤见 HANDOVER §6.11。

## 2026-12-06 · Agent 分享提取与会话重命名

共享解析器支持抖音分享短链。Agent 的音频归档默认抽出 M4A 音轨。会话可重命名，标题按所属账号持久化。管理台精简了完全访问模式的提示。

## 2026-12-03 · 网页与 Android 版本

- 公开站第二轮布局和管理员注销提示已进入源码，注册接口及客户端取消年龄确认。
- 用户协议 v3、隐私说明 v6，生效日期 2026-12-03。Android 两种风味 0.1.69 / 70 已签名归档，证书与 0.1.68 一致。两包哈希已登记到 PLAN §15-7。
- 生产服务端 release `20261203-admin-legal-357e64c`（源提交 `357e64c`），schema 线上 **30**；管理台 `index-BH33T_v8.js` / `style-V4dGWXCZ.css`（首包 gzip 85.6 KB，按需 chunk 合计 48.0 KB），公开站 `index-BVtAcUJp.js` / `style-CV6gq5QI.css`。两个 APK 已落到 `/var/www/getmedia/download/`。用当前源码重新构建两套网页，产物名与线上逐字一致。
- 12-02 起的新增能力：语音合成目标流水线（翻唱 / 训练 / 试转 / 混音，模型下载由 Windows Worker 执行）、管理台「格式转换」（FFmpeg 串行转换，批量上传共用目标格式，schema v28 `convert_jobs` / v29 `sources_json`）、表格分页与列宽可拖、媒体库取流错误可见。细节见 HANDOVER §6.7–§6.9。
- 本机测试复核（2026-12-03）：vitest **393**（24 文件）、pytest **914 passed / 60 skipped**。
- 同日 Agent 页支持用户自带模型密钥（schema v31 `agent_api_keys` / `agent_prefs`）：管理员不限次、完整版按每日上限（Agent 页可改）、自有密钥不计次；管理台产物 `index-CtFqI043.js` / `style-CY-NZUo-.css`（首包 gzip 87.4 KB）。测试：pytest **927**、vitest **398**。
- 同日 Agent 页交互收尾：密钥弹窗只能点右上角的叉关（遮罩不再关闭），顶部「已添加 N 个」删掉、改成一个「已保存的密钥」下拉查看已有密钥；表单四个输入框字号从浏览器默认 13px 提到 15px；对话区去掉「发一句话开始」空状态块、快捷键提示与 placeholder 里的括号；页面内提示统一带关闭按钮并在 5 秒后自动消失（弹窗内的回执显示在弹窗里）。生产 `/etc/getmedia/llm.env` 的 DeepSeek 实测只支持 `deepseek-flash`、`deepseek-v4-pro` 两个模型，都在切换下拉里。管理台 `index-BN22KuM5.js` / `style-BB1aF-DB.css`（首包 gzip 87.8 KB）。测试：vitest **402**。
- 2026-12-05 Agent 自带密钥的 SSRF 修复（服务端）：`base_url` 原来只校验 https，`https://127.0.0.1/v1`、`https://10.0.0.8/v1`、`https://169.254.169.254/…` 都能存进库、随后被服务端带着密钥请求。新增 `server/getmedia/netguard.py`（IP 字面量 / 内部主机名 / 单标签主机名 / DNS 解析后逐条校验 + 每次请求前重查），接进 `normalize_base_url`、`fetch_models`、`ModelBrain._post(guard=True)`。注意判据不能用 `ip.is_global`：线上 fake-IP 代理会把所有域名解析成 `198.18.0.x`，实测会把 8 个正规平台全误杀。测试 pytest **985 passed / 60 skipped**。
- 同日 Agent 页三处修正：额度文案改对：管理员看的是参数本身「完整版每日 50 次」（不显示自己的用量），普通完整版才是「今日 N / cap」，自有密钥「不计次」——修掉管理员被显示成「今日 2 / 50」的问题；快捷键改成 **Enter 发送**、Shift / ⌘ / Ctrl + Enter 换行；输入框占位去掉「（不要粘贴 Cookie 或令牌）」。测试：vitest **404**（agent 16 例）。
- 同日 Agent 页重排（纯前端）：删 4 张统计卡并入标题行与新的引擎条，两栏按视口高度各自滚动，<1100px 会话栏收进抽屉；密钥拆成「添加 API Key」与「我的密钥」两个弹窗，服务器默认密钥固定在第一项；模型下拉展示官方名称并在 >10 项时带搜索；本页原生 `confirm` 全部换成 `ConfirmDialog`（新增 `maskClose` / `closeIcon` 透传）；偏好记忆整块撤掉（接口保留）。新增 `agent-host.tsx` 把这一页拆成按需 chunk，首包 gzip 86.0 KB（上限 90）。测试：vitest **401**（agent 13 例），Chromium 5 宽度 × 7 状态共 35 张截图，无横向滚动、无整页纵向滚动。


> **这份文件是流水账式的里程碑记录。** 想知道「现在是什么版本、下一步做什么」，
> 看 [HANDOVER.md](HANDOVER.md)——那份跟着版本走。下面是本文件里最新的几段。

## 历史状态（2026-12-01）

| 项 | 现状 |
|---|---|
| Android | `free` / `full` **0.1.68 / versionCode 69**（构建已出；0.1.60 是最后一版上过手机的，0.1.61–0.1.68 待装） |
| 服务端 | release `20261201-main-9`（平台授权的 `hint` 留空），schema **27**（`extraction_failures.log_file`） |
| 管理台 | 库维护页的失败上报可展开「查看日志」（手机端回传的诊断全文），剪辑弹窗的说明行不再有空白行；媒体库 / 单个提取 / 批量提取都能剪辑音频与视频（多段拼接、另存或覆盖、快速或精确、**输出格式多选**），剪辑弹窗已照手机端重排（画面 → 时间轴 → 当前位置 → 播放控制 → 片段卡片 → 保存卡片 → 通栏按钮，只有右上角的叉能关），点时间轴就定位到那一帧，快捷剪辑是「开头剪 x 秒 / 结尾剪 y 秒」两个数值参数，批量提取支持预览分页、多任务展开、复制标题和元数据进度，平台授权页只留两张平台卡（顶部整块指引已删），产物 `index-DoaDVAhp.js` / `style-CMcK19ln.css`（+ 按需 `trim-DLbUq5kO.js`，首包 83.9 KB） |
| 语音合成 | 分离和转换支持带音轨的 MP4，最新任务置顶。与管理台同一个产物 |
| 线上协议 | 隐私 **v5**、用户协议 **v2** |
| 测试基线 | Android 单测 free / full 两个风味全过、vitest **362**、pytest `server/tests` **613 passed**（1 条 `test_creator_api` 撞 B 站 `-352 风控`，与改动无关）、`tools/tests` 全过 |

> 0.1.59–0.1.65 的逐版改动、两个包的 SHA-256 与 release / schema 变化记在
> [PLAN.md](PLAN.md) §15-7；本机的取证与部署流水账在 `docs/STATUS.local.md`（不入库）。
> 下面几段是 11-29 及更早的里程碑，按时间倒序保留。

最近一轮（服务端 + 管理台 + APK 0.1.68）：**平台授权页去噪，只留两个平台卡**。
① 手机端「我的 → 平台授权」删掉卡片上方那段（「授权后，服务端会用你的登录态去抓取……」）和下方那段
（「抖音的网页版只认桌面浏览器……」）；连与顶栏重复的 `SectionTitle("平台授权")` 一起去掉，页面进来就是
B 站、抖音两张卡。卡片的副标题改成**有内容才占位**：已授权显示来源与时间，未授权只在服务端给了 `hint`
时显示，不再补一句「还没有授权」（左边的「未授权」标签已经说过了）。
② 管理台平台授权页删掉顶部整块 `alert`（推荐在 App 里授权 / 这一页保留两种备用方式 / 抖音开放平台 OAuth
未配置），`Data.oauth` 随之删除。抖音那张卡下面改由前端自己写一句
「推荐在 App「我的 → 平台授权」里登录抖音进行授权。」——网页端做不到 App 内登录，得指明去哪儿；
B 站卡不放说明（按钮上已经写着「扫码登录授权」）。
③ 服务端 `PLATFORMS` 的 `hint` 两个平台都留空（接口字段保留，客户端可不用）：放在服务端会连 App 里也
显示，等于让 App 自己推荐自己。原句「用 B 站 App 扫一下二维码即可授权…」「在 App 里登录抖音即可授权…」
随之消失。schema 不变（27），无需迁移。
④ APK **0.1.68 / vc 69**（free + full）：SHA-256 `full` = `06425a27…d89649`、`free` = `2cbb233f…099c68`。
管理台产物 `index-DoaDVAhp.js` / `style-CMcK19ln.css`（首包 gzip **83.9 KB**）。
⑤ 测试：vitest **362**（平台授权那条改成断言新引导语、并断言页面上不再出现 `OAuth`）、Android 单测
free/full 两个风味全过；pytest 613 passed / 1 failed——失败的是
`test_creator_api.py::test_preview_accepts_homepage_link_for_same_platform`，本机出口 IP 撞上 B 站
`-352 风控`（该用例走真实 B 站空间接口），与本次改动无关。free APK 反编译校验
`PlatformAuthApi` / `DouyinAuthActivity` 仍各 0 处。

最近一轮（服务端 + 管理台 + APK 0.1.67）：**手机端加「平台授权」：抖音在 App 内登录、B 站扫码**。
① 抖音的网页登录只认桌面 UA（手机 UA 打开首页被重定向到「下载 App」落地页，`/passport/web/login/` 直接回
「非法应用」22），登录接口还要 Argus 签名，服务端算不出来——扫码这条路对抖音走不通。改成在 App 里开一个
**只有抖音网页的全屏 WebView**：桌面 UA + `loadWithOverviewMode=false`（按 1:1 渲染；打开 overview 会把
980px 宽的桌面页压进手机屏、约 0.42 倍，字小到看不清），用户用手机号 + 验证码自己登录，App 从系统
`CookieManager` 读到 httpOnly 的 `sessionid` 后交给服务端——抖音自己的 JS 在跑，签名自然是对的。进页面时
**先清掉抖音旧 Cookie**：否则上一次留下的过期 sessionid 会被当成"已登录"立刻交回去，存进去是一份死凭据，
批量提取照样失败。页面没有任何标题栏/提示文字，登录成功自己关掉。
② 新页面「我的 → 平台授权」：B 站扫码（服务端出码 + 2 秒轮询 `qr/poll`，确认后 Cookie 直接落到服务端，
不经过手机）、抖音进 WebView 登录、已授权/未授权状态与解除绑定；成功后提示「已授权」。两个平台各自上传，
都授权就都记在账号名下（`creator-cookies/<平台>.<user_id>.txt`，批量提取优先用自己那份）。**App 内不再有
粘贴 Cookie**（手机上粘贴既难操作又容易贴坏），管理台保留作为备用方式，并在页头加了一段「推荐在 App 里
授权」的指引。
③ 服务端新增 `method=app`：与 `cookie` 走同一个 `_save()`，只把 `source` 记成 `app`，管理台据此显示
「App 内登录」；`PLATFORMS` 的 `methods`/`hint` 同步改。schema 不变（仍 27）。
④ **这组接口走 owner 通道**：它们挂在 `require_tier(*FULL_TIERS)` 下，而 `/getmedia/api` 在边缘只有免费路由
白名单（不在其中一律 404），所以新增 `data/platformauth/PlatformAuthApi.kt` 用
`BuildConfig.OWNER_SERVER_BASE`，与 `CreatorApi` 同一条通道、同一把会话令牌。界面先按本地 tier 挡一道——
免费账号在边缘会被回成 404（边缘刻意不区分"无权"与"不存在"），不先挡就是一句莫名其妙的「内容不存在」。
⑤ `OwnerGate` 加 `platformAuth` 闸门：免费版连入口都没有。free APK 反编译校验 `PlatformAuthApi` /
`DouyinAuthActivity` 各 **0** 处，full 分别 24 / 13 处；`tools/forbidden-heavy.txt` 的裸词 `PlatformAuth`
改成 `re:PlatformAuth(Api|Screen|Session|Service)`——接口里的接缝名（`PlatformAuth` 方法、`getPlatformAuth`
getter）本来就在 `main` 里，跟 `Recreation` 那条同一个理由。
⑥ APK **0.1.67 / vc 68**（free + full）：SHA-256 `full` = `55693a46…6ec85a8`、`free` = `61989eea…6d7c64`。
管理台产物 `index-CQef1nJD.js` / `style-CMcK19ln.css`（首包 gzip **84.1 KB**，上限 90）。
⑦ 测试：pytest **771**（+1：`test_app_method_is_cookie_path_with_its_own_source`——app 会话不出二维码、
来源记 `app`、拿它去轮询要 409）、vitest **362**、Android 单测 free/full 两个风味全过
（`testFreeDebugUnitTest` / `testFullDebugUnitTest`；release 变体那 65 条失败是 `ui-test-manifest` 只挂
debug 的老问题，与本次改动无关）。部署：release `20261201-main-8`（`cp -a` 自 `main-7`，只换
`platform_auth*.py` 与测试，无需迁移），管理台换产物，`/etc/getmedia/release.json` 指到 0.1.67、
两个 APK 落到 `/var/www/getmedia/download/`。

最近一轮（服务端 + 管理台 + APK 0.1.66）：**保留期改成 7 天、管理台拆包、发 0.1.66**。
① 失败上报的记录与日志文件保留期从 30 天改成 **7 天**（用户要求）：新增 `diagnostics_retention_days`（默认 7，`GETMEDIA_DIAGNOSTICS_RETENTION_DAYS` 可调），`RETENTION_TARGETS` 里 `extraction_failures` 指向它，`prune_logs` 用同一个 cut，两者口径一致——7 天前的上报既没有行、也没有文件，不会出现「有记录点开日志 404」。
② **管理台拆包**：`trim.tsx`（剪辑弹窗）改成动态 chunk，新增 `trim-host.tsx` 做 loader——没用 `preact/compat` 的 `lazy` + `Suspense`，因为 compat 那层自己就要几 KB，拆出来的空间正好被它吃回去。两级体验：chunk 已到手（按钮 hover/focus 预热过）就同步渲染、跟拆包前一样；没到手就先渲染 null，几十毫秒后出弹窗。首包 gzip **89.7 → 83.8 KB**，按需 chunk 7.7 KB。`size.mjs` 同步改成**只算首包**（index.html 直接引用的 js/css），按需 chunk 单列打印——不然拆了包红线还是按合计算，等于白拆。
③ **APK 0.1.66 / vc 67**（free + full）：含手机端失败自动上报，构建、扫描、归档、上传都做完；SHA-256 `full` = `91ca7e99…cc7859`、`free` = `c9f133c7…335da7`。
④ 词表：`tools/forbidden-heavy.txt` 去掉裸 `v2/diagnostics`——免费版现在**合法**调用写接口（免费版也会提取失败），读侧仍是管理员；不删的话 free APK 的 heavy 扫描会红。
⑤ 测试：vitest **356**（剪辑弹窗用例加 `beforeAll(prefetchTrim)` 预热，否则第一条用例的 2s 超时会耗在 Vite 现场编译这 19 KB 上）、pytest **770**（+1：7 天边界清理，6 天不动、第 8 天记录与文件一起清）。

最近一轮（服务端 + 管理台 + 手机端代码）：**手机端提取失败自动上报，服务端按日期落盘**。
① 用户问「以前手机端提取失败会自动把日志发给服务器，怎么没了」——查下来**从来没有过**（`git log -S"diagnostics/extractions" -- android` 为空，`DiagnosticsStore` 只写本机档案）。现在补上：单条与批量提取的失败分支都调 `AccountService.reportFailure(...)`，把平台、作品号、阶段、错误码、一行摘要和**这次**的诊断全文（`DiagnosticsStore.snapshot()`，取的是内存里这次的行，不是 `exportFailures()` 那份历史归档）POST 到 `/v2/diagnostics/extractions`；错误码由 `FailureReport.codeOf` 归一（`HTTP 403` → `http_403`、网络类 → `network`、其余退回异常类名），不带地址与签名；没登录不发、失败静默。
② 服务端：`ReportBody` 多一个 `log`（≤20000 字），全文**不进库**，落成 `<数据目录>/diagnostics/<日期>/<时间>-<平台>-<作品>-r<上报号>-<随机8位>.log`（日期目录 + 上报号 + 随机后缀，同一秒同一个作品连报也不会重名），行里只存相对路径 `log_file`（schema v27）；写入侧加了每账号每天 40 条的限流，`ops.cleanup()` 顺手把超过保留期的日期目录删掉。③ **等级口径改了**：这个上报从「完整版」放宽到**任何登录账号**（免费版也会提取失败，收不到就看不见真实问题），同步登记进 `FREE_ROUTES` 与 nginx 白名单；读侧仍是管理员。
④ 管理台：每条带 `log_file` 的上报说明行尾多一个「查看日志」，点开就地展开等宽全文（一次只开一条）。
⑤ 剪辑弹窗的空白行：`styles.css` 全局没有 `p { margin: 0 }`，`.trim-body` 又是 `gap: 10px`，两行说明之间成了 15+10+15=40px，看着像空了一行；加 `.trim-body > p { margin: 0 }` 后一律 10px，「选中的是保留部分…」到波形也是 10px（真 Chromium 量过：`p1→p2` 10px、`p2→时间轴` 10px）。
⑥ 产物 `index-CVXAqZ0L.js` / `style-Dzot4rO8.css`（gzip 89.7 KB，上限 90，**余量只剩 0.3 KB**，下个功能得先拆包）；vitest **356**（新增「带日志的展开/收起」「没有日志的不出按钮」两条）、pytest **769**（新增免费账号可上报、日志文件名唯一且带日期、无日志返回 404、每账号限流四条，`test_deploy_templates` 的 nginx 白名单也跟着更新）。APK 未打，手机端改动只在代码里。

最近一轮（只换管理台静态产物，服务端与 APK 未动）：**库维护页瘦身**。① 去掉标题下那句
「看服务端媒体占用了多少、有没有该清的缓存与孤儿文件，以及最近的提取失败上报。」② 「存放方式 / 条目 / 占用」
那张表不再列「元数据」那一行——元数据条目本来就没有文件、占 0 B，列出来只是噪音，只留存储与缓存两行。
③ 「清理」下面那段说明按用户给的新文案精简：去掉「服务器上只有完整版与管理员会用到服务端媒体库」和
「由 `getmedia-ai-gc.timer` 每天自动跑」两处解释。产物 `index-B2BF4YII.js` / `style-CekijmqC.css`
（gzip 89.5 KB）；vitest 那条占用用例改成断言表格只有两行、不含「元数据」，并断言页头那句已经没了，共 **354**。

上一轮（只换管理台静态产物，服务端与 APK 未动）：**覆盖时可以「原文件名覆盖」**。
剪辑默认把名称改成「原名（剪辑）」，覆盖原文件时这会让原条目也被改名；现在选了「覆盖原文件」之后，
名称区右上角多一个「原文件名覆盖」按钮，点一下把所有名称改回原文件名（不带后缀），批量剪辑的逐个改名
输入框照常还能再改；另存模式下不出现这个按钮（另存本来就该有个新名字区分）。产物
`index-DFspUezM.js` / `style-CekijmqC.css`（gzip 89.6 KB，上限 90，余量只剩 0.4 KB）；vitest 新增一条
（默认带后缀、另存没有按钮、切覆盖才出现、点完名称回原名、切回另存补回后缀、手改过的不跟着变），共 **354**。
**修了一个自己挖的坑**：点完「原文件名覆盖」再切回另存，名称还是原名——现在记着「名称是哪个预设」，切换另存 / 覆盖一律回到带「（剪辑）」的名字，只有在覆盖里点那个按钮才变原名（用户的原话：「不管怎么切换，永远都有（剪辑）」）。名称区标签同步简化成「逐个改名」。

上一轮（服务端 + 管理台，APK 未动）：**覆盖优先写回源容器，浏览器播不了的格式加悬停提示**。
① 上一版覆盖时按「请求顺序取第一个同类型」写回，源是 mkv 又勾了 mp4 + mkv 就会被顺手换成 mp4；改成
`_primary_output`——先找扩展名等于源文件容器的那份，没勾源容器才退回第一个同类型。批量条目（多份并存）
的主格式也按同一规则选。② 管理台的格式胶囊加悬停提示：只勾了浏览器播不了的容器（目前只有 `.mkv`）、
**并且当前勾选里一个能播的格式都没有**时，鼠标移上去出现「浏览器不支持播放 .mkv，建议先勾选浏览器能播的
格式（如 .mp4）」，移开即消失——纯 CSS 气泡，不是要点关闭的弹窗；勾了任意能播的格式（mp4 / webm / m4a /
mp3 / flac / wav）就都不提示（「mp4」只是举例，不是必须选它）。③ 产物 `index-B1cbtp1f.js` /
`style-YJxjkHxj.css`（gzip 89.4 KB，上限 90，余量只剩 0.6 KB）。④ 测试：pytest 新增
`test_overwrite_prefers_the_source_container`（源 mkv + 勾 mp4/mkv → 写回 mkv、mp4 另存，`test_trim.py` 33 条），
vitest 新增一条走完「默认不提示 → 只剩 mkv 才提示 → 勾回能播的就不提示」，共 **353**。⑤ 部署：release
`20261201-main-5`（`cp -a` 自 `main-4`，只换 `trim_api.py` 与测试，schema 仍 26），管理台换产物。

上一轮（服务端 + 管理台，APK 未动）：**剪辑可以一次出多种格式，快捷剪辑改成两个秒数参数**。
① 用户否掉了上一版的快捷剪辑：「剪掉开头 / 剪掉结尾 / 两头都剪」三个按钮 + 连点累加不是他要的，他要的是
两个数值参数 x、y——开头剪 x 秒、结尾剪 y 秒，都可以是 0 或小数、上下步进 0.5，填完（或上下调）立刻生效，
不用再点按钮，直接「另存 / 覆盖 → 开始剪辑」。按钮全部删掉，两个 `type=number` 输入框直接改保留段的首尾。
② 文案照他的原话改：卡片标题「快捷剪辑 · 按秒裁剪开头和结尾」，「覆盖服务器文件」→「覆盖原文件」，
「另存为新视频 / 新音频」→「另存为新文件」。③ 新增**输出格式多选**：剪音频只给 `m4a/mp3/flac/wav`，
剪视频给 `mp4/mkv/webm` + 上面四个（顺带抽音轨），默认勾的就是源文件的容器（`/v2/trim/waveform` 新返回
`format`，拿不到才退回 mp4 / m4a）。服务端 schema **26** 给 `trim_jobs` 加 `results_json`，一次任务可以落成
多条条目：另存时每份一条（多份时第 2 份起叫「名称（mp3）」），覆盖时**同类型那份写回原条目、其余另存**
（曲库条目只能放一个文件，勾了却没有同类型格式就 409 `no_matching_format`，前端直接禁用提交并说明原因）。
切出来的容器跟请求格式相同时复用同一份文件，不白跑 ffmpeg。④ 格式胶囊上的写法按用户的第二句反馈改成扩展名的样子——`.mp4` / `.wav` 这种小写带点，不是 `MP4` 大写。产物 `index-CSIV_vuL.js` / `style-D_cVqyu3.css`
（gzip 89.2 KB，上限 90——余量只剩 0.8 KB，再涨就该按路由拆包）。⑤ 测试：pytest 新增 6 条（两条条目、
默认沿用源容器、覆盖写回同类型 + 其余另存、没有同类型格式被拒、音频给视频格式 400、波形报源容器），
`test_trim.py` 30 条全过；vitest 新增 6 条、改写快捷剪辑 3 条，共 **352**。⑥ 部署前先用新 release 的 venv
把线上库拷到 `/tmp` 干跑一遍迁移（25 → 26，老数据 1 条任务不受影响），再拿 ffmpeg 生成 6 秒测试视频冒烟：
1–4 秒快速切出 3.08 秒、转 mp3 3.06 秒、音频 0.5–2.5 秒切出 2.0 秒转 wav 2.02 秒。

上一轮（只换管理台静态产物，服务端与 APK 未动）：**剪辑弹窗的三个交互补齐 + 快捷剪辑**。
① 点时间轴原来只挪红线、画面不动：`onDown` 只在「点在空档里」那条分支上 seek 过播放器，点在保留段里
（最常见的情况）直接去起拖拽了；改成按下就先定位，播放中会从新位置接着放。② 视频预览一直是一块黑：
`preload="metadata"` 下浏览器常常一帧都不解，改成 `auto`。③ 名称输入框的焦点环上下左右都被切掉：
环是画在盒子外面的（outline 3px + offset 1px），而 `.trim-titles` 为了批量时不被撑长用了 `overflow-y: auto`，
外面那圈正好被裁；留 5px 内边距再负回去即可。新功能「快捷剪辑」：填秒数后剪掉开头 / 结尾 / 两头，
作用在保留段的首尾而不是把整条重置，多段拼接不会被冲掉，连点就累加。产物
`index-C9upAM9y.js` / `style-C7OreNXv.css`（gzip 87.8 KB，上限 90）。开头和结尾是两个独立参数（片头 2 秒、片尾 3 秒可以不一样）。**插曲**：第一次构建时本地还落后一个提交（远端的 `fix(tts)` 也改了 `pages/tts.tsx`），换上的是只含剪辑改动的包，会把线上语音合成页顶回旧版；发现后 `rebase` 到 `fede382` 重新构建再换，现在这个产物里两个功能都在（`grep -c 请上传音频或带音轨的 MP4` = 1）。

上一轮：**剪辑弹窗照手机端重排**。手机端的 `AudioEditScreen`
是「一块一块」的：画面 → 时间轴 → 当前位置 → 播放控制 → 片段卡片 → 保存卡片 → 通栏按钮；网页版原来挤成
一个表单，这次照同一套排下来，宽度 920→760，视频还给了一块真画面（同一条 `<video>` 兼作试听）。弹窗
**只有右上角的叉能关**（点遮罩不再关闭——剪到一半手一滑点到遮罩，选好的段就全丢了；Esc 保留，对应手机端
返回键）。同一轮修掉单个提取表格最右侧「剪辑」只露半个的问题：加了剪辑之后操作列要并排放两个按钮，
而列宽还是「一行一个按钮」时的 92px，超出的部分被 `.box` 的 `overflow: clip` 静默裁掉，所以既没滚动条
也看不见按钮；操作列 92→124、其余列各让几像素（合计仍 1028），宽屏吸顶断点 1272→1280。
产物 `index-BI-S4g3H.js` / `style-C78TVI7W.css`（gzip 87.1 KB，上限 88）。

上一轮（服务端 + 网页，APK 未动）：**网页端也能剪辑了**。手机端 0.1.65 已经能在本机剪视频，
这一轮把同一件事搬到网页：媒体库 / 单个提取 / 批量提取三处都有「剪辑」，音频与视频都支持，时间轴画
波形或缩略图、可缩放，能拼多段，可另存为新条目也可覆盖服务器文件（仅元数据的条目只能另存），视频默认
关键帧快速切、可改精确重编码，批量时一套段应用到同类型的每个文件但名字逐个改。服务端新增
`trim.py`（纯 ffmpeg）与 `trim_api.py`，schema **25** 加 `trim_jobs`；剪辑只读写文件、不占配额，
临时目录任务结束即清。详见 [PLAN.md](PLAN.md) §15-7「网页端剪辑」与 [HANDOVER.md](HANDOVER.md) §6.3。

再往前一轮（服务端 + 网页，APK 未动）：**定时任务也能选输出格式、也能「指定起点」**。网页端加了
输出格式多选（跟着音频/视频给候选，与批量提取页同一套规则），选取方式补「指定起点」+ 起点序号 +
往更久/往最新；服务端 schema 23 给 `schedules` 加了 `formats` / `start_n` / `direction`，
触发时原样传给新建的批量任务。顺手修了两处 `PATCH /v2/schedules` 的老毛病：改条数不生效（`n`
与库字段 `limit_n` 没对上）、没传的日期与起点被当成显式置空。

再往前一轮（服务端 + 网页，APK 未动）：`/v2/feedback*`、`/v2/maintenance/*` 与诊断读接口收紧到
**只认管理员**（诊断上报仍给完整版，读改跨账号口径）；「反馈收件箱」改名「反馈邮件箱」；平台卡片
不再显示平台 id；**平台授权支持 B 站扫码登录**（服务端 `platform_qr.py` + `qr_key` 列 + 轮询接口，
抖音因 Argus 签名不支持），owner 页 CSP 放行 `img-src 'self' data:` 让二维码能显示。

0.1.55 给登录页加了「记住这台设备用过的账号」：登录成功后记住登录名，勾了「记住密码」才连密码
一起记（Android Keystore 加密存本机，不存明文）；点登录名列出全部账号，输入时按前缀筛，
点一条自动填好。注册只记登录名，改密码 / 找回密码 / 注销账号都会同步这份记录。

0.1.54 让备份更省：**内容与上次完全一样就不传，空库也不传**。原来用户点「立即备份」时 `force`
会跳过指纹判断，同一个曲库被反复传上去，服务端每账号只留 3 份，多传几份相同的就把更早的、
可能有内容的备份挤掉了。现在指纹相同且 `lastId` 还在就一律不传（手动也一样），`force` 只跳过
10 分钟窗口；`lastId` 必须一起看——云端那份被删掉后本机只清 id、保留指纹，这时"一样"并不代表
有备份可用。空库那条整条链路（确认框 + 「仍要上传」）都删了。点了没内容要说一句：
「本机没有内容，不用备份」「内容和上次一样，不用备份」，自动触发时静默。

0.1.53 清的是「上次备份」那行**过期记录**：luckyrichor 名下三份被污染的备份在服务端删掉后，
卡片仍写着「上次备份：4 个 · 11月29日 14:11」，而「管理云端备份」里空空如也。0.1.52 先只在两个
手动入口（`listCloud()` / 恢复决策）对账，装到真机一看那行字还在——用户不会去点「管理云端备份」。
0.1.53 把核对挂到卡片本身：一进「我的」页 `verifyLastBackup()` 核一次（只在本机记着 `lastId` 时发请求，
同一个 id 一个进程只查一次），云端没有就清掉 id/条数/时间，`lastHash` 不动。两台手机重启 App 后
都显示「还没备份过」。`v0.1.52` 因此没有单独发布，`release.json` 直接跳到 0.1.53。

0.1.51 修的是**账号隔离漏掉的两处**（真机验收 0.1.49 时发现）：备份快照用 `allNow()` 取全库，
于是登录着 luckyrichor 触发自动备份，owner1 的 4 条被传成了 luckyrichor 的云端备份
（拿这份备份恢复，owner1 的条目会以 luckyrichor 的身份重建）；`CategoryRepository.recursiveTracks`
与 `delete` 也是全库，A 账号「播放/删除整个类别」会连 B 的条目和文件一起动。两处都改成按账号取，
删类别时别人的行只放回「未分类」。同轮确认了 0.1.49 的隔离真机有效：owner1 的 4 条与文件都在
`files/accounts/a_owner1/`，登录 luckyrichor 时媒体库 0 条。

0.1.50 把「新版本提示」的三个按钮收成两个：**更新 / 忽略**。原来「稍后」与「不再提示这个版本」
的区别只在"下次启动要不要再问一遍"，用户看不出来。忽略不等于放弃更新——设置页的「检查更新」
本来就不看忽略标记，下次出更新的版本也会重新提示。服务端 `min_version` 抬过当前版本时仍只给「更新」。

0.1.49 做的是**账号隔离**：换账号后还能看到上一个账号的音频、视频与播放列表。根因有三层——
老行的 `accountKey` 全是 NULL（从来没有"这条归谁"这回事）、行 id 只由 `platform:key` 决定
（两个账号的同一作品会撞主键，后插入的那条被 `insertIgnore` 静默丢掉）、文件全在
`filesDir/audio|video` 一个公共目录。修法是三层一起补：`AccountScope` + 所有读入口
`accountKey IS :account`、`LocalIds.localId(account, ...)` 把账号拌进 id 的 seed、
文件按 `filesDir/accounts/a_<账号>/` 分目录，再加一支幂等迁移 `AccountScopeMigration`
（认领 → 重算 id → 搬文件）。同版还有五处界面修正：账号页四个动作都先弹确认窗、「关于」把版本号
并进「检查更新」行、「本机存储」改成行内展示不再弹空窗、两个提取页加「文件命名」框、
切账号时清空播放队列。细节见 `PLAN.md` §15-7。

0.1.48 修的是「手机上删掉本机导入的条目、云端那份没删」——`LibraryLocalEdits.canQueueCloudDelete`
最后一句是 `restoredKey() != null`，而 `restoredIdentity` 对 `local` 平台返回 null，于是本机导入的条目
一条都进不了删除队列。新增 `localIdentity()` 后走通，服务端 `delete_for_sync` 本来就支持 `local` 行
（`_unlink` + 四个字段清回 metadata）。同版把量词统一成「个」、网页端上传上限从 200 MiB 放到 1 GB、
413 改成说人话。细节见 `PLAN.md` §15-7。

## 已完成的旧待办（2026-11-20 那张表的去向）

| 原待办 | 结论 |
|---|---|
| 会话 Cookie 路径由部署配置提供 | **已完成**（0.1.38）：`GETMEDIA_COOKIE_PATH`，删掉 nginx 两处 `proxy_cookie_path` |
| 部署探测检查证书有效期 | **已完成**：`ops.py` 报 `cert_expiring`，`smoke_deploy.py` 输出 `days_left` |
| owner 网页展开 B 站 `b23.tv` 短链 | **已完成**（0.1.38）：`creator_links.py` 白名单主机、仅 http/https 80/443、最多 5 跳 |
| owner 网页保留 B 站 `?p=N` | **已完成**（0.1.38）：短链展开后保留 `?p=N` |
| 阶段 5 服务端小补丁部署后真机验收 | **已完成**：0.1.45 / 0.1.46 两轮真机验过条件写、墓碑与改名 |

## 2026-11-20 曲库同步阶段 5

Android full 0.1.11 / versionCode 12 已实现删除同步与标题推送。服务端新增手机专用条件 `DELETE /v2/sync/tracks/{id}` 与 `PATCH /v2/sync/tracks/{id}`（`If-Match` 必填，事务内校验账号/版本/存储类型，archive 拒绝写墓碑，旧网页接口行为不变）；**未部署**。手机端删除只对已绑定的非归档行入队，Room v3→v4 新增版本/世代/状态与墓碑待确认表；重放支持离线持久化、退避、幂等、先删后加、迟到旧响应与归档保护；墓碑只在批量确认里默认「保留本机文件」，任何自动路径都不删本机文件；绑定行改名只写待推送草稿，条件 PATCH 以服务器为准，备份恢复不生成 PATCH。单测 free 326 / full 508 通过，Lint 双风味 0 错误 / 26 警告；pytest 408 passed / 50 skipped。APK 已签名归档，未安装、未部署；真机验收等服务端部署后另行批准。

## 2026-11-20 曲库同步阶段 4

Android full 0.1.10 / versionCode 11 实现备份恢复项原行关联及缺文件恢复。升级和备份预览已验证。恢复、匹配、直取与重新下载纳入整体真机验收；Android 单测已覆盖。下一次 full versionCode ≥ 12。

## 2026-11-17 补充任务（批量导出 + 定时倒计时缺陷）

| 事项 | 状态 | 证据 |
|---|---|---|
| 定时倒计时挤掉排序控件（缺陷） | **已修复并提交**（`15a1481`）；free/full 单测当轮全过（工具栏回归 10 项）；真机验收由用户执行 | `docs/timer-bug-report.md`、`docs/reports/timer-bug-shots/` |
| 批量导出 · 节点 A（纯逻辑 + 单测） | **已交付、未提交**：`ExportTrack` / `ExportNaming` / `ExportPlan` + 两个测试类（16 个方法，覆盖 §9.1 的 1–13），含整名 240 字节上限；free 145 项 / full 165 项单测全过 | `data/export/*`、`test/.../data/export/*` |
| 批量导出 · 节点 B / C | 未开始（B：确认页与 SAF；C：前台服务与收口） | `docs/export-plan.md` §10 |
| Android UI 方案 v3（P4a） | v2 + free 的「我的」页账号卡片不显示 tier（`OwnerGate.AccountTierBadge` 空实现），仅 full 显示 | `docs/ui-plan.md` |
| P6 部署材料 v3 | 已准备部署、验证与回滚步骤 | 部署记录在本地维护 |

## 2026-11-17 阶段进度（P1–P5f + P2h + P2i）

| 阶段 | 状态 | 证据 |
|---|---|---|
| P1 双风味与 owner 模块拆分 | 完成（未提交本轮之外的改动） | `docs/p1-evidence-2026-11-16.md` |
| P2 服务端功能合并（媒体/批量/定时/Agent/授权/上报/AI） | 完成 | `docs/p2-report.md`、`docs/p2-api-mapping.md`、`docs/p2-acceptance-evidence.md` |
| P2h Agent 接模型（方案 B）+ 动作闭环 | 服务端完成（schema v11）；**未部署、未用真实密钥调用** | `docs/agent-model-plan.md` §0 |
| P2i AI 存储归属 + 保留期清理 | 完成（未改 schema）：AI 计入服务器库 3 GiB、保留 14 天、超限 409、`ai-gc` + 每天 04:10 timer；**未部署** | `docs/p2i-report.md`、`docs/p2-report.md` §8.1 |
| P3 旧库迁移工具 | 工具与演练完成；**执行手册已写（2026-11-17），待用户审**；真实迁移需先定账号映射与时间窗 | `docs/p3-report.md`、本地 `docs/p3-migration-runbook.md` |
| P4a UI 方案 | 完成，等用户确认 5 个决策后才写 UI | `docs/ui-plan.md` |
| P5a web-public 接新服务 | 完成 | `docs/p5-web-report.md` |
| P5b owner 认证壳 | 完成 | `docs/p5-web-report.md` |
| P5c 反馈收件箱 + 媒体库与播放 | 完成（含收件箱读接口 4 条） | `docs/p5c-report.md` |
| P5d 提取 / 批量 / 定时 / Agent | 完成（未新增服务端接口） | `docs/p5d-report.md` |
| P5e 平台授权 + 库维护 | 完成（未新增服务端接口） | `docs/p5e-report.md` |
| P5f AI 视频重建 | 完成（未新增服务端接口）；九栏全部接真实页面 | `docs/p5f-report.md` |
| P6 部署 | 公开页与管理台已上线；部署和联调细节在本地维护 | — |

> 说明：含真实服务器路径、旧账号片段、nginx 细节的文档只留本地，见 `.gitignore` 末段。
>
> **P2i 已实施**。AI 文件按保留期清理，元数据按既有规则保留。部署记录在本地维护。

> 批量条目支持直接下载到本机。
> `GET /v2/creators/jobs/{job}/items/{video_id}/file` 按附件转发（B 站无直链时回退现解析）。

## 工作包（历史）

| 工作包 | 状态 | 分支 |
|---|---|---|
| WP0 脚手架、契约、扫描工具、协议种子 | 完成（已推送） | `wp0-scaffold` |
| WP1 账号/注册/会话/同意/协议 | 完成（已推送） | `wp1-accounts` |
| WP2 tier/审计/配置/心跳 | 完成（已推送） | `wp2-tier` |
| WP3 反馈 | 完成（已推送） | `wp3-feedback` |
| WP4 运维：CLI/注销/快照/告警/部署模板 | 完成（已推送）；**服务器侧验证项由用户执行**，见 `docs/reports/wp4-summary.md`（证书续期工具为假设、systemd 实际启动、真实 SMTP、恢复演练等未验证） | `wp4-ops` |
| WP5a Android 底座（音频部分） | Mac 回传（提交 `0f4dfc3`）：JVM 单测 81 项通过；Lint 0 错误 / 19 警告 / 3 信息；debug 构建成功（1 分 40 秒）。release 构建、真机均未验。见 `docs/reports/wp5a-summary.md` | `wp5a-android-base` |
| WP5b 并入视频 | Mac 回传（提交 `e1258bb`）：`testDebugUnitTest`、`lintDebug`、`assembleDebug` 一次构建全部成功（33 秒，无失败任务）；输出未含单测数量与 Lint 计数；release 与真机未验。见 `docs/reports/wp5b-summary.md` | `wp5b-video`（基于 wp5a） |
| WP6 Android free | 代码完成。Mac 回传（提交 `cef7bd9`）：`testFreeDebugUnitTest`、`lintFreeDebug`、`assembleFreeDebug` 一次构建全部成功（58 秒）；输出未含单测数量与 Lint 计数。free debug APK：包名 `com.getmedia.app`、无明文流量声明、禁用词(legacy)与泄露扫描通过，heavy 扫描仅 AndroidX 的 `Recreation` 误报（词表已收窄）；`assembleFreeRelease` 成功（1 分 10 秒）；解压 release APK 后 heavy / legacy / 泄露扫描均通过（465 个文件）；真机与服务端联调未验。见 `docs/reports/wp6-summary.md` | `wp6-free`（基于 wp5b） |
| WP7 web-public | 已完成于 `wp7-web-public`；**已作为 P5a 的基础合入 `wp6-free` 并按新服务契约校正**（见 `docs/p5-web-report.md`） | `wp7-web-public` |
| WP8 验收报告 | 未开始 | |

未验收内容、阻塞项与需要用户操作的事项在各 `docs/reports/wp*-summary.md` 中列出。

## 多端同步 Phase 0

本机唯一副本的墓碑保护、剪辑新副本独立绑定、覆盖后上一版本保护、网页及 Agent 条件写已进入源码。多类型迁移、内容修订提示和设备快照暂未实施。详见 [同步审查与方案](multi-device-sync-review.md)。
