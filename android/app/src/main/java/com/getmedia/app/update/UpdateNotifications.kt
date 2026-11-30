package com.getmedia.app.update

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat

/**
 * 新版本通知。
 *
 * 与导出通知分开一个渠道：用户可以在系统设置里单独关掉"版本提醒"，不影响导出进度。
 * 通知权限被拒（Android 13+）时这里静默失败——App 内的弹窗仍然会显示，提醒不会丢。
 */
object UpdateNotifications {

    const val CHANNEL_ID = "getmedia:update"
    const val NOTIFY_ID = 4301

    private const val PREFS = "app-update"
    private const val KEY_PERMISSION_ASKED = "notif-permission-asked"

    /** 系统层面允许发通知吗（Android 13 起要运行时授权）。 */
    fun canNotify(context: Context): Boolean =
        ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED

    /**
     * 要不要问一次通知权限。
     *
     * 只在**查到新版本**时问：那正是"这条提醒马上要发、却没有权限"的时刻，用户
     * 能明白为什么要给。整个安装期只问一次，拒了就不再纠缠（App 内弹窗照常）。
     */
    fun shouldAskPermission(context: Context): Boolean {
        if (canNotify(context)) return false
        return !context.applicationContext
            .getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .getBoolean(KEY_PERMISSION_ASKED, false)
    }

    fun markPermissionAsked(context: Context) {
        context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit().putBoolean(KEY_PERMISSION_ASKED, true).apply()
    }

    fun ensureChannel(context: Context) {
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        if (manager.getNotificationChannel(CHANNEL_ID) != null) return
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "版本更新", NotificationManager.IMPORTANCE_DEFAULT).apply {
                description = "有新版本可以下载时提醒（同一版本一天最多一次）"
                setShowBadge(true)
            },
        )
    }

    fun notify(context: Context, version: String, notes: String, apkUrl: String) {
        if (!canNotify(context)) return
        ensureChannel(context)
        val manager = context.getSystemService(NotificationManager::class.java) ?: return
        val text = notes.lineSequence().firstOrNull { it.isNotBlank() }?.trim().orEmpty()
        val open = if (apkUrl.isNotBlank()) downloadIntent(context, apkUrl) else null
        val builder = NotificationCompat.Builder(context, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.stat_sys_download_done)
            .setContentTitle("GetMedia $version 可以更新了")
            .setContentText(text.ifBlank { "有新版本可用，点按下载" })
            .setStyle(NotificationCompat.BigTextStyle().bigText(text.ifBlank { "有新版本可用，点按下载" }))
            .setAutoCancel(true)
            .setOnlyAlertOnce(true)
        if (open != null) builder.setContentIntent(open)
        runCatching { manager.notify(NOTIFY_ID, builder.build()) }
    }

    private fun downloadIntent(context: Context, apkUrl: String): PendingIntent? = runCatching {
        val intent = Intent(Intent.ACTION_VIEW, Uri.parse(apkUrl)).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        PendingIntent.getActivity(
            context, 0, intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }.getOrNull()
}
