package com.getmedia.app.ui.screen

import android.content.ClipboardManager
import android.content.Context
import android.os.SystemClock
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.CloudDownload
import androidx.compose.material.icons.filled.ContentPaste
import androidx.compose.material.icons.filled.Download
import androidx.compose.material.icons.filled.GraphicEq
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.Link
import androidx.compose.material.icons.filled.Person
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.compose.viewModel
import com.getmedia.app.data.local.MediaKind
import com.getmedia.app.ui.components.NoticeHost
import com.getmedia.app.data.local.TrackEntity
import com.getmedia.app.data.repo.ErrorText
import com.getmedia.app.data.repo.FailureReport
import com.getmedia.app.data.repo.TrackRepository
import com.getmedia.app.data.repo.DiagnosticsStore
import com.getmedia.app.data.repo.PendingNotice
import com.getmedia.app.ui.formatDuration
import com.getmedia.app.ui.LoginRequest
import com.getmedia.app.ui.ownerGate
import com.getmedia.app.ui.components.uiAccentContainer
import com.getmedia.app.data.localextract.LinkScanner
import com.getmedia.app.account.AccountService
import com.getmedia.app.ui.components.uiCardColor
import com.getmedia.app.ui.components.uiHairline
import com.getmedia.app.ui.components.uiMuted
import com.getmedia.app.ui.components.uiSuccess
import com.getmedia.app.ui.components.uiSuccessContainer
import kotlinx.coroutines.launch

class ExtractViewModel(private val repo: TrackRepository, private val version: String) : ViewModel() {

    var input by mutableStateOf("")
    /** 要保存成音频还是视频；批量提取沿用同一个选择。 */
    var kind by mutableStateOf(MediaKind.AUDIO)
    var busy by mutableStateOf(false)
        private set

    /**
     * 「文件命名」框。用户填了就用它当标题（批量时加序号），**文件一落地就清空**：
     * 名字只属于这一批，留着会让下一次提取莫名继承上一批的名字。
     */
    var name by mutableStateOf("")
        private set
    var result by mutableStateOf<TrackEntity?>(null)
        private set
    var error by mutableStateOf<String?>(null)
        private set
    internal val notification = PendingNotice<String>()
    private var startedAt = 0L

    /** 当前输入里识别到的链接；只有 1 条时按单条提取处理。 */
    val links: List<LinkScanner.Found> get() = LinkScanner.scan(input)

    /** 批量进度：当前第几条 / 总条数，以及本轮每条的成败。 */
    var batchIndex by mutableStateOf(0)
        private set
    var batchTotal by mutableStateOf(0)
        private set
    var batchCurrent by mutableStateOf("")
        private set
    var batchDone by mutableStateOf<List<Pair<String, String?>>>(emptyList())
        private set

    /** 批量结束后的结果摘要，留在页面上，不用等一闪而过的提示条。 */
    var batchSummary by mutableStateOf<String?>(null)
        private set

    private fun record(message: String) {
        DiagnosticsStore.record(startedAt, message)
    }

    /**
     * 提取失败自动上报（登录态下）。
     *
     * 快照要在**起协程之前**取：下一轮提取一开始就会把 `lines` 换掉，而这条上报是异步发的。
     * 上报本身失败一律静默，不打断用户、也不改动界面上的提示。
     */
    private fun reportFailure(link: LinkScanner.Found?, error: Throwable?, message: String) {
        val log = DiagnosticsStore.snapshot()
        viewModelScope.launch {
            AccountService.reportFailure(
                platform = link?.platform ?: "unknown",
                videoId = link?.key ?: "-",
                stage = "extract",
                errorCode = FailureReport.codeOf(error),
                detail = FailureReport.detailOf(error, message),
                log = log,
            )
        }
    }

