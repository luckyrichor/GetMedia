# GetMedia 接手说明（面向下一个 Agent）

写于 2026-11-27，最后更新 2026-12-06。`feature/tts-windows-worker` 已 squash 合入 `main`，TTS 目标流水线
（翻唱 / 训练 / 模型下载）也已合入。生产服务端为 release `20261203-admin-legal-357e64c`（源提交 `357e64c`，
schema 30）。源提交 SHA 见发布记录 `DEPLOY-SOURCE`。

当前源码已进入 Agent 工具调用阶段，数据库迁移到 v32，详见 §6.11。上方版本是历史基线，具体发布记录见本机交接记录。

本文件是**接手入口**，只讲"怎么接着干"。历史流水账在 `docs/STATUS.local.md`（本机，不入库），
方案与契约在 `docs/PLAN.md` / `docs/contracts/`。**旧文档与本文件冲突时，以本文件为准。**

`AGENTS.md` 的"当前进度"快照已在 2026-12-03 对齐到本文件（版本 / release / schema / 基线），
但它只是快照，跟着版本走的仍是本文件。

---

## 0. 三十秒了解现状

产品 = Android 音视频提取/管理/播放 App + Python/FastAPI 服务端 + 两个网页。

| 部分 | 状态 |
|---|---|
| Android | free / full 两个包，`0.1.69 / versionCode 70`（已正式签名并本地归档，证书与 0.1.68 一致；0.1.60 是最后一版上过手机的，0.1.61–0.1.69 待装；0.1.66 起提取失败会自动回传诊断全文）；新版本提醒改为「进前台即查 + 前台每小时 + 后台 6 小时闹钟」，通知同版本一天最多一条（见 §7）；播放列表入队顺序、启动自检与播放器重连监听已修，媒体库排序按钮显示当前字段（见 §7）；**本机数据按账号隔离**（见 §7 第 1 条）；登录页记住账号（密码 Keystore 加密，见 §7）；0.1.69 起注册不再问年龄，注销文案统一为「冻结期」 |
| 服务端 | release `20261203-admin-legal-357e64c`（确切 SHA 见发布记录 `DEPLOY-SOURCE`），SQLite schema 线上 **31** / 代码 **31**（v22 = 扫码登录的 `platform_auth_sessions.qr_key`；v23 = 定时任务的 `formats` / `start_n` / `direction`；v24 = 备份去重的 `metadata_backups.content_hash` + 索引；v25 = 网页端剪辑的 `trim_jobs`；v26 = 剪辑产多份的 `trim_jobs.results_json`；v27 = 失败上报的 `extraction_failures.log_file`；v28 = 网页端格式转换的 `convert_jobs`；v29 = 批量转换的 `convert_jobs.sources_json`；v30 = 管理员不变量清理；v31 = Agent 自带模型密钥的 `agent_api_keys` / `agent_prefs`；v31 = Agent 自带模型密钥的 `agent_api_keys` / `agent_prefs`），运行中；平台授权只剩扫码（B 站）与粘贴 Cookie，`webview` 已删除 |
| 账号等级 | `free` / `full`（可有时效，默认 6 个月）/ `admin`（唯一 `luckyrichor`，永久）；管理员等级与状态受服务端保护，管理员自行注销会被明确拒绝 |
| 线上协议 | 隐私说明 **v6**、用户协议 **v3**（2026-12-03 生效） |
| 线上管理台 | `index-BH33T_v8.js` / `style-V4dGWXCZ.css`（2026-12-03：公开站第二轮 + 管理员保护 + 格式转换重做 + 语音合成目标流水线界面；首包 gzip **85.6 KB**，上限 90；按需 chunk `tts-DeFyTjpO.js` 34.7 KB / `trim-CFRa57ry.js` 8.3 KB / `format-convert-B_QCh8Xc.js` 6.2 KB，合计 48.0 KB。用当前源码 `npm run build:owner` 重新构建，产物名与线上逐字一致）。此前 `index-Dlkhbnp3.js` / `style-Dzot4rO8.css` + 按需 `trim-CFHKk3Od.js`（2026-12-01 深夜 **剪辑弹窗拆包**：`trim.tsx` 改成动态 chunk，`trim-host.tsx` 是二十行 loader（没用 `preact/compat` 的 lazy+Suspense，那层自己就要几 KB）；按钮 hover/focus 时 `prefetchTrim()` 预热，到手了就同步渲染、跟拆包前一样，没到手先渲染 null。首包 gzip **89.7 → 83.8 KB**，按需 7.7 KB；`scripts/size.mjs` 改成**只算首包**（index.html 直接引用的 js/css），按需 chunk 单列。此前 `index-CVXAqZ0L.js` / `style-Dzot4rO8.css` 是 **手机端失败自动上报 + 库维护页看日志**：剪辑弹窗里每行说明不再带浏览器默认段间距（`.trim-body > p { margin: 0 }`，原来两行字之间是 15+10+15=40px，看着像空了一行），「选中的是保留部分…」与波形之间也收到 grid 的 10px；库维护页每条上报若带诊断全文，说明行尾多一个「查看日志」，点开就地展开等宽全文（`.diag-log`，限高 280px 自己滚）。此前 `index-B2BF4YII.js` / `style-CekijmqC.css` 是**库维护页瘦身**：去掉标题下那句「看服务端媒体占用了多少…」的说明；存放方式表不再列「元数据」那一行（没有文件、占 0 B，纯噪音，只留存储与缓存）；「清理」下面那段说明按用户给的新文案精简（去掉「服务器上只有完整版与管理员会用到」与 `getmedia-ai-gc.timer` 的解释）。此前 `index-DFspUezM.js` / `style-CekijmqC.css` 是**覆盖时可「原文件名覆盖」**：剪辑默认把名称加成「原名（剪辑）」，选了「覆盖原文件」之后名称区右上角多一个同名按钮，点一下把每个名称改回原文件名（不带后缀），名称区标签是「逐个改名」。名称记着「现在是哪个预设」（`namePreset`：剪辑后缀 / 原名 / 用户手改）：**切换另存 / 覆盖一律回到带「（剪辑）」的名字**，只有在覆盖里点「原文件名覆盖」才会变成原文件名（再切一次模式又补回后缀）；手改过的名字切模式不动。只换静态产物，服务端没动。此前 `index-B1cbtp1f.js` / `style-YJxjkHxj.css` 是**覆盖优先写回源容器 + 播不了的格式悬停提示**：只勾了 `.mkv`、又没勾任何能播的格式时，鼠标移上去出现「浏览器不支持播放 .mkv，建议先勾选浏览器能播的格式（如 .mp4）」，移开即消失，纯 CSS 气泡不是弹窗；勾了任意能播的格式就不再提示。此前 `index-CSIV_vuL.js` / `style-D_cVqyu3.css` 是**剪辑输出格式多选**：剪音频给 m4a/mp3/flac/wav，剪视频给 mp4/mkv/webm + 上面四个（顺带抽音轨），默认勾源文件的容器；另存时每份一条条目、多份时第 2 份起叫「名称（mp3）」，覆盖时同类型那份写回原条目、其余另存（曲库条目勾了却没有同类型格式就禁用提交）；快捷剪辑改成「开头剪 x 秒 / 结尾剪 y 秒」两个数值参数（0 或小数、步进 0.5、填完即生效、不累加），删掉原来三个按钮；「覆盖服务器文件」→「覆盖原文件」、「另存为新视频/音频」→「另存为新文件」；胶囊上写扩展名的样子（`.mp4` / `.wav`，小写带点）；gzip 89.2 KB，上限 90。此前 `index-BJg8hfef.js` / `style-CRWNzUhP.css` 是 2026-12-01 改上限弹窗**右上角加圆形叉，点遮罩不再关闭**，只有叉、底部「取消」或 Esc 能关；此前 `index-D736Ln4D.js` 是**概览页 5 项运行上限可改**：媒体缓存时间 / 媒体缓存上限 / 媒体存储上限 / 最近 N 条上限 / 提取起点上限，只有 `admin` 且 `login_name=luckyrichor` 能改；保存后服务端先落 `/var/lib/getmedia/limits.json` 再就地更新运行中的配置，下一个请求即生效、重启仍保持，其他账号仍是只读卡。此前 `index-C9upAM9y.js` / `style-C7OreNXv.css` 是**剪辑弹窗交互补齐**：点时间轴就把画面/声音定位到那一帧（原来只挪红线）、视频预览改 `preload=auto` 不再是一片黑、名称输入框的焦点环不再被滚动容器裁掉，并新增「快捷剪辑」按秒掐头去尾（开头、结尾各一个参数）；同日**语音合成**的分离与转换支持带音轨的 MP4、任务按创建时间倒序；同日前一版 `index-BI-S4g3H.js` 是剪辑弹窗照手机端重排 + 单个提取操作列不再被裁；再前一版 `index-CkqD7t9e.js` 是批量提取预览和展开条目更新；2026-11-30 **网页端剪辑**：媒体库 / 单个提取 / 批量提取三处都能剪音频与视频，弹窗里画时间轴（波形或缩略图，1×–64× 缩放）、多段拼接、`mm:ss.mmm` 输入、只放保留段的试听、另存为新条目或覆盖服务器文件（仅元数据的条目只能另存）、视频默认关键帧快速切也可选精确重编码、批量按类型一套段应用到每个文件且逐个改名；服务端 `trim.py` + `trim_api.py` + `trim_jobs` 表。此前：语音合成页改用四边加粗的独立展开卡，空文件区可直接选择素材，按上传、处理和记录呈现，保留多卡展开与搜索，支持全部收起；媒体库新增「重置筛选」：一用上筛选就出现在「全选 / 本页 N 项」那一行的最右侧，一次清空搜索/平台/存放方式/只看有文件/起止日期；空状态里也给同一个出口。2026-11-30 新增「语音合成」页，仅指定管理员可见，匿名地址 404；定时任务页新增「输出格式」多选与「指定起点」；导航顺序：概览、权限管理、邀请码、平台授权、媒体库、单个提取、批量提取、定时任务、Agent、AI 视频、语音合成、反馈邮件箱、库维护；其中权限管理 / 邀请码 / 反馈邮件箱 / 库维护仅管理员可见，手输地址按「页面不存在」处理，**接口也只认管理员**；平台授权页支持 B 站扫码登录，卡片右上角不再显示平台 id。此前：单个提取页：作品名两行截断 + 点击展开、右击复制、分页 5/10/20、宽屏表头吸顶、作者列收窄；两页的「存放与输出」拆成「存放」+「格式」；媒体库页改版 + 三个列表页的 SWR 缓存（内存 + sessionStorage）+ gate 两个请求并行，`src/swr.ts` 是缓存层，见 STATUS.local 2026-11-28 条目） |
| 线上公开站 | `index-BVtAcUJp.js` / `style-CV6gq5QI.css`（2026-12-03 第二轮改版：1200px 响应布局，登录/注册复用产品介绍，账号页改侧栏） |
| 用户 | 一个人在用（admin），手机 1 / 手机 2 两台 |

