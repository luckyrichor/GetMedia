package com.getmedia.app.update

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent

/**
 * 后台「有没有新版」的定时闹钟。
 *
 * 为什么是 AlarmManager 而不是 WorkManager / 服务端推送：
 * - 服务端推送要 FCM（国内基本不通）或厂商推送通道，还得给每台设备发 token，
 *   为"提醒更新"这件事不值当，所以不做；
 * - WorkManager 要多引一个依赖，而这里只需要"每几小时醒一次、发个通知"，
 *   系统闹钟就够了。
 *
 * 用的是**不精确**闹钟（`setInexactRepeating`）：不需要 `SCHEDULE_EXACT_ALARM`
 * 权限，代价是系统在省电模式下会把它往后挪，实际间隔可能比 6 小时长。
 * 对"提醒更新"来说够用——真着急的用户打开 App 就会查一次（见 [UpdateChecker.onForeground]）。
 *
 * 闹钟在重启后会丢，所以 [UpdateBootReceiver] 收到开机广播时重新排一次；
 * 每次 App 启动也会重排一次（重复排同一个 PendingIntent 是覆盖，不会叠加）。
 */
object UpdateScheduler {

    /** 后台检查间隔：6 小时。 */
    const val INTERVAL_MS = 6 * 60 * 60 * 1000L

    const val ACTION_TICK = "com.getmedia.app.UPDATE_TICK"

    private const val REQUEST_CODE = 4302

    fun schedule(context: Context) {
        val manager = context.getSystemService(AlarmManager::class.java) ?: return
        val pending = pendingIntent(context) ?: return
        val firstAt = System.currentTimeMillis() + INTERVAL_MS
        runCatching {
            manager.setInexactRepeating(AlarmManager.RTC, firstAt, INTERVAL_MS, pending)
        }
    }

    fun cancel(context: Context) {
        val manager = context.getSystemService(AlarmManager::class.java) ?: return
        pendingIntent(context)?.let { runCatching { manager.cancel(it) } }
    }

    private fun pendingIntent(context: Context): PendingIntent? = runCatching {
        val intent = Intent(context, UpdateTickReceiver::class.java).setAction(ACTION_TICK)
        PendingIntent.getBroadcast(
            context,
            REQUEST_CODE,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }.getOrNull()
}
