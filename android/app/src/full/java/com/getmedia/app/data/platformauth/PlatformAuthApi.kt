package com.getmedia.app.data.platformauth

import com.getmedia.app.account.AccountApi
import com.getmedia.app.account.AccountJson
import com.getmedia.app.account.ApiException
import com.getmedia.app.account.SessionStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.URLEncoder

/**
 * 平台授权（P2e）接口。走 **owner 通道** `/getmedia/owner/api`（`BuildConfig.OWNER_SERVER_BASE`）。
 *
 * 为什么不能用免费通道：这组接口在服务端挂在 `require_tier(*FULL_TIERS)` 下，而
 * `/getmedia/api` 在边缘只有一张免费路由白名单，不认识的路径直接 404。owner 通道由 nginx
 * 的 auth_request 判定"这个会话够不够等级"，通过后剥掉前缀原样转给应用——与
 * [com.getmedia.app.data.creator.CreatorApi] 同一条通道、同一把会话令牌。
 *
 * 也正因为如此，免费账号在边缘就会被挡成 **404**（边缘刻意不区分"无权"和"不存在"），
 * 界面侧先按本地等级判断，别把 404 当成"服务器上没有这个接口"。
 *
 * 这组接口只经手状态与会话号；Cookie 明文只在 [submitCookie] 那一刻穿过内存，
 * 服务端也只回「存了几个」，从不回显。
 */
class PlatformAuthApi(
    baseUrl: String = com.getmedia.app.BuildConfig.OWNER_SERVER_BASE,
    private val client: OkHttpClient = AccountApi.defaultClient(),
    private val token: () -> String? = SessionStore::token,
) {
    private val base = baseUrl.trimEnd('/')
    private val json = "application/json; charset=utf-8".toMediaType()

    init {
        require(base.startsWith("https://") || AccountApi.ALLOW_TEST_HTTP) { "只允许 HTTPS" }
    }

    suspend fun platforms(): List<PlatformInfo> =
        PlatformInfo.parseList(get("/account/platforms").optJSONArray("platforms"))

    suspend fun bindings(): List<PlatformBinding> =
        PlatformBinding.parseList(get("/account/platform-bindings").optJSONArray("bindings"))

    /**
     * 发起授权会话。
     * - `qr`：服务端向平台要一张登录二维码，返回里带 `qr_image`（PNG data URI）；
     * - `app`：App 内网页登录，会话只是等着收 Cookie 的占位（抖音走这条）；
     * - `cookie`：自己粘贴（App 里不做，留给管理台）。
     */
    suspend fun start(platform: String, method: String): PlatformAuthSession =
        PlatformAuthSession.parse(post("/account/platform-auth/start",
            JSONObject().put("platform", platform).put("method", method)))

    /** 扫码会话专用：扫没扫 / 扫了没确认 / 确认了（此时服务端已经把 Cookie 落库）。 */
    suspend fun pollQr(sessionId: String): PlatformAuthSession =
        PlatformAuthSession.parse(post("/account/platform-auth/qr/poll",
            JSONObject().put("session_id", sessionId)))

    suspend fun submitCookie(sessionId: String, cookie: String): PlatformAuthSession =
        PlatformAuthSession.parse(post("/account/platform-auth/cookie",
            JSONObject().put("session_id", sessionId).put("cookie", cookie)))

    suspend fun cancel(sessionId: String) {
        send("POST", "/account/platform-auth/cancel",
            JSONObject().put("session_id", sessionId).toString().toRequestBody(json))
    }

    suspend fun unbind(platform: String) {
        send("POST", "/account/platform-bindings/" + URLEncoder.encode(platform, "UTF-8") + "/unbind",
            "{}".toRequestBody(json))
    }

    private suspend fun get(path: String) = JSONObject(send("GET", path, null))

    private suspend fun post(path: String, body: JSONObject) =
        JSONObject(send("POST", path, body.toString().toRequestBody(json)))

    /** 返回响应正文；非 2xx 抛 [ApiException]（错误码与文案由 [AccountJson] 统一解析）。 */
    private suspend fun send(method: String, path: String, body: RequestBody?): String = withContext(Dispatchers.IO) {
        val session = token() ?: throw ApiException(401, "unauthenticated", "请先登录")
        val request = Request.Builder()
            .url((base + path).toHttpUrl())
            .header("Accept", "application/json")
            .header("X-GetMedia-Session", session)
            .method(method, body)
            .build()
        try {
            client.newCall(request).execute().use { response ->
                val text = response.body?.string().orEmpty()
                if (response.isSuccessful) text
                else throw AccountJson.error(response.code, text, response.header("Retry-After"))
            }
        } catch (e: IOException) {
            throw ApiException(0, "network", "网络不可用，请检查连接后重试")
        }
    }
}

// ---------------- 数据模型 ----------------

/** 一个可授权的平台。`methods` 决定界面给不给按钮（qr=扫码，app=App 内登录，cookie=粘贴）。 */
data class PlatformInfo(
    val platform: String,
    val name: String,
    val methods: List<String>,
    val hint: String,
) {
    fun supports(method: String): Boolean = methods.contains(method)

    companion object {
        fun parse(o: JSONObject) = PlatformInfo(
            platform = o.getString("platform"),
            name = o.optString("name").ifBlank { o.getString("platform") },
            methods = o.optJSONArray("methods")?.let { a -> (0 until a.length()).map { a.optString(it) } }
                ?: emptyList(),
            hint = o.optString("hint"),
        )

        fun parseList(a: JSONArray?): List<PlatformInfo> =
            if (a == null) emptyList() else (0 until a.length()).map { parse(a.getJSONObject(it)) }
    }
}

/** 已绑定记录。`source` 是 qr / app / cookie（老数据里可能是 webview）。 */
data class PlatformBinding(
    val platform: String,
    val boundAt: Long,
    val source: String?,
    val status: String?,
    val label: String?,
) {
    companion object {
        fun parse(o: JSONObject) = PlatformBinding(
            platform = o.getString("platform"),
            boundAt = o.optLong("bound_at"),
            source = o.optString("source").ifBlank { null },
            status = o.optString("status").ifBlank { null },
            label = o.optString("label").ifBlank { null },
        )

        fun parseList(a: JSONArray?): List<PlatformBinding> =
            if (a == null) emptyList() else (0 until a.length()).map { parse(a.getJSONObject(it)) }
    }
}

/**
 * 授权会话。`qrState` 只有扫码会话有：
 * waiting（没扫）/ scanned（扫了没确认）/ done / expired / failed。
 */
data class PlatformAuthSession(
    val sessionId: String,
    val platform: String,
    val method: String,
    val status: String,
    val expiresAt: Long,
    val qrState: String? = null,
    val qrImage: String? = null,
) {
    companion object {
        fun parse(o: JSONObject) = PlatformAuthSession(
            sessionId = o.getString("session_id"),
            platform = o.optString("platform"),
            method = o.optString("method"),
            status = o.optString("status", "pending"),
            expiresAt = o.optLong("expires_at"),
            qrState = o.optString("qr_state").ifBlank { null },
            qrImage = o.optString("qr_image").ifBlank { null },
        )
    }
}
