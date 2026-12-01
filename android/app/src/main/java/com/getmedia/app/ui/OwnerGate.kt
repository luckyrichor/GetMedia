package com.getmedia.app.ui

import androidx.compose.material3.SnackbarHostState
import androidx.compose.runtime.Composable
import com.getmedia.app.data.cloud.CloudRemovedAsk
import com.getmedia.app.data.cloud.CloudUploadAsk
import com.getmedia.app.data.local.MediaKind

/**
 * 完整版能力接缝。
 *
 * `main` 只依赖这个接口，具体实现在风味源码集里：
 * - `free`：只弹"暂未开放"，不 import 任何重型功能的类；
 * - `full`：打开真实的博主批量页面、服务器提取面板。
 *
 * 这样做是为了让免费版产物里**不存在**重型功能的代码（反编译可验证），
 * 而不是"有代码但把入口藏起来"。
 */
interface OwnerGate {
    /** 当前风味是否具备博主批量能力。 */
    val batchExtract: Boolean

    /** 当前风味是否具备"链接交给服务器提取"能力（P0-1）。免费版为 false，提取页不出现这个开关。 */
    val serverExtract: Boolean

    @Composable
    fun BatchExtract(onBack: () -> Unit)

    /**
     * 服务器提取面板：输入、四段进度、队列与失败卡片都在实现里。
     * 调用方只负责把它放进提取页的滚动容器，并复用自己的 snackbar。
     *
     * @param onKindChange 面板里切了音频/视频要报上来，提取页的标题得跟着当前模式的选择走。
     * @param onUseLocal 服务器侧原因失败时的出路：切回本机提取，并把这条链接带过去。
     * @param onGoLogin 未登录、或账号无权时的出路：切到"我的"页打开登录。
     */
    @Composable
    fun ServerExtract(
        snackbar: SnackbarHostState,
        onKindChange: (MediaKind) -> Unit,
        onUseLocal: (String) -> Unit,
        onGoLogin: () -> Unit,
    )

    /**
     * 导出确认页里「其中 N 项在本机找不到文件」整块（那句文案只存在于 full 源码集）。
     *
     * - `free`：空实现，不渲染、不持有任何文案；这些项只会在摘要里按"本机文件缺失"记失败。
     * - `full`：显示条数，给「先下载这 N 项」（走阶段 6 的统一下载入口）与「跳过这 N 项」。
     *
     * @param busy 正在下载：按钮禁用并显示进度，避免重复点。
     * @param message 上一次下载的结果（含失败原因），成功后为空。
     * @param onDownload 点了先下载：父级按统一入口逐条补齐，再让列表自然刷新。
     * @param onSkip 点了跳过：父级把这批 id 从本次导出里剔掉，计数重算。
     */
    @Composable
    fun ExportMissingNotice(
        missingCount: Int,
        busy: Boolean,
        message: String?,
        onDownload: () -> Unit,
        onSkip: () -> Unit,
    )

    /**
     * 「有 N 条只在这台手机上，上传到账号 X？」的一次性确认（P0-2 阶段 3）。
     *
     * - `free`：空实现——免费版没有服务器曲库，这个询问永远不会出现；
     * - `full`：真实的确认弹窗，文案只存在于 full 源码集。
     *
     * @param onUpload 点了上传：该账号以后自动同步，不再问。
     * @param onDecline 点了暂不上传：该账号以后不问、也不自动传。
     */
    @Composable
    fun UploadAsk(ask: CloudUploadAsk, onUpload: () -> Unit, onDecline: () -> Unit, onDismiss: () -> Unit)

    /**
     * 「云端已移除 N 项，本机文件还在」的批量确认（P0-2 阶段 5）。
     *
     * - `free`：空实现——免费版没有服务器曲库，这个状态不可能出现；
     * - `full`：两个动作都必须有结果——「保留」脱钩留文件，「删除」连同本机文件一起移除。
     *   没有"稍后处理"（0.1.58）：那个出口不改任何状态，标记留着，于是每次启动都再问一遍。
     */
    @Composable
    fun RemoteRemoved(ask: CloudRemovedAsk, onKeep: () -> Unit, onRemove: () -> Unit)

    @Composable
    fun AdditionalBackupSettings()

    /**
     * 当前风味是否具备「平台授权」能力（P2e）。
     *
     * 它服务的是博主批量提取——把用户自己的登录态交给服务器，让服务端用这份登录态去抓。
     * 批量提取本身就是完整版能力，所以免费版不给这个入口，页面与 WebView 也只在 full 源码集里。
     */
    val platformAuth: Boolean

    /**
     * 平台授权页：B 站扫码、抖音在 App 内登录，成功后登录态直接存到服务端该账号名下。
     *
     * - `free`：只弹"暂未开放"，不 import 平台授权页与抖音登录 Activity；
     * - `full`：真实页面。
     *
     * @param onBack 页面左上角返回（与系统返回键同一条路）。
     */
    @Composable
    fun PlatformAuth(onBack: () -> Unit)
}
