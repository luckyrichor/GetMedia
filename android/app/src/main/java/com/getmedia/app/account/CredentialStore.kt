package com.getmedia.app.account

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import androidx.annotation.VisibleForTesting
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * 本机记住的账号（0.1.55）。
 *
 * 登录页的「登录名」下拉就是这里来的：登录成功后记住登录名；用户勾了「记住密码」才连密码
 * 一起记。密码**不是明文落盘**——与 [SessionStore] 同一套做法：Android Keystore 里一把
 * 不可导出的 AES-GCM 密钥，密文写 `filesDir/saved-accounts.enc`。Keystore 不可用（模拟器
 * 换机、系统升级清掉密钥）时解密失败，当作"什么都没记住"，绝不让登录流程崩掉。
 *
 * 与 [SessionStore] 的分工：那是"当前登录态"（退出登录就清），这是"这台设备用过的账号"
 * （退出登录也留着，否则下次还得手打）。注销账号、改密码、找回密码时要跟着动，见
 * [forget] / [forgetPassword] / [updatePassword]。
 */
object CredentialStore {

    /** 一条记住的账号。[password] 为 null = 只记住了登录名（没勾「记住密码」）。 */
    data class SavedAccount(
        val loginName: String,
        val password: String?,
        val savedAtMs: Long,
    )

    /** 最多记这么多个，按最近使用排前面；多了就丢最久没用的。 */
    const val MAX_ACCOUNTS = 10

    private const val ALIAS = "getmedia.account.credentials"
    private const val FILE = "saved-accounts.enc"

    /**
     * 加解密。抽出来是为了能在 JVM 单测里跑——Robolectric 没有 Android Keystore，
     * 真实密钥在测试里造不出来（同 [SessionStore.setForTest] 的处境）。
     */
    internal interface Codec {
        fun encrypt(plain: ByteArray): ByteArray
        fun decrypt(sealed: ByteArray): ByteArray
    }

    private val _accounts = MutableStateFlow<List<SavedAccount>>(emptyList())

    /** 按最近使用排序（新的在前）。登录页直接 `collectAsState` 用。 */
    val accounts: StateFlow<List<SavedAccount>> = _accounts.asStateFlow()

    private var file: File? = null
    private var codec: Codec = KeystoreCodec

    fun initialize(context: Context) {
        val f = File(context.applicationContext.filesDir, FILE)
        file = f
        _accounts.value = runCatching { read(f) }.getOrDefault(emptyList())
    }

    /**
     * 登录（或注册）成功后调用。[keepPassword] 来自「记住密码」那个勾：
     * 勾了才存密码，没勾就只记登录名，并且**把以前存的密码一并清掉**——
     * 用户取消勾选再登录，意思就是"别再替我记着了"。
     */
    fun remember(loginName: String, password: String, keepPassword: Boolean) {
        val name = loginName.trim()
        if (name.isEmpty()) return
        val entry = SavedAccount(name, if (keepPassword) password else null, System.currentTimeMillis())
        persist(
            (_accounts.value.filterNot { it.loginName.equals(name, ignoreCase = true) } + entry)
                .sortedByDescending { it.savedAtMs }
                .take(MAX_ACCOUNTS),
        )
    }

    /** 整条忘掉（注销账号时用）。 */
    fun forget(loginName: String) {
        val name = loginName.trim()
        persist(_accounts.value.filterNot { it.loginName.equals(name, ignoreCase = true) })
    }

    /** 只清密码、留登录名（找回密码后旧密码就作废了）。 */
    fun forgetPassword(loginName: String) {
        val name = loginName.trim()
        persist(_accounts.value.map { if (it.loginName.equals(name, ignoreCase = true)) it.copy(password = null) else it })
    }

    /** 改密码成功：之前记着的那份要跟着换，否则下拉一填就是个错密码。 */
    fun updatePassword(loginName: String, password: String) {
        val name = loginName.trim()
        persist(
            _accounts.value.map {
                if (it.loginName.equals(name, ignoreCase = true)) it.copy(password = password) else it
            },
        )
    }

    fun passwordOf(loginName: String): String? =
        _accounts.value.firstOrNull { it.loginName.equals(loginName.trim(), ignoreCase = true) }?.password

    /**
     * 下拉里该显示哪些：输入为空给全部（最近用过的在前），否则按**前缀**匹配（不分大小写）。
     *
     * 前缀而不是"包含"：登录名是标识符，用户记得开头；包含匹配在账号多时反而更难找。
     */
    fun matches(query: String, from: List<SavedAccount> = _accounts.value): List<SavedAccount> {
        val q = query.trim()
        val sorted = from.sortedByDescending { it.savedAtMs }
        if (q.isEmpty()) return sorted
        return sorted.filter { it.loginName.startsWith(q, ignoreCase = true) }
    }

    // ---------- 存储 ----------

    private fun read(f: File): List<SavedAccount> {
        if (!f.exists()) return emptyList()
        val text = String(codec.decrypt(f.readBytes()), Charsets.UTF_8)
        val arr = JSONObject(text).optJSONArray("accounts") ?: return emptyList()
        return (0 until arr.length()).mapNotNull { i ->
            val o = arr.optJSONObject(i) ?: return@mapNotNull null
            val name = o.optString("name").takeIf { it.isNotBlank() } ?: return@mapNotNull null
            // `optString` 对 JSON null 会给出字符串 "null"（项目里踩过），这里必须显式判空。
            val pwd = if (o.isNull("pwd")) null else o.optString("pwd").ifEmpty { null }
            SavedAccount(name, pwd, o.optLong("at"))
        }.sortedByDescending { it.savedAtMs }
    }

    /** 先更新内存（界面立刻能看到），再尽量落盘；写不进去也不影响这次登录。 */
    private fun persist(list: List<SavedAccount>) {
        _accounts.value = list
        val f = file ?: return
        runCatching {
            val arr = JSONArray()
            list.forEach { a ->
                arr.put(
                    JSONObject()
                        .put("name", a.loginName)
                        .put("pwd", a.password ?: JSONObject.NULL)
                        .put("at", a.savedAtMs),
                )
            }
            val data = JSONObject().put("accounts", arr).toString().toByteArray()
            val temp = File(f.parentFile, f.name + ".tmp")
            temp.writeBytes(codec.encrypt(data))
            check(temp.renameTo(f)) { "无法保存记住的账号" }
        }
    }

    @VisibleForTesting
    internal fun setCodecForTest(value: Codec) {
        codec = value
    }

    @VisibleForTesting
    internal fun resetForTest() {
        file?.delete()
        file = null
        codec = KeystoreCodec
        _accounts.value = emptyList()
    }

    private object KeystoreCodec : Codec {
        private fun key(): SecretKey {
            val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
            (store.getKey(ALIAS, null) as? SecretKey)?.let { return it }
            return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
                init(
                    KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                        .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                        .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                        .build(),
                )
            }.generateKey()
        }

        override fun encrypt(plain: ByteArray): ByteArray {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key()) }
            return cipher.iv + cipher.doFinal(plain)
        }

        override fun decrypt(sealed: ByteArray): ByteArray {
            require(sealed.size > 28)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding").apply {
                init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, sealed.copyOfRange(0, 12)))
            }
            return cipher.doFinal(sealed.copyOfRange(12, sealed.size))
        }
    }
}
