# GetMedia 项目交接

## 项目与工作边界

GetMedia 是新的 Android 音视频提取、管理和播放项目，配套账号/反馈服务端与公开网页计划。具体有效方案是 [docs/PLAN.md](docs/PLAN.md) v4.1；先读该文件、[docs/STATUS.md](docs/STATUS.md)、[docs/DECISIONS.md](docs/DECISIONS.md)。本文件记录接手入口，详细契约仍以 `docs/contracts/` 为准。

- 一切改动在本项目；同级 GetAudio、GetVideo 只读，不改分支、不提交、不推送。
- 未经用户指示，不部署生产、不安装手机、不提交/推送，不修改签名密钥。
- 免费版（`free`）只保留本地功能；云端同步、本机文件归档与重型能力只在完整版（`full` / `admin`）。
  不得仅隐藏 UI 而保留重型功能实现——隔离由 `scan_forbidden.py heavy` 扫 `src/free` 与 `src/main` 兜底。
  注意术语：代码与文档里的「owner」是**通道名**（`/getmedia/owner/`、`owner-app`），
  等级早已改成 `free` / `full`（可有时效）/ `admin`（唯一，永久），不要再把等级写成 owner。
- 既有 `GetAudio与GetVideo功能清单.md` 是旧项目静态盘点，不能作为 GetMedia 已实现功能说明，也不覆盖新版方案。

## 技术与环境

- Android：Kotlin 1.9.23、AGP 8.3.2、Gradle 8.7、JDK 17、Compose、Room 2.6.1、Media3 1.3.1、OkHttp；compile/target SDK 34，minSdk 26。
- 后端：Python、FastAPI、SQLAlchemy/SQLite，依赖见 `server/requirements.txt`，测试见 `server/tests`。
- 网页：`web/public-app`（公开页，`/getmedia/`）与 `web/owner-app`（管理台，`/getmedia/owner/`）两个独立构建，共用 `web/shared`。P5a/P5b 实现认证壳与公开页，P5c–P5f 接入管理台九个功能页；构建产物隔离由 `tools/tests/test_web_contract.py` 在真实 dist 上断言（公开页零 owner 代码）。
- Mac JDK 17：`/Library/Java/JavaVirtualMachines/temurin-17.jdk/Contents/Home`；SDK：`/Users/lc/Library/Android/sdk`。
- 后端配置变量、账号规则和部署路径详见方案 §9 与 `deploy/env/*.example`。仅记录变量名及用途，不写入真实凭据。
- Release 固定签名配置从本机 `~/.android-keys/getmedia.properties` 或项目忽略的 `android/keystore.properties` 读取；缺失时 release 构建应失败。Debug 构建不要求 release 密钥。

## 快速上手

```sh
cd /Users/lc/Project/GetMedia
export JAVA_HOME=/Library/Java/JavaVirtualMachines/temurin-17.jdk/Contents/Home
export ANDROID_HOME=/Users/lc/Library/Android/sdk

# 首次构建前：准备编译期服务器地址（该文件不入库，仓库只有 .example）
cp android/app-config.properties.example android/app-config.properties
# 然后编辑 serverBase=https://<地址>/getmedia/api
# 缺这一步也能编译，但产物连不上服务器，构建日志会警告

# Android：只出正式包，永远不打 debug 包
sh android/gradlew -p android testFullDebugUnitTest testFreeDebugUnitTest assembleFullRelease --console=plain

# 后端开发命令
python3 -m venv .venv
.venv/bin/pip install -r server/requirements.txt
.venv/bin/python -m pytest -q server/tests tools/tests

# 仓库提交前扫描要求，详见 docs/DEV.md
python3 tools/scan_leaks.py --all
python3 tools/scan_forbidden.py legacy server android web
python3 tools/scan_forbidden.py heavy android/app/src/main android/app/src/free web/public-app web/shared
```

测试基线与构建细节以 [docs/HANDOVER.md](docs/HANDOVER.md) §2 为准（本文只留 2026-12-03 的复核快照，冲突时以 HANDOVER 为准）。
部署前阅读 `deploy/DEPLOY.md`，本机不自动执行生产部署。

## 目录与核心流程

- `android/`：单 app 工程；入口 `MainActivity.kt`、`GetMediaApp.kt`；包名取自 `android/app-ids.properties`。
- `android/app/src/main/java/com/getmedia/app/data/localextract/`：分享链接解析、平台直提取、音轨处理。
- `data/local/`：Room 数据库、媒体/类别/播放列表；`data/repo/`：本地文件与库管理。
- `data/cloud/`：曲库同步（`LibrarySyncEngine` / `LibrarySyncRunner` / `LibrarySyncClient` / 本地删除队列 `LibraryLocalEdits` 与重放 `LibraryRemovalReplay`）。
- `data/backup/`：元数据备份与恢复（`BackupManager`、`SnapshotReader`）。
- `data/download/`：下载中心与 `DownloadProgress`（与上传的 `UploadProgress` 是两个独立槽位，别合并）。
- `data/library/`：`LocalArchiveBackup`（本机导入原件自动上传，退避/冷却/`archiveState`）、`LibraryUploader`、`RepairRules`。
- `data/export/`：批量导出（命名、计划、SAF 落地）。
- `player/`：Media3、队列规则、播放状态持久化；`audioedit/`：本地音频/视频剪辑（`AudioEditor` 出波形、`MediaEditor` 出结果：音频 M4A、视频 MP4）；`ui/`：Compose 页面与背景。
- 主流程：分享链接或本机文件导入（音频/视频）→ 本地文件 + Room 入库 → 播放、分类整理、播放列表、剪辑；
  完整版另有曲库同步（元数据 + 本机原件归档）与批量导出。
- `server/getmedia/`：账号/配置/等级/反馈/协议/运维服务；入口见 `server/getmedia/main.py` 与 `server/getmedia/api.py`，契约见 `docs/contracts/`。
- `deploy/`：生产部署模板；`tools/`：扫描、签名工具及测试。
- `docs/reports/`：工作包报告；`docs/provenance.md` 与 `docs/reports/wp5-merge-map.md`：上游移植来源。

## 网页 Agent 会话列表（2026-12-07）

- `web/owner-app/src/pages/agent.tsx` 的桌面侧栏和窄屏抽屉复用会话列表。列表只展示标题和操作，双击标题原地编辑，失焦或 Enter 通过原有会话改名接口保存，Esc 放弃。铅笔仍打开重命名弹窗。
- 交互回归在 `web/owner-app/tests/agent.test.tsx`。本次由 Codex 直接实现，网页 414 项测试通过，管理台首包 gzip 87.9 KB。部署为管理台静态更新，发布记录与回退点见本机 `docs/STATUS.local.md`。

## 手机曲库清单备份

- 手动和自动上传共用 10 秒间隔。Android 按本机上次成功与服务端 `Retry-After` 等待。服务端按账号检查所有设备，提前请求不会顺延间隔。代码在 `BackupRules.kt`、`BackupManager.kt`、`server/getmedia/metadata_backup.py`。与剪辑归档修复同批发布。
- 清单包含符合筛选条件的曲目元数据和整理信息，也可包含本机导入与剪辑产物的记录。音视频原件走独立的文件归档流程。手机「上次备份」显示该清单的条目数，网页媒体库显示当前服务器登记的条目数。

## 剪辑归档与上传并发

- 手机新增和覆盖剪辑进入归档流程。已存在的本机剪辑可从媒体库详情上传原文件；云端内容变化时需另存或明确确认覆盖。网页媒体库剪辑输出存入归档池，缓存行也可原地转存。
- 文件下载后的同序播放队列只更新变动的媒体项。手机把标题推送与文件上传分开；服务端允许同条目的首次文件上传和改名并行，以内容修订保护编辑和归档。生产发布记录见本机 `docs/STATUS.local.md`。