**工作节奏**：用户提具体界面问题 → 一轮改完 → 立刻部署 → 他验收 → 下一轮。
一轮改动通常很小，但要求"改完就上线"。**不要攒着不改，也不要擅自扩大改动范围。**

---

## 1. 先读什么

1. 本文件。
2. `AGENTS.md` 的「更新日志」与「当前进度」——2026-12-02 / 12-03 这几轮（TTS 目标流水线、格式转换、
   公开站第二轮、管理员保护）只在这里和 PLAN §15-7 有完整记录。
3. `docs/STATUS.local.md` — 本机流水账（不入库）。本机这份停在 2026-12-01，12-02 之后的记录在另一台
   工作机上，**不要把它当最新状态**；要核对线上就以 §0 的 release / schema / 产物名为准。
4. `docs/PLAN.md` §2 决定记录、§14 协作规则、§15-7 发版记录（每次构建的哈希都在这）。
5. `docs/DECISIONS.md` — 计划之后的追加决定。
6. 需要动网页时看 `web/owner-app/src/pages/library.tsx`（最近迭代最密集的文件）与
   `pages/format-convert.tsx`、`pages/tts-*.tsx`（12-02 之后改动集中在这两处）。

---

## 2. 环境与命令

```sh
cd /Users/lc/Project/GetMedia
export JAVA_HOME=/Library/Java/JavaVirtualMachines/temurin-17.jdk/Contents/Home
export ANDROID_HOME=/Users/lc/Library/Android/sdk

# 网页（在 web/ 下，npm 依赖已装好）
cd web && npm run typecheck          # tsc --noEmit
npm test                             # vitest，基线 393 项 / 24 个文件（务必在 web/ 下跑，config 在 web/vitest.config.ts）
npm run build:owner                  # 产物 web/owner-app/dist/
npm run size:owner                   # 首包 gzip 体积与上限（owner 上限 90 KB）

# 服务端（在仓库根）
.venv/bin/python -m pytest -q server/tests tools/tests        # 基线 914 passed / 60 skipped（974 项）
python3 tools/scan_leaks.py --all                             # 提交前必跑
python3 tools/scan_forbidden.py legacy server android web
python3 tools/scan_forbidden.py heavy android/app/src/main android/app/src/free web/public-app web/shared

# Android（构建慢，务必后台跑并用日志文件接退出码）
# 基线：testFullDebugUnitTest 798 / testFreeDebugUnitTest 495，全 0 failed（2026-12-03 复核）
sh android/gradlew -p android testFullDebugUnitTest testFreeDebugUnitTest assembleFullRelease --console=plain > /tmp/build.log 2>&1; echo exit=$?
```

沙箱里跑 pytest 的两个坑：
- 不能重复 `mkdir`，用 `T=$(mktemp -d local-artifacts/tmp/run.XXXXXX) && TMPDIR="$T" .venv/bin/python -m pytest ...`，每次新建。
- 命令**不要接 `| tail`**，会吞掉退出码。写成 `命令 > 日志 2>&1; echo exit=$?`。

---

## 3. 代码地图

```
android/                 单 app 工程，free / full 两个 flavor，另有 preview 构建类型
  app/src/main/java/com/getmedia/app/
    data/localextract/   分享链接解析、平台直提取、音轨处理
    data/local/          Room 库（媒体/类别/播放列表/同步状态）
    data/repo/           本机文件与库管理
    player/              Media3、队列规则、播放状态持久化
    ui/                  Compose 页面
server/getmedia/
  api.py                 总装路由；main.py 入口
  media.py / media_api.py  曲库条目、文件归档（archive/cache/metadata 三种存放方式）
  platform_qr.py         扫码登录客户端（B 站登录二维码 + 轮询状态机，segno 画 PNG）
  ops.py                 删除/淘汰/注销级联
  creator_*.py           博主批量提取（抖音/B站）与任务调度
  legal.py               协议文本热加载（版本号从文首"版本：vN"解析）
  db.py                  SQLite WAL + 版本化迁移（迁移写在这个文件里）
web/
  owner-app/             管理台（Preact + @preact/signals）
    src/pages/library.tsx  媒体库（改得最多的页面）
    src/select.tsx         自绘下拉（原生 <select> 会盖住控件，不许换回去）
    src/styles.css         单一样式表
  public-app/            公开页
docs/legal/              协议文本（与 android assets/legal/ 必须字节一致）
tools/                   scan_leaks / scan_forbidden / smoke_deploy
local-artifacts/         本机产物（备份、APK、临时截图），**不入 git**
```

---

## 4. 三类改动，三套交付流程（最容易搞错的地方）

| 你动了什么 | bump Android 版本？ | 建 tag/Release？ | 怎么上线 |
|---|---|---|---|
| 只 `web/owner-app` 或 `web/public-app` | **不用** | **不用** | 构建 → rsync dist → `chown www-data` |
| `server/` 代码 | 不用 | 不用 | 新 release 目录 → 切 `current` → restart → `chown getmedia:getmedia` |
| `docs/legal/` 协议文本 | **要** | **要** | 两份副本同步 → 服务器 `/etc/getmedia/legal/` 替换（热加载）→ 抬客户端 `MIN_PRIVACY_FOR_SYNC` |
| `android/` | **要** | **要** | 构建 free+full → 登记哈希 → 归档 → 上传 → `release.json` → tag/Release |

### 4.1 纯网页改动（最常见）

```sh
cd web && npm run build:owner
# 1) 先备份旧目录（命名沿用 _owner-bak-<日期>-<时分>，位置照上一次的记录）
# 2) 再覆盖（--delete，属主必须修）
rsync -rlpt --delete --rsync-path="sudo rsync" web/owner-app/dist/ <别名>:/var/www/getmedia/owner/
ssh <别名> "sudo chown -R www-data:www-data /var/www/getmedia/owner"
```

- `<别名>` 是服务器 SSH 别名，向用户索取或看 `~/.ssh/config`；绝对路径与历次备份目录名在本地
  `docs/STATUS.local.md` 里能查到（**本文件不写主机信息，仓库是 public**）。
- 公开页同理，目标是 `/var/www/getmedia/`（`base` 已经是 `/getmedia/`）。**不要动 owner 子目录。**
- 忘 `chown` → 页面 403。
- 公开站改版上线后，管理台页面（含 TTS）的 `auth_request` 拒绝会返回 302 到公开登录页，管理台 API 与静态资源仍返回 404。发布时同时更新两个 Nginx 片段，运行 `nginx -t` 后重载，详见 [部署说明](../deploy/DEPLOY.md)。
- 改完在 `docs/STATUS.local.md` 顶部加一节：起因 / 改动 / 部署（新产物名 + 备份目录）/ 验证。

### 4.2 服务端改动

关键顺序（踩过两次）：

1. `cp -a` 上一个 release 目录为新 `<日期>-<n>`，只换改动的文件。
2. **`chown -R getmedia:getmedia`** —— 属主是 `root:root` 时服务起不来（`PermissionError creators/__init__.py`），
   因为运行用户读不到 600 的配置文件。
3. 切 `current` 软链 → `systemctl restart getmedia-api` → `curl` 一下 `/getmedia/api/v2/config` 确认 200。
4. 有 DDL 时先在发布前做库快照，并记下 schema 版本变化。
5. 回滚 = 把 `current` 切回上一个目录 + restart，目录先别删。

检查备份库/快照**只能**用：
```sh
sqlite3 "file:路径.db?mode=ro&immutable=1" "…"
```
单独用 `mode=ro` 也会在同目录生成 `-wal` / `-shm`，等于改了备份目录。

### 4.3 Android 发版

1. 改 `android/app/build.gradle.kts` 的 `versionName` / `versionCode`（**必须递增**，否则覆盖安装被系统拒绝）。
   双风味 0.1.71 / 72 使用固定发布签名。下次构建应递增至至少 73。两包 SHA-256 见 PLAN §15-7。
