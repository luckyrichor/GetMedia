# GetMedia 多端同步源码审查与待确认设计

审查基线为 `main@bd20196`。本阶段是静态代码审查。矩阵描述能从实现推导的行为，具体时序尚需用隔离 DB、两个浏览器与两个模拟客户端复现。A 是仅元数据，B 是服务器缓存，C 是平台媒体长期归档，D 是本机导入内容的云端归档。C 和 D 在服务端都使用 `storage=archive`，D 另外通过 `platform=local` 区别来源。严重度按后果分为高（内容、身份或用户修改可能丢失）、中（暂时失配或恢复不完整）、低（边界和使用体验）。

## 场景与现状

| 场景 | 当前行为与源码 | 是否有问题及严重度 |
| --- | --- | --- |
| 两台手机同时改同一标题 | `LibraryTitlePush.push` 保存草稿基线，读取服务器明细后用 `If-Match` 写 `MediaStore.patch_title_for_sync`。其他端已经写成同名时认领结果，版本变化且标题不同则采用云端值并提示。任意曲目 seq 变化都可能让标题草稿产生冲突。 | **低到中**。有并发保护。收藏等不相关修改也会触发冲突提示，草稿不作为可重试候选保留。 |
| 手机改名与网页改名，两个浏览器改名或删除，Agent 参与 | 网页 `ownerApi.renameTrack/deleteTrack` 和 Agent `library_track_patch/delete` 调普通 `/v2/tracks/{id}`；`MediaStore.patch/delete` 未比较观察到的版本。若手机后提交，它的草稿可检测冲突；若网页后来提交，网页可直接覆盖手机或另一浏览器的写入。 | **高**。保护不对称，过期页面也可以覆盖或删除。 |
| 第二个浏览器一直开着媒体库 | `LibraryPage.load` 在挂载时读取云端、同页主动刷新或部分操作后重读。`swr.ts` 的内存和 sessionStorage 会先呈旧值；该页面缺少定时或重新聚焦时的刷新机制。 | **中**。缓存不会永久阻止重读，但长开页面没有自动收敛保证。 |
| 网页剪辑覆盖，另一台手机已下载 | `trim_api._replace_track_file` 保持曲目 id，保存新文件指针、摘要和 seq，标题另写。手机 `LibrarySyncEngine.mergeServer` 保留原有文件路径和本机文件摘要。/v2/sync 的曲目摘要不带文件校验和或内容版本。 | **高**。手机会继续播放旧文件，可能同时显示从云端拉到的新时长或标题。对原样同名的覆盖也是如此。 |
| 同时运行两个网页覆盖任务，或覆盖与删文件交错 | `create_trim/_run_job` 可重读来源，但不记录任务开始时的期望内容版本。最终 `_replace_track_file` 未传 `attach_file` 已有的可选 `expected_seq`，文件绑定和改名分开，旧文件清理独立。批量条目 `_save_overwrite_creator` 同样整体写回文件映射。 | **高**。较旧结果可能晚完成而覆盖新内容，并可能留下部分结果、失去中间结果或留下孤儿文件。 |
| 手机剪辑覆盖已归档原件或平台媒体 | `TrackRepository.saveEdit(overwrite=true)` 保持 id、重新算本地哈希，复制旧 `serverId/serverSeq/archiveState`，只调用清单备份通知，未排内容覆盖上传。即使以后重新走原件上传，`LocalArchiveBackup.pending` 只认待上传，而 `MediaStore.save_upload` 已有归档就返回旧记录。平台媒体本身也没有该上传路径。 | **高，线索 a、b 确认**。同一曲目在源手机和其他端长期对应不同文件。问题在客户端排队和服务端重复上传语义两处。 |
| 手机另存为，同名或改名，有或无原曲目墓碑 | `saveEdit(overwrite=false)` 生成新 Room id 和 `edit-UUID`，名称不会参与判重；但它从原行 `copy`，仍可继承 `serverId`、同步状态、草稿和归档标记。带绑定的副本被 `LibraryUploader.eligible` 跳过，无绑定的平台剪辑还会继承原链接，服务端即使有记录也无法从原链接重建剪辑字节。旧作品墓碑一般不撞新 `edit-UUID`，错误继承的绑定依然会让客户端按旧行操作。 | **高，线索 c 部分确认**。问题是新副本的云端身份和可恢复性，非同名误判；必须拆除继承字段。 |
| 网页另存为，同名或改名 | `trim_api._store_track/_save_copy` 为每个产物创建新的 `platform=local`、随机作品键。同名不并入原曲目，正常不会撞原墓碑。多输出任务逐份落地。 | **主体正确，中**。部分输出失败或重跑时缺少整批提交与幂等键，可能出现部分成功或同意图重复提交。 |
| A→B/C，B/C→A（过期、淘汰、网页只删文件） | `media_api` 先 `MediaStore.upsert`，下载后再 `attach_file`；`_drop_one/prune_cache/remove_file` 清文件并改为 metadata，推进 seq。网页播放取当前文件或由原链接重新取流。`file_for` 还会检查实际落盘和期限。手机本机仍可保留旧文件，无文件时按来源和服务器能力尝试下载。 | **高**。新提取会先重写同作品的名称、类型和存放状态，下载失败会出现阶段不一致，且同 URL 取回的原始作品不保证是被删掉的已剪辑版本。缓存过期但 GC 尚未处理时，展示和读取也可能短暂不一致。 |
| A→D（手机后补上传）、D→A（只删文件/清理） | `LocalArchiveBackup` 拿到绑定后只传 `platform=local` 原件。清掉文件后行还在；若没有原链接或其他副本，`GET /v2/media/{id}` 无法回源。手机以前上传成功的记录会按 storage 标作淘汰，已有文件仍在。 | **高**。丢了最后一份原件后仅保留元数据，不能按平台媒体方式恢复。对 D 支持保护、找回和明确状态很重要。 |
| 删除后重新导入相同文件 | 手机 `importId` 用账号、类型、哈希做本地防重，云端作品键单独使用随机 `loc_…`。网页 `localId` 也为导入生成新键。旧条目墓碑不会撞上新作品键。App 通过“目标文件是否已存在且长度匹配”短路本次导入；另一台手机或浏览器独立导入同字节没有账号级指纹合并。 | **中**。重新导入是新条目，有利于保留墓碑；同一文件在多设备主动导入会形成多个独立条目。若旧文件有残留，本地短路可能与 Room 里的条目真实状态不同。 |
| 反复提取同作品，不同类型或格式 | 服务端 `tracks` 唯一键是账号、平台、作品、分 P，不含 `media_type`。`MediaStore.upsert` 可更新同键记录的类型、标题与存放状态；`create_metadata` 则已存在直接返回，遇墓碑 409。Android 规范恢复键区分音视频，但普通本地主键通常仍是账号加平台作品和分 P。 | **高**。同作品音频和视频能否并存没有统一规则；重新提取与用户明确的覆盖共享部分路径，行为难预测。 |
| 收藏、类别和列表同时编辑 | `LibraryMetaPush.push` 一次提交当前收藏与类别，没有版本约束，并在成功时清脏位；`LibraryPlaylistSync.sync` 与 `CollectionStore.replace` 整表替换。同一设备等待响应时再次编辑也要防止旧请求清掉新脏状态。 | **高，线索 e 确认**。改变不同字段也可能相互覆盖；列表并发没有服务器冲突响应。 |
| 清单与多设备轮换、剪辑后恢复 | `BackupManager.runCheck`、`MetadataSnapshot.fingerprint`、`MetadataBackupService.create`。账号共用三份版本，定义和排序不同就可能互相挤掉。文件 bytes/format 不单独触发新备份；标题等其他被纳入字段变化时仍可能生成新份。恢复按稳定主键跳过已有曲目，补回的是清单，没恢复文件。 | **中，线索 f 确认并限界**。这是保留策略和恢复能力的边界。不能把快照或“备份成功”解释为最新剪辑媒体已保存。 |
| 已删除条目与恢复历史清单 | `RestoreService.restore` 以手机现有 ID 为主要判据。历史清单可重新插一行 `RESTORED`，文件为空。`RestoredMatcher` 排除墓碑或有歧义的对应项；`LibraryUploader` 不把恢复行当本机新增自动上传。 | **中**。通常不会自动复活云端条目，但手机可能看到仅有历史清单的旧影子。是否允许重新恢复云端条目需要明确的用户操作。 |
| 同手机切换不同账号后备份或推列表 | `BackupManager.runCheck` 曲目按 `allVisible(account)` 取，成员在 `MetadataSnapshot.build` 按入选曲目筛；分类、列表定义仍用全表。`LibraryPlaylistSync` 也用全局 `byName/dirtyNow` 处理列表容器，上传成员再按账号过滤。 | **高，线索 g 确认**。应将设备上的组织名称、同步标记及列表容器按账号分开。需要覆盖账号切换和旧版升级。 |