- Android 0.1.72：曲库详情里的「剪辑文件」菜单统一提供「另存为本机副本」。可以上传剪辑但缺少云端摘要或关联时，菜单仍提供另存。覆盖按钮继续依赖明确的云端版本，文件版本组保留下载云端新版的入口。
- Android 0.1.73：同步 JSON 保留初始内容修订号 0，归档队列读取 `PENDING:seq:contentRev` 时分别取两个版本。已有剪辑的条目若被旧版误报冲突，升级后会使用修订号 0 条件重试。已有真实云端版本的条目仍需版本检查。复现测试检查 Android 实际发出的文件请求与服务端归档内容。

## 多端曲库同步

- Phase 0 已提交条件写和本机文件保护。Phase 1–3 代码新增 SQLite v34、Room v8、同源音视频身份、版本与设备快照；入口为 `media_api.py`、`LibrarySyncEngine.kt` 与管理台媒体库。
- 更新数据和发布的分界以 [HANDOVER §6.12](docs/HANDOVER.md) 为准，查看 [同步审查与迁移方案](docs/multi-device-sync-review.md) 及 [接口契约](docs/contracts/api.md)。
- 2026-12-07 版本：生产 schema 34、管理台与 Android 0.1.70 已发布（源码 `7773535`）。真机跨设备走查待验，签名、下载和自动化结果见 HANDOVER。
- 2026-12-07 留档：CodeBuddy 国内站 Kimi K3.1 Pro 编写设备备份保留的初稿。Codex 实施其余代码并独立完成备份逻辑复核与验证。

## 语音合成目标流水线

