package com.getmedia.app.data.localextract

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 「实际请求地址」这一行的内容契约。
 *
 * 重点不是格式好看，而是**能活到用户看到的诊断里**：`DiagnosticArchive.sanitize()`
 * 会把含 `http(s)://` 的整段换成「地址已省略」、含敏感词的整行抹掉。这两条一旦踩中，
 * 这一行等于没写，所以下面每个用例都在钉这个。
 */
class RequestDigestTest {

    /** 与 `DiagnosticArchive.sanitize()` 里的两条规则逐字一致（复制过来当断言用）。 */
    private val sensitive = Regex("(?i)cookie|authorization|password|密码|token|session|api[_-]?key|secret|凭据")
    private val urlLike = Regex("https?://\\S+")

    private fun survives(line: String) {
        assertFalse("这一行会被 sanitize 抹掉：$line", sensitive.containsMatchIn(line))
        assertFalse("这一行会被 sanitize 替换地址：$line", urlLike.containsMatchIn(line))
    }

    @Test fun keepsHostAndPathButDropsQueryValues() {
        val line = RequestDigest.of(
            "https://aweme.snssdk.com/aweme/v1/playwm/?video_id=v0300fg&ratio=720p&line=0",
        )
        assertEquals("aweme.snssdk.com/aweme/v1/playwm/ 参数[line,ratio,video_id]", line)
        survives(line)
    }

    /** `playwm` 与 `play` 的差别正是抖音 403 排查的关键：路径必须原样留着。 */
    @Test fun distinguishesPlayFromPlayWm() {
        val wm = RequestDigest.of("https://aweme.snssdk.com/aweme/v1/playwm/?video_id=1")
        val raw = RequestDigest.of("https://aweme.snssdk.com/aweme/v1/play/?video_id=1")
        assertTrue(wm.contains("/playwm/"))
        assertTrue(raw.contains("/play/"))
    }

    /** 签名、`expires` 这类值本身就是凭据，一个字节都不能留。 */
    @Test fun neverLeaksParameterValues() {
        val line = RequestDigest.of(
            "https://v3-web.douyinvod.com/abc/def/video.mp4?a=1&expires=1999999999&signature=deadbeef",
        )
        assertFalse(line, line.contains("deadbeef"))
        assertFalse(line, line.contains("1999999999"))
        assertTrue(line, line.startsWith("v3-web.douyinvod.com/abc/def/video.mp4"))
        survives(line)
    }

    /** `cookie_enabled` 里带 cookie：不过滤掉就会让整行被抹，只剩数量也是有效信息。 */
    @Test fun hidesParameterNamesThatTripTheSanitizer() {
        val line = RequestDigest.of(
            "https://www.douyin.com/aweme/v1/web/aweme/detail/?aid=6383&aweme_id=742&cookie_enabled=true",
        )
        assertEquals(
            "www.douyin.com/aweme/v1/web/aweme/detail/ 参数[aid,aweme_id，另略 1 个]",
            line,
        )
        survives(line)
    }

    @Test fun reportsCountWhenEveryParameterNameIsSensitive() {
        val line = RequestDigest.of("https://www.douyin.com/x/?msToken=abc&sessionid=def")
        assertEquals("www.douyin.com/x/ 参数[已略 2 个]", line)
        survives(line)
    }

    @Test fun saysNoParameterWhenThereIsNone() {
        assertEquals("www.iesdouyin.com/share/video/742/ 无参数",
            RequestDigest.of("https://www.iesdouyin.com/share/video/742/"))
    }

    @Test fun blankPathFallsBackToSlash() {
        assertEquals("aweme.snssdk.com/ 无参数", RequestDigest.of("https://aweme.snssdk.com"))
    }

    @Test fun unparsableUrlSaysSo() {
        assertEquals("无法解析的地址", RequestDigest.of("not a url"))
    }
}
