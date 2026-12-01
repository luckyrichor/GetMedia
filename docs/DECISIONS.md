# 决定记录

详见 `docs/PLAN.md` §2。此处只追加计划之后的新决定，每条写日期、内容、原因、谁决定。

- 2026-10-31：免费版也必须注册，公开注册；仅上线前自测期间 `registration_open` 保持关闭（用户确认）。
- 2026-10-31：协议热加载按版本+sha256 绑定：同版本不同哈希拒绝加载、记日志、告警（用户确认）。
- 2026-10-31：owner 是账号等级，不是独立应用；完整版为另一安装包 `com.getmedia.app.full`，任务二实现。
- 2026-10-31：公开仓库的文档不写线上现有服务的弱点（用户要求）；PLAN 已删除相关两处。
- 2026-10-31：签名密钥只在用户 Mac + 用户自己的离线加密备份，不放服务器；`setup-release-key.sh` 改为从本机路径复制（用户确认）。
- 2026-10-31：证书到期告警阈值 24 小时，可配置，上线后按实际续期周期再调（用户确认）。
- 2026-10-31：对外不再用 9443，改走现有 443 的 `/getmedia/` 路径前缀；nginx 剥前缀，片段文件 include 进现有 443 块；Cookie 改 `__Secure-` + `Path=/getmedia/`；不需要防火墙规则（用户决定，取代 PLAN v3 的 9443）。
- 2026-10-31：PLAN v4 生效（用户："没有问题就对着这个方案开发"）。取代上面关于路径的条目：接口为 `/getmedia/api/`（网页 `/getmedia/`），Cookie 为 `__Secure-gm_session`、`Path=/getmedia/api/`；错误码用 `legal_outdated`；登录名先 NFKC 与小写再校验 ASCII；WP5 拆 5a/5b；证书续期任务最终由 GetMedia 维护（用户手动交接，见 PLAN §15-8）。
- 2026-10-31（WP4，Agent 实现中的决定，PLAN 已同步为 v4.1）：
  - nginx 去前缀改用带 URI 的 `proxy_pass`，不再用 `rewrite … break`。原因：真实 nginx 功能测试发现 rewrite 阶段早于 limit_req，`$uri` 被改写后 `$gm_auth_key`（按原始路径匹配）永远不匹配，nginx 层对注册/登录/找回的限流静默失效。
  - 免费路径白名单放在 http 级文件的 `map`，键用整串锚定的正则。字面键会进哈希表，键长超过默认 `map_hash_bucket_size`（`nginx -t` 实测报错）；而该指令在 http 级只能设一次，同机其他项目若也设了会让整个 nginx 配置失败，所以不碰全局指令。
  - `limit_req_status`/`limit_conn_status` 只写在 GetMedia 自己的 location 里，不放 http 级，避免改变同机其他项目的限流状态码（测试守护）。
  - `runtime.json` 放 `/var/lib/getmedia/`（`GETMEDIA_RUNTIME_FILE`），不放 root 只读的 `/etc/getmedia/`：管理 CLI 要同目录写临时文件再原子替换。
  - 管理 CLI 增加 `invite-required on|off`（方案 §8 要求邀请码开关可由 CLI 切换，此前缺失）、`alert KIND`（证书续期脚本失败时发告警）、`mail-test`（邮件通道自检，失败只输出异常类别与 SMTP 数字码）。
  - 证书续期脚本按 certbot 编写，**这是假设**（开发环境看不到服务器上现有续期任务）；交接手册第 0–1 步要求先只读确认，若是别的 ACME 客户端只改 `run_acme` 一个函数。
