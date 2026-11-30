package com.getmedia.app.update

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * 开机 / 覆盖安装之后重新排上后台检查闹钟。
 *
 * 系统闹钟在重启后会清空，不重新排的话「App 没打开也能收到更新提醒」就只对
 * 那次开机有效。覆盖安装（`MY_PACKAGE_REPLACED`）同理——升级到新版之后
 * 闹钟同样会丢。
 */
class UpdateBootReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent?) {
        when (intent?.action) {
            Intent.ACTION_BOOT_COMPLETED,
            Intent.ACTION_MY_PACKAGE_REPLACED,
            -> UpdateScheduler.schedule(context.applicationContext)
        }
    }
}