2. 构建：`assembleFreeRelease` + `assembleFullRelease`。
3. 把版本、versionCode、两个包的 SHA-256 登记到 `docs/PLAN.md` §15-7。
4. 归档到 `local-artifacts/getmedia-apk/`，并上传到服务器 `/var/www/getmedia/download/`。
5. 更新 `/etc/getmedia/release.json`（`latest.apk` 指向 full 直链，**App 内更新走这里，与 GitHub Release 无关**）。
6. `gh release create` / `gh release upload` —— **只挂 `GetMedia-free-*.apk`**，full 包绝不进 Release。

---

## 5. 硬规则（违反会被用户直接指出来）

1. **GitHub Release 只发免费版**。full 只放本机归档 + 服务器下载目录。
2. **不要自动删旧包**。清哪几个等用户逐个说；删本机包用 `~/.Trash`，删服务器包用 `rm`。
3. `local-artifacts/` 只在 `.git/info/exclude` 里忽略（`/local-artifacts/`）。**不要 `git add` 它，也不要写进 `.gitignore`。**
4. 逐文件 `git add`，提交前 `git status` 核对 + 跑 `tools/scan_leaks.py --all`。
5. 仓库是 **public**：文档里不写服务器路径/别名/实例信息、不写真实博主名与真实条目、不写现网弱点。
   这类内容只进 `docs/STATUS.local.md`（本地忽略）。
6. **不擅自部署生产、不擅自装手机、不碰 `~/.android-keys/`**。用户说"部署"/"发版"才做。
7. 协议文本**只能升版本，不能降**；`docs/legal/` 与 `android/app/src/main/assets/legal/` 必须字节一致。
8. 免费版不得只隐藏 UI 而保留重型功能实现。
9. 用户说"优化一下"时**别删功能**。之前删掉行内按钮被明确纠正过：他只是要优化，不是要砍。
10. **构建目录里只留 release 包**。debug 包与正式包包名相同、签名不同，误装会把正式包顶掉（必须卸载重装才能恢复）。跑完单测/调试编译后，`android/app/build/outputs/apk/*/debug/` 要清掉。

---

## 6. 当前待办

同账号多端同步的一致性审查和阶段方案见 [多端同步审查](multi-device-sync-review.md)。Phase 0 已在之前提交。Phase 1–3 在本轮落地，参见 §6.12 与接口契约。

| # | 事项 | 状态 / 判据 |
|---|---|---|
| 0 | 真机验收 0.1.49（账号隔离 + 五处界面） | **①② 已在两台手机上验过（2026-11-29），其余界面项待用户自己点**。<br>**①老数据还在、且只归当前账号——通过**：两台手机都装 0.1.51 后登录着 `luckyrichor`，媒体库 0 条、「本机存储 0 个条目」；而 owner1 的 4 条一条没少（见 ②）。<br>**②文件真的搬进 `accounts/`——通过**：手机 `17ead82e` 上 `files/accounts/a_owner1/audio` 有 3 个文件（4.47 / 3.29 / 3.56 MB）、`a_owner1/video` 有 1 个（162,446,384 B，就是那条《老友记》）；`tracks` 表 4 行**全部** `accountKey='owner1'`，id 已是含账号的新值（`-5230166611794883271` / `-7120262440859358630` / `-7909614448581877218` / `-8056924557599993793`），`serverId` 76–79 不变。老目录 `files/audio`、`files/video` 还在，但里面只剩 2026-11-19 的 3 个孤儿文件（对应的行早就删了，迁移只搬「行还在」的文件）。<br>**取证方式**：正式包不可 `run-as`，临时把 release 的 `isDebuggable` 打开构建了一版（同签名、同 versionCode，`adb install -r -d` 覆盖装，**数据不动**），`run-as` 拉库后立刻改回 `false` 重新构建——`aapt2 dump xmltree` 已确认最终包里没有 `debuggable`。<br>**③退出登录后只显示未登录那份**：未验（要用户点）。④⑤⑥⑦四处界面：未验。<br>**这一步顺带查出两个跨账号漏洞**（0.1.51 已修，见 §7）：备份快照把 owner1 的 4 条传成了 luckyrichor 的云端备份；`recursiveTracks`/`delete` 按全库跑。<br>**⑤「上次备份」那行过期记录——已清（0.1.53，两台手机 2026-11-29 01:5x 复核）**：luckyrichor 名下三份被污染的备份在服务端删掉后，卡片仍写着「上次备份：4 个 · 11月29日 14:11」，而「管理云端备份」空空如也。0.1.52 只在两个手动入口（`listCloud()` / 恢复决策）对账，装上真机一看**那行字还在**——用户不会去点「管理云端备份」。0.1.53 把核对挂到卡片本身（`BackupCard` 的 `LaunchedEffect` → `BackupManager.verifyLastBackup()`），两台手机重启 App 进「我的」都显示「还没备份过」。 |
| 1 | 真机验收 0.1.48 | **①②③ 都已验过，另有四项零碎未验（见下）**。<br>**①删本机导入条目连带删云端——已验（2026-11-28）**：手机删掉 `tracks.id=80`（`platform=local`、视频、标题《老友记 第五季 第14集》完整版免费在线观看）后，另一台手机同步过去确实看不到了；服务端该行 `deleted=1`、`storage='metadata'`、`media_path=NULL`、`bytes=0`、`sha256=NULL`、`updated_seq=20`；**盘上文件真的删了**——`/var/lib/getmedia/media/` 的 mtime 是 `11:28:52.368`，与该行 `updated_at`（`11:28:52`）是同一秒，目录里只剩 `79-6f7b5cc0….mp4`（另一条 `local` 视频，162,446,384 B，未受影响）。`_unlink` 只在 `media_path` 非空时执行，所以 mtime 变化本身就是「原本有文件」的证据。<br>**另一台手机不是「只藏起来」**：`LibrarySyncEngine.applyPage` 对 `local` 行收到墓碑时走的是`db.trackDao().delete(row.id)` + 把 `localPath` 收进 `orphanFiles`，再由 `pull()` 在**事务外**`java.io.File(it).delete()`（事务回滚时文件不该已经没了）。所以 App 自己那份副本真删，**用户导入时选的那个原文件不动**（App 从来没引用过它，只复制一份进 `filesDir/audio|video`）。用例 `tombstoneForLocalRowDeletesTheRowAndItsCopy` 钉住这一点（真建临时文件，断言 pull 完文件不存在）。唯一漏网：删除包在 `runCatching` 里，删不掉（文件被占用等）只留个孤儿文件，不报错。<br>**②「我的 → 管理云端备份」显示「5 个」——已验**（用户 2026-11-28 确认）。<br>**③网页端上限——已验但发现漏部署**：改完代码没重新构建 `web/owner-app`，线上还是 06:13 的旧产物，页面仍写「单个不超过 200MB」。已重新 `npm run build:owner` → 备份 `_owner-bak-2026-11-28-1132` → rsync `--delete` → `chown www-data`，产物 `index-C_BuvK91.js`（md5 `2d04d974…`）三份文件双端一致。现在文案是「可多选；单个不超过 1 GB。原件存进服务器「存储」，计入账号配额。」（门槛文案单独去掉 `.0`，见 `limitText()`；列表里的实际体积仍用 `fmtBytes` 保留一位小数）<br>**还没验**：网页端真传一个 >200 MB 的文件走通全程（文案已对，实际传没传过）。<br>0.1.47 遗留：批量「下载缺的 N 项」中途取消 **已验通过**；断网导入时进度停住 → 消失 → 行内「未备份 · …」红字、恢复网络后自动重试 **仍未验**。<br>0.1.47 已验（手机 `17ead82e`）：上传进度看得见（「正在上传 8% · 7.9 MB / 96.1 MB」匀速到 100% 后消失，服务器 `storage=archive` / `bytes` 一致）、下载可取消并从 19% 续传。 |
| 2 | 管理台「权限管理」「邀请码」两页的真实浏览器验收 | 只做过构建 + vitest（数据层桩），没在真账号上点过。要验：改等级是否踢下线、待注销行的截止时间、邀请码明文只出现一次、**「改有效期」设完 /account/me 是否立刻反映新时间且设备没被踢**。 |
| 3 | 邀请码发放流程 | 只能由 admin 在 `/invites` 生成，1 天有效、一码一人。生成后关掉面板就没了，必须当场「下载 .txt」。 |
| 4 | 网页端「上传本地文件」 | 已做（媒体库页顶部），串行上传并汇总失败项。**上限 0.1.48 起从 200 MiB 放到 1 GB**（`UP_LIMIT` / `FILE_LIMIT`，跟着 nginx `client_max_body_size 1024m` 走），页面文案由 `limitText(UP_LIMIT)` 生成，所以是「1 GB」（整数不带小数位）。**改前端记得重新构建并部署**——0.1.48 第一次只改了源码没部署，线上仍旧文案（已补部署，见第 1 条）。真要再往上提，必须同时扩 `archive_quota_bytes`（现 5 GiB），只改 nginx 会把 413 换成 `quota_exceeded` 409。 |
| 5 | ~~手机上删掉「本机导入」的条目，云端那份没删~~ | **0.1.48 已修**。根因：`LibraryLocalEdits.canQueueCloudDelete` 最后一句是 `restoredKey() != null`，而 `restoredIdentity` 只解析 bilibili/douyin、`local` 落到 `else -> null`，本机导入的条目一条都进不了删除队列。修法是新增 `localIdentity()`（`videoId` 非空 + 类型可认 → `RestoredIdentity("local", videoId, 1, kind)`），`identityOf = restoredKey() ?: localIdentity()`；**不按 `loc_` 前缀筛**（0.1.36 之前的老行 `videoId` 是标题算的），也**不改 `restoredIdentity`**（`RestoredMatcher` 与 `ServerExtractClient` 也在用）。服务端不用改：`delete_for_sync` 对 `local` 行会 `_unlink` 文件并把 `media_path/bytes/sha256/storage` 清回 metadata，重放幂等。 |