当前的标题、磁盘文件名和下载文件名已经有部分分离。Android 剪辑文件使用内部唯一文件名；网页长期文件也用内部名字，浏览器下载再由当前标题和后缀生成展示文件名。改名不等于内容变化，同名覆盖也要推进内容版本。

另有水位边界。服务端 `/v2/sync` 用**全库**最大 seq 判断手机水位是否在数据库回退后过高，其他账号可能遮蔽某一账号的回退。客户端的全量对账依赖完整读到所有页。建议引入服务端库世代与账号一致的游标截点，同时保留旧的整数游标。严重度中。

## 建议设计，确认前只保留在文档

### 身份、版本和文件分别建模

- 曲目有不可变 `track_id` 和 `entry_uuid`。平台+作品+分 P 是来源键。现有条目保留主键。导入的 SHA-256 用于校验或显示「已有相同内容」，默认不把用户主动创建的副本强行合并。
- 保留旧版 `updated_seq` 做增量游标，新增 `meta_rev`、`content_rev`、`storage_rev`。新客户端以内容修订号和服务器 SHA-256 区分本机当前文件与云端现行版本。只缓存到期或清理，只动存放版本和可用性；重新上传相同字节可认领旧内容，不凭名字或字节数判断。历史行从已有标识和哈希渐进回填，未知明确保留未知。
- 覆盖保持身份。客户端记录它开始编辑的 `content_rev`，对外提交专用的覆盖动作。另存为分配新身份并清空来源条目的云端绑定、草稿和归档状态。剪辑副本保留来源关联供查阅，独立存储内容。
- 本机已有旧文件时，默认继续可播并提示「云端有新版」；下载新版用临时文件校验后替换。若用户选择保留旧版或自己也有未提交剪辑，给出“保留本地”或“另存副本”选项。后台不覆盖未上传的本机修改。

