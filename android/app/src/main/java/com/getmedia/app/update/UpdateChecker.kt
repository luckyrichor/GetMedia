package com.getmedia.app.update

import android.content.Context
import android.content.SharedPreferences
import com.getmedia.app.BuildConfig
import com.getmedia.app.account.AccountService
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

/** 一次"有新版本"的提示。`mandatory` 由服务端 `min_version` 决定。 */
data class UpdatePrompt(
    val version: String,
    val notes: String,
    val apkUrl: String,
    val sha256: String,
    val mandatory: Boolean,
)

/**
 * 新版本检查（免费版与完整版共用）。
 *
 * 复用既有的公开接口 `GET /v2/config`：它本来就返回 `min_version` 与 `latest`
 * （版本、更新说明、APK 直链、sha256），免费通道也在白名单里，所以不需要为这件事
 * 新开一个接口，也不需要登录。
 *
 * 三条路都进同一个 [check]，区别只在"什么时候来"：
 * 1. [onForeground]——冷启动、从后台切回来（5 分钟内不重复查）；
 * 2. [periodicTick]——App 一直开着时由界面上的 1 小时定时器调；
 * 3. [backgroundCheck]——[UpdateScheduler] 的 6 小时系统闹钟，App 没打开也能提醒。
 *
 * 自我约束：
 * - 同一个版本的系统通知**一天最多一条**（[UpdateGate.shouldNotify]）：用户把通知
 *   划掉了，第二天还在，而不是"一次之后就永远消失"；
 * - 弹窗上只有「更新」与「忽略」两个出口——点「更新」后本次进程内不再弹，
 *   点「忽略」则该版本不再自动提示；
 * - 任何失败都静默：版本检查不该让开 App 变慢或报错；
 * - 设置页的「检查更新」走 [checkNow]：不受节流限制、忽略"不再提示这个版本"，
 *   并把结果（正在查 / 已是最新 / 失败）通过 [manual] 显示出来——手动动作必须有回应。
 */
object UpdateChecker {

    private const val PREFS = "app-update"
    private const val KEY_LAST_CHECK = "last-check-at"
    private const val KEY_CHECKED_VERSION = "checked-version"
    private const val KEY_IGNORED = "ignored-version"
    private const val KEY_NOTIFIED = "notified-version"
    private const val KEY_NOTIFIED_AT = "notified-at"

    /** 用户手动检查的可见结果；自动检查从不写它，保持静默。 */
    sealed class ManualCheck {
        data object Checking : ManualCheck()
        data object UpToDate : ManualCheck()
        data object Failed : ManualCheck()
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val _prompt = MutableStateFlow<UpdatePrompt?>(null)
    val prompt: StateFlow<UpdatePrompt?> = _prompt.asStateFlow()

    private val _manual = MutableStateFlow<ManualCheck?>(null)
    val manual: StateFlow<ManualCheck?> = _manual.asStateFlow()

    private var checking = false

    /** 本次进程里点过「更新」（或已经打开过下载页）的版本；下次启动会重新提示。 */
    @Volatile
    private var snoozedVersion: String? = null

    /**
     * 冷启动 / 回前台。5 分钟内不重复查，其余情况一律查一次——
     * 「打开 App 就该知道有没有新版」是这里的硬要求。
     */
    fun onForeground(context: Context) {
        val app = context.applicationContext
        val prefs = app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val now = System.currentTimeMillis()
        val due = UpdateGate.shouldCheckOnForeground(
            now = now,
            lastCheckAt = prefs.getLong(KEY_LAST_CHECK, 0L),
            checkedVersion = prefs.getString(KEY_CHECKED_VERSION, null),
            currentVersion = BuildConfig.VERSION_NAME,
        )
        if (!due) return
        check(app, prefs, now, manual = false)
    }

    /** App 一直开着：界面上的定时器每小时调一次，节流交给 [UpdateGate.AUTO_INTERVAL_MS]。 */
    fun periodicTick(context: Context) {
        val app = context.applicationContext
        val prefs = app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val now = System.currentTimeMillis()
        val due = UpdateGate.shouldCheck(
            now = now,
            lastCheckAt = prefs.getLong(KEY_LAST_CHECK, 0L),
            checkedVersion = prefs.getString(KEY_CHECKED_VERSION, null),
            currentVersion = BuildConfig.VERSION_NAME,
        )
        if (!due) return
        check(app, prefs, now, manual = false)
    }

