package com.getmedia.app.ui

import androidx.compose.material3.SnackbarHostState
import androidx.compose.runtime.Composable
import com.getmedia.app.data.cloud.CloudRemovedAsk
import com.getmedia.app.data.cloud.CloudUploadAsk
import com.getmedia.app.data.local.MediaKind
import com.getmedia.app.ui.screen.CloudRemovedDialog
import com.getmedia.app.ui.screen.CreatorBatchScreen
import com.getmedia.app.ui.screen.ExportMissingNoticeBody
import com.getmedia.app.ui.screen.ServerExtractPanel
import com.getmedia.app.ui.screen.UploadAskDialog
import com.getmedia.app.ui.screen.LibrarySyncSettings
import com.getmedia.app.ui.screen.PlatformAuthScreen

/** 完整版：博主批量与服务器提取都接真实实现（`data/creator`、`data/serverextract` 只在 full 源码集里）。 */
val ownerGate: OwnerGate = object : OwnerGate {
    override val batchExtract = true
    override val serverExtract = true

    @Composable
    override fun BatchExtract(onBack: () -> Unit) {
        CreatorBatchScreen(onBack = onBack)
    }

    @Composable
    override fun ServerExtract(
        snackbar: SnackbarHostState,
        onKindChange: (MediaKind) -> Unit,
        onUseLocal: (String) -> Unit,
        onGoLogin: () -> Unit,
    ) {
        ServerExtractPanel(
            snackbar = snackbar,
            onKindChange = onKindChange,
            onUseLocal = onUseLocal,
            onGoLogin = onGoLogin,
        )
    }

    /** 真实实现只存在于 full 源码集（`ExportMissingNoticeBody`），free 产物里查不到这个类名。 */
    @Composable
    override fun ExportMissingNotice(
        missingCount: Int,
        busy: Boolean,
        message: String?,
        onDownload: () -> Unit,
        onSkip: () -> Unit,
    ) = ExportMissingNoticeBody(
        missingCount = missingCount,
        busy = busy,
        message = message,
        onDownload = onDownload,
        onSkip = onSkip,
    )

    /** 上传确认弹窗：文案与按钮都在 `UploadAskDialog` 里，free 产物里没有这个类。 */
    @Composable
    override fun UploadAsk(ask: CloudUploadAsk, onUpload: () -> Unit, onDecline: () -> Unit, onDismiss: () -> Unit) =
        UploadAskDialog(ask = ask, onUpload = onUpload, onDecline = onDecline, onDismiss = onDismiss)

    /** 云端墓碑确认：保留（脱钩留文件）或删除（连同本机文件一起移除）。 */
    @Composable
    override fun RemoteRemoved(ask: CloudRemovedAsk, onKeep: () -> Unit, onRemove: () -> Unit) =
        CloudRemovedDialog(ask = ask, onKeep = onKeep, onRemove = onRemove)

    @Composable
    override fun AdditionalBackupSettings() = LibrarySyncSettings()

    /** 平台授权页（B 站扫码 / 抖音 App 内登录）只在完整版源码集里。 */
    override val platformAuth = true

    /** 返回栏由调用方的二级页外壳提供，这里只放内容。 */
    @Composable
    override fun PlatformAuth(onBack: () -> Unit) {
        PlatformAuthScreen()
    }
}
