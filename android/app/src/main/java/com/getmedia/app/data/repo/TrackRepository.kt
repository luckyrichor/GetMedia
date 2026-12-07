package com.getmedia.app.data.repo

import android.content.Context
import android.net.Uri
import android.os.SystemClock
import android.provider.OpenableColumns
import androidx.room.withTransaction
import com.getmedia.app.account.SessionStore
import com.getmedia.app.data.backup.BackupManager
import com.getmedia.app.data.cloud.cloudSync
import com.getmedia.app.player.PlayerHolder
import com.getmedia.app.data.local.AccountScope
import com.getmedia.app.data.local.AppDatabase
import com.getmedia.app.data.local.ArchiveState
import com.getmedia.app.data.local.LocalIds
import com.getmedia.app.data.local.MediaKind
import com.getmedia.app.data.local.SyncState
import com.getmedia.app.data.local.TrackEntity
import com.getmedia.app.data.localextract.DirectExtractor
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.withContext
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.security.MessageDigest
import java.io.File

class TrackRepository(
    private val context: Context,
    private val db: AppDatabase = AppDatabase.get(context),
) {

    companion object {
        internal val fileMutex = Mutex()
    }

    private val trackDao = db.trackDao()

    /**
     * 当前账号放音频的目录。**文件跟着账号走**（0.1.49）：`filesDir/accounts/<账号>/audio`。
     * 换账号只换目录，删账号时按目录整体清理，不会碰到别人的文件。
     */
    private val audioDir: File
        get() = AccountScope.mediaDir(context, AccountScope.current(), video = false)

    // ---------- 读 ----------
    //
    // 全部按当前账号筛。界面拿到的是"我的库"，不是"这台手机的库"。

    fun filtered(q: String, platform: String?, favoritesOnly: Boolean) =
        trackDao.filtered(AccountScope.current(), q, platform, favoritesOnly)

    fun observeAll(): Flow<List<TrackEntity>> = trackDao.observeAll(AccountScope.current())
    fun search(q: String): Flow<List<TrackEntity>> = trackDao.search(AccountScope.current(), q)
    fun byPlatform(p: String): Flow<List<TrackEntity>> = trackDao.byPlatform(AccountScope.current(), p)
    fun favorites(): Flow<List<TrackEntity>> = trackDao.favorites(AccountScope.current())

    fun allWithTimeRange(q: String, startMs: Long?, endMs: Long?) =
        trackDao.allWithTimeRange(AccountScope.current(), q, startMs, endMs)

    fun inCategory(categoryId: Long) = trackDao.inCategory(AccountScope.current(), categoryId)

    suspend fun allNow(): List<TrackEntity> = trackDao.allOf(AccountScope.current())

    /**
     * 保存列表的手动顺序。
     *
     * 只替换「可见项」在原全量顺序里占的位置，其余记录原地不动 —— 这样在搜索结果或
     * 类别里拖动，不会把没显示的音频挤到别处。最后整库重编号 1..N，
     * 排序规则就变成纯粹的 sortIndex。
     */
    suspend fun reorderLibrary(visibleIds: List<Long>, newVisibleOrder: List<Long>) {
        if (visibleIds.isEmpty() || visibleIds.size != newVisibleOrder.size) return
        if (visibleIds.toSet() != newVisibleOrder.toSet()) return
        val visible = visibleIds.toSet()
        val full = trackDao.allOf(AccountScope.current()).sortedWith(
            compareBy<TrackEntity> { it.sortIndex }
                .thenByDescending { it.addedAtMs }
                .thenByDescending { it.id },
        ).map { it.id }.toMutableList()
        val slots = full.indices.filter { full[it] in visible }
        if (slots.size != newVisibleOrder.size) return
        slots.forEachIndexed { i, slot -> full[slot] = newVisibleOrder[i] }
        db.withTransaction {
            full.forEachIndexed { i, id -> trackDao.setSortIndex(id, i + 1L) }
        }
        BackupManager.noteWrite()
    }

    suspend fun byId(id: Long): TrackEntity? = trackDao.byId(id)

    /**
     * 磁盘上已经有文件、库字段还没跟上时，把字段补成一致（0.1.16，不新增行）。
     *
     * 为什么需要：列表上的「云端未下载」读库字段，条目菜单读磁盘。两者不一致时会出现
     * "菜单里已经没有『下载到本机』，列表还标着云端未下载"。下载入口在"磁盘已有文件"
     * 的早返回分支上调这里，把差异当场抹平，而不是等下一次同步。
     *
     * @param state 这一行该归一成的同步状态（有服务器身份给 `SYNCED`，否则 `LOCAL_ONLY`）
     * @param replaceStates 只替换这些状态值；别的状态（待推送草稿、已脱钩）原样保留
     */
    suspend fun markFilePresent(
        id: Long,
        file: File,
        state: String,
        replaceStates: Collection<String>,
    ): TrackEntity? = withContext(Dispatchers.IO) {
        val bytes = file.length()
        if (bytes <= 0L || !file.isFile) return@withContext null
        trackDao.markFilePresent(
            id, file.absolutePath, bytes, state, replaceStates.toList(), System.currentTimeMillis(),
        )
        BackupManager.noteWrite()
        trackDao.byId(id)
    }

    suspend fun rename(id: Long, title: String) {
        require(title.isNotBlank()) { "音频名称不能为空" }
        val clean = title.trim()
        val track = trackDao.byId(id)
        val now = System.currentTimeMillis()
        // 已绑定服务器 ID 的行：full 只写待推送草稿；其它行走原来的本机改名（free 永远走这里）
        val handled = track != null && withContext(Dispatchers.IO) {
            db.withTransaction { cloudSync.onTitleEdited(db, track, clean, now) }
        }
        if (!handled) trackDao.rename(id, clean, now)
        withContext(Dispatchers.Main) {
            com.getmedia.app.player.PlayerHolder.rename(context, id, clean)
        }
        BackupManager.noteWrite()
        // 已绑定云端的行：改完立刻推一轮，不等下一次进前台（内部有 1.5 秒防抖与闸门）。
        if (handled) cloudSync.onLocalChange(context)
    }

    suspend fun remove(id: Long, cloud: Boolean = false) =
        removeAll(setOf(id), if (cloud) setOf(id) else emptySet())

    /**
     * Delete metadata and every playlist reference in one transaction, then reconcile playback.
     *
     * `cloudIds` 是本机确认要"同时从云端曲库移除"的条目。队列写入与删行在同一事务里：
     * 不会出现行已经删了、删除意图却没记下来的情况。归档行即使被传进来也会被服务端拒绝，
     * 客户端只按已知 storage 提前跳过。
     */
    suspend fun removeAll(ids: Set<Long>, cloudIds: Set<Long> = emptySet()): Int {
        if (ids.isEmpty()) return 0
        return withContext(NonCancellable) {
            // 删行会把列表成员一起清掉，但清成员本身不会把列表标成"有本机改动"。
            // 不标的话：本机列表少了几条，云端那份还留着指向已删作品的成员，另一台设备上
            // 这个列表的项数就对不上，而且要等下一次谁真改了才整表覆盖、才谈得上以谁为准。
            // 所以在清成员之前记下"哪些列表被动到了"，这一轮把云端成员一并清掉。
            var listsTouched = false
            val removed = withContext(Dispatchers.IO) {
                fileMutex.withLock {
                    db.withTransaction {
                        val tracks = ids.mapNotNull { trackDao.byId(it) }
                        val account = SessionStore.current.value?.loginName
                        if (account != null && tracks.isNotEmpty()) {
                            // 本机导入（`local`）的条目一删就是连云端备份一起删：
                            // 那份文件本来就没有别处能取回，留着只会变成"看不见、删不掉、还占配额"的孤儿。
                            // 平台条目仍按用户勾选（只删本机 = 不碰云端）。
                            val wanted = cloudIds + tracks
                                .filter { it.platform.equals("local", ignoreCase = true) }
                                .map { it.id }
                            cloudSync.queueRemovals(db, account, tracks, wanted, System.currentTimeMillis())
                        }
                        val playlists = db.playlistDao()
                        // Bound query size so selecting a large library cannot exceed SQLite bind limits.
                        tracks.map { it.id }.chunked(500).forEach {
                            // DB 顺序不能反：先问"这条在哪些列表里"，再删成员。
                            val holders = playlists.idsContaining(it)
                            if (holders.isNotEmpty()) {
                                playlists.markDirtyAll(holders)
                                listsTouched = true
                            }
                            trackDao.removePlaylistReferences(it)
                            trackDao.deleteByIds(it)
                        }
                        tracks
                    }.also { removed -> removed.forEach { it.localPath?.let { path -> File(path).delete() }; CoverCache.forget(context, it.id) } }
                }
            }
            withContext(Dispatchers.Main) { PlayerHolder.removeTracks(context, removed.map { it.id }.toSet()) }
            BackupManager.noteWrite()
            // 云端删除要重放，或者本机列表因为这次删除变了：立刻推一轮，别等下一次进前台。
            // 本机导入的条目即使没勾"同时从云端移除"，也已经排进删除队列（见上），所以也要推。
            val queuedLocal = removed.any {
                it.platform.equals("local", ignoreCase = true) && it.serverId != null
            }
            if (cloudIds.isNotEmpty() || listsTouched || queuedLocal) cloudSync.onLocalChange(context)
            removed.size
        }
    }

    /**
     * 移除一条「恢复空壳」（阶段 6）：清单恢复出来、没有服务器身份、本机也没有文件的行。
     *
     * 与普通删除的区别有两个：
     * - **不写云端删除队列**（`cloudIds` 留空）：云端本来就没有这一条（或已经是墓碑），再删一次是多余请求；
     * - **不碰播放队列**：空壳没有文件，本来就进不了队列（入队必须先取到文件），
     *   所以这里不需要 `PlayerHolder` 的那次主线程调度，避免为了删一行把主线程拉进来。
     *
     * 有本机文件的行一律拒绝：那种情况要走普通删除，那里才有"文件也删掉吗"的确认。
     */
    suspend fun removeShell(id: Long): Int = withContext(Dispatchers.IO) {
        val row = trackDao.byId(id) ?: return@withContext 0
        require(row.localPath == null || !File(row.localPath).exists()) {
            "这条有本机文件，请用普通删除"
        }
        db.withTransaction {
            trackDao.removePlaylistReferences(listOf(id))
            trackDao.deleteByIds(listOf(id))
        }
        CoverCache.forget(context, id)
        BackupManager.noteWrite()
        1
    }

    suspend fun setFavorite(id: Long, fav: Boolean) {
        // 标脏 + 立刻推一轮：收藏是用户最常点的一个动作，不能等下一次进前台。
        // 没登录/没绑定服务器 id 时脏位会留着，等绑定补上后由同步器带走。
        trackDao.setFavoriteDirty(id, fav)
        BackupManager.noteWrite()
        cloudSync.onLocalChange(context)
    }

    // ---------- 提取 ----------

    /**
     * 分享文本由手机直接提取，保存到本地库；不经过任何服务器。
     *
     * [titleOverride] 是提取页那个「文件命名」框：给了就用它当标题（同时写进
     * `localTitleOverride`，这样以后同步回来的服务器标题不会盖掉用户自己起的名字）。
     */
    suspend fun extract(
        text: String,
        kind: MediaKind = MediaKind.AUDIO,
        titleOverride: String? = null,
        onDiagnostic: (String) -> Unit = {},
    ): Result<TrackEntity> = runCatching {
        withContext(Dispatchers.IO) {
            val account = AccountScope.current()
            val extractor = DirectExtractor(context) { line ->
                withContext(Dispatchers.Main) { onDiagnostic(line) }
            }
            val entity = if (cloudSync.supportsManagedRestores) {
                val staged = File.createTempFile("extract-", ".part", context.cacheDir)
                try {
                    val extracted = extractor.extractTo(text, kind, staged, verifyIdentity = false)
                    adoptStaged(extracted.named(account, titleOverride), staged)
                } finally {
                    staged.delete()
                }
            } else fileMutex.withLock {
                val extracted = extractor.extract(text, kind).named(account, titleOverride)
                trackDao.upsertLocal(extracted)
                BackupManager.noteWrite()
                extracted
            }
            withContext(Dispatchers.Main) { onDiagnostic("已加入本地媒体库") }
            entity
        }
    }

    /**
     * 提取结果补上账号与用户起的名字。
     *
     * `localTitleOverride` 一起写：只改 `title` 的话，下一轮同步拿到服务器标题就会
     * 把用户刚起的名字盖掉（`mergeServer` 的"本机改名优先"认的是 override）。
     */
    private fun TrackEntity.named(account: String?, rename: String?): TrackEntity {
        val name = rename?.trim()?.takeIf { it.isNotEmpty() }
        return copy(
            accountKey = accountKey ?: account,
            title = name ?: title,
            localTitleOverride = name ?: localTitleOverride,
        )
    }

    // ---------- 下载 ----------

    /**
     * 把「已经在本地落好、但还没入库」的暂存文件纳入媒体库。
     *
     * full 版的服务器提取用它：服务器下载完的文件先写成 `.part`，校验长度后再由这里
     * 搬到最终路径、算 sha256、写一行。`id` 由调用方按 [com.getmedia.app.data.local.LocalIds]
     * 算好，因此同一作品和本机提取共用一行：收藏、分类、重命名、入库时间都保留。
     *
     * 只有本方法成功返回，库里才会出现这一行——文件与记录始终一一对应。
     */
    suspend fun adoptStaged(entity: TrackEntity, staged: File): TrackEntity = withContext(Dispatchers.IO) {
        require(staged.isFile && staged.length() > 0) { "下载结果为空" }
        fileMutex.withLock {
            val account = entity.accountKey ?: AccountScope.current()
            val video = MediaKind.of(entity.mediaType) == MediaKind.VIDEO
            val dir = AccountScope.mediaDir(context, account, video)
            val dest = File(dir, if (video) "${entity.id}.mp4" else "${entity.id}.audio")
            val (saved, previousPath) = db.withTransaction {
                val id = if (entity.platform == "local") entity.id else LocalIds.preferredId(
                    trackDao, account, entity.platform, LocalIds.key(entity.platform, entity.videoId, entity.serverPage),
                    MediaKind.of(entity.mediaType),
                )
                val existing = trackDao.byId(id)
                check(existing == null || !cloudSync.protectsRecovery(existing, SessionStore.current.value)) {
                    "曲库已有此项，请从原条目或「恢复条目」下载"
                }
                if (dest.exists() && !dest.delete()) error("无法覆盖本地文件")
                if (!staged.renameTo(dest)) {
                    staged.copyTo(dest, overwrite = true)
                    staged.delete()
                }
                val now = System.currentTimeMillis()
                val record = entity.copy(
                    id = id,
                    localPath = dest.absolutePath,
                    audioBytes = dest.length(),
                    audioSha256 = sha256(dest),
                    favorite = existing?.favorite ?: false,
                    localCategoryId = existing?.localCategoryId ?: entity.localCategoryId,
                    localTitleOverride = existing?.localTitleOverride,
                    title = existing?.localTitleOverride ?: entity.title,
                    addedAtMs = existing?.addedAtMs?.takeIf { it > 0 } ?: now,
                    sortIndex = existing?.sortIndex ?: entity.sortIndex,
                    // 归属：已有行不动，新行落到当前账号
                    accountKey = existing?.accountKey ?: account,
                    updatedAtMs = now,
                )
                trackDao.upsertAll(listOf(record))
                record to existing?.localPath
            }
            BackupManager.noteWrite()
            // 覆盖到同一行时，旧路径（例如本机剪辑副本）留着就是孤儿文件
            previousPath?.takeIf { it != dest.absolutePath }?.let { File(it).delete() }
            saved
        }
    }

    /** 已校验的文件只补到原行；UPDATE 保留引用原主键的播放列表条目。 */
    suspend fun fillExistingFile(
        original: TrackEntity,
        staged: File,
        bytes: Long,
        hash: String,
        serverSeq: Long?,
        serverUpdatedAtMs: Long?,
        sameSession: () -> Boolean,
    ): TrackEntity = fillOriginal(original, staged, bytes, hash, serverSeq, serverUpdatedAtMs, null, null, sameSession)

    internal suspend fun fillRestoredFile(
        original: TrackEntity,
        staged: File,
        bytes: Long,
        hash: String,
        format: String,
        account: String,
        sameSession: () -> Boolean,
    ): TrackEntity = fillOriginal(original, staged, bytes, hash, null, null, account, format, sameSession)

    private suspend fun fillOriginal(
        original: TrackEntity,
        staged: File,
        bytes: Long,
        hash: String,
        serverSeq: Long?,
        serverUpdatedAtMs: Long?,
        recoveredBy: String?,
        format: String?,
        sameSession: () -> Boolean,
    ): TrackEntity = withContext(Dispatchers.IO + NonCancellable) {
        fileMutex.withLock {
            var dest: File? = null
            val saved = try {
                db.withTransaction {
                    val existing = trackDao.byId(original.id)
                    check(sameSession() && existing != null && existing.serverId == original.serverId &&
                        existing.accountKey == original.accountKey && existing.platform == original.platform &&
                        existing.videoId == original.videoId && existing.serverPage == original.serverPage &&
                        existing.mediaType == original.mediaType) { "账号或原条目已变化，请重新打开" }
                    if (recoveredBy != null) {
                        check(existing.syncState == SyncState.RESTORED.name && existing.serverId == null &&
                            existing.localPath == null && existing.sourceUrl == original.sourceUrl) {
                            "恢复条目已变化，请重新核对"
                        }
                    }
                    if (existing.localPath?.let { File(it).isFile && File(it).length() > 0 } == true) {
                        return@withTransaction existing
                    }
                    check(existing.syncState == original.syncState) { "原条目已变化，请重新打开" }
                    val video = MediaKind.of(existing.mediaType) == MediaKind.VIDEO
                    val dir = AccountScope.mediaDir(context, existing.accountKey, video)
                    val file = File.createTempFile("refill-${existing.id}-", if (video) ".mp4" else ".audio", dir)
                    dest = file
                    staged.copyTo(file, overwrite = true)
                    check(file.length() == bytes && bytes > 0 && sha256(file) == hash) { "本机文件校验失败" }
                    check(sameSession()) { "账号已变化，请重新打开" }
                    val updated = existing.copy(
                        localPath = file.absolutePath, audioBytes = bytes, audioSha256 = hash,
                        audioFormat = format ?: if (video) "mp4" else "m4a",
                        accountKey = recoveredBy ?: existing.accountKey,
                        syncState = if (recoveredBy == null) SyncState.SYNCED.name else SyncState.LOCAL_ONLY.name,
                        serverSeq = serverSeq,
                        serverUpdatedAtMs = serverUpdatedAtMs, updatedAtMs = System.currentTimeMillis(),
                    )
                    check(trackDao.updateExisting(updated) == 1) { "原条目已变化，请重新打开" }
                    updated
                }
            } catch (e: Exception) {
                dest?.delete()
                throw e
            }
            staged.delete()
            if (dest != null) BackupManager.noteWrite()
            saved
        }
    }

    /** Install the verified revision by switching the Room pointer after staging on the same volume. */
    suspend fun installCloudRevision(
        original: TrackEntity, staged: File, digest: String, revision: Long, sameSession: () -> Boolean,
    ): TrackEntity = withContext(Dispatchers.IO + NonCancellable) {
        fileMutex.withLock {
            val dir = AccountScope.mediaDir(context, original.accountKey, MediaKind.of(original.mediaType) == MediaKind.VIDEO)
            val temp = File.createTempFile("revision-${original.id}-", ".part", dir)
            val ext = if (MediaKind.of(original.mediaType) == MediaKind.VIDEO) "mp4" else "m4a"
            val target = File(dir, "${original.id}-${java.util.UUID.randomUUID()}.$ext")
            val updated = try {
                staged.copyTo(temp, overwrite = true)
                check(temp.length() > 0 && sha256(temp).equals(digest, ignoreCase = true)) { "下载文件校验失败" }
                check(temp.renameTo(target)) { "无法保存下载文件" }
                db.withTransaction {
                    val existing = trackDao.byId(original.id)
                    check(sameSession() && existing != null && existing.accountKey == original.accountKey &&
                        existing.serverId == original.serverId && existing.localPath == original.localPath &&
                        existing.audioSha256 == original.audioSha256 && !existing.hasPendingFileEdit() &&
                        (existing.serverContentRev ?: 0) <= revision) { "内容已变化，请重新打开条目" }
                    val record = existing.copy(
                        localPath = target.absolutePath, audioBytes = target.length(), audioSha256 = digest,
                        serverContentSha256 = digest, serverContentRev = revision, localContentRev = revision,
                        updatedAtMs = System.currentTimeMillis(),
                    )
                    check(trackDao.updateExisting(record) == 1)
                    record
                }
            } catch (error: Exception) {
                target.delete()
                throw error
            } finally {
                temp.delete()
                staged.delete()
            }
            original.localPath?.let(::File)?.delete()
            withContext(Dispatchers.Main) { PlayerHolder.edited(context, updated) }
            BackupManager.noteWrite()
            updated
        }
    }

    fun hasPreviousEdit(track: TrackEntity): Boolean = previousEdit(track) != null

    private fun previousEdit(track: TrackEntity): File? =
        EditFileHistory(File(AccountScope.root(context, track.accountKey), "edit-history"))
            .latest(track.id, System.currentTimeMillis())

    suspend fun recoverPreviousEdit(track: TrackEntity): TrackEntity = withContext(Dispatchers.IO) {
        check(track.accountKey == AccountScope.current()) { "账号已变化" }
        val prior = previousEdit(track) ?: error("上一版本已过期或不可用")
        saveEdit(track, prior, "${track.title.take(190)}（历史副本）", overwrite = false)
    }

    suspend fun keepEditedCopy(track: TrackEntity): TrackEntity = withContext(Dispatchers.IO) {
        check(track.hasPendingFileEdit()) { "这条没有待处理的本机剪辑" }
        val file = track.localPath?.let(::File)?.takeIf { it.isFile } ?: error("找不到本机文件")
        val copy = saveEdit(track, file, "${track.title.take(190)}（本机副本）", overwrite = false)
        db.withTransaction {
            val current = trackDao.byId(track.id)
            if (current != null && current.localPath == track.localPath && current.archiveState == track.archiveState) {
                trackDao.updateExisting(current.copy(archiveState = ArchiveState.NONE.name, archiveNote = null))
            }
        }
        copy
    }

    fun localFile(id: Long): File = File(audioDir, "$id.audio")

    /**
     * 返回曲目的本地文件。GetMedia 免费版没有服务器下载：文件只来自本机提取或导入，
     * 文件缺失时只能重新提取。保留 [Result] 形式，调用方统一处理失败。
     *
     * 两种情况必须分开说（P0-2 阶段 3）：`localPath == null` **且**这行有服务器身份
     * （`serverId` 非空，即"云端有、本机没下过"）→ 是"还没下载"，不是"文件丢了"。
     * 说成"已丢失，请重新提取"会让人去重提取一遍，白做；真正的丢失是下面那条：
     * 有 `localPath` 但文件不在了。
     *
     * 0.1.13 又拆出第三种：从云端清单恢复出来的空壳（`RESTORED`、没有 `serverId`、
     * 也没有 `localPath`）。它本来就没有过文件，说"已丢失"同样会误导。
     */
    suspend fun download(track: TrackEntity): Result<File> = runCatching {
        withContext(Dispatchers.IO) { fileMutex.withLock {
            val current = trackDao.byId(track.id) ?: error("音频已被移除")
            val file = current.localPath?.let(::File)
            if (file != null && file.exists() && file.length() > 0) return@withLock file
            if (current.locallyEdited) error("本地剪辑文件已丢失，请重新剪辑")
            if (current.localPath == null && current.serverId != null) error("尚未下载到本机，请先下载")
            // 恢复出来的空壳（清单回来了、文件从没下过）以前也落到最后一条"已丢失"，
            // 让人以为文件被系统清了。它本来就没有过文件，说法要分开（0.1.13）。
            if (current.localPath == null && SyncState.of(current.syncState) == SyncState.RESTORED) {
                error("这条是从云端清单恢复的，本机还没有文件")
            }
            error("本机音频文件已丢失，请重新提取")
        } }
    }

    /** A stable snapshot prevents background server downloads from changing an open edit. */
    suspend fun editSource(id: Long): File = withContext(Dispatchers.IO) {
        val track = trackDao.byId(id) ?: error("内容已被删除")
        download(track).getOrThrow()
        fileMutex.withLock {
            val current = trackDao.byId(id) ?: error("内容已被删除")
            val source = current.localPath?.let(::File)?.takeIf { it.exists() } ?: error("内容已更新，请重新打开剪辑")
            val snapshot = File.createTempFile("edit-source-", ".audio", context.cacheDir)
            try { source.copyTo(snapshot, overwrite = true); snapshot }
            catch (e: Exception) { snapshot.delete(); throw e }
        }
    }

    /**
     * Commit a complete export under a unique path before touching the library record.
     *
     * 音频与视频共用这条路径：文件后缀、`audioFormat` 都按这条原本的类型走
     * （视频 mp4 / 音频 m4a）。`mediaType` 一个字都不改——剪辑不会把视频变成音频。
     */
    suspend fun saveEdit(source: TrackEntity, output: File, title: String, overwrite: Boolean): TrackEntity = withContext(Dispatchers.IO) {
        require(title.isNotBlank()) { "名称不能为空" }
        withContext(NonCancellable) {
            var previousPath: String? = null
            val saved = fileMutex.withLock {
                val original = trackDao.byId(source.id) ?: error("内容已被删除")
                check(!overwrite || (original.localPath == source.localPath &&
                    original.audioSha256 == source.audioSha256 && original.serverId == source.serverId)) {
                    "源文件已变化，可以另存为新文件"
                }
                val format = com.getmedia.app.audioedit.editFormatOf(original.mediaType)
                val newId = if (overwrite) source.id else generateSequence { -java.util.concurrent.ThreadLocalRandom.current().nextLong(1, Long.MAX_VALUE) }
                    .first { trackDao.byId(it) == null }
                val target = File(audioDir, "$newId-edit-${java.util.UUID.randomUUID()}.$format")
                val duration = com.getmedia.app.audioedit.AudioEditor.duration(output)
                require(duration > 0 && output.length() > 0) { "剪辑结果无效" }
                val digest = MessageDigest.getInstance("SHA-256")
                output.inputStream().use { input -> val buffer = ByteArray(65536); while (true) {
                    val count = input.read(buffer); if (count < 0) break; digest.update(buffer, 0, count)
                } }
                val hash = digest.digest().joinToString("") { "%02x".format(it) }
                try { output.copyTo(target) } catch (e: Exception) { target.delete(); throw e }
                if (overwrite) previousPath = original.localPath
                val now = System.currentTimeMillis()
                val record = original.copy(id = newId, title = title.trim(), localTitleOverride = title.trim(),
                    videoId = if (overwrite) original.videoId else "edit-${java.util.UUID.randomUUID()}",
                    localPath = target.absolutePath, locallyEdited = true,
                    sourceTrackId = original.sourceTrackId ?: original.id,
                    durationSec = duration / 1000.0, audioBytes = target.length(), audioFormat = format, audioSha256 = hash,
                    updatedAtMs = now, addedAtMs = if (overwrite) original.addedAtMs else now,
                    favorite = if (overwrite) original.favorite else false)
                val edited = editSyncState(record, source, overwrite)
                val history = EditFileHistory(File(AccountScope.root(context, original.accountKey), "edit-history"))
                val retained = try {
                    previousPath?.takeIf { it != edited.localPath }?.let { path ->
                        val previous = File(path)
                        if (previous.isFile) history.preserve(previous, now, original.id) else null
                    }
                } catch (e: Exception) {
                    target.delete()
                    throw e
                }
                try { trackDao.upsertAll(listOf(edited)) } catch (e: Exception) { retained?.delete(); target.delete(); throw e }
                history.prune(now)
                BackupManager.noteWrite()
                edited
            }
            withContext(Dispatchers.Main) { PlayerHolder.edited(context, saved) }
            previousPath?.takeIf { it != saved.localPath }?.let { File(it).delete() }
            cloudSync.onLocalChange(context)
            saved
        }
    }

    // ---------- 导入本地媒体（音频 / 视频） ----------

    /**
     * 把系统文件选择器选中的媒体（音频或视频）复制进应用私有目录并入库。
     *
     * 场景：重装/换机后把之前导出的媒体搬回来，或把手里的本地文件加进库。
     * 每个文件按内容判断是音频还是视频（有没有视频轨），分别落库到 audio/video 目录、
     * 标对应的 mediaType。id 由「账号 + 类型 + 文件内容 sha256」派生（负数），
     * 同一个文件重复导入不会产生副本，且同一内容当音频/视频导入互不冲突。
     *
     * **账号也进 id**（0.1.49）：两个账号导入同一个文件时不能撞同一行，否则后导入的
     * 那个账号会看到"已在库中"却什么也没有。
     */
    suspend fun importAudio(uris: List<Uri>, onProgress: (String) -> Unit = {}): Result<Int> = runCatching {
        withContext(Dispatchers.IO) {
            val account = AccountScope.current()
            var added = 0
            uris.forEachIndexed { index, uri ->
                val name = displayName(uri)?.takeIf { it.isNotBlank() } ?: "未命名媒体"
                val title = titleOf(name)
                onProgress("正在导入 ${index + 1}/${uris.size}：$title")
                val staged = File.createTempFile("import-", ".part", context.cacheDir)
                try {
                    context.contentResolver.openInputStream(uri)?.use { input ->
                        staged.outputStream().use { out -> input.copyTo(out) }
                    } ?: error("无法读取：$title")
                    if (staged.length() <= 0L) error("文件为空：$title")
                    val video = hasVideoTrack(staged)
                    val hash = sha256(staged)
                    val id = importId(account, hash, video)
                    val dir = AccountScope.mediaDir(context, account, video)
                    val dest = File(dir, if (video) "$id.mp4" else "$id.audio")
                    if (dest.exists() && dest.length() == staged.length()) {
                        onProgress("已在库中：$title")
                        return@forEachIndexed
                    }
                    fileMutex.withLock {
                        if (dest.exists() && !dest.delete()) error("无法覆盖：$title")
                        if (!staged.renameTo(dest)) {
                            staged.copyTo(dest, overwrite = true)
                            staged.delete()
                        }
                        trackDao.upsertLocal(TrackEntity(
                            id = id,
                            platform = "local",
                            // 稳定身份：用随机编号而不是标题。标题一改（网页端、手机端都能改）
                            // 旧身份就对不上了；这个编号从导入那一刻起不再变化。
                            videoId = "loc_" + java.util.UUID.randomUUID(),
                            title = title,
                            uploader = null,
                            durationSec = durationOf(dest),
                            audioBytes = dest.length(),
                            audioFormat = name.substringAfterLast('.', if (video) "mp4" else "m4a").lowercase(),
                            sourceUrl = "",
                            audioSha256 = hash,
                            localPath = dest.absolutePath,
                            mediaType = (if (video) MediaKind.VIDEO else MediaKind.AUDIO).name,
                            // 本机导入没有可重新拉取的来源，必须备份到服务器归档（登录后自动开始）
                            archiveState = ArchiveState.PENDING.name,
                            accountKey = account,
                        ))
                    }
                    added++
                    BackupManager.noteWrite()
                } finally {
                    staged.delete()
                }
            }
            onProgress("导入完成：$added 个")
            // 导入即排队上传：登录了就在后台把文件传到服务器归档；没登录/免费版这里什么也不做
            if (added > 0) cloudSync.onLocalChange(context)
            added
        }
    }

    private fun displayName(uri: Uri): String? = runCatching {
        context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
            if (cursor.moveToFirst()) cursor.getString(0) else null
        }
    }.getOrNull()

    private fun titleOf(name: String): String =
        name.substringAfterLast('/').substringBeforeLast('.').ifBlank { name }.trim()

    private fun durationOf(file: File): Double? = runCatching {
        val retriever = android.media.MediaMetadataRetriever()
        try {
            retriever.setDataSource(file.absolutePath)
            retriever.extractMetadata(android.media.MediaMetadataRetriever.METADATA_KEY_DURATION)
                ?.toDoubleOrNull()?.div(1000.0)
        } finally {
            retriever.release()
        }
    }.getOrNull()

    private fun sha256(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(65536)
            while (true) {
                val count = input.read(buffer)
                if (count < 0) break
                digest.update(buffer, 0, count)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }

    private fun importId(account: String?, hash: String, video: Boolean): Long {
        val kind = if (video) "video" else "audio"
        val scope = AccountScope.norm(account)
        val seed = if (scope.isEmpty()) "import:$kind:$hash" else "import:$scope:$kind:$hash"
        val bytes = MessageDigest.getInstance("SHA-256").digest(seed.toByteArray())
        val positive = java.nio.ByteBuffer.wrap(bytes).long and Long.MAX_VALUE
        return -(positive.takeIf { it > 0 } ?: 1L)
    }

    /** 用 MediaMetadataRetriever 判断文件里有没有视频轨；检测失败（例如损坏文件）按音频兜底。 */
    private fun hasVideoTrack(file: File): Boolean = runCatching {
        val retriever = android.media.MediaMetadataRetriever()
        try {
            retriever.setDataSource(file.absolutePath)
            retriever.extractMetadata(android.media.MediaMetadataRetriever.METADATA_KEY_HAS_VIDEO)
                ?.let { it == "yes" } ?: false
        } finally {
            retriever.release()
        }
    }.getOrDefault(false)
}