> 2026-11-27 之前的四项待办（上传入口、Cookie 路径、B 站短链 `b23.tv`/`?p=N`、运维页「只记清单」→「元数据」）
> 都已在 0.1.38 这一批做完，不要再按旧的 `docs/STATUS.local.md` 里"下个版本待办"照着做一遍。

### 6.1 语音合成（TTS）生产记录（2026-11-30）

管理台「语音合成」页、服务端任务索引/队列/暂存、Windows Worker 已于 2026-11-30 发布生产。
功能分支 `feature/tts-windows-worker` 随后以 **squash merge** 合入 `main`，生产改为从 `main` 构建，
当时的 release 为 `20261130-main-3`（源提交 `a8fbdfa`），上一生产版本为 `20261130-main-2`。此次同步更新 API、TTS transport、管理台与 Windows Worker，回退记录见本机 `docs/STATUS.local.md`。
（后续演进见 §6.7；当前生产版本看 §0。）
运行、配置、目录覆盖与回退步骤见 [docs/tts-worker.md](tts-worker.md)。

| 项 | 结论 |
|---|---|
| 端到端 | `.agent-tasks/tts-live-smoke/run-6-follow-through.log` 记 **`E2E PASS`**：训练产出 `model.pth` / `model.index`（`sha256` 见日志），下载双端一致，ACK 后清暂存，登记后模型出现在转换模型列表。Codex 另行核对 Windows 原件 SHA 匹配；`E:\TTS\PROGRESS.md` 已回查写好 |
| 功能与边界 | 任务名搜索、队列、训练默认 40 kHz、Worker 子目录可配（`GETMEDIA_TTS_*_DIR`）、越界/跨盘/互相嵌套的拒绝路径，测试都已核对 |
| 网页验收 | 独立 Chromium 跑过管理员上传、重新打开任务、搜索，以及 full 用户无权访问；`build:owner` 通过，**282** 项测试全绿 |
| Python | 补齐本机 Android SDK 环境变量后，`server/tests` 和 `tools/tests` 全量 **719 项通过**，包含 Unicode FAISS 回归 |
| 部署状态 | 生产 release `20261130-main-1` 健康；API 健康、主库 schema 23；匿名 `/getmedia/owner/tts` 与 owner TTS API 均 404，公开配置 200；Windows Worker 实际心跳与能力清单（分离 5 / 声音 2 / f0 3 / 格式 5）已确认（发布当时的状态；现为 `20261203-admin-legal-357e64c` / schema 30，见 §0） |
| 本版回退 | 按本机 `docs/STATUS.local.md` 恢复旧管理台首页及 Windows Worker 包，将 API 与 TTS transport 切回 `20261130-main-2`，重启后核对 API 与 Worker 心跳 |
| 来源 | `main`（squash 合并 `feature/tts-windows-worker` 净变更）。首次 TTS 发布 `20261130-tts-1` 对应功能分支提交 `a8b0df5`。CodeBuddy 实施，Codex 独立核验 |

---

### 6.2 语音合成任务页改版（2026-11-30）

新版只发布管理台静态产物。TTS 文件列使用固定操作区与中间省略，移动端将操作移到文件信息下方。处理表单字段随类型切换，失败原因和日志贴在对应的作业行内。新任务会展开并获得焦点，刷新完成移除加载态。展开卡片四边采用相同的加粗主题色边框。「暂无文件」整块可用鼠标或键盘触发现有上传入口。删除与暂存清理确认沿用原流程。

以 `web/owner-app/tests/tts.test.tsx` 为回归入口。Chromium 用真实本地登录与任务创建验证焦点和权限，用测试状态覆盖收起、展开、多个展开、失败、长文件名、空任务、320/390 px 窄屏及深色。生产回退使用本次管理台快照，保留现用 API 与 Worker。

### 6.3 网页端剪辑（2026-11-30）

手机端 0.1.65 已能在本机剪视频；这一轮把同一件事搬到网页端，**APK 未动**。服务端新增 `server/getmedia/trim.py`（纯 ffmpeg：段校验合并、`probe`、切片、拼接、波形、缩略图雪碧图）与 `server/getmedia/trim_api.py`（`POST /v2/trim`、`GET /v2/trim`、`GET /v2/trim/{id}`、`POST /v2/trim/{id}/cancel`、`GET /v2/trim/waveform`、`GET /v2/trim/thumbs`，全部 owner 及以上），任务落 **schema 25** 的 `trim_jobs`；管理台加 `src/trim.tsx` 一个弹窗，媒体库 / 单个提取 / 批量提取三处入口。完整取舍与踩坑写在 `docs/PLAN.md` §15-7「网页端剪辑」那一段。

| 项 | 结论 |
|---|---|
| 快速 vs 精确 | 快速 = `-c copy`，但**先把切点吸附到关键帧**（起点退到前一个；最后一段终点推到后一个，中间段终点收到前一个）；不吸附时 ffmpeg 会把每段拉长到「前一个关键帧 → 请求终点」（请求 4 秒切出过 10 秒）；某段吸附后不足 200 ms、或两段之间没有关键帧（间隔剪不掉）直接 409 `need_precise` 让用户勾精确；**音频一律重编码 AAC**，视频只有勾「精确到帧」才 x264 |
| 另存 vs 覆盖 | 另存 = 新建 `platform='local'` 的条目（`video_id` 为 `local-…`）；覆盖 = 换文件**并更新 `duration_sec`**；仅元数据条目覆盖返回 409 `overwrite_needs_file`，前端置灰 |
| 配额 | 剪辑只读写文件，**不走 `ensure_room`**：既不新增占用，也不挤别人的缓存；临时目录任务结束即清 |
| 测试 | `server/tests/test_trim.py` 24 例，pytest 全量 **746 passed / 56 skipped**；`owner-app/tests/trim.test.tsx` 10 例，vitest **334** |
| 产物体积 | 管理台 JS+CSS gzip **84.4 KB**（改动前 78.4），`web/scripts/size.mjs` 的 owner 上限 80 → **88 KB**；再涨要拆包，别再抬 |
| 部署 | release `20261130-main-6`，线上 schema **25**，管理台 `index-CiJAIUgg.js` / `style-BpSs94F8.css`；`main-4` / `main-5` 是同日被替下的中间版本（冒烟先发现时长翻倍，再发现"终点一律后推"会把间隔吃掉） |
| 回退 | `current` 指回 `20261130-main-3` 并重启 `getmedia-api`，管理台换回上一份静态产物；旧代码不认 `trim_jobs` 表，留着无害 |

**2026-12-01 补：输出格式多选 + 快捷剪辑改成两个参数（release `20261201-main-4`，schema 26）**

用户否掉了第一版快捷剪辑的三个按钮（剪掉开头 / 剪掉结尾 / 两头都剪、连点累加），要的是两个数值参数：
**开头剪 x 秒、结尾剪 y 秒**，都可以是 0 或小数、上下步进 0.5，填完立刻生效、不累加，然后直接另存或覆盖。
同时要能选输出格式：剪音频给音频的四种，剪视频给视频 + 音频全部（顺带抽一条音轨），默认跟源文件一样。

| 项 | 结论 |
|---|---|
| 接口 | `POST /v2/trim` 多收一个 `formats`（最多 6 个）。音频只认 `m4a/mp3/flac/wav`，给视频容器直接 400 `bad_format`；空列表按 `["source"]`（沿用源容器）处理。`/v2/trim/waveform` 多返回 `format`（源文件实际容器），前端拿它当默认格式 |
| 落库 | schema **26**：`trim_jobs.results_json` 存完整产物清单 `[{track_id, format, media_type, bytes}]`，`result_track_id` 仍留同类型那份当主产物（覆盖批量条目时可能为空） |
| 多份怎么存 | 另存：每份一条 `local` 条目，多份时第 2 份起叫「名称（mp3）」。覆盖：**同类型那份写回原条目（id 不变、时长更新、旧文件删掉），其余另存**；曲库条目勾了却没有同类型格式 → 提交即 409 `no_matching_format`，前端禁用提交并说明原因。**同类型有多个时优先写回和源文件同容器的那份**（`_primary_output`：先按 `info["file"].suffix` 找，找不到才退回第一个同类型；2026-12-01 改过一次——以前按请求顺序取第一个，源是 mkv 时会被顺手换成 mp4），第二个视频容器（比如同时勾 mkv + webm）也会另存成一条新条目——一条曲库条目背后只有一个文件。注意切出来的中间文件永远是 mp4 / m4a（`trim.run` 定的），所以「勾了和源文件一样的容器」照样会跑一次封装转换（`-c copy`，无损但多一次读写）；覆盖成 mkv 后网页端 `<video>` 播不了（浏览器不支持 matroska），手机端 ExoPlayer 正常 |
| 少跑一次 ffmpeg | 切出来的容器跟请求格式相同时直接复用那个文件，只有真的换容器才走 `creator_formats.convert`（先 `-c copy` 再退回重编码） |
| 文案 | 「快捷剪辑 · 按秒裁剪开头和结尾」「覆盖原文件」「另存为新文件」（音频/视频一致） |
| 测试 | `test_trim.py` 30 例（新增：两条条目、默认沿用源容器、覆盖写回同类型 + 其余另存、没有同类型格式被拒、音频给视频格式 400、波形报源容器）；vitest **352**（快捷剪辑改成三条：两个数立刻生效、0 与小数、填超夹到 0.2 秒后失焦回填） |
| 产物体积 | 管理台 gzip **89.2 KB**，上限仍是 90 —— 余量只剩 0.8 KB，**下次再涨就按路由懒加载 trim**，别再抬上限 |
| 部署前验证 | 用新 release 的 venv 把线上库拷到 `/tmp` 干跑迁移（25 → 26，原有 1 条任务不受影响）；再用 ffmpeg 生成 6 秒视频冒烟：1–4 秒快速切出 3.08 秒、转 mp3 3.06 秒、音频 0.5–2.5 秒切出 2.0 秒转 wav 2.02 秒 |

