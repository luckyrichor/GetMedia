package com.getmedia.app.ui.screen

import android.app.Activity
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.util.Base64
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.CheckCircle
import androidx.compose.material.icons.rounded.ErrorOutline
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.getmedia.app.account.AccountService
import com.getmedia.app.account.ApiException
import com.getmedia.app.account.SessionStore
import com.getmedia.app.data.platformauth.PlatformAuthApi
import com.getmedia.app.data.platformauth.PlatformAuthSession
import com.getmedia.app.data.platformauth.PlatformBinding
import com.getmedia.app.data.platformauth.PlatformInfo
import com.getmedia.app.ui.components.InlineBanner
import com.getmedia.app.ui.components.PlatformColors
import com.getmedia.app.ui.components.RoundBadge
import com.getmedia.app.ui.components.SectionCard
import com.getmedia.app.ui.components.SectionTitle
import com.getmedia.app.ui.components.StatusChip
import com.getmedia.app.ui.components.uiAccentContainer
import com.getmedia.app.ui.components.uiIsDark
import com.getmedia.app.ui.components.uiMuted
import com.getmedia.app.ui.components.uiSuccess
import com.getmedia.app.ui.platformauth.DouyinAuthActivity
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 平台授权（P2e）：把「让服务端能用你的登录态抓内容」这件事收到 App 里。
 *
 * 两条路，都不是粘贴 Cookie——手机上粘贴 Cookie 既难操作又容易贴坏：
 * - **哔哩哔哩**：服务端向 B 站要一张登录二维码，这里显示出来，用户用 B 站 App 扫一下，
 *   服务端每 2 秒问一次状态，确认后 Cookie 直接落到服务端（不经过这台手机）。
 * - **抖音**：打开 [DouyinAuthActivity]，那是一个只有抖音网页的页面，用户自己登录，
 *   App 从系统 CookieManager 读到登录态后原样交给服务端。
 *
 * 授权成功就地提示「已授权」。两个平台各自独立：谁成功谁立刻上传，都授权了两份都在，
 * 服务端按 user_id 各存一份（`creator-cookies/<平台>.<user_id>.txt`），批量提取时优先用
 * 自己的那份。
 *
 * 这一页是完整版功能（服务端那组接口挂在完整版等级下）。免费账号打开会收到 403，
 * 这里如实说明原因并禁用按钮，而不是让用户点出一个看不懂的报错。
 */