    fun submit() {
        val text = input.trim()
        if (text.isEmpty() || busy) return
        val found = LinkScanner.scan(text)
        if (found.size > 1) {
            submitBatch(found)
            return
        }
        viewModelScope.launch {
            busy = true
            error = null
            result = null
            batchIndex = 0
            batchTotal = 0
            batchDone = emptyList()
            batchSummary = null
            notification.take()
            startedAt = SystemClock.elapsedRealtime()
            DiagnosticsStore.beginLocal(version)
            repo.extract(text, kind, name.trim().ifEmpty { null }, ::record)
                .onSuccess {
                    result = it
                    // 文件已经生成：名字的使命结束
                    name = ""
                    notification.post("${it.title} · ${formatDuration(it.durationSec)} · 已加入${if (it.mediaType == MediaKind.VIDEO.name) "视频" else "音频"}库")
                    DiagnosticsStore.finish(true)
                }
                .onFailure {
                    error = ErrorText.humanMessage(it)
                    notification.post(error!!)
                    record("提取失败：${it.javaClass.simpleName} · $error")
                    reportFailure(found.firstOrNull(), it, error!!)
                    DiagnosticsStore.finish(false)
                }
            busy = false
        }
    }

    /**
     * 批量提取：逐条串行执行，单条失败不影响后面的条目。
     * 每条都单独记录诊断，失败原因保留在列表里给用户看。
     */
    private fun submitBatch(found: List<LinkScanner.Found>) {
        if (found.isEmpty()) return
        viewModelScope.launch {
            busy = true
            error = null
            result = null
            notification.take()
            batchTotal = found.size
            batchIndex = 0
            batchDone = emptyList()
            batchSummary = null
            startedAt = SystemClock.elapsedRealtime()
            DiagnosticsStore.beginLocal(version)
            record("批量提取：共 ${found.size} 个链接")
            var ok = 0
            val failures = mutableListOf<Pair<String, String?>>()
            // 批量时名字当前缀：不给序号的话一批作品会全叫同一个名字
            val baseName = name.trim()
            found.forEachIndexed { i, link ->
                batchIndex = i + 1
                batchCurrent = "第 ${i + 1}/${found.size} 条 · ${link.label} ${link.key}"
                record("---- ${link.label} ${link.url}")
                val rename = baseName.takeIf { it.isNotEmpty() }?.let { "$it ${i + 1}" }
                val outcome = runCatching { repo.extract(link.url, kind, rename, ::record) }
                val entity = outcome.getOrNull()?.getOrNull()
                if (entity != null) {
                    ok++
                } else {
                    val reason = outcome.getOrNull()?.exceptionOrNull()
                        ?: outcome.exceptionOrNull()
                    val message = ErrorText.humanMessage(reason ?: IllegalStateException("未知错误"))
                    failures.add(link.url to message)
                    record("提取失败：$message")
                    reportFailure(link, reason, message)
                }
            }
            batchDone = failures
            batchCurrent = ""
            if (ok > 0) name = ""
            val summary = if (failures.isEmpty()) "批量完成：$ok 条全部成功"
            else "批量完成：成功 $ok 条，失败 ${failures.size} 条"
            notification.post(summary)
            batchSummary = summary
            error = if (failures.isEmpty()) null else "$summary。失败的链接已保留在下方列表。"
            DiagnosticsStore.finish(failures.isEmpty())
            busy = false
        }
    }

    /**
     * 读剪贴板自动填入。
     *
     * 这是整个 App 最关键的体验点：用户刚从抖音复制完分享文案切过来，
     * 手动粘贴多一步就少一分用。
     */
    fun pasteFromClipboard(context: Context) {
        val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager ?: return
        val text = cm.primaryClip?.getItemAt(0)?.coerceToText(context)?.toString().orEmpty()
        if (text.isNotBlank() && looksLikeShareLink(text)) {
            input = text
            // 换了新内容，上一批起的名字就不该跟着走
            name = ""
        }
    }

    fun rename(value: String) { name = value.take(40) }

    /** 「清空」：链接与名字一起清，别留个名字挂在空输入框上。 */
    fun clearAll() {
        input = ""
        name = ""
    }

    private fun looksLikeShareLink(text: String): Boolean =
        listOf("bilibili.com", "b23.tv", "douyin.com", "BV").any { text.contains(it) }

