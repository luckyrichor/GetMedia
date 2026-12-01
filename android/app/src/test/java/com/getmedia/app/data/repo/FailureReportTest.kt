package com.getmedia.app.data.repo

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

/**
 * 上报用的错误码：要稳定、可聚合，且**不能把地址/签名带进去**。
 * 服务端拿它做"这周有多少次 403"这类统计，所以同一个原因永远得出同一个码。
 */
class FailureReportTest {

    @Test fun httpStatusBecomesCode() {
        val e = IllegalStateException("短链展开 请求失败：HTTP 403")
        assertEquals("http_403", FailureReport.codeOf(e))
    }

    @Test fun wrappedHttpStatusIsFoundThroughCauseChain() {
        val inner = IllegalStateException("下载 请求失败：HTTP 412")
        val outer = IllegalStateException("所有下载地址均失败：https://x/y?sig=abc", inner)
        assertEquals("http_412", FailureReport.codeOf(outer))
    }

    @Test fun networkErrorsShareOneCode() {
        assertEquals("network", FailureReport.codeOf(java.net.UnknownHostException("v.douyin.com")))
        assertEquals("network", FailureReport.codeOf(java.net.SocketTimeoutException("timeout")))
        assertEquals(
            "network",
            FailureReport.codeOf(IllegalStateException("所有下载地址均失败", java.io.EOFException())),
        )
    }

    @Test fun otherErrorsFallBackToClassName() {
        assertEquals("illegalargumentexception", FailureReport.codeOf(IllegalArgumentException("bad")))
        assertEquals("unknown", FailureReport.codeOf(null))
    }

    @Test fun detailKeepsClassNameAndHumanMessageButNotUrls() {
        val detail = FailureReport.detailOf(IllegalStateException("x"), "网络不可用，稍后再试")
        assertEquals("IllegalStateException：网络不可用，稍后再试", detail)
    }

    @Test fun detailIsCapped() {
        assertEquals(2000, FailureReport.detailOf(null, "长".repeat(3000)).length)
    }

    @Test fun codesAreStableAcrossRepeatedCalls() {
        val e = IllegalStateException("下载 请求失败：HTTP 500")
        assertFalse(FailureReport.codeOf(e).isEmpty())
        assertEquals(FailureReport.codeOf(e), FailureReport.codeOf(e))
    }
}
