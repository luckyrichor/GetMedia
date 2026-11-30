package com.getmedia.app.update

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * 系统闹钟到点：查一次新版本，该发通知就发。
 *
 * 用 `goAsync()` 把广播的存活期借出来跑网络请求——不然 `onReceive` 一返回，
 * 进程随时可能被回收，请求就断了。查到结果（成功或失败）立刻 `finish()`。
 */
class UpdateTickReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent?) {
        val pending = goAsync()
        val app = context.applicationContext
        runCatching {
            UpdateChecker.backgroundCheck(app) { runCatching { pending.finish() } }
        }.onFailure { runCatching { pending.finish() } }
    }
}