    class Factory(private val context: Context) : ViewModelProvider.Factory {
        @Suppress("UNCHECKED_CAST")
        override fun <T : ViewModel> create(modelClass: Class<T>): T =
            ExtractViewModel(
                TrackRepository(context),
                context.packageManager.getPackageInfo(context.packageName, 0).versionName ?: "未知版本",
            ) as T
    }
}

@Composable
fun ExtractScreen(prefill: String? = null, onSharedConsumed: () -> Unit = {}) {
    val context = LocalContext.current
    val vm: ExtractViewModel = viewModel(factory = ExtractViewModel.Factory(context))
    val snackbar = remember { SnackbarHostState() }
    var showCreator by rememberSaveable { mutableStateOf(false) }
    // 免费版没有服务器提取（ownerGate.serverExtract = false），开关不出现，永远是本机提取。
    var mode by rememberSaveable { mutableStateOf(ExtractMode.LOCAL) }
    // 服务器面板自己管着音频/视频选择，切了会报上来；标题得跟着当前模式的那一份走。
    var serverKind by rememberSaveable { mutableStateOf(MediaKind.AUDIO) }
    val titleKind = if (mode == ExtractMode.SERVER) serverKind else vm.kind

    if (showCreator) {
        BackHandler { showCreator = false }
        ownerGate.BatchExtract(onBack = { showCreator = false })
        return
    }

    LaunchedEffect(prefill) {
        if (!prefill.isNullOrBlank()) {
            vm.input = prefill
            vm.rename("")
            onSharedConsumed()
            // 分享进来的只有一条就立刻提取；多条先列清单让用户确认，避免一次触发一串下载。
            if (vm.links.size <= 1) vm.submit()
        } else if (vm.input.isBlank()) vm.pasteFromClipboard(context)
    }
    LaunchedEffect(Unit) {
        snapshotFlow { vm.notification.value }.collect { message ->
            if (message != null) {
                vm.notification.take()
                snackbar.showSnackbar(message, withDismissAction = true, duration = SnackbarDuration.Short)
            }
        }
    }

    Scaffold(
        containerColor = Color.Transparent,
        // 提示条右上角带「×」：提取失败等原因不用等它自己消失。
        snackbarHost = { NoticeHost(snackbar) },
    ) { padding ->
        Column(Modifier.fillMaxSize().padding(padding).verticalScroll(rememberScrollState()).padding(horizontal = 20.dp, vertical = 12.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text(
                if (titleKind == MediaKind.VIDEO) "提取视频" else "提取音频",
                style = MaterialTheme.typography.headlineSmall,
                // Scaffold 的容器是透明的，取不到 contentColorFor，标题会退回黑色；暗色下必须显式给色
                color = MaterialTheme.colorScheme.onBackground,
            )
            if (ownerGate.serverExtract) {
                ExtractModeSwitch(
                    mode = mode,
                    enabled = !vm.busy,
                    onChange = { mode = it },
                )
            }
            if (mode == ExtractMode.SERVER) {
                ownerGate.ServerExtract(
                    snackbar = snackbar,
                    onKindChange = { serverKind = it },
                    // 服务器侧原因失败时的出路：切回本机模式，并把这条链接带进本机输入框（不自动提交）。
                    onUseLocal = { url ->
                        mode = ExtractMode.LOCAL
                        vm.input = url
                        vm.rename("")
                    },
                    onGoLogin = { LoginRequest.request() },
                )
            } else {
                AreaAction(onClick = { showCreator = true }, tone = ActionTone.SYNC) {
                    Icon(Icons.Default.Person, null, Modifier.size(17.dp))
                    Spacer(Modifier.width(8.dp))
                    Column(Modifier.weight(1f)) {
                        Text("博主批量提取", style = MaterialTheme.typography.titleSmall)
                        Text("传一个博主主页，先看作品列表再挑着提取", fontSize = 11.sp, color = uiMuted())
                    }
                    Text("进入", fontSize = 12.sp)
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    FilterChip(vm.kind == MediaKind.AUDIO, { vm.kind = MediaKind.AUDIO }, { Text("音频") }, enabled = !vm.busy)
                    FilterChip(vm.kind == MediaKind.VIDEO, { vm.kind = MediaKind.VIDEO }, { Text("视频") }, enabled = !vm.busy)
                }
                Text("粘贴视频链接或完整分享文本，自动识别 B站、抖音。多个链接可以一起粘贴。", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                OutlinedTextField(
                    value = vm.input, onValueChange = { vm.input = it }, enabled = !vm.busy,
                    placeholder = { Text("粘贴分享文本或链接，可一次粘贴多条", style = MaterialTheme.typography.bodyMedium) },
                    minLines = 4, maxLines = 8, modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(18.dp),
                    colors = OutlinedTextFieldDefaults.colors(
                        focusedBorderColor = MaterialTheme.colorScheme.primary.copy(alpha = 0.45f),
                        unfocusedBorderColor = Color.Transparent,
                        focusedContainerColor = uiCardColor(),
                        unfocusedContainerColor = uiAccentContainer(),
                    ),
                )
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    AreaButton(onClick = { vm.pasteFromClipboard(context) }, enabled = !vm.busy, tone = ActionTone.SYNC) {
                        Icon(Icons.Default.ContentPaste, null, Modifier.size(15.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("粘贴剪贴板")
                    }
                    // 「文件命名」夹在"粘贴剪贴板"和"清空"中间：填了就用它当标题。
                    NameField(
                        value = vm.name,
                        onChange = vm::rename,
                        enabled = !vm.busy,
                        modifier = Modifier.weight(1f),
                    )
                    AreaButton(
                        onClick = { vm.clearAll() },
                        enabled = !vm.busy && (vm.input.isNotBlank() || vm.name.isNotBlank()),
                    ) { Text("清空") }
                }
                // 识别结果：一条以上就展示清单，用户能确认到底抓到了哪些链接。
                val found = vm.links
                if (found.size > 1) {
                    val bili = found.count { it.platform == "bilibili" }
                    val douyin = found.size - bili
                    Row(
                        Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(uiAccentContainer())
                            .padding(horizontal = 14.dp, vertical = 11.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Icon(Icons.Default.Link, null, Modifier.size(17.dp), tint = MaterialTheme.colorScheme.primary)
                        Spacer(Modifier.width(9.dp))
                        Text(
                            "识别到 ${found.size} 个链接" +
                                listOfNotNull(
                                    if (bili > 0) "B站 $bili" else null,
                                    if (douyin > 0) "抖音 $douyin" else null,
                                ).joinToString(" · ", prefix = "（", postfix = "）"),
                            Modifier.weight(1f),
                            fontSize = 13.sp,
                            color = MaterialTheme.colorScheme.primary,
                        )
                    }
                    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(uiCardColor())) {
                        found.forEachIndexed { index, link ->
                            if (index > 0) Box(Modifier.fillMaxWidth().padding(horizontal = 14.dp).height(1.dp).background(uiHairline()))
                            Row(
                                Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 9.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    "${index + 1}",
                                    Modifier.width(22.dp),
                                    fontSize = 12.sp,
                                    color = uiMuted(),
                                )
                                Column(Modifier.weight(1f)) {
                                    Text(link.label, fontSize = 12.sp, color = MaterialTheme.colorScheme.primary)
                                    Text(
                                        link.url,
                                        fontSize = 11.sp,
                                        color = uiMuted(),
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                }
                            }
                        }
                    }
                }
                Spacer(Modifier.height(2.dp))
                Button(
                    onClick = { vm.submit() },
                    enabled = !vm.busy && vm.input.isNotBlank(),
                    modifier = Modifier.fillMaxWidth().height(54.dp),
                    shape = RoundedCornerShape(16.dp),
                ) {
                    Icon(if (found.size > 1) Icons.Default.Download else Icons.Default.GraphicEq, null, Modifier.size(18.dp))
                    Spacer(Modifier.width(8.dp))
                    Text(
                        when {
                            vm.busy && vm.batchTotal > 0 -> "正在批量提取 ${vm.batchIndex}/${vm.batchTotal}"
                            vm.busy -> "正在提取…"
                            found.size > 1 -> "批量提取 ${found.size} 条"
                            else -> if (vm.kind == MediaKind.VIDEO) "提取视频" else "提取音频"
                        },
                        style = MaterialTheme.typography.titleSmall,
                    )
                }
                Text(
                    if (found.size > 1) "批量提取会逐条用手机直连解析；某条失败不影响其它条。"
                    else "用手机直连解析，不经过任何服务器。",
                    style = MaterialTheme.typography.bodySmall,
                    color = uiMuted(),
                    lineHeight = 18.sp,
                )
                if (vm.busy) {
                    LinearProgressIndicator(Modifier.fillMaxWidth().clip(RoundedCornerShape(4.dp)))
                    Text(
                        when {
                            vm.batchTotal > 0 -> vm.batchCurrent.ifBlank { "准备中…" }
                            else -> if (vm.kind == MediaKind.VIDEO) "手机正在解析并下载视频" else "手机正在解析并下载音频"
                        },
                        style = MaterialTheme.typography.bodySmall,
                        color = uiMuted(),
                    )
                }
                if (vm.batchSummary != null && !vm.busy) {
                    Row(
                        Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp))
                            .background(uiSuccessContainer())
                            .padding(horizontal = 14.dp, vertical = 11.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Icon(
                            if (vm.batchDone.isEmpty()) Icons.Default.CheckCircle else Icons.Default.Info,
                            null,
                            Modifier.size(17.dp),
                            tint = if (vm.batchDone.isEmpty()) uiSuccess() else MaterialTheme.colorScheme.error,
                        )
                        Spacer(Modifier.width(8.dp))
                        Text(
                            vm.batchSummary!!,
                            fontSize = 13.sp,
                            fontWeight = FontWeight.Medium,
                            color = if (vm.batchDone.isEmpty()) uiSuccess() else MaterialTheme.colorScheme.onSurface,
                        )
                    }
                }
                if (vm.batchDone.isNotEmpty() && !vm.busy) {
                    Column(
                        Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp))
                            .background(MaterialTheme.colorScheme.error.copy(alpha = 0.07f))
                            .padding(horizontal = 14.dp, vertical = 11.dp),
                        verticalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        Text("${vm.batchDone.size} 条失败", fontSize = 13.sp, color = MaterialTheme.colorScheme.error)
                        vm.batchDone.forEach { (url, reason) ->
                            Text(
                                "$url · ${reason ?: "未知原因"}",
                                fontSize = 11.sp,
                                color = MaterialTheme.colorScheme.error.copy(alpha = 0.85f),
                                maxLines = 2,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                    }
                }
                ExtractionDiagnostics()
            }
        }
    }
}

/** 提取方式：手机上直接解析，或把链接交给服务器（P0-1）。 */
enum class ExtractMode(val label: String) {
    LOCAL("本机提取"),
    SERVER("服务器提取"),
}

/**
 * 两段式开关。没有用 SegmentedButton：那是实验 API，且这里要跟卡片、强调色走同一套底色。
 */
@Composable
private fun ExtractModeSwitch(mode: ExtractMode, enabled: Boolean, onChange: (ExtractMode) -> Unit) {
    val shape = RoundedCornerShape(11.dp)
    Row(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(uiAccentContainer()).padding(4.dp),
        horizontalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        ExtractMode.entries.forEach { item ->
            val selected = item == mode
            Box(
                Modifier.weight(1f).clip(shape)
                    .background(if (selected) uiCardColor() else Color.Transparent)
                    .then(if (selected) Modifier.border(1.dp, uiHairline(), shape) else Modifier)
                    .clickable(enabled = enabled) { onChange(item) }
                    .padding(vertical = 9.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    item.label,
                    fontSize = 13.sp,
                    fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                    color = if (selected) MaterialTheme.colorScheme.primary else uiMuted(),
                )
            }
        }
    }
}
