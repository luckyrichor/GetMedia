# 语音合成与 Windows Worker

GetMedia 管理台的「语音合成」页供 `luckyrichor` 管理员使用。Windows Worker 处理人声分离、声音转换与 Applio 训练。任务可以独立发起，也可以使用同一任务中已有的产出继续处理。

## 架构

- 浏览器经现有 GetMedia 登录访问 `/getmedia/owner/tts`。Nginx 在发送页面前调用应用的权限探针。所有浏览器 API 复用后端的管理员校验，并核对登录名。
- GetMedia 保留任务索引、队列和可回收的文件暂存。Windows Worker 经 Tailscale 主动连接独立的 Worker HTTP 入口。监听地址绑定 TX 的 Tailscale IP，同时校验 Windows 节点 IP 和独立 Token。Tailscale 提供传输加密。
- Windows 每次只处理一个动作。文件、任务清单、作业清单和完整日志留在任务目录。网页轮询服务器状态，关闭浏览器后作业继续。
- 上传在 Windows 校验长度和 SHA-256 后才能作为作业输入。下载由页面完成校验并确认保存，随后向服务器确认；未确认的服务器暂存到期回收。Windows 上的原件和产物可以重新获取。

### 任务目录命名与旧目录

- 新建任务目录固定为 `tasks\task-<task uuid>`，目录名只含 ASCII，显示名只写在 `task.json` 里。改显示名不会移动目录，也不会改任何相对文件引用。
- 旧版本已经建好的 `<显示名slug>-<uuid>` 目录继续有效：Worker 按目录名末尾的 `-<uuid>` 查找，`task.json`、`input/` 与 `jobs/<job>/output/` 的相对路径都保持不变；同一个 UUID 不会另建 `task-<uuid>` 把文件拆成两处。
- 旧任务目录仍可按任务 ID 后缀查找。现网已将 9 个中文目录同盘改名为 ASCII，清单、文件相对路径和目录权限保持原值。操作与回退清单见 Windows 进展记录。

## 安装与配置

### Windows

需要 NVIDIA 驱动、`E:\TTS` 内自带 Python 环境的 Applio、`audio-separator`、FFmpeg，以及同目录下的模型副本。仅初次准备副本时访问原安装目录。运行时的缓存、临时文件、配置、模型与任务均放在 `E:\TTS` 内。

- 分离模型与配套元数据放入 `models\separation\MDX_Net_Models` 或 `models\separation\VR_Models`。
- 声音模型按模型建目录，放 `models\voice\<ID>\model.pth` 及可选的 `model.index`。Train 作业输出需在网页选择「登记」才能进入这个库。
- 把 `tools/tts_worker` 放到 `E:\TTS\worker\tts_worker`。在 `E:\TTS\worker\worker.env` 设置 `GETMEDIA_TTS_SERVER`（TX 的私有 HTTP 地址，含端口）和 `GETMEDIA_TTS_TOKEN`（与服务端一致）。可设 `GETMEDIA_TTS_CPU_CORES`、`GETMEDIA_TTS_GPU`、`GETMEDIA_TTS_PYTHON`、`GETMEDIA_TTS_APPLIO_CORE` 和 `GETMEDIA_TTS_FFMPEG`。工具和模型路径都须位于 TTS 根目录内。仅 Windows 登录用户和 SYSTEM 读取配置。
- 用 `powershell -NoProfile -File E:\TTS\worker\tts_worker\install-worker.ps1` 安装并启动单条 S4U 开机任务 `GetMedia-TTS-Worker`。更新后停止任务并重新运行安装脚本加 `-Replace`。日常日志为 `E:\TTS\run\worker.log`，作业日志随作业保留。手动测试可用同目录的 `start-worker.ps1`。

#### 目录覆盖

上面这些子目录默认固定在 TTS 根目录下。如需把它们放到根目录里的其他位置，在 `worker.env` 中设置下表变量；不设置时保持原布局不变。

| 变量 | 默认值 |
|---|---|
| `GETMEDIA_TTS_TASKS_DIR` | `E:\TTS\tasks` |
| `GETMEDIA_TTS_MODELS_DIR` | `E:\TTS\models` |
| `GETMEDIA_TTS_RUN_DIR` | `E:\TTS\run` |
| `GETMEDIA_TTS_WORK_DIR` | `E:\TTS\work` |
| `GETMEDIA_TTS_TEMP_DIR` | `<work>\temp` |
| `GETMEDIA_TTS_CACHE_DIR` | `<work>\cache` |

可用 `GETMEDIA_TTS_MIN_FREE_MB` 设置工作机低磁盘空间阈值，默认 2048 MiB。

