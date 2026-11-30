package com.getmedia.app.ui.screen

import android.Manifest
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.platform.LocalContext
import com.getmedia.app.update.UpdateNotifications

/**
 * 查到新版本时顺手要一次通知权限（Android 13+）。
 *
 * 之前权限只在「导出」流程里请求，没导出过的用户根本收不到任务栏那条更新提醒——
 * 于是"有新版本"只在 App 内弹窗里出现，人一走开就错过了。这里把请求挪到
 * "正好要发这条通知"的时刻，理由对用户是清楚的：给权限才收得到更新提醒。
 *
 * 只问一次：拒了就靠 App 内弹窗，不再纠缠（见 [UpdateNotifications.shouldAskPermission]）。
 */
@Composable
fun AskUpdateNotificationPermission() {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
    val context = LocalContext.current
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        UpdateNotifications.markPermissionAsked(context)
    }
    LaunchedEffect(Unit) {
        if (!UpdateNotifications.shouldAskPermission(context)) return@LaunchedEffect
        // 先记"问过了"再弹：中途进程被杀也不会下次又冒出来。
        UpdateNotifications.markPermissionAsked(context)
        launcher.launch(Manifest.permission.POST_NOTIFICATIONS)
    }
}
