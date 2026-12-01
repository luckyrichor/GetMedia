package com.getmedia.app.data.repo

/**
 * 把一次提取失败整理成上报用的字段。
 *
 * 服务端要按 `error_code` 聚合（"这周有多少次 403""多少个域名解析失败"），所以码必须
 * **稳定、可归类**，不能直接把异常 message 塞进去——那里面会有地址、端口甚至签名参数。
 * 人话摘要走 `detail`，两者分工与 [ErrorText] 一致：码给人聚合，原文只留在诊断档案里。
 */
object FailureReport {

    private val httpCode = Regex("HTTP (\\d{3})")

    /** HTTP 4xx/5xx → `http_403`；网络类 → `network`；其余退回异常类名（小写）。 */
    fun codeOf(error: Throwable?): String {
        val chain = generateSequence(error) { it.cause }.take(5).toList()
        chain.firstNotNullOfOrNull { httpCode.find(it.message.orEmpty())?.groupValues?.get(1) }
            ?.let { return "http_$it" }
        val network = chain.any {
            it is java.net.UnknownHostException || it is java.net.ConnectException ||
                it is java.net.SocketTimeoutException || it is java.net.SocketException ||
                it is java.io.EOFException || it is javax.net.ssl.SSLException
        }
        if (network) return "network"
        if (error == null) return "unknown"
        return error.javaClass.simpleName.lowercase().take(64).ifEmpty { "unknown" }
    }

    /** 一行摘要：异常类名 + 给用户看的那句话（与界面上的提示完全一致）。 */
    fun detailOf(error: Throwable?, message: String): String =
        "${error?.javaClass?.simpleName ?: "Error"}：$message".take(2000)
}