- 相对路径按 TTS 根目录展开，例如 `GETMEDIA_TTS_TASKS_DIR=data\tasks` 即 `E:\TTS\data\tasks`；也可写同盘符的绝对路径。
- 所有覆盖值都必须位于 `GETMEDIA_TTS_ROOT` 之下，不能等于根目录本身，也不能跨盘符。越界、符号链接或 Windows 重解析点（含 junction）会在启动建目录之前报配置错误，Worker 直接退出，不会先创建一半目录。
- `tasks` 与 `models` 不得彼此相等、互相包含，也不得与 `run`、`work`、`temp`、`cache`、`imports`、`logs` 相等或嵌套。任务目录由 Worker 写入，模型库只允许「登记」写入，两者必须隔离；`work` 内的 `temp`、`cache`、`imports` 属正常布局，仍然允许。
- 目标路径已存在但实际是文件（例如误建了同名文件）时，同样在创建任何目录之前报配置错误。
- 空白值视为未设置。未单独覆盖的 `work` 子目录（`temp`、`imports`、`cache`）跟随新的 `work` 位置。
- 只改配置不会搬移已有文件。切换目录前先停止 Worker，再把原目录内容移到新位置；`tasks`、`models` 与 `run` 里的锁和日志路径都会随配置变化。

### TX

配置模板见 `deploy/env/getmedia-tts.env.example`。生成独立随机 Token，同步到 Windows 的本地配置文件。只给两个服务的账户读写 TTS 数据目录。Nginx 的新增页面片段和 systemd 配置见 `deploy/nginx` 与 `deploy/systemd`。

- `GETMEDIA_TTS_DIR` 下保存 `tts.sqlite3` 和 `staging/`。默认单文件 100 MiB、暂存共 1 GiB、回传副本保留 86400 秒。用 `GETMEDIA_TTS_MAX_FILE_MB`、`GETMEDIA_TTS_STAGING_MB` 和 `GETMEDIA_TTS_RETENTION_SECONDS` 调整。
- `GETMEDIA_TTS_BIND_HOST`、`GETMEDIA_TTS_BIND_PORT` 决定私有监听，`GETMEDIA_TTS_WORKER_HOSTS` 固定允许的 Windows Tailscale 地址。应用直接校验连接来源和 `GETMEDIA_TTS_WORKER_TOKEN`，Uvicorn 禁用转发头。浏览器与 Worker 使用同一个 TTS 索引。

上线前快照 GetMedia 数据库、备份现有管理台静态文件和 Nginx 片段，并保留旧 release。构建管理台 `npm run build:owner`，按现有发布流程切换 API release，再启动独立的 TTS Worker 监听单元。先检查 GetMedia API 健康，再用 `nginx -t` 验证新增配置并平滑加载。检查匿名页面返回 404 和 Worker 在线。

## 日常操作

在管理台打开「语音合成」，新建命名任务并上传一个或多个文件。文件显示就绪后选择分离、转换或训练。训练数据可以是多个音频或 ZIP；训练输出可以下载，也可以登记为可选声音模型。取消会终止当前作业；Worker 重启后，中断的 GPU 作业由用户自行选择是否重新发起。

新建任务名使用前后端同一套白名单：允许各语种文字、数字、组合记号、ASCII 空格、连字符、下划线和常见中点，最多 120 个字符；控制符、代码样式符号、路径符号、其他空白和只有符号的名字会被拒绝。显示名按输入原样保存，不做裁剪或替换；旧任务名不受这条新建规则影响。

分离音轨、转换音色可选一个就绪的音频或带音轨的 MP4。Worker 在 Windows 用配置好的 FFmpeg 提取 MP4 的第一条音轨为临时 WAV，保留原件，作业结束后移除临时 WAV。没有音轨的 MP4 会提示更换素材。训练使用音频或 ZIP。任务列表按创建时间从新到旧，同一秒里后建的排在前面。

人声分离默认 WAV，并可选单轨。声音转换默认 `rmvpe`、变调 0、索引权重 0.75、保护系数 0.5。训练默认 40 kHz、20 轮、batch 2、每 5 轮保存一次、HiFi-GAN 底模，开启省显存的 checkpointing。短样本用于验收流程，正式训练素材由使用者挑选。训练的中间数据、检查点和最终导出均保存在该作业目录。

若某次浏览器下载中断，请保留暂存并重试。暂存到期或已确认清除时，使用「重新获取」。显存同时被桌面应用占用时，先查看工作机的显存状态。没有返回百分比的阶段以阶段和滚动日志显示。

## 恢复与移除