- 2026-11-01（用户决定）：先带入 GetAudio 的 14 张静态 + 3 动图 + 3 视频内置壁纸（`assets/backgrounds`，18 MB），之后由用户安排其他 Agent 替换为有版权的素材；**公开发布前必须完成替换**（版权不明）。
- 2026-11-01（WP5a，按 PLAN §12 执行）：Android 本地库 Room schema 从 1 起，不迁移 GetAudio / GetVideo 旧数据；`TrackEntity.mediaType`（`MediaKind`）5a 只写 `AUDIO`；删除失败上报与全部服务器调用代码；依赖去掉 Retrofit / kotlinx-serialization / WorkManager / DataStore / logging-interceptor（源码零引用）。
- 2026-11-16（用户决定）：公开仓库的去弱点化从 PLAN 扩展到**全部入库文档** —— 接口对照表的"丢弃"理由只写中性说法（旧版历史接口 / 新客户端不调用 / 功能已被新路由覆盖），不描述现网越权与弱点；迁移报告不写真实文件名、可识别的条数与字节，只留方法与结论（数字留在服务器终端）。
- 2026-11-16（用户决定）：owner 入口对**匿名与非 owner 一律 404**，边缘不做任何 `302` 登录跳转；登录统一走公开站 `/getmedia/login`，登录成功后由前端按 `tier` 决定是否进 `/owner/`。
- 2026-11-18（用户要求，记入发布清单）：发给别人的 APK 必须递增 `versionCode`。本次 v1→v2 覆盖安装验证用的两个包都是 `versionCode 1`，只能靠 `adb install -r` 装上；正常覆盖升级时系统会拒绝同号或降号的包。构建命令与版本号约定见 PLAN §15-7。
- 2026-11-27（用户决定，0.1.38）：账号等级从 `free` / `owner` 改为 **`free` / `full`（可有时效，默认 6 个月）/ `admin`（全站唯一、永久）**。迁移 v20 把 owner→full、`luckyrichor`→admin，并加部分唯一索引 `idx_users_one_admin` 兜底。**「owner」此后只作通道名**（`/getmedia/owner/`、`web/owner-app`、`OWNER_SERVER_BASE`），不再表示等级——这条取代 2026-10-31「owner 是账号等级」的说法，接口鉴权统一走 `require_tier(*FULL_TIERS)`。
- 2026-11-28（用户决定，0.1.48）：**计数单位统一用「个」**——不写「首」，也不写「文件」。理由：视频不是「首」，而「个」对音频、视频和混合列表都成立。改动落在 `MediaWording.counted` / `categoryCount` / `deleteOneQuestion` 与界面 10 处文案。
- 2026-11-28（用户决定，0.1.48）：**单文件上传上限 1 GiB，网页端与手机端同口径**（网页端原来自行挡 200 MiB，手机端无检查）。这个上限与归档池绑在一起：单个文件不能比整个池子大，现池 5 GiB。**要再往上提必须同时扩 `archive_quota_bytes`**，只改 nginx `client_max_body_size` 会把错误从 413 变成 `quota_exceeded` 409。
- 2026-11-29（用户要求，0.1.49）：**本机媒体库按账号隔离**——用户原话是"切账号时每个账号建一个单独的文件夹，存放专属于该账号的内容和文件"，并允许用更好的方式。最终做的是三层一起隔离，只分目录不够：①认证/数据层所有读入口加 `accountKey IS :account`；②**行 id 拌进账号**（`LocalIds.localId(account, …)`），否则两个账号的同一作品会撞主键、后插入的那条被 `insertIgnore` 静默丢掉；③文件落 `filesDir/accounts/a_<账号>/audio|video`。存量数据由幂等迁移 `AccountScopeMigration` 处理：**先认领**（`accountKey IS NULL` 的行归当前登录账号）、再重算 id、最后搬文件。**认领规则是这套方案唯一的取舍**：老行没有任何账号痕迹，所以"升级时登录的是哪个账号，历史行就归谁"；换账号前先升级完就不会错。播放列表本身仍全设备共用，只过滤成员（`itemsVisible`，`LEFT JOIN` 保留"行真的不存在"的占位、只隐藏"属于别人"的）。
- 2026-11-29（用户要求，0.1.49）：**会立即生效的账号操作一律先弹确认窗**——退出登录、注销账号、让其他设备全部退出、让某一台设备单独退出。注销原本就有"输密码 + 确认注销"两层，保持不变；其余三处补 `ConfirmAsk`。同批界面决定：版本号并进「检查更新」行（不再单列）、「本机存储」改成行内展示（`SettingRow` 的 `onClick` 允许为空 = 纯展示行）、两个提取页加「文件命名」框且**文件一生成就清空名字**。
- 2026-12-01（用户要求）：**概览页那 5 项运行上限改成网页可改**——媒体缓存时间、媒体缓存上限、媒体存储上限、最近 N 条上限、提取起点上限，只有 `admin` 且 `login_name=luckyrichor` 能改（与语音合成同一条规则）。保存后服务端**先落 `limits.json`、再就地改共享的 `Settings` 实例**，配额/缓存时长/批量上限在下一个请求就按新值算，不需要重启，重启后也仍然是网页改过的值。要点：①`limits.json` 与 `runtime.json` **分开**——后者由管理 CLI 原子改写、只认自己那三个键，混在一起会被 CLI 顺手抹掉；②文件只存改过的项，没写的仍按 `GETMEDIA_*` 环境变量算，删文件即回到环境变量；③允许区间只在服务端定义（`limits.SPECS`），网页从 `GET /v2/admin/limits` 取，避免两边各写一套；④`GETMEDIA_CREATOR_MAX_ITEMS` 的环境上限从 50 放宽到 200、并补上此前只读不生效的 `GETMEDIA_CREATOR_MAX_START`（1–2000），与网页可改范围对齐。
