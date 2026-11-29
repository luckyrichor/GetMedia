package com.getmedia.app.data.local

import android.content.Context
import android.content.SharedPreferences
import androidx.room.withTransaction
import com.getmedia.app.data.repo.CoverCache
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File

/**
 * 把 0.1.48 及以前的"一台手机一个库"迁到"一行属于一个账号"（0.1.49）。
 *
 * 三件事，按顺序：
 *
 * 1. **认领**：登录状态下，`accountKey IS NULL` 的行划给当前账号。老版本从来没写过这一列，
 *    所以升级后第一次登录就是全部行。未登录时不动——那些行本来就属于"本机库"。
 * 2. **重算 id**：账号进了 id 的哈希（见 [LocalIds]），旧 id 全部作废。改写
 *    `tracks.id` 的同时改掉 `playlist_items.trackId`，并把封面缓存里按旧 id 命名的那份删掉。
 * 3. **搬文件**：媒体文件从 `filesDir/audio|video` 挪进 `filesDir/accounts/<账号>/audio|video`，
 *    文件名跟着新 id 走，`localPath` 同步改写。
 *
 * **幂等**：跑完一次会写一个标记，之后只在"又认领到新行"时才重跑；每一步都先看当前状态，
 * 中途被杀掉下次接着来。挪文件用 `renameTo`，跨卷失败退回复制+删源，失败就保留原路径
 * （宁可文件留在老目录，也不能让 `localPath` 指向一个不存在的位置）。
 */
object AccountScopeMigration {

    private const val PREFS = "account-scope"
    private const val KEY_DONE = "migrated-v1"

    /** 返回这次改了多少行，只用于日志/测试。 */
    suspend fun run(
        context: Context,
        db: AppDatabase = AppDatabase.get(context),
        account: String? = AccountScope.current(),
    ): Int = withContext(Dispatchers.IO) {
        val app = context.applicationContext
        val dao = db.trackDao()

        // 1) 认领。未登录时不动：没登录就没有"归属给谁"这回事。
        val claimed = if (account != null) dao.claimUnassigned(account) else 0
        if (claimed == 0 && prefs(app).getBoolean(KEY_DONE, false)) return@withContext 0

        val rows = dao.allNow()
        if (rows.isEmpty()) {
            prefs(app).edit().putBoolean(KEY_DONE, true).apply()
            return@withContext 0
        }
        val taken = rows.mapTo(HashSet()) { it.id }
        var changed = 0
        for (row in rows) {
            val expected = LocalIds.localId(row.accountKey, row.platform, row.videoId, row.serverPage)
            // 目标 id 被别人占着（历史上撞过 id 的重复行）就保留旧 id：宁可这一行 id 不合公式，
            // 也不能把两行并成一行、丢掉其中一条的文件。
            val reId = row.id != expected && expected !in taken
            val path = moveFile(app, row, if (reId) expected else row.id)
            if (reId) {
                taken.remove(row.id)
                taken.add(expected)
                db.withTransaction {
                    dao.remapPlaylistItems(row.id, expected)
                    dao.rewriteId(row.id, expected, path)
                }
                CoverCache.forget(app, row.id)
                changed++
            } else if (path != row.localPath) {
                dao.setLocalPath(row.id, path)
                changed++
            }
        }
        prefs(app).edit().putBoolean(KEY_DONE, true).apply()
        changed
    }

    /**
     * 把这一行的文件挪进账号目录，返回新的绝对路径。
     *
     * 文件不在（历史行指向已删的文件）时**原样返回**：`localPath` 保持不动，
     * 界面照旧显示"文件缺失"，而不是被改成一个同样不存在的路径。
     */
    private fun moveFile(context: Context, row: TrackEntity, targetId: Long): String? {
        val path = row.localPath ?: return null
        val src = File(path)
        if (!src.isFile) return path
        val video = MediaKind.of(row.mediaType) == MediaKind.VIDEO
        val dir = AccountScope.mediaDir(context, row.accountKey, video)
        val name = "$targetId." + if (video) "mp4" else "audio"
        val dst = File(dir, name)
        if (src.absolutePath == dst.absolutePath) return path
        // 目标已经有一份（上次跑到一半）：大小一致就认定是同一份，删掉源文件
        if (dst.isFile && dst.length() == src.length()) {
            src.delete()
            return dst.absolutePath
        }
        if (dst.exists() && !dst.delete()) return path
        if (!src.renameTo(dst)) {
            val copied = runCatching { src.copyTo(dst, overwrite = true) }.getOrNull() ?: return path
            if (copied.length() != src.length()) return path
            src.delete()
        }
        return dst.absolutePath
    }

    private fun prefs(context: Context): SharedPreferences =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
}
