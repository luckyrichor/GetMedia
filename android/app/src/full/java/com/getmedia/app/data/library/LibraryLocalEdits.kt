package com.getmedia.app.data.library

import com.getmedia.app.data.local.AppDatabase
import com.getmedia.app.data.local.LocalIds
import com.getmedia.app.data.local.SyncState
import com.getmedia.app.data.local.TrackEntity
import com.getmedia.app.data.local.TrackRemovalEntity

/**
 * 本机删除 / 改名的"入队"规则（P0-2 阶段 5）。
 *
 * 只有**真正绑定在当前账号上**的行才允许进队列：
 * - 正的服务器 ID 与已见版本（否则没有 If-Match 可用）；
 * - 账号匹配；
 * - 状态是 `SYNCED` 或 `PENDING_UP`（`RESTORED` / `DETACHED` / 纯本机都不算）；
 * - 不是本机剪辑派生行（`sourceTrackId` / `locallyEdited`）；
 * - 平台条目的 `archive` 行不入队（服务端也会拒绝，这里只是少发一次必然被拒的请求）；
 *   **本机导入（`local`）的归档行可以删**——那份文件就是这台手机传上去的备份，
 *   手机端删条目就该连云端备份一起删。
 *
 * 删除的入队调用发生在 [com.getmedia.app.data.repo.TrackRepository.removeAll] 的事务里：
 * 队列写入与删行、播放列表引用清理同生共死，不会出现"行删了但删除没记下来"。
 */
object LibraryLocalEdits {

    fun canQueueCloudDelete(track: TrackEntity, account: String?): Boolean {
        if (account.isNullOrBlank()) return false
        if (track.serverId == null || track.serverId <= 0) return false
        if (track.serverSeq == null || track.serverSeq <= 0) return false
        if (track.accountKey != account) return false
        // `CLOUD_ONLY`（云端有、本机没文件）也算：这种行删掉必须同时写墓碑，
        // 否则下一轮拉取会把它原样拉回来——用户看到的就是「删了又长回来」。
        if (track.syncState != SyncState.SYNCED.name &&
            track.syncState != LibraryMark.PENDING_UP &&
            track.syncState != LibraryMark.CLOUD_ONLY
        ) return false
        if (track.serverStorage == "archive" && !isLocal(track)) return false
        if (track.sourceTrackId != null || track.locallyEdited) return false
        return identityOf(track) != null
    }

    /** 归档行里只有"平台资产"受保护；本机导入的那份是用户自己的备份，可以删。 */
    fun isKnownArchive(track: TrackEntity): Boolean =
        track.serverStorage == "archive" && !isLocal(track)

    private fun isLocal(track: TrackEntity): Boolean = track.platform.equals("local", ignoreCase = true)

    /**
     * 本机导入行的队列身份。
     *
     * `videoId` 不随改名变化（改名改的是 `title`，不是这一列），本身就是稳定主键——不需要像
     * B 站/抖音那样从链接里解析作品号，所以走不到 [restoredIdentity] 那条路（那个函数只认
     * bilibili / douyin，`local` 落到 `else -> null`）。0.1.36 起新导入的行是 `loc_<uuid>`，
     * 更早的行是导入时的标题，两者都能当主键，这里不按前缀筛。
     *
     * 这一条以前是漏的：`canQueueCloudDelete` 最后一句原本是 `restoredKey() != null`，
     * 于是**所有本机导入的条目都进不了删除队列**，云端行与归档文件永远删不掉——另一台
     * 手机还能看到、还能下回来，还白占配额。
     */
    private fun localIdentity(track: TrackEntity): RestoredIdentity? {
        if (!isLocal(track)) return null
        if (track.videoId.isBlank()) return null
        val kind = track.mediaType.lowercase().takeIf { it == "audio" || it == "video" } ?: return null
        return RestoredIdentity("local", track.videoId, 1, kind)
    }

    // Existing queue rows keep their original key. New protocol rows scope it by media type.
    internal fun removalKey(key: String, type: String?): String =
        type?.lowercase()?.takeIf { it == "audio" || it == "video" }?.let { "typed:$it:$key" } ?: key

    /** 删除队列用的身份：平台条目靠链接解析，本机导入靠 `loc_` 编号。 */
    private fun identityOf(track: TrackEntity): RestoredIdentity? =
        track.restoredKey() ?: localIdentity(track)

