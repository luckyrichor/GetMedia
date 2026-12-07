# 接口清单（任务一：免费档）

> 此处为服务端内部路径；客户端访问时加基址 `https://<服务器>/getmedia/api`（见 conventions.md）。免费档服务端只有下列接口。新增路由默认归 owner，须显式加入免费白名单。

## GET /health
`200 {"ok": true}`。无需登录。

## GET /v2/config
无需登录。返回：`registration_open`（bool）、`invite_required`（bool）、`maintenance`（`null` 或文案）、`min_version`、`latest`（`version`、`notes`、`apk`：GitHub Release 链接、`sha256`）、`server_time`。内容来自 `GETMEDIA_RELEASE_FILE` / `GETMEDIA_RUNTIME_FILE`，改文件无需重启。

## GET /v2/legal
无需登录。返回 `documents`：`user_agreement`、`privacy_policy`，各含 `version`、`effective_date`、`sha256`、`text`。
同版本号不同哈希的文本拒绝加载（日志 + 告警），继续提供首次加载的版本。

## POST /account/register
2026-12-03 已取消年龄勾选与相关协议表述。

请求：`login_name`、`password`、`invite_code?`、`consent`：`{user_agreement:{version,sha256}, privacy_policy:{version,sha256}}`、`client`。
成功 `201`：`session`（`token`、`expires_at`）、`account`（`id`、`login_name`、`tier`）、`recovery_code`（仅此一次）。
失败：`403 registration_closed`（未开放且无有效邀请码）、`409 name_taken`、`422`、`429`；协议版本或哈希与服务端当前不符 → `409 legal_outdated`（客户端刷新文本后重新展示并重新勾选）。

## POST /account/login
请求：`login_name`、`password`、`client`。成功返回 `session`、`account`、`consent_required`（bool）、`recovery_confirmed`（bool）。失败统一 `401 invalid_credentials`。设备数超限 → `409 device_limit`，返回设备列表供选择后重试（带 `evict_device_id`）。

## POST /account/logout
吊销当前会话。`204`。

## GET /account/me
返回 `id`、`login_name`、`tier`、`tier_expires_at`、`consent_required`、`recovery_confirmed`、`status`。

## POST /account/consent
请求同 `register.consent`。记录版本 + 哈希 + 时间。`204`。

## POST /account/recovery/ack
用户确认已保存恢复码。`204`。客户端未确认不得继续使用。

## GET /account/devices · DELETE /account/devices/{id} · POST /account/devices/revoke-others
App ≤ 5 台、网页 ≤ 3 个。设备项：`id`、`channel`、`device`、`app_version`、`created_at`、`last_used_at`、`current`。

## POST /account/password
`old_password`、`new_password`。成功后吊销其他会话。

## POST /account/recover
`login_name`、`recovery_code`、`new_password`。旧恢复码作废并发新码（响应返回一次）；吊销全部会话；同账号每小时 5 次。

## DELETE /account/me
`password`。停用并吊销会话；7 天后物理删除（含反馈文字与图片）；写删除台账。冻结期内仅管理 CLI 可恢复。提交注销时同时删除该账号的云端曲库清单备份。

## GET /account/metadata-backups · POST /account/metadata-backups
曲库清单备份（元数据快照），免费账号可用，需登录。
`GET`：列表，不含备份内容。返回 `backups`（各含 `id`、`bytes`、`counts`、`app_version`、`device`、`created_at`）、`total_bytes`、`keep`（普通轮转份数，当前 3，每个有效 Android 会话的最新一份另行保留）。
`POST`：请求体是 `application/gzip` 的 JSON 快照（`v=1`），响应 `201`：`id`、`created_at`、`pruned`（本次被挤掉的旧备份 id 列表）。`Content-Type` 不是 `application/gzip` → `415`；内容不合法 → `422 backup_invalid`；超过体积或条数上限 → `413 backup_too_large`；同一账号所有设备共用 10 秒上传间隔，手动与自动同规则；提前上传返回 `429`（带 `Retry-After`；格式校验失败与被限频的请求都不延长间隔）。`X-GetMedia-App`、`X-GetMedia-Device` 两个可选头用于列表页显示。

## GET /account/metadata-backups/{id} · DELETE /account/metadata-backups/{id} · DELETE /account/metadata-backups
`GET` 返回 `application/gzip` 原始字节，响应头 `X-Backup-Sha256` 供客户端校验完整性。
`DELETE /{id}` 返回 `{"deleted":1}`；备份不存在或不属于本账号 → `404 backup_not_found`。
`DELETE`（不带 id）删除本账号全部备份，返回 `{"deleted":n}`。备份严格按账号隔离。

## POST /v2/heartbeat
`client`。每端每天最多记一次，多余的静默成功。`204`。

