package com.getmedia.app.data.local

import java.nio.ByteBuffer
import java.security.MessageDigest

/**
 * 本地行 id 的唯一算法：`-(sha256("<账号>|<platform>:<key>") 的低 63 位)`，必须为负数。
 *
 * 手机直提取与服务器提取共用它，所以同一作品不论从哪条路进来都落**同一行**，
 * 重复提取是幂等的（[TrackDao.upsertLocal] 会保留收藏、分类、重命名与入库时间）。
 *
 * 从 [com.getmedia.app.data.localextract.DirectExtractor] 抽出来单独放，
 * 是为了让 full 版的服务器提取能复算同一个 id，而不必复制一遍哈希逻辑。
 *
 * **账号进哈希**（0.1.49）：两个账号都收藏了同一个抖音作品时，如果 id 只由
 * `platform:key` 决定，后一个账号的行会撞上先插进去的那行主键，`insertIgnore`
 * 静默丢弃 → 那个条目在第二个账号里永远不出现。把账号混进哈希之后，
 * 两个账号各有各的行，互不干扰。未登录（`account == null`）走空作用域。
 *
 * 代价是**老数据的 id 全都要重算**：升级后由 [AccountScopeMigration] 按新公式
 * 改写 `tracks.id` 与 `playlist_items.trackId`，并把媒体文件挪进账号目录。
 */
object LocalIds {

    /**
     * 算 id 用的键：**B 站多 P 必须带页码**，其余平台就是作品 id。
     *
     * B 站一个链接下可能有多个分 P，服务器把它们存成同一个 `video_id` 的若干行
     * （`page` 不同）。若键里不带页码，P2 就会算出和 P1 相同的 id，直接覆盖 P1。
     * 这条规则手机直提取（[com.getmedia.app.data.localextract.DirectLink]）与服务器提取
     * 共用一处，改动只改这里。
     *
     * **幂等**：`videoId` 已经带了 `-pN` 后缀就直接返回。两个原因——
     * 1. 手机直提取写进库的 `videoId` 本身就是键形态（`BV1xx-p2`），快照把它原样带上，
     *    恢复时再拼一次就会变成 `BV1xx-p2-p2`，每往返一次后缀长一截、id 也跟着变；
     * 2. 恢复要能算回和原行相同的 id，否则同一台设备恢复一次就多一条重复。
     */
    fun key(platform: String, videoId: String, page: Int): String {
        if (page <= 1 || !platform.equals("bilibili", ignoreCase = true)) return videoId
        return if (videoId.endsWith("-p$page")) videoId else "$videoId-p$page"
    }

    /** 带账号作用域的 id。[account] 为 null / 空表示未登录的本机库。 */
    fun localId(account: String?, platform: String, key: String): Long {
        val scope = AccountScope.norm(account)
        val seed = if (scope.isEmpty()) "$platform:$key" else "$scope|$platform:$key"
        val bytes = MessageDigest.getInstance("SHA-256").digest(seed.toByteArray())
        val positive = ByteBuffer.wrap(bytes).long and Long.MAX_VALUE
        return -(positive.takeIf { it > 0 } ?: 1L)
    }

    /** Existing rows keep their ids; new rows get a type-specific id. */
    fun typedId(account: String?, platform: String, key: String, kind: MediaKind): Long =
        localId(account, "typed:${kind.name}:${platform.lowercase()}", key)

    suspend fun preferredId(dao: TrackDao, account: String?, platform: String, key: String, kind: MediaKind): Long {
        val typed = typedId(account, platform, key, kind)
        if (dao.byId(typed) != null) return typed
        val old = localId(account, platform, key)
        val existing = dao.byId(old)
        return if (existing?.mediaType.equals(kind.name, ignoreCase = true)) old else typed
    }

    /** 按 [key] 的规则先归一键再算 id；两条提取路径都该用这个重载。 */
    fun localId(account: String?, platform: String, videoId: String, page: Int): Long =
        localId(account, platform, key(platform, videoId, page))
}
