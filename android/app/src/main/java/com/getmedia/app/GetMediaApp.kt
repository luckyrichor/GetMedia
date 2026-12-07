package com.getmedia.app

import android.app.Application
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

class GetMediaApp : Application() {

    private val startup = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onCreate() {
        super.onCreate()
        com.getmedia.app.data.repo.DiagnosticsStore.initialize(this)
        com.getmedia.app.account.AccountService.initialize(this)
        com.getmedia.app.data.backup.BackupManager.initialize(this)
        // 新版本提醒的后台闹钟：每 6 小时醒一次查有没有新版。
        // 重复排同一个 PendingIntent 是覆盖，不会叠加；重启由 UpdateBootReceiver 补排。
        runCatching { com.getmedia.app.update.UpdateScheduler.schedule(this) }
        // 曲库按账号隔离（0.1.49）：老数据的行还没有归属、id 也还是旧公式，
        // 这里在后台认领 + 重算 + 把媒体文件挪进账号目录。界面按账号筛，
        // 所以迁移没跑完之前列表是空的，跑完自然出现（几百行也就几十毫秒）。
        startup.launch {
            runCatching { com.getmedia.app.data.local.AccountScopeMigration.run(this@GetMediaApp) }
            val now = System.currentTimeMillis()
            java.io.File(filesDir, "accounts").listFiles().orEmpty().filter { it.isDirectory }.forEach { account ->
                com.getmedia.app.data.repo.EditFileHistory(java.io.File(account, "edit-history")).prune(now)
            }
        }
    }
}
