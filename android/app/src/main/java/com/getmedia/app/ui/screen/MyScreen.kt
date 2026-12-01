package com.getmedia.app.ui.screen

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.widget.Toast
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.ChevronRight
import androidx.compose.material.icons.rounded.Cloud
import androidx.compose.material.icons.rounded.ContentCopy
import androidx.compose.material.icons.rounded.Description
import androidx.compose.material.icons.rounded.Feedback
import androidx.compose.material.icons.rounded.GraphicEq
import androidx.compose.material.icons.rounded.Image
import androidx.compose.material.icons.rounded.Person
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material.icons.rounded.Storage
import androidx.compose.material.icons.rounded.SystemUpdate
import androidx.compose.material.icons.rounded.VerifiedUser
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.getmedia.app.data.local.AppDatabase
import com.getmedia.app.data.repo.DiagnosticsStore
import com.getmedia.app.ui.components.HeroCard
import com.getmedia.app.ui.components.PageColumn
import com.getmedia.app.ui.components.RowDivider
import com.getmedia.app.ui.components.SectionCard
import com.getmedia.app.ui.components.SectionTitle
import com.getmedia.app.ui.components.SettingRow
import com.getmedia.app.ui.components.StatusChip
import com.getmedia.app.ui.components.SubPageScaffold
import com.getmedia.app.ui.components.uiAccentContainer
import com.getmedia.app.ui.components.uiHairline
import com.getmedia.app.ui.components.uiIsDark
import com.getmedia.app.ui.components.uiMuted
import com.getmedia.app.ui.components.uiSuccess
import com.getmedia.app.ui.formatCapacity
import com.getmedia.app.ui.components.uiSuccessContainer
import com.getmedia.app.update.UpdateChecker
import java.io.File
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