- 目标流水线已合入 `main`（合并提交 `40a4ace`）。阶段 1 翻唱框架提交 `724e681`，阶段 2 训练与检查点提交 `05e3249`。原任务仍保留旧作业、日志、历史产物。TTS 接口和预览只接受管理员 `luckyrichor`，Worker 传输仍由独立 Token 和 Tailscale 源地址约束。
- API 入口在 `server/getmedia/tts_api.py`，Run/Step 调度、状态与 Windows 恢复在 `tts.py`，参数在 `tts_training.py`。Worker 在 `tools/tts_worker`，管理台页面在 `web/owner-app/src/pages/tts*.tsx`。日常启动、文件布局、回退与卸载见 [TTS Worker](docs/tts-worker.md)。
- 已在独立 SQLite 与 Windows 测试目录实测完整翻唱、试转调整、手动跳过、向导关闭和下载校验。Chromium 用生产快照打开过 10 个旧项目。训练实测两轮、质检排除一个片段、对比试听、Torch/FAISS 验证再登记并按二次确认清理另一个保存点。测试模型只在隔离库。
- 40 kHz 短样本 34.84 秒，batch 2 与 4 整卡峰值分别为 5743 / 5448 MiB。默认 batch 2。HiFi-GAN f0 底模为 32/40/48 kHz，RefineGAN f0 为 24/32 kHz。RefineGAN 24 kHz 是库存项，32 kHz 已接实际 CLI 选项，训练实测使用 HiFi-GAN。
- 阶段 3 调度测试覆盖三个关卡开关的 8 种组合，实机验证一轮训练自动登记、试转及成品混音。阶段 4 实机通过提取音轨、提人声、去和声、去混响和降噪，自定义是固定顺序勾选流程。
- 2026-12-02 发布 `20261202-tts-46d9bd8`，后端只替换五个 TTS 模块，管理台已切新构建，Windows Worker 已恢复心跳。发布前后逐 ID 核对 10 个项目、11 个历史作业和 15 个文件。公开网页及健康/配置/协议接口 200。匿名 TTS 边缘请求 404，应用隔离鉴权验证非管理员 403。备份 `/opt/getmedia/tts-rollback/page-redesign-release-46d9bd8`。
- 2026-12-02 在 `main` 优化语音合成 UI。状态栏和能力库、项目卡与筛选、行内试听、三步向导只改 `web/owner-app/` 展示与交互。历史作业的重试尚无 API，显示禁用占位；新流水线复用现有步骤重试。管理台独立构建 `cd web && npm run build:owner && npm run size:owner`。静态发布先放带哈希资源，再原子切换 `index.html`，回退恢复入口，发布实录见本机 `docs/STATUS.local.md` 和飞书。
- 语音合成反馈调整：顶部状态按网格排列并放大，模型库提高字号，展开项目使用 2px 边框；页内三步草稿增加关闭入口，切换目标提示可关闭并在五秒后消失。发布记录见本机 `docs/STATUS.local.md`。
- 能力库将可提交模型与下载目录分开。分离目录 `web/owner-app/src/pages/tts-separation-catalog.json` 是工作机 audio-separator 0.48.0 的包内 `models.json` 按 `list_supported_model_files` 的规则与 [UVR download_checks](https://github.com/TRvlvr/application_data/blob/main/filelists/download_checks.json) 合并、按模型文件名去重的 169 项快照，包含 Demucs v4 的 YAML 标识。预训练目录 `tts-pretrained-catalog.json` 来自工作机 Applio 的 `rvc/models/pretraineds/custom/pretrains.json`（22 个名称/采样率组合）。更新目录时核对运行环境中的清单和入口，不把目录项加入提交选项。原始素材与产物共用已鉴权的取回、下载和 SHA-256 校验/确认接口。
- Windows 进展、实测数据、实际回退命令及卸载方式见 `E:\TTS\PROGRESS.md` 的「页面重做」小节。需要维护生产时先核对真实 release 与打包 SHA，而后查看 [TTS Worker](docs/tts-worker.md)。飞书归档位于「我的文档库 → GetMedia」的《GetMedia 项目概览与接手指南》，链接见本机 `docs/STATUS.local.md`。

## 管理员保护、协议与公开站第二轮（2026-12-03）

- 管理员等级和账号状态受保护，管理员自行注销由服务端明确拒绝。公开站保留注销入口，并显示服务端提示。账号等级覆盖和数据库保护由服务端专项测试验证。
- 注册移除了年龄确认。用户协议 v3、隐私说明 v6 自 2026-12-03 生效，网页端与 Android 协议副本一致。注销文案统一为「冻结期」。
- Android 双风味 0.1.69 / 70 已完成正式签名和本地归档，签名证书与 0.1.68 一致。两包 SHA-256 见 PLAN §15-7，GitHub Release 仅挂免费版。
- 公开站采用 1200px 响应布局。登录与注册复用产品介绍，账号采用侧栏，联系作者保留拖拽上传。实际生产版本及回退点见本机发布记录。

## 公开站改版（2026-12-03）

- `web/public-app` 的首页、登录、注册、账号和联系作者已更新。首页分别读取 `latest.apk` 和 `latest.free.apk`。账号页保留设备管理、密码修改与注销，联系作者保留原有反馈协议及图片限额。
- `deploy/nginx/getmedia-prefix.conf` 与 `getmedia-tts-page.conf` 将未授权的管理台页面跳转到公开登录页。管理台 API 与静态资源保持 404，应用鉴权继续生效。运行中的管理台通过公开会话接口确认失效后提示「登录已过期」并跳转。
- 已在本地 Chromium 核对 390px / 1280px 与浅色 / 深色模式，并验证管理员进入管理台、免费账号收到说明、会话过期跳转。部署需更新两套网页静态文件与两个 Nginx 片段，通过 `nginx -t` 后重载并运行部署探测。实际发布版本、线上验证和回退点见本机 `docs/STATUS.local.md` 与飞书发布记录。

## 网页 Agent 工具调用（2026-12-06）

- 管理台 Agent 通过 SSE 执行工具，显示步骤、提问、操作确认和任务状态。会话模式与未处理的确认保存在 SQLite，刷新后恢复。
- 服务端 schema v32 增加运行、确认、工具审计及按模型用量。工具调用经过现有业务路由与当前用户鉴权，反馈原文在独立的无工具请求中总结。Android 使用原 JSON 对话和动作协议。
- 联调入口为 `server/getmedia/agent_runtime.py`、`agent_tools.py` 与 `web/owner-app/src/pages/agent.tsx`。本地端到端用例见 `server/tests/test_agent_runtime.py`，模型网络及执行器见 `server/tests/test_agent_exec.py`。发布流程及剩余验证见 [HANDOVER](docs/HANDOVER.md#611-网页-agent-工具调用2026-12-06)。

- 2026-12-06 修复更新。共享解析器支持抖音分享短链。Agent 的音频归档默认抽出 M4A 音轨。会话可重命名，标题按所属账号持久化。管理台精简了完全访问模式的提示。

- 2026-12-06 跨角色验收补齐媒体库播放和下载卡片、格式转换及邀请码原页面入口。批量提取等长任务立即交回任务标识。隔离验收见 `server/tests/test_agent_acceptance.py`，测试覆盖双平台提取、三种模式、概览五项设置及 TTS Worker 协议。

## 当前进度（2026-12-03）

**接手先看 [docs/HANDOVER.md](docs/HANDOVER.md)**——那份是唯一跟着版本走的现状说明（版本、基线、
部署路径、踩坑、待办）。本节只给一个快照，细节与判据一律以 HANDOVER 为准。

| 项 | 现状 |
|---|---|
| Android | `free` / `full` 两个包，**0.1.69 / versionCode 70**（已正式签名并本地归档，证书与 0.1.68 一致；0.1.60 已装两台手机，0.1.61–0.1.69 待装；下次构建 versionCode ≥ 71） |
| 服务端 | release `20261203-admin-legal-357e64c`（源提交 `357e64c`，确切 SHA 见发布记录 `DEPLOY-SOURCE`），SQLite schema 线上 **30** / 代码 **30**（v27 = 失败上报的 `extraction_failures.log_file`；v28 = 网页端格式转换的 `convert_jobs`；v29 = 批量转换的 `convert_jobs.sources_json`；v30 = 管理员不变量清理），运行中 |
| 线上协议 | 隐私说明 **v6**、用户协议 **v3**（2026-12-03 生效）；`LibrarySyncGate.MIN_PRIVACY_FOR_SYNC = 5` |
| 账号等级 | `free` / `full`（可有时效，默认 6 个月）/ `admin`（唯一 `luckyrichor`，永久；管理员等级与状态受保护，自行注销被拒绝） |
| 测试基线 | Android **full 798 / free 495**（0 failed）、网页 vitest **393**（24 文件）、pytest **914 passed / 60 skipped**（974 项），2026-12-03 复核 |

### 语音合成（TTS）主干部署（2026-11-30）

管理台「语音合成」页 + 服务端任务索引/队列/暂存 + Windows Worker 已于 2026-11-30 发布生产；
功能分支 `feature/tts-windows-worker` 以 squash merge 合入 `main`，生产改由 `main` 构建。
当前生产 release `20261130-main-3`（TTS 任务名校验、纯 ASCII 目录和管理台升级），源提交 SHA 见发布记录 `DEPLOY-SOURCE`。
运行、配置与回退步骤见 [docs/tts-worker.md](docs/tts-worker.md)。

- **合并方式**：`git merge --squash`，只把分支净变更并进 `main`，运行逻辑沿用功能分支；
  首次 TTS 发布 `20261130-tts-1` 对应功能分支提交 `a8b0df5`。
- **E2E**：`.agent-tasks/tts-live-smoke/run-6-follow-through.log` 记 `E2E PASS`——训练产出 `model.pth` / `model.index`，
  下载双端 SHA-256 一致，ACK 后暂存清空，登记后模型已出现在转换模型列表。Codex 另行核对 Windows 原件 SHA 匹配；
  Windows 侧 `E:\TTS\PROGRESS.md` 已回查写好。
- **功能面**：任务名搜索、队列、训练默认 40 kHz、Worker 子目录可配（`GETMEDIA_TTS_*_DIR`）以及越界/互相嵌套等边界测试均已核对。
- **网页**：独立 Chromium 验收了管理员上传、重新打开任务、搜索，以及 full 用户无权访问；`build:owner` 通过，当时 **282** 项测试全绿（现基线 285）。
- **Python**：补齐本机 Android SDK 环境变量后，`server/tests` 和 `tools/tests` 当时全量 **719 项通过**，包含 Unicode FAISS 回归（现基线 684 passed / 56 skipped）。
- **上线**：2026-11-30 部署 release `20261130-main-1`，API 健康、主库 schema 23；匿名 `/getmedia/owner/tts` 与 owner TTS API 均 404，公开配置 200；Windows Worker 心跳与能力清单（分离 5 / 声音 2 / f0 3 / 格式 5）已在生产确认。
- **回退**：按本机发布记录将 `current` 指回 `20261130-tts-1`，重启本次切换的 GetMedia 单元，再核对 API 与 Worker 心跳。
- **来源**：`main`（squash 合并 `feature/tts-windows-worker` 净变更）；CodeBuddy 实施，Codex 独立核验。

### TTS 任务名白名单与管理台整理（feature/tts-task-names-and-ui，2026-11-30）

- `feature/tts-task-names-and-ui` 从 `2c20686` 开发，合入以 GitHub `ce7c66d` 为基线的 `main`。Codex 直接部署 `main@a8fbdfa`，生产 API、管理台和 Windows Worker 已切换。
- 新建任务名走前后端同一白名单：各语种文字、数字、组合记号、ASCII 空格、连字符、下划线和常见中点，最多 120 个 Unicode 字符；控制符、代码样式符号、路径符号、其他空白和只有符号的名字返回可读 422。旧任务名、文件名、模型名与库存恢复仍走原规则，不收紧。
- Windows 新任务目录用纯 ASCII 的 `task-<原任务 ID>`，原有任务仍按 ID 后缀和相对路径查找。已在 Windows 改名 9 个中文目录。
- 管理台 TTS 页整理刷新反馈、常显任务总数、稳定编号、多任务独立展开、素材/执行记录布局与短 ID 隐藏；保留权限、删除确认、下载 SHA-256 校验和任务历史。
- 合并版验证通过 199 项 Python 专项、324 项网页测试和管理台构建。验证命令为 `pytest -q server/tests/test_tts_*.py server/tests/test_admin_api.py server/tests/test_feedback_admin.py server/tests/test_tiers_config.py tools/tests/test_tts_windows_worker.py`，以及在 `web/` 下运行 `npm run build:owner` 和 `npm test -- --maxWorkers=1`。

### 语音合成管理页改版（2026-11-30）

- 管理台按系统概览、任务列表、任务卡内的素材与产物 → 新建处理 → 执行记录组织。保留多卡展开和搜索，增加全部收起；新建后焦点移到新任务，手动刷新只显示进行中或失败反馈。
- 状态用文字和语义色圆点，文件名中间省略并可查看全名，错误和日志放在对应记录内。展开卡片用四边等粗的主题色边框标明范围。空任务的「暂无文件」整块可打开同一个素材选择器，无就绪素材时提示入队条件。
- 改动定位于 `web/owner-app/src/pages/tts.tsx` 与 `styles.css`。沿用原 API、任务参数、文件校验及删除确认。运行 324 项网页测试、管理台构建、体积检查，并用 Chromium 检查 1440、390 和 320 px、深色、键盘操作和多种数据状态。

### 0.1.48 这一版做了什么

1. **删本机导入的条目，云端那份也一起删**——`LibraryLocalEdits.canQueueCloudDelete` 原来最后一句是
   `restoredKey() != null`，而 `restoredIdentity` 只解析 bilibili/douyin，`local` 落到 `else -> null`，
   于是本机导入的条目一条都进不了删除队列（云端行与归档文件原地不动，另一台手机还能下回来）。
   新增 `localIdentity()`，`identityOf = restoredKey() ?: localIdentity()`；**不按 `loc_` 前缀筛**
   （0.1.36 之前的老行 `videoId` 是标题算的），**也不改 `restoredIdentity`**（`RestoredMatcher` 与
   `ServerExtractClient` 也在用）。服务端不用改：`delete_for_sync` 对 `local` 行会 `_unlink` 文件并把
   `media_path/bytes/sha256/storage` 清回 metadata，重放幂等。
2. **量词统一用「个」**——`MediaWording.counted` 去掉 `music` 分支，`deleteOneQuestion` 改「删除这个音频？」，
   界面 10 处「首」→「个」。
3. **网页端上传上限 200 MiB → 1 GB**——`UP_LIMIT = 1024 * 1024 ** 2`、`FILE_LIMIT` 再减 1 MiB。
   原来那道 200 MiB 是前端自己挡的（注释还停在 nginx 210m 的年代）。手机端本来没有检查，
   真边界是 nginx `client_max_body_size 1024m` 与归档池 5 GiB（`ensure_room`）。
4. **413 说人话**——413 只可能来自边缘（应用自己的配额错误是 409 `quota_exceeded`），
   以前落到 `INPUT` 兜底被 `LocalArchiveBackup.permanent()` 判成永久失败，现在单独回
   「文件太大，服务器不接受这么大的上传（单个上限 1 GB）」。

### 更早的里程碑（只记结论，过程见 PLAN §15-7）

- 0.1.44：本机原件上传/下载闭环（nginx 子请求 413、裸 400 误判永久失败、下载进度透传）。
- 0.1.45：改名跨设备同步（`localTitleOverride` 曾经永久挡住服务器的新名字）、「未备份」原因可见。
- 0.1.46：下载可取消（靠写盘循环每 64 KB 查 `cancelled()`，只 cancel 协程停不下来）、草稿基线修正。
- 0.1.47：上传进度条（`UploadProgress` + `ForwardingSink` 只在真写 socket 时回调）。
- 阶段 1–6（0.1.6–0.1.16）：账号、同步写接口、备份恢复、原行匹配、直取、墓碑与条件写。
- 0.1.29–0.1.41：收藏/类别/播放列表跨设备、列表占位行与补绑定、孤儿行对账、`optString` 的 `"null"` 坑。

## 历史进度（2026-11-19）

- 按部署记录，公开页与 owner 管理台已上线。11-19 元数据备份部署为 `20261119-1`（schema 13、隐私 v2），见本地 `docs/metadata-backup-golive.md` §14。
- 批量导出 A/B/C 已交付，模拟器验收见 [导出方案](docs/export-plan.md) §12–13。曲库同步阶段 0–3 已提交至 `e0e3b05`，阶段 1 写入接口和隐私 v3 等待部署，部署前后核对与日期规则见本地 `docs/p0-2-golive.md`。
- 手机 2 的 0.1.5 负向验证在隐私 v2 下拉到了 6 行云端条目，这些行保留。0.1.6 的本地闸同时要求 owner、服务端未要求重新同意且该账号已同意隐私版本至少为 3。v2 或版本未知时拉取和上传均被拦截。部署并核对后再用手机 2 验收。
- 0.1.6 / versionCode 7 已签名归档，证书与 0.1.5 相同。free 320、full 454 项单测全部通过，两种风味 Lint 均为 0 错误、26 警告。PLAN §15-7 记录包哈希与下一次版本下限 8。
- 隐私 v3 定稿在本地 `local-artifacts/legal-v3/privacy-policy.md`，已用服务端解析器验证。部署时按 TX 上的中国日期核对首行，首次加载前调整日期需重新解析并取哈希。

## 历史进度（2026-11-17）

- 补充任务（2026-11-17）：定时倒计时挤掉首页排序控件的缺陷已修复并提交（`15a1481`，`LibraryToolbar` 抽出、定时独立成行、排序+导入改 FlowRow、48 dp 热区），`LibraryToolbarLayoutTest` 10 项在 free/full 通过，真机验收由用户执行；批量导出按 A → B → C 交付，**节点 A 已交付**（`data/export/ExportTrack|ExportNaming|ExportPlan` + 13 个编号用例，free 145 / full 165 单测全过），B/C 未开始。
- UI 方案 v3（`docs/ui-plan.md`）：v2 基础上加一条——free 的「我的」页账号卡片**不显示 tier**，只留设备数，tier 走 `OwnerGate.AccountTierBadge()`（free 空实现）。
- P6 部署材料 v4（本地文件，不入公开仓库）：v3 基础上修掉"会直接踩到"的几处——env 备份改 `sudo sh -c … "$B"` 在 root 下展开通配符并强制校验份数（0 份停手）；快照改 `ssh "sudo cat"` 落到本机并核 sha256（不用 `ssh -t`，PTY 会损坏库文件）；`rsync` 明确在本机执行、加 `--rsync-path="sudo rsync"` 与 `--chown`；**每个 release 独立 venv**（不装进线上共用 venv）；`awk` 长度校验改 `sub()`（base64 末尾 `=` 会让 `-F=` 少 1）；`sed` 只动 api/ai-worker/ai-gc 三单元并全局 grep 旧路径（snapshot 不动，改手动触发验证）；`python -m` 前先 `cd`；回退前先 disable timer/worker、`daemon-reload` 放最后；新增 §3.5 覆盖前 diff 线上 nginx 片段（防抹掉 register 精确 403 热修）；`create-account` 与写 Cookie 改为**你本人 `ssh -t` 执行**、Agent 只做只读核对；退役前置删掉"7 天观察期"。

- 服务端 P1–P3 完成（迁移工具就绪，真实迁移等部署后）；Android 双风味（free/full）已就绪。
- 网页：公开页接新服务 + owner 认证壳 + 功能页 5c–5f 全部完成，管理台九栏都接真实接口
  （`docs/p5{c,d,e,f}-report.md`）。
- 服务端 P2h（Agent 接模型 + 动作闭环，schema v11）与 P2i（AI 存储归属 + 14 天保留期清理）完成，
  均**未部署**（`docs/p2i-report.md`）。
- 部署材料 P6 已备好但**未部署**；用户明确说"部署"之前不改动服务器。
- Android UI 等 `docs/ui-plan.md` 的 5 个决策。
- 仓库为 public：含真实服务器路径/旧账号片段/nginx 细节的文档不入库（`.gitignore` 末段）。

## 历史进度（2026-11-01）

- 当前分支 `wp5a-android-base`，本轮同步源码提交 `0f4dfc3`，跟踪 `origin/wp5a-android-base`。
- 远端已有 WP0～WP4 代码与文档，其完成记录见 STATUS；本轮没有重新验证这些工作包。
- WP5a 音频 Android 底座由 Claude 实现。本轮 Codex 未改业务代码，按用户指定命令在 Mac 构建：81 项 JVM 单测通过，Lint 0 错误/19 警告/3 信息，Debug 构建成功。
- APK：`android/app/build/outputs/apk/debug/app-debug.apk`，`com.getmedia.app`，0.1.0 (1)。完整证据见 [本轮构建报告](docs/reports/wp5a-mac-build-2026-11-01.md)。
- 本轮新增交接文档、构建报告与日志，更新状态说明；未提交、未推送。
- WP5b 并入视频、WP6 客户端账号接入、后续网页及最终验收未在本轮执行，不从其他远端分支推断为当前工作区已完成。

## 已知限制与下一步

**待办以 [docs/HANDOVER.md](docs/HANDOVER.md) §6 为准**，那里带判据。当前只剩三类：

1. **真机验收 0.1.48 已过（2026-11-28）**：删本机导入条目 → 云端行 `deleted=1` / `storage='metadata'` /
   `media_path=NULL` / `bytes=0`，媒体目录 mtime 与该行 `updated_at` 同秒、盘上文件确实消失、另一台手机同步后看不到；
   「管理云端备份」显示「5 个」。**只剩「网页端真传一个 >200 MB 的文件」没跑过全程**（文案已是 1 GB）。
2. **还没验的零碎**：断网导入时进度停住 → 消失 → 行内「未备份 · …」红字、恢复网络后自动重试。
   批量「下载缺的 N 项」中途取消**已验通过**。
   注意：改了 `web/owner-app` 的源码必须重新 `npm run build:owner`，再用
   `sh deploy/bin/deploy-owner.sh tx` 发布。**不要手敲 rsync**——macOS 会把 `._*` AppleDouble
   垃圾带到生产（2026-11-30 清过 6 个），脚本内置了排除规则与双端 md5 校验。
   0.1.48 漏过一次构建，线上文案还停在旧的 200MB。
3. **管理台两页没在真账号点过**：`/invites` 与「权限管理」（改等级是否踢下线、改有效期是否即时生效）。

几条长期约束，别踩：

- 构建通过 ≠ 真机验收；发版前必须双端 md5/sha256 核对（本地归档 = `build/outputs/apk` = 服务器 `download/`）。
- `versionCode` 必须递增，否则覆盖安装被系统拒绝（当前 49，下次 ≥ 50）。
- 单文件上限 1 GiB 与归档池 5 GiB 是绑在一起的；只改 nginx 会把 413 换成 `quota_exceeded` 409。
- 内置壁纸公开发布前要替换，见 DECISIONS；构建通过不代表素材已可发布。
- 仓库是 public：服务器路径、账号片段、nginx 细节只写 `docs/STATUS.local.md`（不入库）；
  `local-artifacts/` 只进 `.git/info/exclude`。

## 飞书与更新约定

- GetMedia 已有飞书《GetMedia 项目概览与接手指南》，归档位置和链接记在本机 `docs/STATUS.local.md`。按用户本轮要求在既有文档追加更新，修改前核对身份和目录。
- 每次发版更新本文件、[docs/HANDOVER.md](docs/HANDOVER.md)、[docs/STATUS.md](docs/STATUS.md) 与 `docs/PLAN.md` §15-7；
  流水账写 `docs/STATUS.local.md`（本机，不入库）。CLAUDE.md 只有一行 `@AGENTS.md`，不重复维护正文。

## 更新日志

- 2026-12-07：管理台 Agent 会话分隔线支持拖动、键盘和双击复位，浏览器记住栏宽。「展开会话」移到标题左侧，收起时聊天占满整行。见 HANDOVER 的 Agent 布局记录。

- 2026-12-06：管理台 Agent 页压缩标题、工具栏和输入框；消息区独立滚动，支持收起会话、阅读历史时保持位置与 Markdown 表格/代码。Chromium 验收及首包检查见 HANDOVER。

- 2026-12-06：Android 媒体库搜索框新增共享清除控件，保留查询变更路径和焦点。free 497 项、full 800 项单测和双风味 Lint 通过。本轮不发 APK。

- 2026-12-05：修 Agent 自带密钥的 **SSRF**。用户填的 `base_url` 会被服务端拿去发请求（`GET {base}/models`、`POST {base}/chat/completions`），原来只校验 https，`https://127.0.0.1/v1`、`https://10.0.0.8/v1`、`https://169.254.169.254/…`（云元数据）都能存进去。新增 `server/getmedia/netguard.py`：保存时挡 IP 字面量（回环 / 私网 / 链路本地 / CGNAT / 组播 / 保留）、内部主机名（`localhost`、`*.internal`、`*.local`…）与单标签主机名；域名还要解析一遍，**任何一条** A/AAAA 落进危险段就拒；`fetch_models` 与 `ModelBrain._post` 在**每次请求前**再查一次（挡 DNS 重绑定，httpx 默认不跟随重定向，302 也导不进去）。判据是**显式网段黑名单**而不是 `ip.is_global`——线上出网走 mihomo TUN + fake-IP，域名一律解析成 `198.18.0.x`，`is_global` 会把 DeepSeek / 火山 / 百炼全误杀（已实测 8 个平台）。测试：pytest **985 passed / 60 skipped**（新增 `test_netguard.py` 54 例 + `test_agent_keys.py` 4 例）。

- 2026-12-03：Agent 页三处修正（纯前端，提交在重排之后）。**额度文案**：管理员那一格显示的是**参数本身**——「完整版每日 50 次」（就是 `llm_daily_cap`，旁边「修改」改的也是它），**不显示自己的用量**（管理员本来不限次，说"今日用了几次"只会让人以为有额度）；普通完整版才是「今日 N / cap」，自有密钥是「自有密钥 · 不计次」。之前一律显示 `calls_today / daily_cap`，管理员看到「今日 2 / 50」，是把完整版的上限参数当成了自己的分母（管理员 `limit.cap` 恒为 0）。**快捷键改成 Enter 直接发送**，Shift / ⌘ / Ctrl + Enter 换行——注意 ⌘/Ctrl + Enter 在 Chromium 里不会触发 textarea 的默认换行（macOS 上 Cmd 是系统修饰键），必须页面自己插；输入法组合中的回车不发送。占位去掉「（不要粘贴 Cookie 或令牌）」，只留「说一句你要什么…」。

- 2026-12-03：**Agent 页重排**（纯前端，接口/服务端/nginx 一律没动）。删掉 4 张统计卡，信息并进标题行（引擎标签 + 额度文案 +「修改」）与新增的引擎条（`密钥：当前来源` / `模型` / `＋ 添加 API Key`）；主区两栏高度按视口算、各自内部滚动，页面不再整页长滚，<1100px 会话栏收进「会话 ▾」抽屉、<640px 引擎条折两行。密钥拆成「添加 API Key」（只添加）与「我的密钥」（第一项是服务器默认密钥，用户密钥卡片带使用中绿标 / 使用 / 刷新 / 手填 / 删除）两个弹窗；模型下拉展示官方名称（`deepseek-flash` → `DeepSeek-V4.1-Flash`）、当前项打勾、>10 项带搜索、没模型时「暂无模型 → 去刷新模型」。本页所有 `window.confirm` 换成 `ConfirmDialog`（新增 `maskClose` / `closeIcon` 透传给 `Modal`，默认值不变），弹窗只有 ✕、取消、Esc 能关。输入区改成圆角容器 + 右下角发送键（自动增高 118→240，`resize:none`），空会话给 3 条可点示例，动作改成默认折叠的「查看这一轮的动作（n）」。偏好记忆整块撤掉（`ownerApi` 的 memories 函数与接口保留）。新增 `pages/agent-host.tsx` 把这一页拆成按需 chunk：首包 gzip 86.0 KB（上限 90），agent chunk 5.8 KB。测试 vitest 401（agent 13 例），Chromium 5 宽度 × 7 状态共 35 张截图，无横向滚动、无整页纵向滚动。

- 2026-12-03：Agent 页交互收尾。密钥弹窗改成**只有右上角的叉能关**（`maskClose={false}`，遮罩点了不消失）；顶部「已添加 N 个」那句删掉，换成一个「已保存的密钥」下拉——选一把就能看平台、首尾掩码、接口地址、模型列表，以及使用 / 刷新模型 / 手填 / 删除。表单四个输入框原来没有 `type="text"`，按属性写的输入框样式选不到，字号退到浏览器默认 13px；现在统一成正文 15px（标签 14px）。对话区删掉「发一句话开始」空状态块、`Ctrl/⌘ + Enter` 提示与 placeholder 里的括号（只剩「发一句话开始」）。页面内所有提示收成同一个 `TipBar`：右侧带关闭按钮，5 秒自动消失；弹窗里的回执用独立状态，显示在弹窗里而不是遮罩背后。平台下拉原来包在 `<label>` 里，点选项时 label 会把点击转发给触发按钮、把刚关掉的菜单又 toggle 开，改成 `<div class="field">` 后选完自动收起。生产 DeepSeek 实测只支持 `deepseek-flash`（V4.1-Flash）与 `deepseek-v4-pro`（V4-Pro），两个都在「切换模型」下拉里。测试：vitest 402、管理台首包 gzip 87.8 KB（上限 90）。

- 2026-12-03：Agent 页支持**用户自带模型密钥**。服务端 `GETMEDIA_LLM_API_KEY` 没配（生产就是这种）时，完整版与管理员都能在页面填自己的 OpenAI 兼容密钥（平台 + Base URL + API Key + 模型），密钥走 `GETMEDIA_CRED_KEY` 保险箱只存密文、接口只回首尾各 4 位（如 `sk-t…1234`）；添加后可自动 `GET /models` 拉列表或手填，选中后按该密钥调用、**不计次**。额度口径：管理员不限次；完整版用服务端密钥时按每日上限（`llm_daily_cap`，新增到 `/v2/admin/limits` 与 `limits.json`，Agent 页上管理员可改，默认 200，0 = 关闭）；自有密钥不计次。新增 schema v31（`agent_api_keys` / `agent_prefs`）、`server/getmedia/agent_keys.py`、`/v2/agent/keys*` 与 `PUT /v2/agent/model`；页面删掉「对话式找作品…」引导语与「当前是规则应答」提示；添加密钥收进弹窗，模型用下拉切换，管理员在「今日调用」卡上点「修改」改完整版上限。生产已用 DeepSeek 配好服务端密钥（火山账户欠费、腾讯可用但未接入）。测试：pytest 927 passed / 60 skipped、vitest 398、管理台首包 gzip 87.4 KB（上限 90）。

- 2026-12-03：管理台格式转换页的保存成功提示增加右侧关闭按钮，并在显示 5 秒后自动收起。直接保存和手动确认保存共用提示规则，确认及文件清理协议沿用。发布和回退记录见本机 `docs/STATUS.local.md`。

- 2026-12-03：管理台「格式转换」上传区标签改为「输出格式：」。`web/owner-app/src/select.tsx` 的多选菜单可按可视空间选择展开方向并在菜单内滚动，由格式转换页启用。页面滚动时菜单保持打开并重新计算可用高度。Chromium 用 390px、1280px 和浅深主题复核向上展开、向下展开后滚动页面两种场景，均能滚到最后一项并选中。管理台发布和回退记录见本机 `docs/STATUS.local.md`。

- 2026-12-03：排查管理台媒体库「播放／下载」无反馈。仅元数据条目必须现取流，平台未返回作品详情时曾有多次取流串行排队后超时。修复在 `web/owner-app/src/pages/library.tsx` 串接取流探测并在条目内显示实际错误，在 `server/getmedia/douyin_media.py` 给排队和解析共用时限。已有服务器文件仍直读。同机对照确认个人授权会话和访客会遇到验证框，配置的默认授权则能为两条样本返回 HTTP 206 并读出媒体。优先通过原授权入口更新个人会话，不默认跨身份重试。发布和回退见本机 `docs/STATUS.local.md`。

- 2026-12-03：管理台「格式转换」前端重做。上传区支持拖入、多次追加、清空及逐个移除文件，按服务端能力限制批次，并用自绘下拉多选共同可用的目标。任务按时间倒序显示，各卡独立展开，完成的任务默认勾选结果，下载后的确认入口位于对应任务内；现有服务端接口和保存确认协议沿用。管理台静态发布流程与回退记录见本机 `docs/STATUS.local.md`。已通过 `web` 下的 `typecheck`、`test`（383 项）、`build:owner`、`size:owner`（首包 gzip 84.6 KB）及泄露扫描。Chromium 在 390px、1280px、浅色和深色下通过布局与模拟接口保存验收。

- 2026-12-02：格式转换（schema v29）支持一次上传多个文件，整批源文件共用目标格式，合计最多 500 MB，混合音视频按共同支持的音频格式转换。单个任务统一从「下载」选择源文件和转换产物，单选保存原文件，多选打包 ZIP。保存确认验证下载凭据后立即清理任务整批文件。旧任务沿用单源文件路径，缓存到期回收规则延续。


- 2026-12-02：管理员和完整版账号在管理台可拖动或用键盘调整侧栏宽度，刷新后保留。新「格式转换」入口位于「AI 视频」下方，服务端 `format_convert.py` 用 FFprobe 校验媒体并以 FFmpeg 串行转换，`format_convert_api.py` 管理每个账号的任务和文件。SQLite v28 新增 `convert_jobs`。文件保存在 `cache_dir/format-convert`，保留期取 `GETMEDIA_CACHE_TTL_SECONDS`，到期停止下载并由分钟清理任务移除。支持直接保存的浏览器在写盘后自动确认，其余浏览器由用户点「确认已保存」。首次确认删除本任务源文件、所有输出及 ZIP。部署需要 FFmpeg、FFprobe 和相应输出编码器。

- 2026-12-02：管理台语音合成的三个模型表使用等高数据行和跨页连续序号。分离模型与预训练底模的下载由 Windows Worker 执行，服务器通过 `tts_actions` 排队并记录实际下载字节。目录 `tools/tts_worker/model-download-catalog.json` 固定公开来源、校验值和必要的辅助文件，下载并校验后再发布至本地模型库。声音模型只列已登记项。当前流程无法提交的 Demucs 目录项保留说明，缺少公开来源的模型不显示下载操作。语音合成的「缓存」指服务端有期限的副本，清理不影响工作机原件。

- 2026-12-01：**失败上报保留期 7 天 + 管理台拆包 + APK 0.1.66**。①上报记录与日志文件统一
  `diagnostics_retention_days`（默认 7，可 `GETMEDIA_DIAGNOSTICS_RETENTION_DAYS` 调），
  `RETENTION_TARGETS` 与 `prune_logs` 同一个 cut，不会出现「有记录点开日志 404」。②管理台把
  `trim.tsx` 拆成动态 chunk（`trim-host.tsx` loader，不用 `preact/compat` 的 lazy+Suspense），
  首包 gzip **89.7 → 83.8 KB**、按需 7.7 KB；`scripts/size.mjs` 改成**只算首包**，按需 chunk 单列。
  ③APK **0.1.66 / vc 67**（free + full）。④`tools/forbidden-heavy.txt` 去掉裸 `v2/diagnostics`
  （免费版现在合法调用写接口，不删 free APK 的 heavy 扫描会红）。vitest **356**、pytest **770**。

- 2026-12-01：**手机端提取失败自动上报 + 服务端按日期落盘**。手机端单条与批量失败都 POST
  `/v2/diagnostics/extractions`（平台、作品号、阶段、归一后的错误码、一行摘要、这次的过程全文），
  没登录不发、失败静默；服务端全文落 `<数据目录>/diagnostics/<日期>/<时间>-<平台>-<作品>-r<上报号>-<随机>.log`
  （同一秒同一作品也不会重名），行里只存相对路径 `log_file`（schema **v27**），写入侧每账号每天 40 条。
  上报从「完整版」放宽到**任何登录账号**（免费版也会提取失败），同步登记 `FREE_ROUTES` 与 nginx 白名单，
  读侧仍是管理员。管理台库维护页每条带日志的上报可展开「查看日志」。剪辑弹窗加
  `.trim-body > p { margin: 0 }` 去掉假空行（原来 15+10+15=40px）。vitest **356**、pytest **769**；APK 未打。

- 2026-12-01：**库维护页瘦身**（只换管理台静态产物）。去掉标题下那句页面说明；存放方式表不再列
  「元数据」那一行（无文件、占 0 B）；「清理」下的说明按用户给的文案精简（去掉「只有完整版与管理员
  会用到」和 `getmedia-ai-gc.timer` 的解释）。产物 `index-B2BF4YII.js` / `style-CekijmqC.css`
  （gzip 89.5 KB）；vitest **354**。

- 2026-12-01：**剪辑覆盖时可以「原文件名覆盖」**（只换管理台静态产物）。剪辑默认把名称加成
  「原名（剪辑）」，覆盖原文件会让原条目跟着改名；现在选「覆盖原文件」后名称区右上角多一个同名按钮，
  点一下把所有名称改回原文件名，另存模式下不出现；切换另存 / 覆盖一律回到带「（剪辑）」的名字，
  只有点这个按钮才变原名，手改过的名字切模式不动。名称区标签简化成「逐个改名」。
  产物 `index-DFspUezM.js` / `style-CekijmqC.css`（gzip 89.6 KB，上限 90）；vitest **354**。

- 2026-12-01：**覆盖优先写回源容器 + 播不了的格式加悬停提示**（API + 管理台一起发布，schema 仍 26）。
  覆盖时先找「扩展名 == 源文件容器」的那份写回原条目，没勾源容器才退回第一个同类型——以前源是 mkv、
  勾了 mp4 + mkv 会把条目换成 mp4，现在保持 mkv、mp4 另存成新条目。管理台的格式胶囊在「只勾了浏览器
  播不了的容器（目前只有 `.mkv`）且一个能播的格式都没勾」时，鼠标移上去出现提示，移开消失（纯 CSS 气泡）；
  勾了任意能播的格式就不再提示。产物 `index-B1cbtp1f.js` / `style-YJxjkHxj.css`（gzip 89.4 KB，上限 90）；
  `test_trim.py` 33 条、pytest 764 passed / 56 skipped，vitest **353**。

- 2026-12-01：**剪辑可以一次出多种格式，快捷剪辑改成两个秒数参数**（API + 管理台一起发布，schema 26）。
  用户否掉了第一版快捷剪辑的三个按钮和连点累加，改成两个数值参数：开头剪 x 秒、结尾剪 y 秒，可以为 0
  或小数、上下步进 0.5、填完即生效，然后直接另存或覆盖；按钮全部删掉。「覆盖服务器文件」→「覆盖原文件」、
  「另存为新视频/音频」→「另存为新文件」。新增输出格式多选：剪音频给 `m4a/mp3/flac/wav`，剪视频给
  `mp4/mkv/webm` + 上面四个，默认跟源文件容器一样（`/v2/trim/waveform` 新返回 `format`）。
  `POST /v2/trim` 收 `formats`，schema 26 加 `trim_jobs.results_json`：另存时每份一条条目（多份时第 2 份起
  叫「名称（mp3）」），覆盖时**同类型那份写回原条目、其余另存**（曲库条目勾了却没有同类型格式 → 409
  `no_matching_format`，前端禁用提交并说明）。容器没变的那份复用同一文件，不白跑 ffmpeg。
  格式胶囊上写扩展名的样子（`.mp4` / `.wav`，小写带点，不用大写字母）。产物 `index-CSIV_vuL.js` / `style-D_cVqyu3.css`（gzip 89.2 KB，上限 90，余量 0.8 KB，再涨就按路由拆包）；
  `test_trim.py` 30 例、pytest 762 passed / 56 skipped，vitest **352**。
  部署前用新 release 的 venv 把线上库拷到 `/tmp` 干跑迁移（25 → 26，老数据不受影响），再用 ffmpeg
  生成 6 秒视频冒烟多格式链路。

- 2026-12-01：语音合成的分离、转换支持就绪 MP4，Windows Worker 提取首条音轨后交给 GPU 流程。训练仍收音频或 ZIP。任务按创建时间从新到旧，同秒按新增顺序倒序。API、管理台和 Windows Worker 一起发布。
- 2026-12-01：**剪辑弹窗交互补齐 + 快捷剪辑**（只换管理台静态产物，release 与服务端未动）。
  点时间轴原来只挪红线、画面不动——`onDown` 只在「点在空档里」那条分支 seek 过播放器，点在保留段里
  直接去起拖拽了；改成按下先定位，播放中会从新位置接着放。视频预览一直黑是因为 `preload="metadata"`
  不解帧，改 `auto`。名称输入框的焦点环被 `.trim-titles` 的 `overflow-y: auto` 裁掉（环画在盒子外面），
  留 5px 内边距再负回去。新增「快捷剪辑」：开头、结尾各一个秒数（片头 2 秒、片尾 3 秒可以不一样），剪掉开头 / 结尾 / 两头，作用在保留段首尾、连点累加。
  产物 `index-C9upAM9y.js` / `style-C7OreNXv.css`（gzip 87.8 KB，上限 90）；vitest **342**。

- 2026-12-01：**剪辑弹窗照手机端重排 + 单个提取的操作列不再被裁**（只换管理台静态产物，release 与服务端未动）。
  弹窗改成手机端 `AudioEditScreen` 那种一块一块的版式：视频画面（同一条 `<video>` 兼作试听）→ 时间轴卡片
  （缩小/放大 + 视窗范围）→ 当前位置淡蓝条 → 播放原文件/播放保留片段/暂停 → 片段卡片 → 起终点输入 +
  应用时间/当前位置为起点终点 → 添加一段 + 最终时长 → 保存卡片 → 通栏「开始剪辑」；宽度 920→760。
  `Modal` 新增 `subtitle` / `maskClose` / `closeIcon`，剪辑弹窗**只有右上角的叉能关**（点遮罩不再关闭，
  Esc 仍等于手机端返回键）。单个提取的「剪辑」被裁是列宽不够 + `.box` 的 `overflow: clip` 静默裁掉：
  操作列 92→124、其余列各让几像素（合计仍 1028），宽屏吸顶断点 1272→1280。
  产物 `index-BI-S4g3H.js` / `style-C78TVI7W.css`（gzip 87.1 KB，上限 88）；vitest **337**。

- 2026-12-01：批量提取和定时任务将置顶作品额外选取。预览与任务条目单列置顶分组，普通条目分页和序号不受影响。右键复制菜单锚定点击行，定时任务移除过时文案。API 与管理台一并发布，SQLite schema 25。

- 2026-12-01：批量提取的预览改用标题表格，5/10/20 条分页并保留至手动关闭。支持独立展开多项任务、滚动长标题、右键复制和明显的条目边框。仅元数据任务按已登记条目显示进度，缓存与长期存储仍按实际下载数。

- 2026-11-30：**网页端剪辑**上线（服务端 + 管理台，APK 未动）。媒体库 / 单个提取 / 批量提取三处都能剪
  音频与视频：多段拼接、另存为新条目或覆盖服务器文件（仅元数据的条目只能另存，覆盖返回 409
  `overwrite_needs_file`）、视频默认关键帧快速切也可选精确重编码、音频一律重编码 AAC、批量按类型
  一套段应用到每个文件且逐个改名。服务端新增 `server/getmedia/trim.py`（纯 ffmpeg）与
  `trim_api.py`（`POST /v2/trim`、`GET /v2/trim`、`GET /v2/trim/{id}`、`POST /v2/trim/{id}/cancel`、
  `GET /v2/trim/waveform`、`GET /v2/trim/thumbs`，owner 及以上），schema **25** 新增 `trim_jobs`；
  剪辑只读写文件、**不动配额**，临时目录任务结束即清。前端新增 `owner-app/src/trim.tsx`（画布时间轴、
  段列表、试听、按文件进度）。测试：`test_trim.py` 24 例、`trim.test.tsx` 10 例，pytest **746 passed /
  56 skipped**、vitest **334**；管理台 gzip 84.4 KB，`scripts/size.mjs` 的 owner 上限 80 → 88 KB。
  生产 release `20261130-main-6`（线上 schema 25；`main-4`/`main-5` 是同日的中间版本），管理台 `index-CiJAIUgg.js` / `style-BpSs94F8.css`；
  部署后冒烟发现快速模式（`-c copy`）会把每段拉长到「前一个关键帧 → 请求终点」（请求 4 秒切出 10 秒），
  已改成先把切点吸附到关键帧（起点退到前一个；最后一段终点推到后一个，中间段终点收到前一个），
  「其实没剪成」时回 409 `need_precise` 让用户勾精确，
  并去掉会把开头推出空白的 `-avoid_negative_ts make_zero`，时长改为量出来的真实值；
  回退：`current` 指回 `20261130-main-3` + 重启 `getmedia-api`（旧代码不认 `trim_jobs`，留着无害）。

- 2026-11-30：语音合成空文件区域支持点击或键盘打开素材选择器，展开卡片使用四边加粗描边。Chromium 验证了两个选择入口、WAV 上传和桌面及窄屏边框。

- 2026-11-30：语音合成任务管理页布局与交互改版。管理台独立发布和回退方式见 [交接说明](docs/HANDOVER.md) 与本机发布记录。

- 2026-11-30：Codex 直接将 `main@a8fbdfa` 发布到生产 `20261130-main-3`。API、TTS transport、管理台静态产物及 Windows Worker 新心跳均已核验，SQLite schema 24。回退记录见本机 `docs/STATUS.local.md`。

- 2026-11-30：TTS 任务名校验、ASCII 目录和管理台整理合入 `main`。Codex 基于 GitHub 最新主干合并并验证。

- 2026-11-30：**0.1.65 的服务端改动补部署**——release `20261130-main-2`（源提交 `09492f0`，上一版
  `20261130-main-1` / `5bd75e1`）。补的是 0.1.64 + 0.1.65 两笔未上线的服务端代码：批量产物
  `POST /v2/creators/jobs/{id}/items/{video_id}/restore`（含 `restore_reserve()` 配额余量判断）与
  备份去重（schema **24**：`metadata_backups.content_hash` + 索引，老行上传时懒补齐）。
  部署前库快照在服务器 `/root/gmdb-pre-20261130-0355.db`（schema 23 / 41 tracks / 2 backups，integrity ok）；
  切换后 API 健康、`/v2/config` 200、schema 24、匿名 `restore` 回 401（路由已注册）、日志无异常。
  回退：`current` 指回 `20261130-main-1` + 重启 `getmedia-api`。

- 2026-11-30：**TTS 合入 main 并部署主干**——`feature/tts-windows-worker` 以 squash merge 并入 `main`，
  生产换成 release `20261130-main-1`（源为 `main` 上的 squash 合并提交，SHA 见发布记录 `DEPLOY-SOURCE`）。
  主库 schema 仍 23；匿名 owner/TTS 路由 404、公开配置 200；Windows Worker 心跳已在生产确认。
  过渡版 `20261130-tts-1`（`a8b0df5`）保留作回退，不再是生产来源。

- 2026-11-30：**TTS 发布生产**——release `20261130-tts-1`，源提交 `a8b0df5`（基于 `b1f70bb`），
  `main` 保持 `b1f70bb`。主库 schema 仍 23；匿名 owner/TTS 路由 404、公开配置 200；
  Windows Worker 心跳与能力清单已在生产确认。回退步骤见 [docs/tts-worker.md](docs/tts-worker.md)。

- 2026-11-29：补「语音合成（TTS）阶段记录」——E2E 训练→下载校验→ACK→登记已通过，网页/后端/边界测试与独立 Chromium 验收
  均核对，生产发布待用户同意。运行与回退见 [docs/tts-worker.md](docs/tts-worker.md)。

- 2026-11-28：**0.1.48 / vc 49 已发布**（tag `v0.1.48`，GitHub Release 只挂免费版，两台手机已装）。
  本版修掉「手机上删本机导入的条目、云端那份没删」（`localIdentity` 补上 `local` 行的队列身份）、
  量词统一用「个」、网页端上传上限 200 MiB → 1 GB、413 改成说人话。基线 full 692 / free 411 / vitest 260（发版时是 691 / 259，之后补了「墓碑删本机文件」与「上限文案写 1 GB」两个用例）。
  本文件重写「当前进度」「已知限制」两节（原内容停在 0.1.11 / 2026-11-01，已过期），
  并订正「owner 是等级」的旧说法——等级是 free/full/admin，owner 只是通道名。

- 2026-11-17：定时倒计时遮挡排序控件的缺陷（三处同源）修复已提交并推送（`15a1481`），工具栏回归 10 项，free/full 单测当轮全过（当前基线 145/165，含导出节点 A 的 16 项）；导出方案按用户 6 点决定修订并确认，节点 A 已交付；`ui-plan.md` 出到 v3；P6 部署材料改到 v4（本地）。未部署、未安装、未退役。

- 2026-11-01：Codex 同步 GitHub wp5a-android-base@0f4dfc3，完成首次本轮 Mac Debug 构建验证，补充 AGENTS/CLAUDE、构建报告和日志，更新 STATUS。没有改业务代码、提交、推送、安装或部署。

## 多端同步 Phase 0

无 schema 改动。Android 拆开剪辑覆盖与另存的同步状态，并保护遭遇墓碑的本机导入文件。管理台、Agent 和服务端用版本前置条件保护媒体写入和剪辑覆盖。手机与服务器的剪辑覆盖保留上一版七天。下一阶段先实现兼容类型键和读路径，设计见 [同步审查与方案](docs/multi-device-sync-review.md)。本阶段管理台需要匹配的服务端版本。

Phase 0 审阅补充了上线兼容矩阵、回滚、旧版手机墓碑保护方案、冲突交互和保留容量，以及 Phase 1 迁移门槛。双 Android 会话、网页失败显示和移动端保留本机文件的复现测试见 [多端同步审查](docs/multi-device-sync-review.md#phase-0-复现测试位置)。API 上线与 Phase 1 迁移均待批准。
