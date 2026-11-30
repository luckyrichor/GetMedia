package com.getmedia.app.data.backup

import com.getmedia.app.account.ApiException
import java.io.IOException

/**
 * 备份的决策规则。抽成纯函数是为了能在 JVM 单测里把边界钉死——
 * 真正的"什么时候传"由 [BackupManager] 调它，不在这里碰数据库或网络。
 */
object BackupRules {
    /** 与服务端限频同一个窗口：10 分钟。 */
    const val WINDOW_MS = 10 * 60_000L

    /** 关键写操作后的防抖：改完立刻退出也不丢，等一下再算。 */
    const val DEBOUNCE_MS = 30_000L

    /** 进入前台先等一会儿：冷启动时库和会话都还没稳。 */
    const val FOREGROUND_DELAY_MS = 5_000L

    /**
     * 登录后补检查的等待时间。
     *
     * 比前台那次短：登录时 App 早就起来了，不需要等冷启动那 5 秒；留一点时间让
     * 首次登录告知先弹出来（两个弹窗不叠在一起，先告知、关掉再问恢复）。
     */
    const val LOGIN_CHECK_DELAY_MS = 1_500L

    /** 前台停留时的检查周期，与限频窗口一致。 */
    const val TICK_MS = 10 * 60_000L

    /**
     * 该不该继续往下走。五个触发点（进前台/退后台/前台周期/写操作防抖/用户开启）
     * 都在**排协程之前**问这一句：关掉或被服务端停用时，一个网络请求都不发。
     */
    fun shouldRun(state: BackupPrefs.State): Boolean = state.enabled && state.blocked == null

    /**
     * 该不该发这次上传。
     *
     * - 关闭、被服务端停用 → 不发；
     * - **内容和上次那份完全一样、而那份还在云端 → 不发**（手动「立即备份」也一样：
     *   传上去只是多一份同样的清单，白占云端 3 份里的一个位置）；
     * - 服务端刚回过 429、还没到它说的那个时间点 → 不发，手动也不发：同一窗口里重试只会
     *   再吃一次 429。0.1.64 之前这条没拦，服务端计数里出现过"一个 10 分钟窗口 7 次"；
     * - 距上次成功不足 10 分钟 → 不发，本地先拦一道，正常路径不会撞 429（`force` 跳过这一条）。
     *
     * `lastId` 必须一起看：云端那份被删掉后 `lastId` 会清空、`lastHash` 还留着
     * （见 `BackupManager.reconcileLastBackup`），这时"内容一样"并不代表有备份可用，必须重传。
     */
    fun shouldUpload(state: BackupPrefs.State, hash: String, nowMs: Long, force: Boolean = false): Boolean {
        if (!shouldRun(state)) return false
        if (hash == state.lastHash && state.lastId != null) return false
        // 限频窗口是服务端说了算的，本地别自作主张重试。
        if (nowMs < state.throttleUntilMs) return false
        if (force) return true
        return nowMs - state.lastAtMs >= WINDOW_MS
    }
}

/** 一次上传的结果。失败分支按"用户接下来该看到什么"分类，而不是按 HTTP 状态码堆砌。 */
sealed interface BackupOutcome {
    data class Done(val id: String, val pruned: List<String>) : BackupOutcome

    /** 429：静默，等下一个窗口。 */
    data object RateLimited : BackupOutcome

    /** 413：设置页常驻「备份已停用：库太大」。 */
    data object TooLarge : BackupOutcome

    /** 422：常驻「备份已停用」，并把 detail 写进诊断记录。 */
    data class Invalid(val detail: String) : BackupOutcome

    /** 404：服务端还没有这套接口，静默跳过（设计 §5.0 ②）。 */
    data object Unsupported : BackupOutcome

    /** 401：会话失效，交给账号模块处理，备份这边不弹错。 */
    data object Unauthorized : BackupOutcome

    /** 网络或其他：留着 dirty，下个窗口再试。 */
    data class Failed(val message: String) : BackupOutcome

    companion object {
        fun of(error: Throwable): BackupOutcome = when (error) {
            is ApiException -> when (error.status) {
                413 -> TooLarge
                422 -> Invalid(error.message)
                404 -> Unsupported
                401 -> Unauthorized
                429 -> RateLimited
                else -> Failed(error.message)
            }
            is IOException -> Failed("网络不可用")
            else -> Failed("服务暂时不可用")
        }
    }
}