## POST /v2/feedback
`multipart/form-data`：`text`（必填，≤ 2000 字）、`category`、`contact?`（≤ 200，只进正文）、`diagnostics?`（JSON，白名单字段）、`idempotency_key`、`images`（≤ 3 张，每张 ≤ 5 MB，合计 ≤ 12 MB；只收 JPEG/PNG/WebP，服务端重新编码并清除元数据）。
先落库，再异步发信；发信失败不影响响应。返回 `201 {"id": "<uuid>"}`；相同 `idempotency_key`（8–64 位字母数字/_/-，按账号隔离）返回同一结果，不重复入库、不计限流。限流：每账号每天 5 条、每 IP 每天 10 条、同账号间隔 ≥30 秒 → `429`；图片不合规 → `422 bad_image`；数量/大小超限 → `413 too_large`；图片总量达 2 GB → `507 storage_full`（可不带图重试）。`category`：bug/suggestion/account/other。
诊断白名单：`app_version`、`os`、`device`、`channel`、`network_type`、`locale`、`last_error_code`。服务端二次过滤，丢弃含 cookie / token / password / Authorization / 带查询串完整 URL 的内容。

## 多端同步 Phase 0 条件写

- `PATCH /v2/tracks/{id}`、`DELETE /v2/tracks/{id}` 和 `DELETE /v2/tracks/{id}/file` 支持查询参数 `expected_seq`，取自条目读取响应的 `updated_seq`。过时写入返回 HTTP 412、`track_version_conflict`。Agent 的这三种调用缺参数返回 428。旧网页和旧手机继续兼容原有请求。
- `POST /v2/trim` 覆盖曲库条目时传 `expected_seq`，覆盖创作产物时传 `expected_file_revision`（创作条目的 `file_revision`）。服务端对提交和落盘均检查，异步冲突用任务的 `error_code` 返回。旧请求会在提交时捕获源版本；Agent 覆盖必须显式传版本。另存无需版本参数。
- `PUT /v2/tracks/{id}/file?expected_seq=<seq>` 是显式覆盖。使用 multipart 的 `file`，可附查询参数 `title`、`duration_sec`。保持曲目 ID，新内容归档并返回 SHA-256。旧的 POST 上传入口仍使用首次归档语义。被替换的旧文件保留七天，受存储池预算限制。

## 曲库同步协议 2

- Android 完整版以 `X-GetMedia-Library: 2` 声明能力。同步返回 `typed_sources`、`generation` 和 `reset`。客户端跨页保留世代和水位，世代变化或水位超出当前账号时从零对账。新条目的来源键含 `media_type`，旧数字 ID 不变，`entry_uuid` 与标题和文件名无关。
- 旧 Android 维持旧水位和每来源一个固定别名。访问别名外的类型返回 `409 sync_upgrade_required`。旧 Android 同步里的已删除本机导入条目保留原 ID 并显示为无云文件，避免旧实现删除本机副本。新版读取真实墓碑并由用户选择。
- `meta_rev` 标记标题和整理信息修订。新版同步整理信息可带 `expected_meta_rev`。`content_rev` 只在文件 SHA-256 变化时增长，`content_sha256` 在有效文件被清理后仍用于核对设备副本。存储位置和可用性随 `updated_seq` 更新。缺少已知摘要的历史条目在下一次内容落盘时补齐。
- 播放列表成员可带 `media_type`，更新支持 `expected_seq`。旧客户端保留旧响应形状。如果列表含旧端不可见的新成员，旧端的整体替换会被拒绝。
- `PUT /v2/sync/device-files` 接受已认证 Android 会话报告的 `items: [{track_id,sha256}]`，替换该会话上次报告。账号内 `GET /v2/tracks/{id}/devices` 返回设备名称、核验时间及摘要是否匹配，无本机路径或可直接访问设备文件的地址。
- `GET /v2/tracks/{id}/history` 列出仍有效的旧文件。用 `POST /v2/tracks/{id}/history/{revision}/restore` 带当前 `expected_seq` 恢复，保留曲目身份并生成新内容修订。网页剪辑保存遇到旧基线时，如报告 `recovery_available`，可用 `POST /v2/trim/{job_id}/save-copy` 把产物保存为新条目。文件最长保留七天，并受配额约束。
- `GETMEDIA_TYPED_LIBRARY` 控制能否新建同来源的第二种类型，默认关闭。关闭后兼容 API 仍读取、维护已经产生的双类型条目。

- `POST /v2/tracks/{id}/archive?expected_seq=<seq>` 将仍可读取的缓存文件转为长期存储，保留条目身份和内容摘要。文件未变时不增加内容修订。
- Android 覆盖上传可同时发送 `expected_content_rev`。文件内容已变化会拒绝覆盖；只改标题等元数据时可继续保存文件，并保留最新云端名称。首次上传原件与标题修改可并行。媒体库里的剪辑结果存入归档池。