    /**
     * 后台闹钟叫醒（App 可能没在前台，甚至进程是刚拉起来的）。
     *
     * 查到新版时除了发通知，也会把 [prompt] 写上：用户点开 App 就能看到更新说明，
     * 不用再等下一次检查。
     *
     * @param onDone 查询结束（无论成功失败）时回调，[UpdateTickReceiver] 用它收尾。
     */
    fun backgroundCheck(context: Context, onDone: () -> Unit) {
        val app = context.applicationContext
        val prefs = app.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        check(app, prefs, System.currentTimeMillis(), manual = false, onDone = onDone)
    }

    /** 用户主动检查（设置页「检查更新」）。忽略节流与"不再提示这个版本"。 */
    fun checkNow(context: Context) {
        val app = context.applicationContext
        check(app, app.getSharedPreferences(PREFS, Context.MODE_PRIVATE), System.currentTimeMillis(), manual = true)
    }

    private fun check(
        app: Context,
        prefs: SharedPreferences,
        now: Long,
        manual: Boolean,
        onDone: (() -> Unit)? = null,
    ) {
        synchronized(this) {
            if (checking) {
                onDone?.invoke()
                return
            }
            checking = true
        }
        if (manual) _manual.value = ManualCheck.Checking
        scope.launch {
            try {
                val config = AccountService.api.config()
                // 只有查成功才推进计时器：网络失败时下次进前台还能再试。
                // 版本号一起记，用来判断"这次记录属于哪个版本"。
                prefs.edit()
                    .putLong(KEY_LAST_CHECK, now)
                    .putString(KEY_CHECKED_VERSION, BuildConfig.VERSION_NAME)
                    .apply()
                val latest = config.latest
                // 免费版只认 free 链接，拿不到就本次不提示（见 UpdateTarget）
                val link = latest?.let { UpdateTarget.pick(it, BuildConfig.FLAVOR == "free") }
                if (latest == null || link == null || !AppVersion.isNewer(latest.version, BuildConfig.VERSION_NAME)) {
                    if (manual) _manual.value = ManualCheck.UpToDate
                    return@launch
                }
                // 自动检查尊重"已打开过下载页"与"已忽略这个版本"；手动检查是明确动作，一律照给。
                if (!manual) {
                    val ignored = prefs.getString(KEY_IGNORED, null) == latest.version
                    if (ignored || snoozedVersion == latest.version) return@launch
                }
                val mandatory = AppVersion.isNewer(config.minVersion, BuildConfig.VERSION_NAME)
                _prompt.value = UpdatePrompt(
                    version = latest.version,
                    notes = latest.notes,
                    apkUrl = link.apk,
                    sha256 = link.sha256,
                    mandatory = mandatory,
                )
                // 弹窗本身就是手动检查的结果，不再额外显示提示文字。
                _manual.value = null
                val shouldNotify = UpdateGate.shouldNotify(
                    now = now,
                    notifiedVersion = prefs.getString(KEY_NOTIFIED, null),
                    notifiedAt = prefs.getLong(KEY_NOTIFIED_AT, 0L),
                    latestVersion = latest.version,
                )
                if (shouldNotify) {
                    UpdateNotifications.notify(app, latest.version, latest.notes, link.apk)
                    prefs.edit()
                        .putString(KEY_NOTIFIED, latest.version)
                        .putLong(KEY_NOTIFIED_AT, now)
                        .apply()
                }
            } catch (_: Exception) {
                // 静默：网络、解析、未初始化都按"这次没查到"处理
                if (manual) _manual.value = ManualCheck.Failed
            } finally {
                checking = false
                onDone?.invoke()
            }
        }
    }

    /** 关掉提示，本次进程内不再为这个版本弹窗（打开下载页之后调用）。 */
    fun snooze() {
        snoozedVersion = _prompt.value?.version
        _prompt.value = null
    }

    /** 不再提示这个版本（直到更新的版本出现）。 */
    fun ignoreCurrent(context: Context) {
        val version = _prompt.value?.version ?: return
        context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit().putString(KEY_IGNORED, version).apply()
        _prompt.value = null
    }

    /** 清掉手动检查的结果文字（设置页在几秒后调用）。 */
    fun clearManual() {
        _manual.value = null
    }
}