### 6.4 批量提取表格与进度（2026-12-01）

预览是上一次成功预览的快照，页内保留到主动关闭或下一次预览成功。预览表格只列序号和标题，默认每页 5 条，可换 10 或 20 条。任务条目可独立展开，标题支持横滚和右键复制，批量下载、剪辑在条目卡标题栏，分页在下方。

`creator_jobs.done` 是落盘成功数，只存元数据及历史 `phone` 任务没有落盘阶段。前端在进行中显示已登记数量，完成后显示条目总数 / 总数。文件任务仍读真实落盘数与失败数。实现与回归在 `web/owner-app/src/pages/creators.tsx` 和 `web/owner-app/tests/creators.test.tsx`，发布只切换管理台静态资源。

### 6.5 批量与定时任务的置顶作品（2026-12-01）

置顶作品独立于普通条目的条数、日期和起点，按平台置顶顺序展示。预览与任务详情都将置顶列在普通条目上方。任务详情使用 `grouped=true`，单独返回 `pinned`，`total` 和分页参数只计算普通条目。默认接口仍返回完整清单，批量下载、批量剪辑和旧客户端沿用该形态。

定时任务复用 `CreatorJobService`，界面显示「包含置顶作品」，并保留最短 15 分钟、最长 7 天的间隔信息。标题菜单用带像素单位的视口坐标定位，复制的是被点击的标题。已完成任务的选取结果保留在原任务内。

### 6.6 语音合成 MP4 输入与任务排序（2026-12-01）

已就绪的 MP4 可用于分离音轨和转换音色。Windows Worker 通过本地 FFmpeg 提取首条音轨为临时 WAV，原素材仍留在任务目录，临时文件随作业清理。无音轨会提示文件原因。训练仍使用音频或 ZIP。服务端任务列表按创建时间和同秒插入顺序倒排。已同步的旧 MP4 直接可选。

### 6.7 语音合成目标流水线（2026-12-02）

翻唱 / 训练 / 试转 / 混音这条主线合入 `main`（合并提交 `40a4ace`，阶段 1 `724e681`、阶段 2 `05e3249`）。

- 代码：`server/getmedia/tts_api.py`（接口）、`tts.py`（Run/Step 调度、状态、Windows 恢复）、
  `tts_training.py`（训练参数）、`tts_catalog.py`（能力库）；Worker 在 `tools/tts_worker/`
  （新增 `training_pipeline.py`、`downloads.py`、`model-download-catalog.json`）；管理台拆成
  `pages/tts-wizard.tsx` / `tts-project.tsx` / `tts-run.tsx` / `tts-training.tsx` / `tts-models.tsx` / `tts-audio.tsx`。
- 权限：TTS 接口与预览只接受管理员 `luckyrichor`；Worker 传输仍由独立 Token + Tailscale 源地址约束。
- 能力库拆成「可提交模型」与「下载目录」：`tts-separation-catalog.json` 是 audio-separator 0.48.0
  包内清单按 `list_supported_model_files` 合并 UVR download_checks 的 169 项快照；`tts-pretrained-catalog.json`
  是 Applio `pretrains.json` 的 22 项。**目录项不加入提交选项**，缺公开来源的模型不显示下载按钮。
- 模型下载由 Windows Worker 执行，服务端只排队并记录实际下载字节，校验通过后才发布到本地模型库。
- 训练默认 40 kHz、batch 2（短样本 34.84 秒实测整卡峰值 5743 MiB，batch 4 是 5448 MiB）。
- 生产：2026-12-02 发布 `20261202-tts-46d9bd8`（只替换五个 TTS 模块），回退快照
  `/opt/getmedia/tts-rollback/page-redesign-release-46d9bd8`。运行与回退详见 [docs/tts-worker.md](tts-worker.md)。

### 6.8 管理台「格式转换」（2026-12-02 / 12-03）

上传 → FFmpeg 转格式 → 下载 → 确认清理，全程在暂存目录，不进曲库、不计配额。

| 项 | 结论 |
|---|---|
| 服务端 | `format_convert.py`（FFprobe 校验 + FFmpeg 串行转换）、`format_convert_api.py`（按账号管理任务与文件）；落 **schema 28** 的 `convert_jobs`，**v29** 加 `sources_json` 支持一次多文件 |
| 批量规则 | 一次上传多个文件共用一组目标格式，合计上限 500 MB，混合音视频按共同支持的音频格式转换；旧任务沿用单源文件路径 |
| 文件与保留期 | 放 `cache_dir/format-convert`，保留期取 `GETMEDIA_CACHE_TTL_SECONDS`，到期停止下载并由分钟清理任务移除；首次确认删除本任务源文件、全部输出与 ZIP |
| 下载 | 单个任务从「下载」选源文件或产物，单选保存原文件、多选打包 ZIP；支持直接写盘的浏览器自动确认，其余点「确认已保存」 |
| 前端 | `pages/format-convert.tsx` + `format-convert-host.tsx`（按需 chunk）：拖拽 / 多次追加 / 清空 / 逐个移除，任务按时间倒序、各卡独立展开，完成默认勾选结果；多选下拉按可视空间决定展开方向并在菜单内滚动，页面滚动时保持打开 |
| 依赖 | 部署机需要 FFmpeg、FFprobe 和对应输出编码器 |

### 6.9 公开站第二轮与管理员保护（2026-12-03）

- 公开站（`web/public-app`）：1200px 响应布局；登录与注册复用产品介绍，账号页改侧栏，联系作者保留拖拽上传；
  首页分别读取 `latest.apk` 与 `latest.free.apk`。协议副本与 `docs/legal/` 字节一致。
- 管理台未授权跳转：`deploy/nginx/getmedia-prefix.conf` 与 `getmedia-tts-page.conf` 把未授权的管理台页面
  302 到公开登录页；管理台 API 与静态资源仍返回 404。运行中的管理台通过公开会话接口确认失效后提示
  「登录已过期」并跳转。**发布时要同时更新两个 Nginx 片段，`nginx -t` 后重载。**
- 服务端：管理员等级与账号状态受保护，管理员自行注销被明确拒绝（schema **v30** 清理既有管理员异常状态）；
  注册接口与客户端取消年龄确认；用户协议 **v3**、隐私说明 **v6** 自 2026-12-03 生效。
- 媒体库取流：仅元数据条目必须现取流，改成串接探测并在条目内显示真实错误；`douyin_media.py` 给排队与解析
  加共用时限，避免多次取流串行排队后超时。已有服务器文件仍直读。

### 6.10 Agent 自带模型密钥与额度（2026-12-03）

生产**没有** `GETMEDIA_LLM_API_KEY`（`/etc/getmedia/llm.env` 不存在），所以 Agent 一直只能规则应答。
这一轮让用户自己填密钥，页面从"只能看"变成"能配"。

