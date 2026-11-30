package com.getmedia.app.data.library

import com.getmedia.app.data.local.MediaKind
import kotlin.coroutines.cancellation.CancellationException

/** 本机提取失败之后的分岔：换服务器，或者把这次失败原样抛给用户。 */
internal enum class FallbackAction {
    /** 手机端这条路走不通，改让服务器去取同一条。 */
    SERVER,

    /** 换路没有意义（或者不该换），直接报失败。 */
    FAIL,
}

/**
 * 本机提取「拿到的不是这条」时抛这个，和网络/平台失败区分开。
 *
 * 分开的理由是决定性的：作品对不上说明手机端解析到的是**另一条内容**，
 * 让服务器再取一遍只会拿到同一条错的内容，反而把用户原本的条目覆盖掉。
 */
internal class IdentityMismatch(message: String) : IllegalStateException(message)

/**
 * 抖音下载兜底规则 —— 纯函数，不碰网络、磁盘、Room，单测直接喂值。
 *
 * 背景（0.1.58 未结案的 403）：抖音的媒体直链是带签名的短时效地址，手机端解析出来的
 * 那一条在 `aweme.snssdk.com` 上会被拒（同一地址用 curl 复刻却 200，说明平台按客户端
 * 返回不同内容）。既然本机这条路对个别作品无解，就退一步：**手机端完全不用**，
 * 让服务器（Playwright 桥接）取同一条，再把字节拉回来。
 *
 * 但兜底不能无条件——[decide] 就是那条线。
 */
internal object LocalExtractFallback {

    /**
     * 这次失败该不该改走服务端。
     *
     * 不换路的三种：
     * 1. **用户取消**：`CancellationException` 不是失败，换路会变成"取消后仍在偷偷下载"；
     * 2. **没有服务器身份**（清单恢复出来的空壳）：服务器上根本没有这条，换过去必然 404；
     * 3. **身份不符**（[IdentityMismatch]）：手机端取到的是别的作品/分集/类型，
     *    服务器取同一条只会得到同样的东西，把用户的行覆盖掉更糟。
     *
     * 其余一律换路：`所有下载地址均失败：HTTP 403`、超时、断流、抽音轨失败、
     * 平台接口改版——这些的共同点是"手机端这次没拿到字节"，服务器有独立的一条链路。
     */
    fun decide(failure: Throwable, serverId: Long?): FallbackAction = when {
        failure is CancellationException -> FallbackAction.FAIL
        failure is IdentityMismatch -> FallbackAction.FAIL
        serverId == null -> FallbackAction.FAIL
        else -> FallbackAction.SERVER
    }

    /**
     * 服务端给回来的整段 mp4 要不要在手机上抽出纯音轨。
     *
     * 只在「这条要的是音频，而服务器给的文件里带画面」时为真。服务器按 `kind` 提取时
     * 一般已经是纯音频，这一条是防"服务器没做音轨分离、直接把 `aweme/v1/play` 的整段
     * 视频存成 audio 行"——那种文件能播但体积翻几倍，也会让 `audioFormat` 说谎。
     */
    fun needsAudioTrack(mediaType: String, hasVideoTrack: Boolean): Boolean =
        hasVideoTrack && MediaKind.of(mediaType) == MediaKind.AUDIO
}
