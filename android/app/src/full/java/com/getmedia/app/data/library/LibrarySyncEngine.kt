package com.getmedia.app.data.library

import androidx.room.withTransaction
import com.getmedia.app.data.backup.MetadataSnapshot
import com.getmedia.app.data.local.AppDatabase
import com.getmedia.app.data.local.ArchiveState
import com.getmedia.app.data.local.LibraryCursorEntity
import com.getmedia.app.data.local.LocalIds
import com.getmedia.app.data.local.MediaKind
import com.getmedia.app.data.local.RemoteMarkEntity
import com.getmedia.app.data.local.SyncState
import com.getmedia.app.data.local.TrackEntity

/**
 * 从服务器把曲库条目拉下来（P0-2 阶段 2）。
 *
 * 四条铁律，每一条都有对应用例：
 *
 * 1. **只新建，唯一例外是补绑定**：本地没有这个键时插入一行 [LibraryMark.CLOUD_ONLY]；
 *    已有的行（`RESTORED` / `LOCAL_ONLY` / `SYNCED`）内容**一个字段都不动**，连 `updated_seq`
 *    比较都不做——恢复关联由 [RestoredMatcher] 先处理，其余合并是阶段 5 的事。
 *    例外：[bindSameKey] —— 同键的本地行若还没有 `serverId`（本机导入、从未上传的条目），
 *    只把"这条对应服务器哪一行"写上去，标题/文件/收藏/顺序照旧。没有这一步，这类行会在
 *    换设备后变成"改不动的本机镜像"：本机改名、删除都传不出去。
 * 2. **只发 GET**：本类拿不到任何写通道，[LibrarySyncTransport] 里只有 `pull`。
 * 3. **不碰备份**：写库直接走 DAO，不经过 `TrackRepository`，因此不会触发 `BackupManager.noteWrite()`
 *    的防抖上传；而且这些行的"无整理痕迹"特征会让它们根本进不了快照（`MetadataSnapshot.keepInSnapshot`）。
 * 4. **水位只在整页全部应用成功后推进**：[applyPage] 里写行与写水位在同一个事务，
 *    中途抛异常整页回滚，水位留在上一页末尾，重跑幂等。
 * 5. **全量拉完之后对账一次**：[reconcileOrphans]。云端既没有这一行也没有它的墓碑时，
 *    本机那行的 `serverId` 就是个指向虚空的指针——它会让条目永远卡在"不能上传、
 *    也不算本机新增"的夹缝里（`eligible()` 第一道判断就返回 false）。这条只在
 *    **从 0 拉到尾且完整收完**时才做，增量拉取不碰。
 */