| 项 | 结论 |
|---|---|
| 服务端 | 新增 `agent_keys.py`（平台预设 / 校验 / 拉模型 / 加密存取）+ schema **v31**（`agent_api_keys`、`agent_prefs`）；`agent_model.ModelBrain` 先试用户自有密钥、再试服务端密钥、最后落回规则 |
| 接口 | `GET/POST /v2/agent/keys`、`DELETE /v2/agent/keys/{id}`、`POST|PUT /v2/agent/keys/{id}/models`、`PUT /v2/agent/model`；`GET /v2/agent/status` 扩成含 `server_ready` / `limit` / `selection` / `keys` / `providers` / `can_edit_cap` |
| 密钥安全 | 只存 `CredentialVault` 密文（`GETMEDIA_CRED_KEY`），接口只回 `key_hint`（首尾各 4 位，如 `sk-t…1234`）；日志只记平台与异常类型；只接受 `https` + `Bearer` 的 OpenAI 兼容地址 |
| 地址安全（SSRF） | 用户填的 `base_url` 是服务端要去请求的地址，2026-12-05 补了 `netguard.py`：保存时挡 IP 字面量（回环 / 私网 / 链路本地含 `169.254.169.254` / CGNAT / 组播 / 保留）、内部主机名（`localhost`、`*.internal`、`*.local`、`metadata.google.internal`…）与**单标签主机名**；域名再解析一遍，任何一条 A/AAAA 落进危险段就拒；`fetch_models` 与 `ModelBrain._post(guard=True)` 在每次请求前重查（DNS 重绑定）。**判据是显式黑名单，不是 `ip.is_global`**——服务器出网是 mihomo TUN + fake-IP（`ip route` 里 `198.18.0.0/15 dev mihomo-tx table 20220`），域名一律解析成 `198.18.0.x`，`is_global` 会把 8 个正规平台全判成内网 |
| 额度 | 管理员不限次（仍记账）；完整版用服务端密钥按 `llm_daily_cap`（默认 200，0 = 关闭）；**自有密钥不计次**。`llm_daily_cap` 进了 `limits.SPECS`，写 `limits.json` 并就地生效，Agent 页上管理员可改（非管理员看不到输入框） |
| 模型切换 | 页面上一个「切换模型」下拉，列出当前密钥支持的模型，选中即 `PUT /v2/agent/model`；添加密钥时没填模型会自动 `GET {base}/models`，拉不到就提示手填。DeepSeek 那把实测只支持两个模型：`deepseek-flash`（DeepSeek-V4.1-Flash）、`deepseek-v4-pro`（DeepSeek-V4-Pro），两个都在 `GETMEDIA_LLM_MODELS` 里，下拉也都能选到 |
| 页面 | **2026-12-03 重排**：删掉 4 张统计卡（引擎标签、额度文案、「修改」并入标题行），下面一条引擎条：`密钥：当前来源` / `模型：当前模型` / 右端「＋ 添加 API Key」。主区两栏（会话 300px + 聊天），高度按视口算、各自内部滚动，页面不再整页长滚；<1100px 会话栏收进「会话 ▾」抽屉，<640px 引擎条折两行。密钥拆成两个弹窗：**添加 API Key**（只添加，不列已有的）与**我的密钥**（第一项固定是服务器默认密钥，下面用户密钥卡片：使用中绿标 / 使用 / 刷新模型 / 手填模型 / 删除）。模型下拉展示官方名称（`deepseek-flash` → `DeepSeek-V4.1-Flash`），提交仍是 API 模型名；没有模型时占位「暂无模型」，点开只有「去刷新模型」。偏好记忆整块撤掉（`ownerApi` 的 memories 函数与接口都保留）。**额度文案**：管理员看的是参数本身「完整版每日 50 次」（即 `llm_daily_cap`，「修改」改的就是它），不显示自己的用量；普通完整版才是「今日 N / cap」，自有密钥「不计次」。`daily_cap` 是**完整版**的上限，不能拿它当管理员的分母（管理员 `limit.cap` 恒为 0）。快捷键：**Enter 发送**，Shift / ⌘ / Ctrl + Enter 换行（⌘/Ctrl + Enter 在 Chromium 里不产生默认换行，页面自己插） |
| 弹窗 | 本页不再用 `window.confirm`：删除会话 / 删除密钥走 `ConfirmDialog`（**新增 `maskClose` / `closeIcon` 两个可选参数**透传给 `Modal`，默认值与原来一致，别的页面行为不变），全部只有 ✕、取消、Esc 能关 |
| 提示 | 成功回执走 `useToast`（底部浮一条，4 秒消失）；失败信息用 `messageFor` 就地显示在弹窗顶部或输入区上方，不弹原生 alert |
| 懒加载 | `pages/agent-host.tsx`：Agent 页从首包拆成按需 chunk（5.8 KB），首包 gzip 回到 **86.0 KB**（上限 90） |
| 生产密钥 | 2026-12-03 实测 `~/.config/llm/` 三份：DeepSeek **可用**（`deepseek-flash` / `deepseek-v4-pro`）、腾讯 tokenhub **可用**（`hy4-flash`）、火山方舟 **不可用**（`AccountOverdueError` 欠费）。`/etc/getmedia/llm.env` 已配 DeepSeek，`llm_daily_cap` 默认 200 |
| 测试 | pytest **985 passed / 60 skipped**（`test_agent_keys.py` 17 例 + `test_netguard.py` 54 例）、vitest **401**（agent 页 13 例）、管理台首包 gzip **86.0 KB**（上限 90）+ agent 按需 chunk 5.8 KB |

## 7. 踩过的坑（省时间用）

**网页**
- 原生 `<select>` 的弹层会盖住控件本身 → 一律用自绘 `Select`；写测试时先点触发器再点 `.select-opt`。
- jsdom 里 `HTMLMediaElement.play()` 返回 `undefined` 不是 Promise，直接 `.catch()` 会崩。写成
  `const p = el.play(); if (p && typeof p.catch === 'function') p.catch(...)`。
- 播放器每次实例持**自己的** ref（`own`），不要共用 `mediaRef.current`：切到上一条时旧实例的 cleanup
  晚于新实例挂载，会把新实例的引用抹成 null，导致"切上去那条播不出声"。
- 标签要整列对齐：`min-width`（按最长值 em 算，`box-sizing:border-box`，记得加 padding+边框的 16px）
  + `text-align:center` + `font-variant-numeric: tabular-nums`。少一样就差 2~3px。
- 测试里 `button('删除')` 会同时命中行内和批量条 → 加容器限定（`.selectbar button`）。
- **B 站扫码成功的登录凭据不只在 `data.url` 的查询串里**：新版把它放在 `Set-Cookie` 响应头。
  只解析 url 就会"拿到成功却没有 SESSDATA"，而这一次已经把二维码 key 消费掉，下一次轮询
  必然 `86038 已失效`——表现就是"手机上确认登录了，网页却显示已过期"。`QrLogin.poll` 两处都取
  （url 优先、Set-Cookie 补缺）并记 `cookie_source`；拿不到凭据时报 502 `qr_no_cookie` 而不是
  400 `missing_cookie`，否则日志里只剩一个看不出所以然的状态码。
- **CSP 是 `default-src 'self'`，没有 `img-src` 就等于 `img-src 'self'`**：`data:` 图片一律被挡。
  扫码登录的二维码就是服务端给的 PNG data URI，owner 页的 location 里单独放行 `img-src 'self' data:`；
  新增任何 data URI 资源（图片、字体）前先想这一步，否则本地测试全绿、线上是一块空白。
- 核对排版用 puppeteer-core + 本机 Chrome 无头渲染 dist，截图放 `local-artifacts/tmp/preview/`（不入库）。

**服务端**
- release 目录 `chown` 不对 → 服务起不来，报 `PermissionError`。
- **清单备份按内容去重（0.1.58 起）**：`POST /account/metadata-backups` 若该账号已有同
  `sha256` 的备份，直接返回那一行（`duplicate: true`），不再插新行。两台设备各有各的
  "上次指纹"，同一份清单以前会各存一份，占掉 3 份配额里的两份。改这一条时注意
  `test_keeps_latest_three` / `test_delete_all` 这类"连续传同一份快照"的用例要换成不同内容，
  否则会走去重分支、测不到原本的意图。
- **rsync 多个源文件到同一个目标目录是"平铺"，不保留 `getmedia/` 这一层**：`rsync a/x.py b/y.py dst/`
  会把两个文件直接放进 `dst/`。新建 release 时正确做法是分两批，或者干脆 `cd server && rsync -R`；
  平铺之后 `import getmedia.platform_qr` 照样能起（旧模块还在），只有用到新模块时才炸。
  2026-11-29 就这么错过一次，靠 `ls` 发现后 `mv` 回 `getmedia/` 并逐个 md5 复核。
- **看线上 schema 别用 `immutable=1`**：`file:...?mode=ro&immutable=1` 会忽略 `-wal`，读到的是上次
  checkpoint 的快照，刚迁移完也会显示旧版本号（本次 schema 22 就被读成了 21）。要读真实状态用
  `mode=ro`（可读 WAL），或者把 db/wal/shm 三个文件一起拷走。
- **核对线上代码版本别 `import getmedia.*`**：那是在服务进程之外执行应用代码。现在
  `getmedia/__init__.py` 只有 `__version__`、各模块顶层只有 `logging.getLogger(...)`，所以确实没副作用，
  但这是"确认过没事"，不是"结构上不可能出事"——以后谁在模块顶层加了读配置、连库、建目录，这条就炸。
  `openapi.json` 不对外（`/getmedia/api/openapi.json` 拿不到），想自证"进程里是这一版代码"用这三样：
  ①文件 md5 双端一致；②`systemctl show -p MainPID` + `readlink -f /proc/<pid>/cwd` 指向新 release；
  ③`grep -n "字段名" 目标文件`（要解析语法就用 `ast.parse`，只解析不执行）。
  另外 SSH 登录用户不是 `getmedia`，直接读 release 里的文件会 `PermissionError .../creators/__init__.py`，
  那是权限不是部署坏了——查库/查模块一律 `sudo -u getmedia`。
- `ops.run_deletions` 要"先收文件名 → 删记录 → 删盘"，顺序反了文件就再也对不上，永久占盘。
- 测试里写死协议版本号的断言会随升版失效，改成相对计算。
- **新增 Python 依赖要同时改 `requirements.txt` 和新 release 的 venv**：release 是 `cp -a` 出来的，
  venv 跟着一起复制，装包必须用 `releases/<新>/venv/bin/python -m pip install`（直接跑
  `venv/bin/pip` 会因 shebang 指向旧 release 而装进旧环境）。

**Android**
- **`remember(key) { dao.xxx() }` 里的查询参数必须进 key**（0.1.58 踩到）：媒体库的
  `allWithTimeRange(account, query, startMs, endMs)` 当时只写了 `remember(account)`，
  打字只改一个没人读的变量，界面永远显示第一次进页面那次查询的结果——表现就是
  「搜索框输什么都没反应」，而且**日期筛选一起坏**（排序和音频/视频筛选在内存里过滤，
  所以只有这两个坏，更容易误判成"搜索本身有问题"）。现在用
  `produceState(initialValue = emptyList(), account, query, startMs, endMs)`：key 变了就重订阅，
  但值保留到新结果回来，不会每按一键闪一次空列表。