@Composable
fun MyScreen(openAuth: Boolean = false, onAuthOpened: () -> Unit = {}) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val session by com.getmedia.app.account.SessionStore.current.collectAsState()
    // 曲库按账号隔离：计数与占用都只算"这个账号的"，换账号要重新订阅。
    val account = session?.loginName
    val tracks by remember(account) { AppDatabase.get(context).trackDao().observeAll(account) }
        .collectAsState(initial = emptyList())
    var showAppearance by remember { mutableStateOf(false) }
    var page by remember { mutableStateOf<String?>(null) }
    // 提取页的"去登录"：进来就落在登录页，而不是让用户再找一次入口。
    LaunchedEffect(openAuth) {
        if (openAuth) {
            page = "auth"
            onAuthOpened()
        }
    }
    val placeholders = com.getmedia.app.placeholder.PlaceholderCatalog.items
    val background by com.getmedia.app.data.repo.BackgroundStore.state.collectAsState()
    val version = remember { context.packageManager.getPackageInfo(context.packageName, 0).versionName ?: "未知" }
    // 「检查更新」的结果只在行副标题上短暂停留，避免一行文字长期挂着过期的结论。
    val manualCheck by UpdateChecker.manual.collectAsState()
    LaunchedEffect(manualCheck) {
        if (manualCheck == UpdateChecker.ManualCheck.UpToDate || manualCheck == UpdateChecker.ManualCheck.Failed) {
            delay(4000)
            UpdateChecker.clearManual()
        }
    }
    val updateHint = when (manualCheck) {
        UpdateChecker.ManualCheck.Checking -> "正在检查…"
        UpdateChecker.ManualCheck.UpToDate -> "已是最新版本"
        UpdateChecker.ManualCheck.Failed -> "检查失败，请稍后重试"
        null -> "有新版本会自动提醒"
    }
    val diagnosticExport = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("text/plain")) { uri ->
        if (uri != null) scope.launch {
            runCatching {
                val text = DiagnosticsStore.exportFailures()
                withContext(Dispatchers.IO) {
                    context.contentResolver.openOutputStream(uri)?.use { it.write(text.toByteArray()) }
                        ?: error("无法创建文件")
                }
            }.onFailure { DiagnosticsStore.event("导出诊断日志", it.javaClass.simpleName, false) }
        }
    }
    val bytes = tracks.sumOf { it.localPath?.let { path -> File(path).takeIf(File::exists)?.length() } ?: 0L }
    if (showAppearance) {
        // 系统返回键与左上角箭头走同一条路：回到「我的」，而不是直接退出应用。
        BackHandler { showAppearance = false }
        SubPageScaffold("背景图片", onBack = { showAppearance = false }) { AppearanceScreen() }
        return
    }
    when (page) {
        "auth" -> { BackHandler { page = null }; AuthPage(onDone = { page = null }); return }
        "account" -> { BackHandler { page = null }; SubPageScaffold("账号与安全", onBack = { page = null }) { AccountPage(onLoggedOut = { page = null }) }; return }
        "platforms" -> { BackHandler { page = null }; SubPageScaffold("平台授权", onBack = { page = null }) { com.getmedia.app.ui.ownerGate.PlatformAuth(onBack = { page = null }) }; return }
        "contact" -> { BackHandler { page = null }; SubPageScaffold("联系作者", onBack = { page = null }) { ContactPage(needLogin = { page = "auth" }) }; return }
        "more" -> { BackHandler { page = null }; SubPageScaffold("更多能力", onBack = { page = null }) { PlaceholderPage() }; return }
    }
    PageColumn(Modifier.verticalScroll(rememberScrollState())) {
        Spacer(Modifier.height(14.dp))
        // 外层 Surface 是透明色，contentColorFor 取不到，不显式指定在暗色下会是黑字黑底
        Text(
            "我的",
            style = MaterialTheme.typography.headlineMedium,
            fontWeight = FontWeight.SemiBold,
            color = MaterialTheme.colorScheme.onBackground,
        )
        Text(
            "账号、外观、存储与诊断",
            style = MaterialTheme.typography.bodySmall,
            color = uiMuted(),
            modifier = Modifier.padding(top = 4.dp),
        )
        Spacer(Modifier.height(16.dp))
        SectionTitle("账号")
        SectionCard {
            SettingRow(
                Icons.Rounded.Person,
                session?.loginName ?: "登录 / 注册",
                subtitle = if (session == null) "联系作者需要账号；本机功能无需登录" else "账号与安全、已登录设备",
                showChevron = true,
                onClick = { page = if (session == null) "auth" else "account" },
            )
        }
        // 平台授权：让服务端能用「你自己的登录态」抓内容（博主批量提取）。
        // 批量提取是完整版能力，所以免费版连入口都不出现（`ownerGate.platformAuth`），
        // 与「免费产物里不该有重型功能代码」这条约定一致，而不是把入口藏起来。
        if (com.getmedia.app.ui.ownerGate.platformAuth) {
            SectionTitle("平台授权")
            SectionCard {
                SettingRow(
                    Icons.Rounded.VerifiedUser,
                    "平台授权",
                    subtitle = if (session == null) "登录后可授权抖音与哔哩哔哩" else "抖音、哔哩哔哩",
                    showChevron = true,
                    onClick = { page = if (session == null) "auth" else "platforms" },
                )
            }
        }
        SectionTitle("外观")
        SectionCard {
            SettingRow(
                Icons.Rounded.Image,
                "背景图片",
                subtitle = if (background.enabled) "已启用" else "用喜欢的图片当页面背景",
                value = if (background.enabled) "已开启" else "默认",
                onClick = { showAppearance = true },
            )
        }

        SectionTitle("存储")
        SectionCard {
            // 直接一行说完，不再点开一个只有同样一句话的弹窗：
            // 左边是"本机有多少条"，右边是"占了多少空间"。
            SettingRow(
                Icons.Rounded.Storage,
                "本机存储",
                value = formatCapacity(bytes),
                subtitle = "${tracks.size} 个条目保存在本机",
            )
        }

        // 云端只存清单（标题/类别/列表顺序），媒体文件始终在本机。
        BackupSection()
        com.getmedia.app.ui.ownerGate.AdditionalBackupSettings()

        SectionTitle("诊断与反馈")
        SectionCard {
            SettingRow(Icons.Rounded.Description, "导出诊断日志", onClick = { diagnosticExport.launch("GetMedia-diagnostics.txt") })
            RowDivider()
            SettingRow(Icons.Rounded.ContentCopy, "复制诊断日志", onClick = { scope.launch {
                runCatching {
                    val text = DiagnosticsStore.exportFailures().ifBlank { "暂无失败诊断日志" }
                    val clipboard = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                    clipboard.setPrimaryClip(ClipData.newPlainText("GetMedia 诊断日志", text))
                }.onSuccess { Toast.makeText(context, "已复制诊断日志", Toast.LENGTH_SHORT).show() }
                    .onFailure { Toast.makeText(context, "复制失败，请重试", Toast.LENGTH_SHORT).show() }
            } })
            RowDivider()
            // 只存在于预览构建里（src/preview）。正式包的 debug/release 源码集给空实现，
            // 所以正式包 APK 里既没有这个入口，也没有它的任何文案。
            RestoreResetSection(account = session?.loginName)
            SettingRow(Icons.Rounded.Feedback, "联系作者", subtitle = "反馈问题或提出建议", showChevron = true, onClick = { page = "contact" })
        }

        if (placeholders.isNotEmpty()) {
            SectionTitle("更多")
            SectionCard {
                SettingRow(Icons.Rounded.Cloud, "更多能力", subtitle = "即将到来的功能", showChevron = true, onClick = { page = "more" })
            }
        }

        SectionTitle("关于")
        SectionCard {
            // 版本号与「检查更新」合成一行：点这一行就是检查，右边常驻当前版本。
            // 分成两行时，用户要点两下才能知道"我是什么版本、有没有新的"。
            SettingRow(
                Icons.Rounded.SystemUpdate,
                "检查更新",
                subtitle = updateHint,
                value = "v$version",
                showChevron = false,
                onClick = {
                    if (manualCheck != UpdateChecker.ManualCheck.Checking) UpdateChecker.checkNow(context)
                },
            )
        }
        Spacer(Modifier.height(28.dp))
        Text(
            "GetMedia · 本机处理优先",
            Modifier.fillMaxWidth(),
            style = MaterialTheme.typography.labelSmall,
            color = uiMuted().copy(alpha = 0.7f),
            textAlign = androidx.compose.ui.text.style.TextAlign.Center,
        )
        Spacer(Modifier.height(24.dp))
    }
}
