package com.getmedia.app.account

import org.json.JSONArray
import org.json.JSONObject

/** 服务端返回的错误：`detail` 是面向用户的中文文案，`code` 是稳定机器码。 */
class ApiException(
    val status: Int,
    val code: String,
    override val message: String,
    val retryAfterSec: Int? = null,
    val devices: List<DeviceInfo> = emptyList(),
) : Exception(message)

data class DeviceInfo(
    val id: String, val channel: String, val device: String, val appVersion: String,
    val createdAt: Long, val lastUsedAt: Long, val current: Boolean,
) {
    companion object {
        fun parse(o: JSONObject) = DeviceInfo(
            id = o.getString("id"), channel = o.optString("channel"), device = o.optString("device"),
            appVersion = o.optString("app_version"), createdAt = o.optLong("created_at"),
            lastUsedAt = o.optLong("last_used_at"), current = o.optBoolean("current"),
        )
        fun parseList(a: JSONArray?): List<DeviceInfo> =
            if (a == null) emptyList() else (0 until a.length()).map { parse(a.getJSONObject(it)) }
    }
}

data class SessionInfo(val token: String, val expiresAt: Long, val deviceId: String?)

data class AccountInfo(
    val id: String, val loginName: String, val tier: String,
    /** 完整版的到期时间（秒）；`null` = 永久或免费版。 */
    val tierExpiresAt: Long? = null,
)

/** 注册 / 登录成功后的结果。`recoveryCode` 只在注册和找回时有值，且只显示这一次。 */
data class AuthResult(
    val session: SessionInfo, val account: AccountInfo,
    val consentRequired: Boolean, val recoveryConfirmed: Boolean, val recoveryCode: String?,
    /** 服务端**当前要求**的隐私版本（`legal_versions.privacy_policy`）；缺失为 null。 */
    val privacyVersion: Int? = null,
)

data class MeInfo(
    val id: String, val loginName: String, val tier: String,
    val consentRequired: Boolean, val recoveryConfirmed: Boolean, val status: String,
    /** 服务端**当前要求**的隐私版本（`legal_versions.privacy_policy`）；缺失为 null。 */
    val privacyVersion: Int? = null,
    /** 完整版的到期时间（秒）；`null` = 永久或免费版。 */
    val tierExpiresAt: Long? = null,
)

/** 邀请码兑换结果：兑换后应立即用这两个值刷新本地会话与界面。 */
data class RedeemResult(val tier: String, val tierExpiresAt: Long?)

// ---------------- 平台授权（P2e） ----------------
// 服务端只回状态与数量，**从不回显 Cookie 明文**：密文在库里，明文只在提交那一刻经过内存。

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

data class LatestRelease(
    val version: String, val notes: String, val apk: String, val sha256: String,
    /** 免费版安装包的直链。免费版与完整版包名不同，装错了就是另一个 App，所以单独给。 */
    val freeApk: String = "", val freeSha256: String = "",
)

data class ServerConfig(
    val registrationOpen: Boolean, val inviteRequired: Boolean, val maintenance: String?,
    val minVersion: String, val latest: LatestRelease?,
)

data class LegalDocument(val version: Int, val effectiveDate: String, val sha256: String, val text: String)

data class LegalBundle(val userAgreement: LegalDocument, val privacyPolicy: LegalDocument)

data class ClientInfo(val appVersion: String, val os: String, val device: String)

object AccountJson {
    fun error(status: Int, body: String?, retryAfter: String?): ApiException {
        val o = runCatching { JSONObject(body.orEmpty()) }.getOrNull()
        val code = o?.optString("code").orEmpty().ifBlank { "http_$status" }
        // 服务端 detail 已是固定中文文案；解析不出来时给通用文案，不回显任何原始响应。
        val detail = o?.optString("detail").orEmpty().ifBlank { defaultMessage(status) }
        return ApiException(status, code, detail, retryAfter?.trim()?.toIntOrNull(), DeviceInfo.parseList(o?.optJSONArray("devices")))
    }

    fun defaultMessage(status: Int): String = when (status) {
        401 -> "登录已失效，请重新登录"
        403 -> "当前账号无权执行此操作"
        404 -> "内容不存在"
        413 -> "内容太大"
        429 -> "操作太频繁，请稍后再试"
        503 -> "服务维护中，请稍后再试"
        else -> "服务暂时不可用，请稍后再试"
    }

    fun session(o: JSONObject) = SessionInfo(o.getString("token"), o.optLong("expires_at"), o.optString("device_id").ifBlank { null })

    fun account(o: JSONObject) = AccountInfo(
        o.getString("id"), o.getString("login_name"), o.optString("tier", "free"),
        tierExpiresAt(o),
    )

    fun auth(o: JSONObject) = AuthResult(
        session = session(o.getJSONObject("session")),
        account = account(o.getJSONObject("account")),
        consentRequired = o.optBoolean("consent_required", false),
        recoveryConfirmed = o.optBoolean("recovery_confirmed", false),
        recoveryCode = o.optString("recovery_code").ifBlank { null },
        privacyVersion = requiredPrivacyVersion(o),
    )

    fun me(o: JSONObject) = MeInfo(
        o.getString("id"), o.getString("login_name"), o.optString("tier", "free"),
        o.optBoolean("consent_required"), o.optBoolean("recovery_confirmed"), o.optString("status"),
        requiredPrivacyVersion(o), tierExpiresAt(o),
    )

    fun redeem(o: JSONObject) = RedeemResult(o.optString("tier", "full"), tierExpiresAt(o))

    /**
     * 到期时间（秒）。服务端对免费版回 `null`、对永久回 `null`；老服务端没有这个字段也是 `null`。
     * 只有正数才算"有到期时间"，0 与负数一律当未知/永久。
     */
    private fun tierExpiresAt(o: JSONObject): Long? =
        if (o.isNull("tier_expires_at")) null else o.optLong("tier_expires_at", 0L).takeIf { it > 0 }

    /**
     * 服务端当前要求的隐私版本。取不到就当"不知道"，由调用方按"不许同步"处理——
     * 不能猜成某个数，否则一次旧服务器的响应就能把闸门打开。
     */
    private fun requiredPrivacyVersion(o: JSONObject): Int? =
        if (o.opt("consent_required") == false) {
            (o.optJSONObject("legal_versions")?.opt("privacy_policy") as? Int)?.takeIf { it > 0 }
        } else null

    fun config(o: JSONObject): ServerConfig {
        val latest = o.optJSONObject("latest")?.let {
            val free = it.optJSONObject("free")
            LatestRelease(
                it.optString("version"), it.optString("notes"), it.optString("apk"), it.optString("sha256"),
                free?.optString("apk").orEmpty(), free?.optString("sha256").orEmpty(),
            )
        }
        return ServerConfig(
            o.optBoolean("registration_open"), o.optBoolean("invite_required"),
            o.optString("maintenance").ifBlank { null }.takeUnless { o.isNull("maintenance") },
            o.optString("min_version"), latest,
        )
    }

    fun legal(o: JSONObject): LegalBundle {
        fun doc(d: JSONObject) = LegalDocument(d.getInt("version"), d.optString("effective_date"), d.getString("sha256"), d.getString("text"))
        val docs = o.getJSONObject("documents")
        return LegalBundle(doc(docs.getJSONObject("user_agreement")), doc(docs.getJSONObject("privacy_policy")))
    }
}
