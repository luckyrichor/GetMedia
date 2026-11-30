package com.getmedia.app.data.library

import com.getmedia.app.data.local.MediaKind
import java.io.IOException
import java.net.SocketTimeoutException
import kotlin.coroutines.cancellation.CancellationException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 抖音下载兜底的**换路判据**。
 *
 * 这一条判断错一次的代价是不对称的：该换没换 → 用户还是那句「所有下载地址均失败」；
 * 不该换却换了 → 服务器把**另一条**内容写进用户的行里，或者取消之后还在偷偷下载。
 * 所以两个方向都要钉住。
 */
class LocalExtractFallbackTest {

    /** 0.1.58 真机上「可能」那首歌的实际失败：抖音直链 403。 */
    @Test fun allAddressesFailedFallsBackToServer() {
        val failure = IllegalStateException("所有下载地址均失败：下载失败：HTTP 403")
        assertEquals(FallbackAction.SERVER, LocalExtractFallback.decide(failure, serverId = 102))
    }

    @Test fun networkFailuresFallBackToServer() {
        assertEquals(FallbackAction.SERVER,
            LocalExtractFallback.decide(SocketTimeoutException("timeout"), serverId = 7))
        assertEquals(FallbackAction.SERVER,
            LocalExtractFallback.decide(IOException("Software caused connection abort"), serverId = 7))
    }

    /** 抽音轨失败也是"手机端没做成"，服务器那条路还没试过。 */
    @Test fun audioTrackFailureFallsBackToServer() {
        assertEquals(FallbackAction.SERVER,
            LocalExtractFallback.decide(IllegalStateException("文件中没有音轨"), serverId = 7))
    }

    /** 取消不是失败：换路会变成"用户已经取消了，后台还在下"。 */
    @Test fun cancellationNeverFallsBack() {
        assertEquals(FallbackAction.FAIL,
            LocalExtractFallback.decide(CancellationException("下载已取消"), serverId = 102))
    }

    /** 清单恢复出来的空壳没有服务器身份，换过去必然 404。 */
    @Test fun noServerIdentityNeverFallsBack() {
        assertEquals(FallbackAction.FAIL,
            LocalExtractFallback.decide(IllegalStateException("所有下载地址均失败：HTTP 403"), serverId = null))
    }

    /** 手机端取到的是**别的作品**：服务器取同一条只会得到同样的东西，覆盖用户的行更糟。 */
    @Test fun identityMismatchNeverFallsBack() {
        val failure = IdentityMismatch("这次取到的作品、分集或媒体类型与这条不符，已保留原样")
        assertEquals(FallbackAction.FAIL, LocalExtractFallback.decide(failure, serverId = 102))
    }

    /** 判据看的是类型，不是文案：就算文案里写着「所有下载地址均失败」，也不换路。 */
    @Test fun identityMismatchIsJudgedByTypeNotByMessage() {
        val failure = IdentityMismatch("所有下载地址均失败：HTTP 403")
        assertEquals(FallbackAction.FAIL, LocalExtractFallback.decide(failure, serverId = 102))
    }

    @Test fun audioRowWithVideoFileNeedsATrim() {
        assertTrue(LocalExtractFallback.needsAudioTrack(MediaKind.AUDIO.name, hasVideoTrack = true))
    }

    @Test fun audioRowWithAudioOnlyFileIsLeftAlone() {
        assertFalse(LocalExtractFallback.needsAudioTrack(MediaKind.AUDIO.name, hasVideoTrack = false))
    }

    /** 视频行要的就是带画面的 mp4，抽掉音轨反而是错。 */
    @Test fun videoRowIsNeverTrimmed() {
        assertFalse(LocalExtractFallback.needsAudioTrack(MediaKind.VIDEO.name, hasVideoTrack = true))
    }

    /** 媒体类型字段脏了按音频处理（与 `MediaKind.of` 的默认一致）。 */
    @Test fun unknownMediaTypeIsTreatedAsAudio() {
        assertTrue(LocalExtractFallback.needsAudioTrack("", hasVideoTrack = true))
    }
}