### 统一写入与状态

- 手机、网页和 Agent 用同一组服务端写服务，新客户端随写请求提交观察版本。Agent 的版本由当前读取结果和服务端执行器携带。旧版缺版本的原有请求保留兼容分支。冲突返回结构化当前版本、已变字段和可用选项；旧客户端存在期间无法承诺所有遗留更新都具备同样的冲突保护。
- 标题或媒体字段按字段冲突处理；收藏与类别独立记录改动字段或代次，确认成功时只清对应代次。播放列表先用整表条件 PUT 和冲突提示，等有足够需求再做可合并的操作日志。网页版在挂载、聚焦和短间隔内刷新，显示写冲突并让用户重读后重试。
- 剪辑提交捕获源版本。任务结束先完成文件校验，再以条件更新切换指针；并发冲突留下暂存产物，供用户另存或放弃。更新成功后才清理旧文件。多产物使用稳定幂等键，重试返回已完成结果。格式转换当前是临时作业，保留其保存回执；若日后增加「导入媒体库」或「覆盖」，再接同一写路径。
- 文件维度状态定义为：无服务器文件、缓存有效、原件/长期归档有效、已过期或淘汰、用户已移除、等待上传。来源是否可重新取得单独显示。D 默认应比可重新提取的缓存更晚淘汰，并标注当前还能在哪台设备找回。
- 先分离账号的本地类别和播放列表，再升级备份清单格式，旧清单仍可读。快照显示设备和时间，恢复前比对本机、云端当前曲目和墓碑。保留份数及设备所占配额和云端实时同步分别管理。

### 建议分阶段落地

1. **兼容字段、标识、读路径**。在本地 DB 做向前迁移，旧 App 协议不变。先补 `entry_uuid` 与修订信息，隔离测试校验分页、水位与旧客户端。
2. **元数据写入与并发**。网页、Agent、Android 新写路径使用条件更新。先完成命名、删除、收藏类别、播放列表和多浏览器刷新。覆盖 A/B 同步、过期页面及两个设备交错提交。
3. **内容写入与存放状态**。增加内容修订、端侧新版提示、本机与网页的覆盖/另存，测试同名、失败重试、并发覆盖、已删除和淘汰。兼容旧格式和旧上传入口。
4. **账号隔离和备份恢复**。迁移本地类别/列表作用域和快照逻辑，验证同设备切换账号、三份轮转、恢复墓碑、恢复无原件。每阶段更新 HANDOVER、contracts 和 STATUS，分别用服务端、Android、网页及双客户端集成测试验收。

需要确认的产品决策有三项。第一，同来源的音频与视频是否能在库里并存，建议可以。第二，本机旧文件默认继续播放并提示新版，是否符合预期。第三，设备快照继续共用三份，还是保留每设备至少一份，以及 D 原件是否获得明确的保留优先级。

## 源码定位

- [Android 剪辑与导入](../android/app/src/main/java/com/getmedia/app/data/repo/TrackRepository.kt)、[本机重提取入库](../android/app/src/main/java/com/getmedia/app/data/local/TrackDao.kt)。
- [Android 拉取](../android/app/src/full/java/com/getmedia/app/data/library/LibrarySyncEngine.kt)、[标题草稿推送](../android/app/src/full/java/com/getmedia/app/data/library/LibraryTitlePush.kt)、[播放列表及整理信息](../android/app/src/full/java/com/getmedia/app/data/library/LibraryCollections.kt)、[导入原件归档](../android/app/src/full/java/com/getmedia/app/data/library/LocalArchiveBackup.kt)。
- [服务端曲库](../server/getmedia/media.py)、[媒体服务 API](../server/getmedia/media_api.py)、[网页剪辑保存](../server/getmedia/trim_api.py)、[列表存储](../server/getmedia/collections.py)、[Agent 工具](../server/getmedia/agent_tools.py)。
- [浏览器列表](../web/owner-app/src/pages/library.tsx)、[浏览器缓存](../web/owner-app/src/swr.ts)、[清单生成](../android/app/src/main/java/com/getmedia/app/data/backup/MetadataSnapshot.kt)、[手机清单恢复](../android/app/src/main/java/com/getmedia/app/data/backup/RestoreService.kt)、[服务端备份表服务](../server/getmedia/metadata_backup.py)。
