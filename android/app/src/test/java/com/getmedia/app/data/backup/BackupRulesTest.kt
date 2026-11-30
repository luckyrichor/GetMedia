package com.getmedia.app.data.backup

import com.getmedia.app.account.ApiException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import java.net.SocketTimeoutException

class BackupRulesTest {

    private fun state(
        enabled: Boolean = true,
        lastHash: String? = "h1",
        lastAtMs: Long = 0,
        lastId: String? = "bkp1",
        blocked: String? = null,
        throttle: Long = 0,
    ) = BackupPrefs.State(
        enabled = enabled, lastHash = lastHash, lastAtMs = lastAtMs, lastId = lastId, blocked = blocked,
        throttleUntilMs = throttle,
    )

    private val now = 1_800_000_000_000L

    @Test
    fun uploadsWhenHashChangedAndWindowPassed() {
        assertTrue(BackupRules.shouldUpload(state(lastHash = "old"), "new", now))
    }

    @Test
    fun skipsWhenNothingChanged() {
        assertFalse("内容一样、云端那份还在：不传", BackupRules.shouldUpload(state(lastHash = "same"), "same", now))
    }

    /**
     * 「内容一样」只有在**云端确实还有那份**时才成立。
     *
     * 云端那份被删掉（另一台设备、网页、运营清理）时 `reconcileLastBackup` 会清 `lastId`
     * 但保留 `lastHash`——这时内容虽然没变，备份却不存在了，必须重传。
     */
    @Test
    fun sameContentIsUploadedAgainWhenTheCloudCopyIsGone() {
        assertTrue(
            "云端那份没了（lastId 已清空），一样的清单也要重传",
            BackupRules.shouldUpload(state(lastHash = "same", lastId = null), "same", now),
        )
    }

    @Test
    fun skipsInsideTenMinuteWindow() {
        val s = state(lastHash = "old", lastAtMs = now - BackupRules.WINDOW_MS + 1)
        assertFalse(BackupRules.shouldUpload(s, "new", now))
        assertTrue(BackupRules.shouldUpload(s, "new", s.lastAtMs + BackupRules.WINDOW_MS))
    }

    @Test
    fun skipsWhenDisabledOrBlocked() {
        assertFalse("关闭后不传", BackupRules.shouldUpload(state(enabled = false, lastHash = "old"), "new", now))
        assertFalse(
            "被服务端停用后不传",
            BackupRules.shouldUpload(state(lastHash = "old", blocked = BackupPrefs.BLOCKED_TOO_LARGE), "new", now),
        )
    }

    @Test
    fun forceOnlyBypassesTheWindow() {
        val justUploaded = state(lastHash = "old", lastAtMs = now)
        assertTrue("立即备份不受 10 分钟窗口限制", BackupRules.shouldUpload(justUploaded, "new", now, force = true))
        assertFalse("但内容没变、云端那份还在，手动点也不传（0.1.54）", BackupRules.shouldUpload(
            state(lastHash = "same", lastAtMs = now), "same", now, force = true,
        ))
        assertFalse("停用状态仍然拦住", BackupRules.shouldUpload(
            state(enabled = false, lastHash = "old", lastAtMs = now), "new", now, force = true,
        ))
    }

    /**
     * 服务端回过 429 之后，到它说的那个时间点之前一次都不再试——手动「立即备份」也不放行。
     *
     * 0.1.64 之前这里没拦，客户端每个触发点都照试，服务端 `rate_limits` 里出现过
     * "一个 10 分钟窗口 7 次"（1 次放行 + 6 次 429）。白跑请求、日志噪音大，还容易被当成故障。
     */
    @Test
    fun serverThrottleBlocksEvenManualUpload() {
        val throttled = state(lastHash = "old", lastAtMs = now - BackupRules.WINDOW_MS, throttle = now + 60_000)
        assertFalse("限频未到点：不发", BackupRules.shouldUpload(throttled, "new", now))
        assertFalse("手动也不放行", BackupRules.shouldUpload(throttled, "new", now, force = true))
        assertTrue("到点后照常", BackupRules.shouldUpload(throttled, "new", now + 60_000))
    }

    @Test
    fun tooLargeAndInvalidBecomeBlockingStates() {
        assertEquals(BackupOutcome.TooLarge, BackupOutcome.of(ApiException(413, "backup_too_large", "备份内容过大")))
        val invalid = BackupOutcome.of(ApiException(422, "backup_invalid", "title 超过 300 个字符"))
        assertEquals(BackupOutcome.Invalid("title 超过 300 个字符"), invalid)
    }

    @Test
    fun missingEndpointIsUnsupportedNotAnError() {
        assertEquals(BackupOutcome.Unsupported, BackupOutcome.of(ApiException(404, "http_404", "未找到")))
    }

    @Test
    fun authAndRateLimitAreTheirOwnBranches() {
        assertEquals(BackupOutcome.Unauthorized, BackupOutcome.of(ApiException(401, "unauthenticated", "登录已失效")))
        assertEquals(BackupOutcome.RateLimited, BackupOutcome.of(ApiException(429, "rate_limited", "太频繁")))
    }

    @Test
    fun networkAndUnknownErrorsStaySilent() {
        assertTrue(BackupOutcome.of(SocketTimeoutException("timeout")) is BackupOutcome.Failed)
        assertTrue(BackupOutcome.of(IOException("离线")) is BackupOutcome.Failed)
        assertTrue(BackupOutcome.of(ApiException(500, "internal", "服务暂时不可用")) is BackupOutcome.Failed)
    }
}
