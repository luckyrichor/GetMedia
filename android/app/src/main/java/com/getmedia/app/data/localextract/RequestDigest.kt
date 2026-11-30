package com.getmedia.app.data.localextract

import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

/**
 * 「实际请求的是哪一条地址」——只留**域名 + 路径 + 参数名**，不留协议头、不留参数值。
 *
 * 为什么需要它：抖音这类平台给的是带签名的短时效直链，失败时诊断里只有一句
 * 「媒体下载 1/1：aweme.snssdk.com HTTP 403」，看不出请求的是 `playwm` 还是 `play`、
 * 带的是 `video_id` 还是 `item_id`，也就无法判断是"地址形态不对"还是"这个地址被拒"。
 *
 * 三条约束（决定了实现长什么样）：
 * - **不能出现 `http://` / `https://`**：[com.getmedia.app.data.repo.DiagnosticArchive]
 *   的 `sanitize()` 会把含协议的整段替换成「地址已省略」，留协议等于自毁证据；
 * - **不能带参数值**：签名、`expires`、`sessionid` 一类值本身就是凭据；
 * - **不能出现敏感词**：`sanitize()` 是整行替换，参数名里若有 `token`/`session` 之类
 *   会把整行抹掉，所以这些参数名单独略去、只报数量。
 */
object RequestDigest {

    /**
     * 与 `DiagnosticArchive.sanitize()` 的敏感词逐字对齐：命中就会导致整行被抹。
     *
     * 注意 `cookie_enabled`、`msToken` 这类**看起来无害的参数名**也会命中，
     * 所以是按名字过滤而不是按值过滤——少报一个名字，好过整行消失。
     */
    private val SENSITIVE = Regex(
        "(?i)cookie|authorization|password|密码|token|session|api[_-]?key|secret|凭据",
    )

    fun of(url: String): String {
        val parsed = url.toHttpUrlOrNull() ?: return "无法解析的地址"
        val all = parsed.queryParameterNames
        val shown = all.filterNot { SENSITIVE.containsMatchIn(it) }.sorted()
        val hidden = all.size - shown.size
        val path = parsed.encodedPath.ifBlank { "/" }
        val suffix = when {
            shown.isEmpty() && hidden == 0 -> "无参数"
            shown.isEmpty() -> "参数[已略 $hidden 个]"
            hidden == 0 -> "参数[${shown.joinToString(",")}]"
            else -> "参数[${shown.joinToString(",")}，另略 $hidden 个]"
        }
        return "${parsed.host}$path $suffix"
    }
}