@Composable
fun PlatformAuthScreen() {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val api = remember { PlatformAuthApi() }
    // 这组接口走 owner 通道：等级不够时边缘直接回 404（刻意不区分"无权"和"不存在"）。
    // 先用本地等级挡一道，免得免费账号点进来只看到一句"内容不存在"。
    val session by SessionStore.current.collectAsState()
    val entitled = session?.tier?.lowercase() in setOf("full", "admin")

    var loading by remember { mutableStateOf(true) }
    var denied by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var platforms by remember { mutableStateOf<List<PlatformInfo>>(emptyList()) }
    var bindings by remember { mutableStateOf<Map<String, PlatformBinding>>(emptyMap()) }
    var busy by remember { mutableStateOf<String?>(null) }      // 正在处理的平台
    var note by remember { mutableStateOf<String?>(null) }
    var noteTone by remember { mutableIntStateOf(TONE_INFO) }
    var qr by remember { mutableStateOf<QrView?>(null) }
    var askUnbind by remember { mutableStateOf<PlatformInfo?>(null) }

    suspend fun load() {
        if (!entitled) {
            loading = false
            denied = true
            return
        }
        try {
            val list = AccountService.authed { api.platforms() }
            val bound = AccountService.authed { api.bindings() }
            platforms = list
            bindings = bound.associateBy { it.platform }
            denied = false
            error = null
        } catch (e: ApiException) {
            if (e.status == 403) denied = true else error = e.message
        } catch (_: Exception) {
            error = "网络异常，请稍后重试"
        } finally {
            loading = false
        }
    }
    LaunchedEffect(entitled) { load() }

    fun say(text: String, tone: Int = TONE_INFO) {
        note = text
        noteTone = tone
    }

    /** 关掉二维码弹窗：会话还挂着就顺手取消，免得服务端留一个 10 分钟的 pending。 */
    fun closeQr(v: QrView) {
        qr = null
        scope.launch { runCatching { api.cancel(v.sessionId) } }
    }

    fun startBilibili() {
        scope.launch {
            busy = "bilibili"
            note = null
            try {
                val s = api.start("bilibili", "qr")
                qr = QrView(s.sessionId, decodeQrImage(s.qrImage), QR_TEXT["waiting"].orEmpty())
            } catch (e: ApiException) {
                say(e.message, TONE_BAD)
            } catch (_: Exception) {
                say("网络异常，请稍后重试", TONE_BAD)
            } finally {
                busy = null
            }
        }
    }

    /** 抖音：WebView 里登录完，拿到 Cookie → 建会话 → 交上去（两步，服务端只认会话号）。 */
    suspend fun saveDouyin(cookie: String) {
        busy = "douyin"
        note = null
        try {
            val s = api.start("douyin", "app")
            api.submitCookie(s.sessionId, cookie)
            say("抖音已授权", TONE_OK)
            load()
        } catch (e: ApiException) {
            say(e.message, TONE_BAD)
        } catch (_: Exception) {
            say("网络异常，请稍后重试", TONE_BAD)
        } finally {
            busy = null
        }
    }

    val douyinLauncher = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { res ->
        val cookie = res.data?.getStringExtra(DouyinAuthActivity.EXTRA_COOKIE).orEmpty()
        if (res.resultCode != Activity.RESULT_OK || cookie.isBlank()) {
            say("已取消抖音授权")
        } else {
            scope.launch { saveDouyin(cookie) }
        }
    }

    // 扫码轮询：2 秒一次，直到 done / 失效 / 弹窗被关掉（qr 变成 null 时这个 effect 自动取消）
    LaunchedEffect(qr?.sessionId) {
        val sid = qr?.sessionId ?: return@LaunchedEffect
        while (true) {
            delay(2000)
            val r: PlatformAuthSession = try {
                api.pollQr(sid)
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e          // 弹窗被关掉时 effect 会被取消，别把它当网络错误吞掉
            } catch (e: ApiException) {
                qr = qr?.copy(text = e.message, closed = true)
                break
            } catch (_: Exception) {
                continue      // 网络抖一下就继续问，不打断用户扫码
            }
            when (r.status) {
                "done" -> {
                    say("哔哩哔哩已授权", TONE_OK)
                    scope.launch { load() }
                    qr = null
                    break
                }
                "expired", "failed", "cancelled" -> {
                    qr = qr?.copy(text = QR_TEXT[r.status] ?: "这次授权没完成，请重新生成二维码", closed = true)
                    break
                }
                else -> qr = qr?.copy(text = QR_TEXT[r.qrState ?: "waiting"].orEmpty())
            }
        }
    }

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(bottom = 24.dp)) {
        SectionTitle("平台授权")
        Text(
            "授权后，服务端会用你的登录态去抓取你授权的平台内容（批量提取博主作品）。" +
                "凭据加密保存，随时可以在这里解除。",
            style = MaterialTheme.typography.bodySmall,
            color = uiMuted(),
            modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
        )
        Spacer(Modifier.height(12.dp))

        when {
            loading -> Box(Modifier.fillMaxWidth().padding(vertical = 40.dp), contentAlignment = Alignment.Center) {
                CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp)
            }
            denied -> InlineBanner(
                "平台授权属于完整版功能，当前账号是免费版：兑换邀请码升级后即可使用。",
                tone = MaterialTheme.colorScheme.primary,
                icon = Icons.Rounded.ErrorOutline,
            )
            error != null -> InlineBanner(error!!, tone = MaterialTheme.colorScheme.error, icon = Icons.Rounded.ErrorOutline)
            else -> {
                platforms.forEachIndexed { index, info ->
                    if (index > 0) Spacer(Modifier.height(10.dp))
                    PlatformCard(
                        info = info,
                        bound = bindings[info.platform],
                        busy = busy == info.platform,
                        onAuthorize = {
                            note = null
                            when {
                                info.platform == "bilibili" && info.supports("qr") -> startBilibili()
                                info.platform == "douyin" && info.supports("app") -> douyinLauncher.launch(
                                    android.content.Intent(context, DouyinAuthActivity::class.java)
                                )
                                else -> say("这个平台暂不支持在 App 内授权", TONE_BAD)
                            }
                        },
                        onUnbind = { askUnbind = info },
                    )
                }
            }
        }

        if (note != null) {
            Spacer(Modifier.height(12.dp))
            InlineBanner(
                note!!,
                tone = when (noteTone) {
                    TONE_OK -> uiSuccess()
                    TONE_BAD -> MaterialTheme.colorScheme.error
                    else -> MaterialTheme.colorScheme.primary
                },
                icon = when (noteTone) {
                    TONE_OK -> Icons.Rounded.CheckCircle
                    TONE_BAD -> Icons.Rounded.ErrorOutline
                    else -> null
                },
            )
        }

        Spacer(Modifier.height(8.dp))
        Text(
            "抖音的网页版只认桌面浏览器：所以授权时看到的是电脑版页面，左右滑动可以看到完整内容。" +
                "抖音不会为此发短信验证码。",
            style = MaterialTheme.typography.bodySmall,
            color = uiMuted(),
            modifier = Modifier.padding(horizontal = 6.dp, vertical = 6.dp),
        )
    }

    val q = qr
    if (q != null) {
        AlertDialog(
            onDismissRequest = { closeQr(q) },
            title = { Text("哔哩哔哩扫码授权") },
            text = {
                Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
                    Box(
                        Modifier
                            .size(200.dp)
                            .clip(RoundedCornerShape(14.dp))
                            // 二维码要白底：暗色主题下透明底会让扫码器读不出来
                            .background(Color.White),
                        contentAlignment = Alignment.Center,
                    ) {
                        val bmp = q.image
                        if (bmp != null) {
                            Image(
                                bmp.asImageBitmap(),
                                contentDescription = "授权二维码",
                                modifier = Modifier.fillMaxSize().padding(8.dp),
                                contentScale = ContentScale.Fit,
                            )
                        } else {
                            CircularProgressIndicator(Modifier.size(22.dp), strokeWidth = 2.dp)
                        }
                    }
                    Spacer(Modifier.height(14.dp))
                    Text(
                        q.text,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurface,
                        textAlign = TextAlign.Center,
                    )
                    Spacer(Modifier.height(6.dp))
                    Text(
                        "手机 B 站 App → 我的 → 扫一扫，扫完在手机上点「确认登录」。",
                        style = MaterialTheme.typography.bodySmall,
                        color = uiMuted(),
                        textAlign = TextAlign.Center,
                    )
                }
            },
            confirmButton = {
                TextButton(onClick = { closeQr(q); startBilibili() }) { Text("重新生成") }
            },
            dismissButton = {
                TextButton(onClick = { closeQr(q) }) { Text("关闭") }
            },
        )
    }

    val ask = askUnbind
    if (ask != null) {
        AlertDialog(
            onDismissRequest = { askUnbind = null },
            title = { Text("解除${ask.name}授权？") },
            text = { Text("会删除服务器上这个平台的凭据与 Cookie 文件，媒体库不受影响。") },
            confirmButton = {
                TextButton(onClick = {
                    askUnbind = null
                    scope.launch {
                        busy = ask.platform
                        try {
                            api.unbind(ask.platform)
                            say("已解除${ask.name}授权", TONE_OK)
                            load()
                        } catch (e: ApiException) {
                            say(e.message, TONE_BAD)
                        } catch (_: Exception) {
                            say("网络异常，请稍后重试", TONE_BAD)
                        } finally {
                            busy = null
                        }
                    }
                }) { Text("解除", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { TextButton(onClick = { askUnbind = null }) { Text("取消") } },
        )
    }
}

// ---------------- 内部 ----------------

private data class QrView(
    val sessionId: String,
    val image: Bitmap?,
    val text: String,
    /** 已经不能扫了（失效 / 失败）：文案变成"重新生成"，但会话本身不用再取消。 */
    val closed: Boolean = false,
)

/** 提示条的三种语气：普通说明 / 成功 / 失败。 */
private const val TONE_INFO = 0
private const val TONE_OK = 1
private const val TONE_BAD = 2

private val QR_TEXT = mapOf(
    "waiting" to "等待扫码：用手机 B 站 App 扫上面的二维码",
    "scanned" to "已扫码，请在手机上点「确认登录」",
    "done" to "扫码确认完成，授权已保存",
    "expired" to "二维码已失效（3 分钟有效），点「重新生成」再试",
    "failed" to "扫码成功了，但平台没把登录凭据交回来，这次作废——请重新生成再扫一次",
    "cancelled" to "这次授权已取消",
)

private val SOURCE_TEXT = mapOf(
    "qr" to "扫码登录",
    "app" to "App 内登录",
    "cookie" to "导入 Cookie",
    "webview" to "网页登录（旧）",
)

private fun fmtDay(sec: Long): String =
    if (sec <= 0) "—" else SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.getDefault()).format(Date(sec * 1000))

/** 二维码是服务端画好的 PNG data URI（`data:image/png;base64,…`），这里只解码，不联网。 */
private suspend fun decodeQrImage(dataUri: String?): Bitmap? {
    if (dataUri.isNullOrBlank()) return null
    return withContext(Dispatchers.Default) {
        runCatching {
            val b64 = dataUri.substringAfter("base64,", dataUri)
            val bytes = Base64.decode(b64, Base64.DEFAULT)
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
        }.getOrNull()
    }
}

@Composable
private fun PlatformCard(
    info: PlatformInfo,
    bound: PlatformBinding?,
    busy: Boolean,
    onAuthorize: () -> Unit,
    onUnbind: () -> Unit,
) {
    // 抖音的品牌色接近纯黑，暗色主题下拿它当文字色等于看不见，换成浅色
    val accent = when {
        info.platform == "bilibili" -> PlatformColors.bilibili
        uiIsDark() -> Color(0xFFE9E6F2)
        else -> PlatformColors.douyin
    }
    SectionCard {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 13.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            RoundBadge(
                size = 36.dp,
                background2 = accent.copy(alpha = if (uiIsDark()) 0.30f else 0.16f),
            ) {
                Text(
                    if (info.platform == "bilibili") "B" else "抖",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                    color = accent,
                )
            }
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(info.name, style = MaterialTheme.typography.bodyLarge, color = MaterialTheme.colorScheme.onSurface)
                    Spacer(Modifier.width(8.dp))
                    if (bound != null) {
                        StatusChip("已授权")
                    } else {
                        StatusChip("未授权", container = uiAccentContainer(), content = uiMuted(), dot = false)
                    }
                }
                Spacer(Modifier.height(3.dp))
                Text(
                    if (bound != null) {
                        "已授权 · ${SOURCE_TEXT[bound.source] ?: bound.source ?: "未知方式"} · ${fmtDay(bound.boundAt)}"
                    } else {
                        info.hint.ifBlank { "还没有授权" }
                    },
                    style = MaterialTheme.typography.bodySmall,
                    color = uiMuted(),
                )
            }
        }
        Row(
            Modifier
                .fillMaxWidth()
                .padding(start = 62.dp, end = 14.dp)
                .padding(bottom = 12.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            OutlinedButton(
                onClick = onAuthorize,
                enabled = !busy,
                contentPadding = PaddingValues(horizontal = 16.dp, vertical = 6.dp),
            ) {
                if (busy) {
                    CircularProgressIndicator(Modifier.size(13.dp), strokeWidth = 2.dp)
                    Spacer(Modifier.width(6.dp))
                }
                Text(if (bound != null) "重新授权" else "授权登录", style = MaterialTheme.typography.labelLarge)
            }
            if (bound != null) {
                OutlinedButton(
                    onClick = onUnbind,
                    enabled = !busy,
                    contentPadding = PaddingValues(horizontal = 16.dp, vertical = 6.dp),
                ) {
                    Text("解除绑定", style = MaterialTheme.typography.labelLarge)
                }
            }
        }
    }
}