class LibrarySyncEngine(
    private val db: AppDatabase,
    private val transport: LibrarySyncTransport,
    private val pageSize: Int = DEFAULT_PAGE,
    private val nowMs: () -> Long = System::currentTimeMillis,
) {

    data class Result(
        val added: Int,
        val skipped: Int,
        val tombstones: Int,
        val pages: Int,
        val cursor: Long,
        /** 本轮新发现的墓碑（本机还有文件或整理痕迹），等用户批量确认。 */
        val marks: Int = 0,
        /** 无文件也无整理痕迹的纯云端行，已直接移出列表（不涉及任何文件）。 */
        val removedRows: Int = 0,
        /** 本轮给多少条本机行补上了 `serverId`（[bindSameKey]）。 */
        val bound: Int = 0,
        /** 随记录一起作废的本机副本路径（本机导入的条目被云端删除时）；事务外再删文件。 */
        /** 本轮脱钩的孤儿行（云端查无此行，清掉 `serverId` 重新排队）。 */
        val detached: Int = 0,
    )

    /**
     * 拉完为止（水位为 0 时就是全量翻页）。
     *
     * [full] 为 true 时无视水位从 0 拉一遍：用于"库里还有本机行没绑 `serverId`"的一次性回填
     * （见 [LibrarySyncRunner]）。增量水位不会把早期行再送回来，只靠增量永远补不上绑定。
     *
     * 不在这里吞异常：调用方按 [LibrarySyncProblem] 决定是静默停手（`NOT_AVAILABLE`）、
     * 退避（`RATE_LIMITED`）还是提示（`LOGIN_REQUIRED`）。
     *
     * [reconcile] 默认跟 [full] 走：全量拉一次本来就是"我要一份完整视图"的语义，
     * 顺手对账最省一次往返。**增量拉取一律不对账**——没有云端 id 全集，断言不了"这条没了"。
     */
    suspend fun pull(account: String, full: Boolean = false, reconcile: Boolean = full): Result {
        require(account.isNotBlank()) { "账号不能为空" }
        val storedCursor = db.libraryAuxDao().cursor(account)
        var cursor = if (full) 0L else storedCursor?.lastPos ?: 0L
        var generation = storedCursor?.generation
        // 一次性回填：旧版本只在"新建云端行"时写 serverStorage，恢复匹配与老绑定行可能一直是空。
        // 增量水位不会再把那些行送回来，所以只要发现"有 serverId 但没 storage"，就退到全量拉一次。
        // 拉取幂等；全量之后仍是空的（服务器没给这个字段）就写 "unknown" 占位，避免每轮都全量。
        var backfill = false
        if (cursor > 0L && db.trackDao().allNow().any {
                it.accountKey == account && it.serverId != null && it.serverStorage == null
            }
        ) {
            cursor = 0L
            backfill = true
        }
        var added = 0
        var skipped = 0
        var tombstones = 0
        var pages = 0
        var marks = 0
        var removedRows = 0
        var bound = 0
        // 对账用：这一轮从 0 开始拉，且把每一页都拉完了，才算"拿到了完整的云端 id 全集"。
        // 只有全集在手，才能断言"本机有 serverId 的行在云端不存在"。
        var fromZero = cursor == 0L
        val seen = HashSet<Long>()
        var complete = false
        while (true) {
            val page = transport.pull(cursor, pageSize, generation)
            if (page.reset) {
                check(pages == 0) { "同步期间云端曲库已变化，请重新同步" }
                cursor = 0
                fromZero = true
            } else if (cursor > 0 && generation == null && page.generation != null && pages == 0) {
                // First contact with the new API: replay held legacy tombstones.
                cursor = 0
                fromZero = true
                generation = page.generation
                continue
            }
            generation = page.generation
            pages++
            // 墓碑（deleted=true）也要收：它证明云端"知道"这条曾经存在，不能算孤儿。
            page.items.mapTo(seen) { it.id }
            val applied = applyPage(account, page.items, cursor, generation, page.typedSources)
            // 文件删除放在事务外：DB 回滚时文件不该已经没了
            added += applied.added
            skipped += applied.skipped
            tombstones += applied.tombstones
            marks += applied.marks
            removedRows += applied.removedRows
            bound += applied.bound
            cursor = applied.cursor
            if (!page.hasMore) {
                complete = true
                break
            }
            // 空页但 has_more=true 是服务端的边界抖动，直接停，别打空请求（此时不算完整）
            if (page.items.isEmpty()) break
        }
        // 孤儿行脱钩：本机记着 `serverId`，云端却既没有这一行、也没有它的墓碑（04:30 那次
        // 硬删就是这种形态）。这种行会永远卡在 `LibraryUploader.eligible()` 的第一道判断上
        // （`serverId != null` 直接返回 false）——既不上传，也不进"上传本机新增"的计数，
        // 用户看到的是「0 条，点不了」。脱钩成"只在这台手机上"之后才能重新上传。
        val detached = if (reconcile && fromZero && complete) reconcileOrphans(account, seen, nowMs()) else 0
        if (backfill) {
            // 服务器没给 storage 的绑定行写占位值：`isKnownArchive` 只认 "archive"，
            // 所以它仍然会被当作"未知"，删除确认照常给勾选项，由服务端兜底。
            db.trackDao().allNow()
                .filter { it.accountKey == account && it.serverId != null && it.serverStorage == null }
                .forEach { db.trackDao().updateExisting(it.copy(serverStorage = "unknown")) }
        }
        return Result(added = added, skipped = skipped, tombstones = tombstones, pages = pages,
            cursor = cursor, marks = marks, removedRows = removedRows, bound = bound, detached = detached)
    }

    /**
     * 云端"查无此行"的本机行脱钩（清掉 `serverId` 那一组列），重新排队成可上传的条目。
     *
     * 只对 `accountKey == account` 的行动手；`seen` 里既有活着的行也有墓碑，所以真正被删过
     * （写了墓碑）的条目不会被误判成孤儿。
     *
     * 状态按本机还有没有文件分两种：
     * - **有文件** → `LOCAL_ONLY`：它就是"只在这台手机上"的条目，下一轮上传/手动上传都能走；
     * - **没文件** → `RESTORED`：内容在云端已经没了、本机也没有，只能当空壳，交给
     *   `RestoredMatcher` 去核对/让用户重新下载或移除。留成 `SYNCED` 会让界面一直标
     *   「云端未下载」并给一个点了必然 404 的下载按钮。
     */
    private suspend fun reconcileOrphans(account: String, seen: Set<Long>, now: Long): Int {
        val orphans = db.trackDao().allNow().filter {
            it.accountKey == account && it.serverId != null && it.serverId !in seen
        }
        if (orphans.isEmpty()) return 0
        db.withTransaction {
            orphans.forEach { row ->
                val hasFile = row.localPath?.let {
                    val f = java.io.File(it)
                    f.isFile && f.length() > 0
                } == true
                db.trackDao().updateExisting(
                    row.copy(
                        serverId = null,
                        serverSeq = null,
                        // `serverPage` 是分集页码（作品身份的一部分，不是云端绑定），保留
                        serverUpdatedAtMs = null,
                        serverStorage = null,
                        confirmedTitle = null,
                        syncState = if (hasFile) SyncState.LOCAL_ONLY.name else SyncState.RESTORED.name,
                        updatedAtMs = now,
                    ),
                )
            }
        }
        return orphans.size
    }

    private data class Applied(val added: Int, val skipped: Int, val tombstones: Int, val cursor: Long,
                               val marks: Int = 0, val removedRows: Int = 0, val bound: Int = 0)

    /** 一页一个事务：写行与写水位要么一起生效，要么一起不生效。 */
    private suspend fun applyPage(
        account: String, items: List<CloudTrack>, since: Long,
        generation: String?, typedSources: Boolean,
    ): Applied =
        db.withTransaction {
            if (items.isEmpty()) {
                if (generation != null) db.libraryAuxDao().putCursor(
                    LibraryCursorEntity(account, since, nowMs(), generation = generation),
                )
                return@withTransaction Applied(0, 0, 0, since)
            }

            // 整表读一次建索引：同步只补缺失，靠 id 与 (platform, videoId, page) 双保险判重。
            // 双保险不是多余的——历史行可能用旧规则算过 id，键相同但 id 不同，只查 id 会插出重复。
            // 判重只在本账号的行里做：别的账号的行既不该影响这一条能不能进来，
            // 也不该被认成"已经有了"（id 已经含账号，见 `LocalIds`）。
            // `accountKey == null` 仍然算进来：那是升级后还没被认领的老行，
            // 漏掉它们会在迁移跑完之前给同一个作品插出第二条。
            val rows = db.trackDao().allVisible(account)
            val knownIds = rows.mapTo(HashSet()) { it.id }
            val knownKeys = rows.mapTo(HashSet()) { keyOf(it) }
            val normalized = rows.mapNotNullTo(HashSet()) { it.restoredKey() }

            var added = 0
            var skipped = 0
            var tombstones = 0
            var marks = 0
            var removedRows = 0
            var bound = 0
            val fresh = ArrayList<TrackEntity>(items.size)
            val boundIds = HashSet<Long>()
            val now = nowMs()
            val aux = db.libraryAuxDao()

            // 本机刚删、还没重放成功的键：拉取不能把它们又建回来（先删后加竞态的读侧保险）
            val queued = aux.removals(account).toMutableList()
            val byServerId = rows.mapNotNull { row -> row.serverId?.let { it to row } }.toMap()
            // 同键但还没绑 id 的本机行（本机导入、从未上传）。按 key 归组，命中判重时补绑定用。
            //
            // 这里不再排除 `CLOUD_ONLY`：曲库行一定是先有 `serverId` 才有 `CLOUD_ONLY`，
            // 所以"`CLOUD_ONLY` 且 `serverId` 为空"只可能是播放列表拉取补出来的**占位行**
            // （见 `LibraryPlaylists.placeholder`）。它正是要绑的对象——绑上之后这条
            // "列表里看得见、下不了"的条目就变成真正的云端未下载条目，可以直接下载。
            val unboundByKey = rows.asSequence()
                .filter { row -> row.serverId == null && (row.accountKey == null || row.accountKey == account) }
                .filter { row -> row.syncState != LibraryMark.DETACHED }
                .groupBy { keyOf(it) }

            for (item in items) {
                val key = Triple(item.platform.lowercase(), LocalIds.key(item.platform, item.videoId, item.page), account)
                val serverKey = Triple(item.platform.lowercase(), item.videoId, item.page)
                val typedRemovalKey = LibraryLocalEdits.removalKey(key.second, item.mediaType)
                val pendingRemoval = queued.firstOrNull {
                    it.platform.equals(item.platform, ignoreCase = true) &&
                        (it.videoKey == typedRemovalKey ||
                            it.videoKey == key.second && (!typedSources || it.remoteId == item.id))
                }
                if (item.deleted) {
                    tombstones++
                    // 自己刚发起的删除：墓碑已生效，清掉待重放记录即可，不必再弹确认
                    if (pendingRemoval != null) {
                        aux.dropRemovalForGeneration(
                            pendingRemoval.platform, pendingRemoval.videoKey, account, pendingRemoval.generation,
                        )
                        queued.remove(pendingRemoval)
                    }
                    val row = byServerId[item.id] ?: continue
                    if (row.accountKey != account) continue
                    if (row.syncState == LibraryMark.DETACHED) continue
                    // 身份必须一致；不一致就只报告，不碰这一行
                    if (row.serverId != item.id || row.restoredKey() != item.restoredKey() ||
                        (row.serverEntryUuid != null && item.entryUuid != null && row.serverEntryUuid != item.entryUuid) ||
                        !row.mediaType.equals(item.mediaType, true)
                    ) continue
                    // A cloud tombstone does not establish that the local file has another copy.
                    // Local imports use the same confirmation queue as platform entries.
                    // 先清掉待推送草稿：墓碑上再 PATCH 只会 409，草稿留着也没意义
                    if (row.pendingTitle != null) {
                        db.trackDao().updateExisting(
                            row.copy(pendingTitle = null, pendingTitleBaseSeq = null, pendingTitleGen = null),
                        )
                    }
                    val itemsInPlaylist = db.playlistDao().itemsAll().any { it.trackId == row.id }
                    val noTrace = row.localPath.isNullOrBlank() && !row.favorite &&
                        row.localCategoryId == MetadataSnapshot.DEFAULT_CATEGORY_ID &&
                        row.localTitleOverride == null && !itemsInPlaylist && !row.locallyEdited
                    if (noTrace) {
                        // 纯云端镜像：没有文件、没有任何用户整理信息，直接移出列表
                        db.trackDao().removePlaylistReferences(listOf(row.id))
                        db.trackDao().delete(row.id)
                        removedRows++
                    } else {
                        // 有文件或整理痕迹：只记下来，绝不自动删文件；等用户批量确认
                        aux.addMark(
                            RemoteMarkEntity(
                                account = account, remoteId = item.id, platform = item.platform,
                                videoKey = key.second,
                                title = row.localTitleOverride ?: row.title, seq = item.updatedSeq, seenAt = now,
                            ),
                        )
                        marks++
                    }
                    continue
                }

                val legacyId = LocalIds.localId(account, item.platform, item.videoId, item.page)
                val id = if (typedSources) LocalIds.typedId(account, item.platform,
                    LocalIds.key(item.platform, item.videoId, item.page), MediaKind.of(item.mediaType)) else legacyId
                val identity = item.restoredKey()
                val existing = byServerId[item.id]?.takeIf {
                    it.accountKey == account && it.restoredKey() == identity &&
                        (it.serverEntryUuid == null || item.entryUuid == null || it.serverEntryUuid == item.entryUuid)
                }
                if (existing != null) {
                    // 已有的绑定行：只更新服务器权威字段，绝不碰收藏/类别/排序/文件。
                    // 除了版本前进，**存储类型变了也要写**：归档行可能版本没动（例如恢复匹配时
                    // 才第一次看到 storage），只比 updated_seq 会让本机永远不知道它是 archive。
                    //
                    // 第三种要写的理由：**服务器标题和我们记的基准不一样**。别的设备改了名，
                    // 服务端只会把这一行的 `updated_seq` 往前推；但本机可能早就把那个新版本号
                    // 写进了 `serverSeq` 却没接住标题（0.1.44 及以前 `mergeServer` 的"本机改名
                    // 优先"分支就是这么把标题丢掉的），此后版本号再也比不过，这条就永远停在
                    // 旧名字上。标题漂移本身也得算一次"服务器动过"。
                    val storage = item.storage.ifBlank { existing.serverStorage }
                    val titleMoved = existing.confirmedTitle != null && item.title != existing.confirmedTitle
                    if (item.updatedSeq > existing.serverSeq.orZero() ||
                        storage != existing.serverStorage || titleMoved || item.contentRev != existing.serverContentRev ||
                        item.entryUuid != existing.serverEntryUuid
                    ) {
                        db.trackDao().updateExisting(mergeServer(existing, item, now))
                    }
                    skipped++
                    continue
                }
                val candidates = unboundByKey[serverKey].orEmpty().filter { it.id !in boundIds }
                val candidate = candidates.singleOrNull {
                    it.mediaType.equals(item.mediaType, ignoreCase = true)
                } ?: candidates.singleOrNull { it.isPlaylistPlaceholder() }
                if (pendingRemoval != null || id in knownIds || identity in normalized ||
                    (!typedSources && serverKey in knownKeys) || candidate != null
                ) {
                    if (pendingRemoval == null && candidate != null) {
                        db.trackDao().updateExisting(bindSameKey(candidate, item, account, now))
                        boundIds += candidate.id
                        bound++
                    }
                    skipped++
                    continue
                }

                knownIds += id
                knownKeys += serverKey
                if (identity != null) normalized += identity
                fresh += entity(item, id, account, now)
                added++
            }

            // IGNORE 语义：万一判重漏了，也只会丢这条新行，绝不会覆盖已有行（REPLACE 会）
            if (fresh.isNotEmpty()) db.trackDao().insertIgnore(fresh)

            // 水位**跟着服务端走，允许回落**。服务端按 `updated_seq > since` 升序返回，所以
            // 正常情况下本页最大序号一定大于请求水位；唯一小于它的情况是服务端计数器被重置
            // （清库、或硬删到 MAX 回落），这时服务端会无视水位从 0 重发全量，本页最大序号
            // 就是新的真实水位。
            //
            // 0.1.40 真机故障：这里原来还有 `.coerceAtLeast(since)`，于是"服务端重置 + 全量重发"
            // 被客户端钉死在旧水位上——设备每轮都拿一个永远高于全库最大序号的值去问，只得到空页，
            // 改名和新增条目（视频）在另一台手机上永远收不到。服务端 11-28 已加兜底（since 超过
            // 全库最大序号时按全量重来），客户端不跟着降水位等于白做。
            val next = items.maxOfOrNull { it.updatedSeq } ?: since
            aux.putCursor(LibraryCursorEntity(account = account, lastPos = next, lastAt = now, generation = generation))
            Applied(added = added, skipped = skipped, tombstones = tombstones, cursor = next,
                marks = marks, removedRows = removedRows, bound = bound)
        }

    private fun Long?.orZero(): Long = this ?: 0L

    /**
     * 给同键的本机行补上 `serverId`（以及服务器权威的几个只读字段）。
     *
     * 只写"这条对应服务器哪一行"和服务器侧的只读列；**标题、本地文件、收藏、类别、手动顺序、
     * 播放列表、入库时间一个字都不动**——用户在这台手机上的整理结果不能被一次绑定冲掉。
     * `confirmedTitle` 记服务器标题作为以后冲突判断的基准，`title` 仍是本机的。
     *
     * 状态按实际情况给：有本地文件就是 `SYNCED`，没文件就是 `CLOUD_ONLY`（列表标"云端未下载"）。
     */
    private fun bindSameKey(row: TrackEntity, item: CloudTrack, account: String, now: Long): TrackEntity {
        // 占位行（播放列表拉取补出来的"有位置、没文件"的条目）：标题只有作品号、
        // 类型标的是"未知"。绑定这一刻正好把服务器的标题与类型补上——它不是用户
        // 在这台手机上的整理结果，覆盖掉不会丢任何东西。
        val placeholder = row.isPlaylistPlaceholder()
        val mediaType = if (placeholder) {
            runCatching { MediaKind.valueOf(item.mediaType.uppercase()) }.getOrDefault(MediaKind.AUDIO).name
        } else {
            row.mediaType
        }
        val archiveState = bindEditedArchive(row, item)
        return row.copy(
            archiveState = archiveState,
            archiveNote = if (archiveState != row.archiveState && ArchiveState.of(archiveState) == ArchiveState.UNABLE)
                "云端已存在不同文件，请另存或确认覆盖" else row.archiveNote,
            serverId = item.id,
            serverSeq = item.updatedSeq,
            serverPage = item.page,
            serverEntryUuid = item.entryUuid,
            serverContentRev = item.contentRev,
            serverContentSha256 = item.contentSha256,
            serverMetaRev = item.metaRev,
            serverUpdatedAtMs = (item.updatedAtSec * 1000).takeIf { it > 0 },
            serverStorage = item.storage.ifBlank { "unknown" },
            accountKey = account,
            title = if (placeholder) item.title else row.title,
            confirmedTitle = item.title,
            mediaType = mediaType,
            syncState = if (row.localPath.isNullOrBlank()) LibraryMark.CLOUD_ONLY else SyncState.SYNCED.name,
            updatedAtMs = now,
        )
    }

    /**
     * 把服务器的新版本合进已有绑定行。**只改服务器权威字段**：
     * 收藏、类别、手动顺序、本地文件、入库时间、播放列表不动（`existing.copy` 的纪律）。
     *
     * 标题的三条规则（从强到弱）：
     *
     * 1. **有待推送草稿**：拉取一律不动标题、不动草稿，也不改 `syncState`。草稿只能由
     *    [LibraryTitlePush] 收尾——它先 `GET` 核对，只有版本冲突（含 412）时才采用服务器标题
     *    并计入 `conflicts`，由调用方给出"已改用云端标题"的明确提示。
     *    以前这里"服务器版本比基线新就清草稿"的做法会让用户改完名、还没推送就被悄悄抹掉。
     * 2. **本机改名（`localTitleOverride`）且服务器这一行没动过**：保留本机标题，只把服务器
     *    的实际标题记到 `confirmedTitle`。
     * 3. 其余情况：**服务器为准**，并把 `localTitleOverride` 一起清掉。
     *
     * 规则 2 为什么要带上"服务器没动过"这个前提：`localTitleOverride` 是"本机最终标题"，
     * 一旦写进去就不会自己消失，而它以前被当成**永久的**"本机改名优先"。结果是只要一台
     * 设备上曾经改过名（哪怕是在还没绑定云端、根本推不上去的时候改的），这一行从此就再也
     * 收不到别的设备改的名字——0.1.44 真机故障：手机 B 把《出山》改成《出山3》，服务端
     * `updated_seq` 已经前进，手机 A 拉到了却仍然显示《出山》，而且因为 `serverSeq` 已被
     * 写成新版本，之后连"版本前进"都不会再触发，永久卡死。
     *
     * 现在只有"服务器这一行确实没变"时才保留本机改名；服务器一变就按服务器来。用户想要
     * 保留的本机改名必须走草稿队列（[LibraryLocalEdits.markTitleEdited]），由
     * [LibraryTitlePush] 推上去，而不是靠一个永远不失效的本机标记。
     */
    private suspend fun mergeServer(existing: TrackEntity, item: CloudTrack, now: Long): TrackEntity {
        var state = existing.syncState
        var title = existing.title
        var confirmed = existing.confirmedTitle
        var override = existing.localTitleOverride
        // 服务器这一行是不是真的变过：版本前进，或标题与我们记的基准不一致（见 applyPage）。
        val serverMoved = item.updatedSeq > existing.serverSeq.orZero() ||
            (existing.confirmedTitle != null && item.title != existing.confirmedTitle)
        val replacementPending = ArchiveState.replacementSeq(existing.archiveState) != null
        if (existing.pendingTitle != null || replacementPending) {
            // 规则 1：草稿受保护，连 title/confirmed 都不动
        } else if (override != null && !serverMoved) {
            // 规则 2：服务器没动过，本机改名保留，服务器标题只作基准
            confirmed = item.title
        } else {
            // 规则 3：服务器为准。`override` 必须一起清掉——留着它，下一次合并又会走回规则 2
            title = item.title
            confirmed = item.title
            override = null
            state = SyncState.SYNCED.name
        }
        // 收藏与类别：本机有未推送的改动就保留本地（下一轮推上去），否则以云端为准。
        // 不做"取并集"之类的聪明事：收藏是单值，取并集会让"取消收藏"永远传不出去。
        var favorite = existing.favorite
        var categoryId = existing.localCategoryId
        if (!existing.metaDirty) {
            favorite = item.favorite
            categoryId = if (item.category.isBlank()) {
                MetadataSnapshot.DEFAULT_CATEGORY_ID
            } else {
                CategoryPaths.ensurePath(db.categoryDao(), item.category, now, existing.accountKey)
            }
        }
        return existing.copy(
            title = title,
            confirmedTitle = confirmed,
            localTitleOverride = override,
            pendingTitle = existing.pendingTitle,
            pendingTitleBaseSeq = existing.pendingTitleBaseSeq,
            pendingTitleGen = existing.pendingTitleGen,
            favorite = favorite,
            localCategoryId = categoryId,
            uploader = item.uploader,
            durationSec = if (replacementPending) existing.durationSec else item.durationSec,
            sourceUrl = item.sourceUrl.ifBlank { existing.sourceUrl },
            serverSeq = item.updatedSeq,
            serverPage = item.page,
            serverEntryUuid = item.entryUuid,
            serverContentRev = item.contentRev,
            serverContentSha256 = item.contentSha256,
            serverMetaRev = item.metaRev,
            serverUpdatedAtMs = (item.updatedAtSec * 1000).takeIf { it > 0 },
            serverStorage = item.storage.ifBlank { existing.serverStorage },
            syncState = state,
            updatedAtMs = now,
        )
    }

    /** 键与 [MetadataSnapshot] 算快照时用的完全一致，三源回退的规则只有那一份实现。 */
    private fun keyOf(t: TrackEntity): Triple<String, String, Int> =
        Triple(t.platform.lowercase(), MetadataSnapshot.videoIdOf(t), MetadataSnapshot.pageOf(t))

    private suspend fun entity(item: CloudTrack, id: Long, account: String, now: Long): TrackEntity {
        // 云端行可能带着别的设备建的类别路径：本地缺哪级就补哪级，条目才落得进去。
        // 路径为空就是「未分类」，不需要建任何节点。
        val categoryId = if (item.category.isBlank()) {
            MetadataSnapshot.DEFAULT_CATEGORY_ID
        } else {
            CategoryPaths.ensurePath(db.categoryDao(), item.category, now, account)
        }
        return TrackEntity(
            id = id,
            platform = item.platform,
            // 与直提取/服务器提取/恢复同一套键形态：B 站 P2 存成 BV1xx-p2，重新下载才落回同一行
            videoId = LocalIds.key(item.platform, item.videoId, item.page),
            title = item.title,
            uploader = item.uploader,
            durationSec = item.durationSec,
            // 云端只有元数据：没有文件、没有字节数、没有格式。格式留空字符串而不是编一个
            // "m4a"——列表要显示的就是"未知/云端"，编出来的值会让"重新下载后格式不对"变成悬案。
            audioBytes = null,
            audioFormat = "",
            sourceUrl = item.sourceUrl,
            localPath = null,
            favorite = item.favorite,
            localCategoryId = categoryId,
            updatedAtMs = now,
            addedAtMs = (item.updatedAtSec * 1000).takeIf { it > 0 } ?: now,
            sortIndex = 0,
            mediaType = runCatching { MediaKind.valueOf(item.mediaType.uppercase()) }
                .getOrDefault(MediaKind.AUDIO).name,
            serverId = item.id,
            serverSeq = item.updatedSeq,
            serverPage = item.page,
            serverEntryUuid = item.entryUuid,
            serverContentRev = item.contentRev,
            serverContentSha256 = item.contentSha256,
            serverMetaRev = item.metaRev,
            serverUpdatedAtMs = (item.updatedAtSec * 1000).takeIf { it > 0 },
            syncState = LibraryMark.CLOUD_ONLY,
            accountKey = account,
            serverStorage = item.storage.ifBlank { null },
            confirmedTitle = item.title,
        )
    }

    companion object {
        /** 与服务器 `limit` 默认值一致；一页 200 行在 2000 条规模下是 10 次请求。 */
        const val DEFAULT_PAGE = 200
    }
}