    /**
     * 入队；调用方必须已经在 Room 事务里。返回实际入队的条数。
     *
     * 同一个键重复删除用 REPLACE 覆盖成一代新操作；`generation` 取"当前时间"，保证比旧的大，
     * 迟到的旧响应只清得掉旧世代。
     */
    suspend fun queue(db: AppDatabase, account: String, tracks: List<TrackEntity>,
              cloudIds: Set<Long>, nowMs: Long): Int {
        var queued = 0
        tracks.filter { it.id in cloudIds && canQueueCloudDelete(it, account) }.forEach { track ->
            val identity = identityOf(track) ?: return@forEach
            val videoKey = removalKey(LocalIds.key(identity.platform, identity.videoId, identity.page),
                identity.type.takeIf { track.serverEntryUuid != null })
            val previous = db.libraryAuxDao().removal(account, identity.platform, videoKey)
            val generation = maxOf(nowMs, (previous?.generation ?: 0L) + 1)
            db.libraryAuxDao().addRemoval(
                TrackRemovalEntity(
                    platform = identity.platform,
                    videoKey = videoKey,
                    account = account,
                    remoteId = track.serverId,
                    requestedAt = nowMs,
                    expectedSeq = track.serverSeq,
                    generation = generation,
                    state = LibraryMark.REMOVAL_QUEUED,
                ),
            )
            queued++
        }
        return queued
    }

    /**
     * 「创建请求已经发出去，行却在路上被删了」：服务器上多出一行本机已经没有的条目。
     *
     * 这条以前是**静默漏掉**的：上传器写完回来发现行没了就直接 return，于是云端那一行
     * 永远留着——本机 34、云端 35，另一台手机和网页都会把它拉回来，用户看到的就是
     * 「我在这台删了，另一台还在」。0.1.58 真机复现：批量上传 34 条期间删掉一首，
     * 删的时候还没有 `serverId`，`canQueueCloudDelete` 判否、队列里一条都没有，
     * 而上传器随后照样把它 create 上去了（服务器上该行 created_at 晚于本地文件时间）。
     *
     * 与 [queue] 的区别只有一个：这里的行**没有** `serverId`/`serverSeq`（绑定还没写回），
     * 目标 id 与版本直接取服务器刚返回的那一行。服务端删除对墓碑是幂等的，
     * 重复重放不会出错。
     *
     * @return 是否真的排进了队列（不是新建行、身份解析不出来时为 false）
     */
    suspend fun queueCreatedButDeleted(
        db: AppDatabase, account: String, track: TrackEntity, created: CreatedTrack, nowMs: Long,
    ): Boolean {
        // `created=false` 说明服务器本来就有同键行（采用而非新建）：那不是我们造出来的孤儿
        if (!created.created) return false
        if (track.accountKey != null && track.accountKey != account) return false
        val remoteId = created.track.id
        val expectedSeq = created.track.updatedSeq
        if (remoteId <= 0 || expectedSeq <= 0) return false
        val identity = identityOf(track) ?: return false
        val videoKey = removalKey(LocalIds.key(identity.platform, identity.videoId, identity.page),
            identity.type.takeIf { created.track.entryUuid != null })
        val previous = db.libraryAuxDao().removal(account, identity.platform, videoKey)
        val generation = maxOf(nowMs, (previous?.generation ?: 0L) + 1)
        db.libraryAuxDao().addRemoval(
            TrackRemovalEntity(
                platform = identity.platform,
                videoKey = videoKey,
                account = account,
                remoteId = remoteId,
                requestedAt = nowMs,
                expectedSeq = expectedSeq,
                generation = generation,
                state = LibraryMark.REMOVAL_QUEUED,
            ),
        )
        return true
    }

    /**
     * 本机改名：绑定行只写草稿，不动已确认标题；返回 true 表示已由同步逻辑接管。
     *
     * - `pendingTitle` = 新标题（显示用）；
     * - `pendingTitleBaseSeq` = 第一次改名前看到的服务器版本（多次改名不重置）；
     * - `pendingTitleGen` = 本次操作世代；
     * - `confirmedTitle` = 上一次服务器确认的标题，草稿不会覆盖它。
     *
     * 纯本机 / `RESTORED` / `DETACHED` 行返回 false，调用方走原来的本机改名。
     */
    suspend fun markTitleEdited(db: AppDatabase, track: TrackEntity, title: String, nowMs: Long): Boolean {
        if (track.serverId == null || track.serverId <= 0) return false
        if (track.accountKey == null) return false
        if (track.serverSeq == null || track.serverSeq <= 0) return false
        if (track.syncState != SyncState.SYNCED.name && track.syncState != LibraryMark.PENDING_UP) return false
        val clean = title.trim()
        if (clean.isEmpty()) return false
        db.trackDao().updateExisting(
            track.copy(
                title = clean,
                localTitleOverride = clean,
                confirmedTitle = track.confirmedTitle ?: track.title,
                pendingTitle = clean,
                pendingTitleBaseSeq = track.pendingTitleBaseSeq ?: track.serverSeq,
                pendingTitleGen = nowMs,
                syncState = LibraryMark.PENDING_UP,
                updatedAtMs = nowMs,
            ),
        )
        return true
    }
}
