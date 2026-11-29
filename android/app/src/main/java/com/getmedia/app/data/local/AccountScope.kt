package com.getmedia.app.data.local

import android.content.Context
import com.getmedia.app.account.SessionStore
import java.io.File

/**
 * 曲库的账号作用域（0.1.49）。
 *
 * 以前本机曲库是**一台手机一个库**：换账号只是换令牌，`tracks` 里的行一条都不动，
 * 于是 B 账号登录后照样看得见 A 账号的条目——用户看到的就是"切账号没做隔离"。
 *
 * 现在一行属于谁由 [TrackEntity.accountKey] 决定，读写都按它筛：
 *
 * - **登录中**：只看 `accountKey == 登录名` 的行，新建的行也写上登录名；
 * - **未登录**：只看 `accountKey IS NULL` 的行（纯本机使用，从没归属过账号）。
 *
 * 登录名的归一化只有一处：[norm]。服务端 `login_name_norm` 本身就是小写唯一，
 * 所以这里跟着小写，大小写不同的写法不会裂成两份数据。
 *
 * **目录也跟着账号走**：媒体文件从 `filesDir/audio|video` 挪到
 * `filesDir/accounts/<dirName>/audio|video`，删账号、清数据时按目录整体处理，
 * 不会碰到别人的文件。
 */
object AccountScope {

    /** 当前会话的登录名；未登录为 null。 */
    fun current(): String? = SessionStore.current.value?.loginName?.trim()?.takeIf { it.isNotEmpty() }

    /** 归一化：小写、去空白。null / 空串都归一成空串（表示"未登录"）。 */
    fun norm(account: String?): String = account?.trim()?.lowercase().orEmpty()

    /**
     * 账号的目录名。登录名只允许 `[A-Za-z0-9_-]`（见 `AccountRules`），
     * 这里仍然按白名单转一遍：目录名会被拼进路径，不赌上游一定守规矩。
     */
    fun dirName(account: String?): String {
        val n = norm(account)
        if (n.isEmpty()) return "local"
        val safe = buildString(n.length) {
            n.forEach { c -> append(if (c.isLetterOrDigit() || c == '-' || c == '_') c else '_') }
        }
        return "a_$safe"
    }

    /** 该账号的媒体根目录：`filesDir/accounts/<dirName>`。 */
    fun root(context: Context, account: String?): File =
        File(File(context.applicationContext.filesDir, "accounts"), dirName(account))

    /** 该账号放音频/视频的目录（已 mkdirs）。 */
    fun mediaDir(context: Context, account: String?, video: Boolean): File =
        File(root(context, account), if (video) "video" else "audio").apply { mkdirs() }

    /** 0.1.48 及以前所有媒体都直接放在 `filesDir/audio|video` 下，迁移时按这个认老文件。 */
    fun legacyDir(context: Context, video: Boolean): File =
        File(context.applicationContext.filesDir, if (video) "video" else "audio")
}
