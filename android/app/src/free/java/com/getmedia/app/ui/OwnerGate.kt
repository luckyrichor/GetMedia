package com.getmedia.app.ui

import androidx.compose.material3.SnackbarHostState
import androidx.compose.runtime.Composable
import com.getmedia.app.data.local.MediaKind
import com.getmedia.app.ui.components.NotAvailableDialog

/**
 * 免费版：博主批量与服务器提取都只保留占位。
 *
 * 这里刻意不 import `data/creator`、`data/serverextract` 下的任何类，也不引用真实页面 ——
 * 免费版 APK 里不应该存在这些类，靠构建产物隔离而不是靠隐藏入口。
 */
val ownerGate: OwnerGate = object : OwnerGate {
    override val batchExtract = false
    override val serverExtract = false

    @Composable
    override fun BatchExtract(onBack: () -> Unit) {
        NotAvailableDialog(title = "博主批量提取", onDismiss = onBack)
    }

    /** 免费版不会渲染这一段（`serverExtract = false` 时提取页不出现开关），保持空实现。 */
    @Composable
    override fun ServerExtract(
        snackbar: SnackbarHostState,
        onKindChange: (MediaKind) -> Unit,
        onUseLocal: (String) -> Unit,
        onGoLogin: () -> Unit,
    ) = Unit

    /** 免费版没有服务器库，也就不存在"本机缺文件还能补下载"这件事：不渲染、无文案。 */
    @Composable
    override fun ExportMissingNotice(
        missingCount: Int,
        busy: Boolean,
        message: String?,
        onDownload: () -> Unit,
        onSkip: () -> Unit,
    ) = Unit

    /** 免费版没有服务器曲库，不会有"本机独有条目要不要上传"的询问。 */
    @Composable
    override fun UploadAsk(ask: com.getmedia.app.data.cloud.CloudUploadAsk, onUpload: () -> Unit, onDecline: () -> Unit, onDismiss: () -> Unit) = Unit

    /** 免费版没有服务器曲库，不会出现"云端已移除"的确认。 */
    @Composable
    override fun RemoteRemoved(ask: com.getmedia.app.data.cloud.CloudRemovedAsk, onKeep: () -> Unit, onRemove: () -> Unit) = Unit

    @Composable
    override fun AdditionalBackupSettings() = Unit

    /** 平台授权只服务于博主批量提取（完整版能力），免费版不提供。 */
    override val platformAuth = false

    @Composable
    override fun PlatformAuth(onBack: () -> Unit) {
        NotAvailableDialog(title = "平台授权", onDismiss = onBack)
    }
}