- **删除与上传之间有窗口**（0.1.58）：上传器先拍候选快照再逐条 POST，一批几十条、每条还可能
  429 退避几十秒。用户在这期间删掉一条时，它还没有 `serverId`，`canQueueCloudDelete` 判否、
  云端删除队列里一条都没有；上传器随后照样把它 create 上去，`writeBack` 发现行没了就
  **静默 return**——结果是本机 34 / 云端 35，另一台手机和网页都把它拉回来。现在：①create 前
  按 id 重读一次，行没了就不发；②`writeBack` 发现行已删且服务器是**新建**（`created=true`）时，
  补一条 `queueCreatedButDeleted`（目标 id 与版本取服务器刚返回的那一行），下一轮重放删掉。
  判据：nginx 里**一条 DELETE 都没有**、手机设置页也没有「N 项云端删除排队中」，
  而服务器该行的 `created_at` 晚于本地文件时间——三条凑齐就是这个竞态。
- `CLOUD_ONLY`（云端有、本机没文件）的行**也要**能连云端一起删：以前只认
  `SYNCED`/`PENDING_UP`，删掉只删本机，下一轮拉取又把它插回来（「删了又长回来」）。
- **备份卡片的"红字"有两个来源，别混**（0.1.58）：`dirty` 以前同时表示「内容变了没到 10 分钟
  窗口」和「上传失败」，卡片一律写「上次备份失败，将在下次打开时重试」。用户刚删完一首就看到
  红字"失败"，点「立即备份」（force 绕过窗口）又好了——反馈里的「一直是无法备份，只有点立即
  备份才有用」就是这个。现在等窗口记 `pendingMs`（中性色「有改动待备份，稍后自动上传」），
  `dirty` 只留给真失败并带上 `lastError`。
- **`reconcileLastBackup` 会清 `lastAtMs`**：`api.list()` 里没有本机记着的 `lastId` 时，
  整条"上次备份"记录（含时间、条数）会被清掉。写备份相关单测时，假 transport 的 `list()`
  返回空列表会让"上次成功时间"凭空变 0，看起来像 bug——测试里把 `restoreDecision` 设成
  `RESTORE_KEEP_LOCAL`，就不会走那次核对。
- **本机数据按账号隔离（0.1.49 起）**，动任何读曲库的代码前先想清楚该用哪个口径：
  `allOf(account)` 严格本账号（界面列表）、`allVisible(account)` 本账号 + `accountKey IS NULL`
  （同步判重/上传/归档/改名草稿）、`allNow()` 全库（只给迁移与测试）。**行 id 里拌了账号**
  （`LocalIds.localId(account, ...)`），所以同一个作品在两个账号下是两行；`TrackDao.byId()` 不带账号，
  按 id 取到的一定是当前账号那一行——但**切账号前留在内存里的旧 id 会查不到**，所以
  `PlayerHolder.onAccountChanged()` 必须清队列。`upsertLocal` 写回时**必须显式带 `accountKey`**
  （`REPLACE` 是整行替换，不带上就把那行从当前账号里清出去了）。
- 文件在 `filesDir/accounts/a_<账号>/audio|video`，未登录是 `filesDir/accounts/local/`；
  老的 `filesDir/audio|video` 只有迁移前才会用到。`AccountScope.dirName()` 会把非
  `[A-Za-z0-9_-]` 的字符换成 `_`，账号名大小写与空格一律归一。
- **`allNow()` 是「整台设备」**，界面/备份/类别这些「我的库」语义一律不能用它。0.1.49 之后还留着
  `allNow()` 的地方基本只有迁移、对账与「按 id 找一行」。真机踩到过的两个：`MetadataSnapshot.build`
  把别的账号的条目传进了当前账号的云端备份；`CategoryRepository.recursiveTracks`/`delete` 让
  「播放/删除整个类别」跨了账号（删类别会把别人的文件真删掉）。
- **「内容没变就不传」必须看 `lastId`**：指纹一样只说明"和上次传的内容相同"，不代表云端那份还在
  （`reconcileLastBackup` 删掉云端那份时只清 `lastId`、保留 `lastHash`）。只看指纹的话，用户删完
  备份再点「立即备份」会什么都不发生。反过来，`force`（用户手动点）也不能绕过这条——
  0.1.54 之前它会，于是同一个曲库被反复传，把更早的备份挤掉。
- **登录页记住的账号**在 `CredentialStore`（`filesDir/saved-accounts.enc`，Keystore AES-GCM，
  与 `SessionStore` 同一套，别名不同）。密码只在勾了「记住密码」时存；取消勾选再登录会把它清掉。
  改动密码 / 找回密码 / 注销账号时**必须同步**（`AccountService.changePassword` / `recover` /
  `deleteAccount` 已经接好），否则下拉填进去的是个错密码。Robolectric 里没有 Keystore：
  单测用 `setCodecForTest` 换一个"原样返回"的 codec，测存什么、怎么取，不测加解密本身。
- **本机记录 ≠ 云端事实**：`BackupPrefs` 里「上次备份」的 id/条数/时间只是本机历史，云端那份可能在
  另一台设备、网页或运营手里删了。这类"显示用的历史字段"要主动对账，且**对账点必须挂在用户能看见
  的地方**（卡片出现时），只挂在手动入口（`listCloud()`）上等于没修——0.1.52 就这么漏过一次，
  真机上那行字照旧。对账只清 id/条数/时间，**`lastHash` 不动**，否则刚删掉的备份会被自动传回来。
- 给这类对账写测试时，先看**登录检查会不会顺带查一次云端**：`restoreDecision` 还是 `UNKNOWN` 时
  `runCheck` 会走 `resolveRestoreDecision` → `api.list()`，于是"我调用的那条路"根本没被测到
  （表现是掐掉被测代码后测试仍然绿）。把 `restoreDecision` 设成 `RESTORE_KEEP_LOCAL` 才是真机
  的常态：决策早落地、内容没变，`runCheck` 在 `shouldUpload` 就返回、一次网络请求都不发。
- **「点播放」在单曲上就是一次下载，失败原因不能吞（0.1.58）**：`queueItems` 里 `tracks.size == 1`
  时会当场 `cloudSync.download(...)`，这条路的 `runCatching {}.getOrNull()` 把异常丢掉之后，界面只剩
  一句「这 1 个都没下载到本机，先在列表里点『下载缺的 1 项』」——用户刚点的就是下载入口，等于让他
  再点一次；真正的失败原因（抖音风控 403 / 作品不可见 / 没有可下载地址 / 身份不符）一个字都没露。
  现在单曲分支把 `ErrorText.humanMessage` 存进 `failure`，失败时直接报「下载失败：<原因>」，并
  `DiagnosticsStore.event("下载失败", ...)` 落一条诊断（提示条只停几秒，事后要能导出对账）；
  「去列表里点下载」那句只留给**整批入队**（那条路确实没试过下载）。加这条提示时顺带发现：
  `DiagnosticsStore.operation` 只在异常冒出来时记失败，被 `runCatching` 吞掉的失败在诊断档案里
  是「操作完成」——排查这类"界面说失败了但日志干净"的问题先看有没有 `runCatching`。
- **「长按」在媒体库只有一个含义，按排序方式决定（0.1.58）**：`sortField == MANUAL` 时是拖动改顺序
  （手势挂在 LazyColumn 上，见 `LibraryTrackList`），一旦按字段排序，顺序由字段说了算、拖动没意义，
  长按就改成进入多选。这两件事互斥，`dragEnabled` 与 `longPressSelects` 必须一个是 true 一个是 false，
  否则长按会同时起拖动和选中两个手势。类别视图那个小列表一直是长按多选（`longPressSelects = true`）。
- **`remote_marks` 不会跟着行一起消失（0.1.58）**：这张表按 `remote_id` 记「云端已移除但本机还有」，
  删 `tracks` 行、纯镜像被静默移除、脱钩后 `serverId` 清空，**都不会连带删标记**。所以摆
  「云端已移除 N 项」之前必须先用 `splitMarksByLiveRows(marks, liveRemoteIds)` 分一次，
  只问本机还真的有这一行的那些，孤儿标记当场 `dropMark`。以前不分，真机上就成了死循环：
  条目早删了、标记还在，每次启动都拿它再问一遍，还挂着「保留本机文件」这个无从保留的选项。
  同一个弹窗也不再有「稍后处理」（0.1.58）：那个出口什么都不改、标记留着，等于保证下次还弹；
  现在只有「保留」（脱钩留文件）和「删除」（连文件一起移除），两条路都清标记。
- **抖音个别作品在手机上必被 403，兜底走服务端（0.1.59）**：`DownloadRoute.SERVER_LOCAL`（抖音等
  非 B 站云端行）先做本机提取，失败后**不再重试手机端**，改由服务器取同一条
  （`GET /v2/media/{id}`，没有已存文件就让服务器按 target 重新提取）。换不换路由
  `LocalExtractFallback.decide` 这个纯函数决定，三种不换：用户取消（换路会变成"取消后还在偷偷下"）、
  没有 `serverId` 的空壳（服务器上没有它）、`IdentityMismatch`（手机端取到的是**别的作品**，
  服务器取同一条只会把用户的行覆盖成同样的错内容）。判据看**异常类型不看文案**。