Windows 的 `task.json`、`jobs/<ID>/job.json` 与原始文件是恢复来源。服务器索引丢失时，备份损坏索引，重新启动 Worker 上报当前 Windows 清单，再检查页面的任务、作业和文件。暂存内容可以按需重新获取。

完全移除 Windows 功能时，运行 `powershell -NoProfile -File E:\TTS\worker\tts_worker\install-worker.ps1 -Remove`，确认任务和进程已停止，再按需要备份并清理 `E:\TTS`。TX 侧停用 TTS 传输和 API 环境覆盖，恢复旧 release、旧 owner 产物及旧 Nginx 片段，再做 API、网页与 Nginx 健康检查。最后按需归档或清理 TTS 独立索引和暂存。上线和现场回退信息记录在 Windows 的进展文件。

## 目标流水线运行与恢复

- 管理台语音合成页支持训练声音模型、用已有模型翻唱、训练并翻唱、只处理人声，以及按固定顺序选择步骤的自定义流程。训练并翻唱使用项目中明确选定的歌曲，登记的本次模型自动接入转换。
- 项目文件和运行记录以工作机为准。上传后先校验大小和 SHA-256。项目文件在 `tasks/<项目>/input/` 与 `jobs/<作业>/output/` 下，`task.json`、`job.json` 和 `runs/<运行>.json` 保留清单、结果和人工决定。服务器索引用于调度与查询，工作机重新登记时可补齐索引，原有运行中的步骤按中断恢复。归档只影响列表可见性。
- 等待质检、对比或试听的运行释放工作机，由管理员继续或跳过。切片排除只改变训练输入。训练作业保留各保存点的 G/D 与推理权重，索引、切片、事件日志同样在工作机保存。只有二次确认后，先复制登记并验证权重与索引，再清理所列的其他检查点。跳过对比会登记最后一个完整保存点，保留所有检查点。
- 内置底模位于 `applio/rvc/models/pretraineds/`。HiFi-GAN f0 有 32、40、48 kHz。RefineGAN 有 24、32 kHz，训练 CLI 可选择 32 kHz 的配对，24 kHz 只在库存列出。自定义模型使用 E 盘内白名单登记与扫描。配对文件缺失时可在提交前看到缺件。
- 8 GB 显存参照使用 40 kHz、HiFi-GAN、RMVPE 和 34.84 秒有效人声。batch 2 与 4 的实测整卡峰值分别为 5743 与 5448 MiB，首轮约 8 分钟，包含冷启动。默认 batch 2，普通素材的耗时和显存峰值须按实际长度、采样率及模型复测。完整训练状态常大于 100 MiB，工作机上报其元数据和真实字节数，下载仍受服务器暂存配置限制。
- Windows Worker 仍需现有 NVIDIA 驱动和 CUDA 运行库、Tailscale 私有连通，以及 Windows 任务计划与进程树控制。Applio、Python 环境、Torch/FAISS、audio-separator、FFmpeg 和业务缓存均在 `E:\TTS` 内。部署验收使用现有 SSH 别名，Worker 正常运行只发起出站连接。

## 更新、回退与彻底移除

1. 更新前确认 Windows Worker 无活跃 GPU 作业，服务器 TTS 作业及动作队列为空。备份服务器 TTS SQLite（用 SQLite 的 backup API）、管理台静态文件、服务器 TTS 源文件及工作机 Worker 包。发布记录保存实际源提交与回退入口。
2. 上传新 Worker 包到 `E:\TTS` 内独立目录。只暂停已有的 `GetMedia-TTS-Worker`，替换 Worker 包后恢复原计划任务。保留原任务与配置、模型、任务目录。
3. 将服务器 TTS 模块放入独立 release 并切换 `/opt/getmedia/current`。重新启动加载该模块的 GetMedia API 和 TTS 传输，管理台资源先增量上传再交换入口 HTML。验证 Worker 心跳、原有页面与公开 API、TTS 鉴权以及旧数据。附在发布记录的回退入口会恢复原 release、原入口和原 Worker 包。生产新增的任务文件始终保留。
4. 完全移除前先备份或导出所需成果。Windows 用一条命令撤销启动项及进程：

   ```powershell
   powershell -NoProfile -File E:\TTS\worker\tts_worker\install-worker.ps1 -Remove
   ```

   确认 `GetMedia-TTS-Worker` 已不存在后，可按需要移除 `E:\TTS`。原 UVR5 / Applio 安装不受影响。
5. 服务器管理员按 `deploy/rollback-tts.sh` 或实际发布的回退记录关闭 TTS 传输、去除 TTS API 环境覆盖，恢复对应的 owner 与边缘配置。验证公开和管理台已有功能后，可归档独立的 TTS SQLite 与暂存目录。主库与其他应用资料继续使用原位置。