- **服务端的抖音文件是整段 mp4，音频行要在手机上抽音轨（0.1.59）**：`_resolve_douyin` 固定
  `ext="mp4"`，`_run_target_job` 直接用 `resolved.ext` 命名，所以一条 `media_type=audio` 的抖音行
  在服务器上存的是带画面的 mp4。手机端落库前用 `trimToAudio` → `DirectExtractor.audioOnly`
  抽成 AAC/m4a；`fillExistingFile` 不传 format，落库后 `audioFormat` 正好是 `m4a`。
  不抽也能播，但体积翻几倍、`audioFormat` 说谎。
- **「实际请求地址」这一行怎么写才不会白写（0.1.59）**：`RequestDigest.of(url)` 只留
  域名 + 路径 + 参数名。两条硬约束都来自 `DiagnosticArchive.sanitize()`：① 含 `http(s)://` 的整段
  会被换成「地址已省略」，所以**一行里不能出现协议**；② 命中
  `cookie|token|session|...` 的**整行**被抹，所以参数名要先过滤——`cookie_enabled`、`msToken`
  这类看着无害的名字一样会连累整行，宁可少报几个名字。抖音排查就靠这一行区分
  `playwm` 与 `play`、`video_id` 与 `item_id`。
- **抖音服务端兜底能不能成，看三样东西**：`GETMEDIA_DOUYIN_BROWSER=true`、
  `PLAYWRIGHT_BROWSERS_PATH=/var/lib/getmedia/ms-playwright`、以及
  `/var/lib/getmedia/creator-cookies/douyin.txt` 那份**登录** Cookie。访客 Cookie
  （`_guest__douyin.txt`）解析不出详情，实测报「页面没有加载出作品详情」；换成登录 Cookie
  立刻拿到 24 条 `douyinvod.com` 直链并 200 下载。服务器走的是 `douyinvod.com`，
  手机端拿到的是 `aweme.snssdk.com/aweme/v1/playwm/`——**两边的地址不是同一族**，
  这也是"手机上 403、服务器能取"能成立的原因。
- `org.json.optString` 对 JSON `null` 返回字符串 `"null"`，`ifBlank` 拦不住 → 用统一的 `JSONObject.text()`。
- versionCode 同号或降号，覆盖安装会被系统拒绝。
- Robolectric 里 `runBlocking` 占主线程时，`withContext(Dispatchers.Main)` 会死锁，测试要
  `Dispatchers.setMain(UnconfinedTestDispatcher())`。

---

## 8. 交接检查单

接手后第一次动手前：

- [ ] 跑一遍前端 `npm test` 和服务端 `pytest`，确认与 §2 的基线一致（vitest 393 / pytest 914 passed、60 skipped；Android full 798 / free 495）。
- [ ] `git status` 干净、`git log -1` 对得上 §0。
- [ ] 确认这次改动属于 §4 的哪一类，**按对应流程走完整套**，不要只改代码不部署。
- [ ] 改完在 `docs/STATUS.local.md` 顶部补一节（起因/改动/部署/验证），并提交。
- [ ] 用户问到"某功能有没有"时，先读代码确认，不要凭历史文档回答——旧文档滞后很多。


### Android 媒体库搜索清空（2026-12-06）

- 免费与完整版共享 `LibrarySearchField`。有查询时显示「清除搜索」，点击直接清空现有查询，原筛选与防抖继续生效。回归用例在共享 `LibrarySearchFieldTest.kt`，验证 48dp 点击区域与触摸后保持焦点。本轮未签名发布 APK，版本在下次发版时按 §4.3 递增。

### 网页 Agent 对话布局（2026-12-06）

管理台 Agent 采用视口约束布局，消息区独立滚动。已有会话的消息回填保留历史阅读位置。会话列表可折叠，窄屏使用弹层。输入框从两行起可增高至约八行。Markdown 表格和代码使用 Agent 按需分块中的安全节点渲染。Chromium 在 1288×684、1440×900 和 360–480px 下通过校验。管理台首包 gzip 86.6 KB。

2026-12-07 补充：桌面会话栏分隔线可拖动，方向键调宽，Home/End 到限位，双击复位。浏览器记住宽度。收起时移除列表和分隔线，「展开会话」在对话标题左边。窄屏从同一位置打开会话抽屉。

### 6.11 网页 Agent 工具调用（2026-12-06）

- owner-app 的 Agent 通过 `Accept: text/event-stream` 选择新对话协议，原 JSON 协议兼容现有客户端。完整会话含模式、工具历史和待确认记录。每用户一个流式运行，预算为 8 轮、12,000 输出 token、120 秒执行时间。挂起确认期间计时暂停。
- `agent_tools.py` 显式登记业务工具并检查路由等级。文件字节传输、凭据、签发会话及 Agent 自管理走原功能页面。`agent_exec.py` 只经本进程 ASGI 转发。管理员账号目标由现有账号查询接口解析，来自外部内容的目标必须确认。
- `agent_policy.py` 与 `agent_runtime.py` 管理三种模式、范围批准、到期、拒绝和中止。SSE 交互在 `pages/agent-flow.tsx`。任务通过 `job_status` 及流事件显示状态。模型输出整段核查后再显示。
- 网关支持 OpenAI 兼容工具。未知模型在首个带工具请求中识别能力，显式不支持时降级，结果缓存 24 小时。可通过 `GETMEDIA_LLM_STRICT_MODELS` 为已验证的服务端模型启用兼容 schema 的严格模式。访问模型前固定校验后的连接 IP，保留原域名 TLS 验证。
- 部署先更新 API，核对 schema v32 和健康检查，再切换管理台入口文件。此次只需要 API 重启及 owner-app 构建，不涉及 Android、公开站或 Nginx 配置。核验使用 pytest、`tools/permission_matrix.py`、网页测试与首包检查，及 Chromium 390px、1280px 的确认恢复和提问。

复验在隔离数据库进行。媒体卡片经过既有曲目详情接口鉴权，用户在浏览器里播放或下载。转换上传与一次性邀请码生成从会话打开原页面，文件及邀请码明文由原页面处理。批量、恢复与重试后台任务交回任务编号后继续处理。双平台用固定上游数据，转换实际用 FFmpeg，TTS 测到 Worker 协议与状态回写。

本轮修复。共享解析器支持抖音分享短链。Agent 的音频归档默认抽出 M4A 音轨。会话可重命名，标题按所属账号持久化。管理台精简了完全访问模式的提示。

### 多端同步 Phase 0

完成无 schema 的止血修复。手机剪辑副本独立绑定，覆盖以编辑前的版本排队归档。本机导入收到墓碑时进入待确认流程，文件继续保留。管理台和 Agent 使用条件写，含剪辑任务落盘前二次检查。Android 与服务器的成功覆盖保留上一版七天。新版管理台依赖新版服务端接口，需要协调部署。后续多类型迁移、内容修订、跨端冲突交互和设备快照见 [同步审查与方案](multi-device-sync-review.md)。

Phase 0 后续审阅补充了新旧网页与 API 的组合、回滚、旧手机墓碑缓解及冲突界面和容量边界。API 上线须单独批准，Phase 1 数据库迁移另行审批。[上线与迁移方案](multi-device-sync-review.md#phase-0-上线与回滚)

### 6.12 多端曲库同步 Phase 1–3

- SQLite v33–34 和 Android Room v8。旧曲目主键、文件引用和固定旧别名继续使用。同源音视频可分别拥有新身份。新同步协议按账号水位和库世代对账。
- 元数据、内容版本与存储变化独立处理。手机保留可播放旧文件，下载新版须校验 SHA-256 后才切换；待提交编辑可另存。网页可恢复旧文件或把冲突剪辑结果另存。
- 手机对云端已删但仍有本机文件的条目请求确认。旧手机使用墓碑兼容视图。清单备份按有效设备保护各自最新版本，账号内另有 3 份普通轮转。设备上报只保存身份与摘要。
- 发布顺序为迁移备份与演练、兼容 API、管理台、开放双类型新增、APK。双类型写入后保留能够读取新 schema 的 API，可关闭新增开关。普通回滚保留当前数据库和文件。涉及恢复数据库时先封存故障时点并对账，按 [多端同步方案](multi-device-sync-review.md) 执行。

- 2026-12-07 验收与发布。服务端及工具 1,097 项通过，Android 完整版 807 项与免费版 500 项通过，两风味 lint 均 0 error，管理台 412 项测试通过，首包 87.9 KB gzip。生产迁移前做过一致备份及恢复演练，迁移后 SQLite 完整性、外键和条目保留检查通过。API、管理台和 Android 发布源码为 `7773535`。只读生产冒烟 17 项通过，缺少验收会话的两项跳过。两台物理手机尚未安装验收。


### 6.13 剪辑归档与上传并发

- 曲库剪辑成品使用归档池，手机可从条目菜单补传已存在的剪辑。文件内容版本与标题修订分别判断，未发生文件变化时允许文件上传与标题更新并行。已有云端不同文件时保留本机结果并提供另存或覆盖确认。
- 下载占位补齐后原位替换播放器媒体项，保持当前曲目、位置及播放意图。清单备份按账号使用 10 秒间隔，旧端的较长客户端间隔会在升级后缩短。
- API 和管理台源码 `a853019`，APK 源码 `c64cdb4`。包括两个 Android 风味在内的自动化回归通过。设备上待复核既有用户文件补传及双机联动。
