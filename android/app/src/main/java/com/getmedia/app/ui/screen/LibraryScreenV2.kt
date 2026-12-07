package com.getmedia.app.ui.screen

import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.gestures.detectDragGesturesAfterLongPress
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.unit.IntOffset
import kotlin.math.abs
import kotlin.math.roundToInt
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.zIndex
import kotlinx.coroutines.CancellationException
import androidx.activity.compose.BackHandler
import com.getmedia.app.data.download.DownloadProgress
import com.getmedia.app.data.download.UploadProgress
import com.getmedia.app.data.repo.DiagnosticsStore
import com.getmedia.app.data.cloud.cloudSync
import com.getmedia.app.account.SessionStore
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import com.getmedia.app.ui.platformLabel
import com.getmedia.app.ui.formatDuration
import com.getmedia.app.ui.components.DownloadLine
import com.getmedia.app.ui.components.UploadLine
import com.getmedia.app.ui.components.uiAccentContainer
import com.getmedia.app.ui.components.uiCardColor
import com.getmedia.app.ui.components.uiHairline
import com.getmedia.app.ui.components.uiMuted
import com.getmedia.app.ui.components.NoticeHost
import androidx.compose.foundation.selection.selectable
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import com.getmedia.app.data.export.ExportTrack
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.material.icons.automirrored.filled.PlaylistAdd
import androidx.compose.material.icons.automirrored.filled.QueueMusic
import androidx.compose.material.icons.automirrored.filled.Sort
import androidx.compose.material.icons.automirrored.filled.DriveFileMove
import com.getmedia.app.data.local.AppDatabase
import com.getmedia.app.data.local.ArchiveState
import com.getmedia.app.data.local.CategoryEntity
import com.getmedia.app.data.local.MediaKind
import com.getmedia.app.data.local.TrackEntity
import com.getmedia.app.data.repo.CategoryRepository
import com.getmedia.app.data.repo.LibraryPrefs
import com.getmedia.app.data.repo.PlaylistRepository
import com.getmedia.app.data.repo.TrackRepository
import com.getmedia.app.data.repo.ErrorText
import com.getmedia.app.player.PlayerHolder
import kotlinx.coroutines.launch
import java.io.File

private sealed interface LibraryTarget {
    data class Audio(val track: TrackEntity) : LibraryTarget
    data class Category(val category: CategoryEntity) : LibraryTarget
}

/**
 * 排序字段：点排序按钮右侧的箭头从下拉里选一个，方向则靠点按钮主体切换。
 *
 * [MANUAL] 是拖动排出来的原始顺序（sortIndex），只有它允许长按拖动；
 * 其余几种由字段决定，拖动没有意义，所以拖动会自动关掉。
 * [defaultAsc] 是第一次选到这个字段时的默认方向：「时间/时长/文件」倒序（新的、长的、大的在前），
 * 「名称」正序（A→Z）。
 */
internal enum class SortField(val label: String, val defaultAsc: Boolean) {
    FILE("文件", false),
    MANUAL("手动", false),
    TIME("时间", false),
    DURATION("时长", false),
    NAME("名称", true),
    ;

    /** 排序结果的一句人话说明，用于切换时弹提示条。 */
    fun describe(ascending: Boolean): String = when (this) {
        MANUAL -> "手动顺序，长按条目可拖动调整"
        FILE -> "按文件大小：" + if (ascending) "小→大" else "大→小"
        TIME -> "按加入时间：" + if (ascending) "旧→新" else "新→旧"
        DURATION -> "按时长：" + if (ascending) "短→长" else "长→短"
        NAME -> "按名称：" + if (ascending) "A→Z" else "Z→A"
    }

    companion object {
        /**
         * 按 [field] + 方向排序；手动方式原样返回，交给拖动顺序。
         *
         * 「时间」把没记录时间（addedAtMs<=0）的条目固定排在末尾，不随方向翻到最前面。
         */
        fun apply(field: SortField, ascending: Boolean, tracks: List<TrackEntity>): List<TrackEntity> {
            if (field == MANUAL) return tracks
            val cmp: Comparator<TrackEntity> = when (field) {
                TIME -> compareBy { it.addedAtMs }
                DURATION -> compareBy { it.durationSec ?: 0.0 }
                NAME -> compareBy { it.title.lowercase() }
                FILE, MANUAL -> compareBy { it.audioBytes ?: 0L }
            }
            val sorted = if (ascending) tracks.sortedWith(cmp) else tracks.sortedWith(cmp.reversed())
            // sortedBy 是稳定排序，等价于把「时间未记录」的条目挪到末尾。
            return if (field == TIME) sorted.sortedBy { it.addedAtMs <= 0 } else sorted
        }
    }
}

/**
 * 排序按钮：「字段 + 方向箭头 | 下拉箭头」两段式，外面套一个和旁边「导入」等高的圆角框。
 *
 * - 点左边主体：当前字段正序/倒序互换（手动模式没有方向，只弹提示）。
 * - 点右侧箭头：展开字段下拉（文件/手动/时间/时长/名称）。
 */
@Composable
private fun SortChip(
    field: SortField,
    ascending: Boolean,
    onToggleDirection: () -> Unit,
    onPickField: (SortField) -> Unit,
) {
    var menu by remember { mutableStateOf(false) }
    // 和旁边的「云端同步」「导入」保持同一套外观：透明底 + outline 描边 + 12dp 圆角 + 32dp 高。
    val shape = RoundedCornerShape(12.dp)
    Box(
        Modifier.testTag(LibraryToolbarTags.SORT).heightIn(min = 48.dp)
            .semantics { contentDescription = "排序方式：${field.label}" },
    ) {
        // 视觉只有 32dp 高（和旁边 chip 齐平），但点击热区撑到 48dp：
        // 上下各 8dp 的透明区域也能点，满足触控目标，不靠"看起来大"。
        Row(
            Modifier.align(Alignment.Center).height(32.dp).clip(shape)
                .border(1.dp, MaterialTheme.colorScheme.outline, shape),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(
                Modifier.fillMaxHeight().padding(start = 9.dp, end = 5.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(
                    Icons.AutoMirrored.Filled.Sort, null, Modifier.size(15.dp),
                    tint = MaterialTheme.colorScheme.onSurface,
                )
                Spacer(Modifier.width(4.dp))
                // 按钮上直接写当前字段（手动 / 文件 / 时间 / 时长 / 名称），不再固定写「排序」：
                // 固定两个字看不出当前是按什么排的，还得展开下拉才知道。字段名都是两个字，
                // 与原来的「排序」同宽，不会把视频模式这一行挤到第二行（320dp + 字体 200% 是历史的真实故障）。
                // 方向箭头只给有方向的字段，手动没有方向，所以不带箭头。
                Text(field.label, style = MaterialTheme.typography.labelLarge)
                if (field != SortField.MANUAL) {
                    Spacer(Modifier.width(2.dp))
                    Icon(
                        if (ascending) Icons.Default.ArrowUpward else Icons.Default.ArrowDownward,
                        if (ascending) "正序" else "倒序",
                        Modifier.size(13.dp),
                        tint = MaterialTheme.colorScheme.primary,
                    )
                }
            }
            Box(Modifier.fillMaxHeight().width(24.dp), contentAlignment = Alignment.Center) {
                Icon(
                    Icons.Default.ArrowDropDown, "选择排序字段", Modifier.size(20.dp),
                    tint = MaterialTheme.colorScheme.onSurface,
                )
            }
        }
        // 透明点击层：高度跟 48dp 的 Box 走，左段翻方向、右段开下拉。
        Row(Modifier.matchParentSize()) {
            Box(Modifier.weight(1f).fillMaxHeight().clickable(onClick = onToggleDirection))
            Box(
                Modifier.width(24.dp).fillMaxHeight()
                    .testTag(LibraryToolbarTags.SORT_MENU).clickable { menu = true },
            )
        }
        DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
            SortField.entries.forEach { f ->
                MenuItemRow(
                    label = f.label,
                    selected = f == field,
                    onClick = { onPickField(f); menu = false },
                    modifier = Modifier.testTag(LibraryToolbarTags.option(f)),
                    labelTag = LibraryToolbarTags.optionLabel(f),
                    checkTag = LibraryToolbarTags.check(f),
                )
            }
        }
    }
}

/**
 * 「音频 / 视频」是一个**一键切换**的按钮：按钮上写当前类型，点一下就换成另一个。
 *
 * 原来是下拉——先点开菜单再选另一项。只有两个状态，多这一层纯属多余，用户明确要求改成
 * 直接切换：当前是音频，点一下就变视频，反过来也一样。所以这里没有菜单、没有「选中态」，
 * 点当前类型等于切到另一个，不存在「都不选」的中间状态。
 * 右侧放 `⇄` 而不是下拉箭头：箭头会让人以为还有一层菜单要点。
 */
@Composable
private fun KindPicker(kind: MediaKind, onPickKind: (MediaKind) -> Unit) {
    val shape = RoundedCornerShape(12.dp)
    val next = if (kind == MediaKind.AUDIO) MediaKind.VIDEO else MediaKind.AUDIO
    // 和排序、导入同一套外观：透明底 + outline 描边 + 12dp 圆角 + 32dp 高，点击热区撑到 48dp。
    Box(
        Modifier.testTag(LibraryToolbarTags.KIND).heightIn(min = 48.dp)
            .clickable { onPickKind(next) },
        contentAlignment = Alignment.Center,
    ) {
        Row(
            Modifier.height(32.dp).clip(shape)
                .border(1.dp, MaterialTheme.colorScheme.outline, shape)
                .padding(start = 10.dp, end = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            // 不放类型图标：这一段宽度要留给「显示画面」，两个字 + 一个切换图标足够说明用途。
            Text(kindLabel(kind), style = MaterialTheme.typography.labelLarge)
            Spacer(Modifier.width(4.dp))
            Icon(
                Icons.Default.SwapHoriz, "切换到${kindLabel(next)}", Modifier.size(18.dp),
                tint = MaterialTheme.colorScheme.onSurface,
            )
        }
    }
}

private fun kindLabel(kind: MediaKind) = if (kind == MediaKind.AUDIO) "音频" else "视频"

/** 菜单项文字与勾之间的间距：只够表示「这两个是一起的」，不多占。 */
private val MENU_CHECK_GAP = 6.dp

/** 菜单项左右内边距：右侧只剩这 12dp，勾就贴着菜单边缘。 */
private val MENU_ITEM_PADDING = 12.dp

/**
 * 下拉菜单的一行：文字 +（可选）左侧图标 +（选中时）勾。
 *
 * 不用 [DropdownMenuItem]：它内部写死 `minWidth = 112dp`，而菜单宽度由下拉容器按
 * 「最宽一项」撑开。两项加起来，两个字的选项（「手动」）在勾后面还要空三十多像素，
 * 勾和菜单右边缘离得很远（用户两次反馈的「右边空白太多」）。
 * 这一版自己画行：整行可点、最小高 48dp、左右各 12dp，宽度完全由内容决定，
 * 所以菜单右边缘与勾之间就只剩这 12dp。样式（字色、字号）照 Material 菜单项取值。
 */
@Composable
private fun MenuItemRow(
    label: String,
    selected: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    leading: (@Composable () -> Unit)? = null,
    labelTag: String? = null,
    checkTag: String? = null,
) {
    Row(
        modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            // 先 clickable 再 padding：水波纹铺满整行，文字再有内边距。
            .clickable(onClick = onClick)
            .padding(horizontal = MENU_ITEM_PADDING, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (leading != null) {
            leading()
            Spacer(Modifier.width(12.dp))
        }
        Text(
            label,
            Modifier.then(if (labelTag != null) Modifier.testTag(labelTag) else Modifier),
            style = MaterialTheme.typography.bodyLarge,
            color = MaterialTheme.colorScheme.onSurface,
            maxLines = 1,
        )
        if (selected) {
            Spacer(Modifier.width(MENU_CHECK_GAP))
            Icon(
                Icons.Default.Check, null,
                Modifier.size(16.dp).then(
                    if (checkTag != null) Modifier.testTag(checkTag) else Modifier,
                ),
                tint = MaterialTheme.colorScheme.primary,
            )
        }
    }
}

/**
 * 媒体库顶部的操作条：定时状态 + 「音频/视频」下拉 + 排序 + 导入（视频模式再加「显示画面」）。
 *
 * 单独抽出来是为了能在 JVM 上做渲染回归（320dp 窄屏、字体 200%、横屏），
 * 不必挂整个页面（整页依赖 Room 与播放器单例）。
 *
 * 布局约束（回归用例守住）：
 * - 定时状态**不能**和排序挤在同一行抢宽度；
 * - 一行从左到右是「类型 …… 显示画面 · 排序 · 导入」，中间那段空白把后三个推到右边，
 *   **导入贴最右**；这样切到视频只是多出「显示画面」，排序与导入的位置一个字都不动；
 * - 宽度不够（窄屏 / 字体 200%）时退回 [FlowRow] 换行，不会把任何一个按钮挤成 0 宽；
 * - 排序控件在任何宽度与字体缩放下都要完整可见、可点击，触控区 ≥ 48dp。
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun LibraryToolbar(
    timer: String?,
    sortField: SortField,
    sortAsc: Boolean,
    importing: Boolean,
    kind: MediaKind,
    onPickKind: (MediaKind) -> Unit,
    onToggleDirection: () -> Unit,
    onPickField: (SortField) -> Unit,
    onImport: () -> Unit,
    onCancelTimer: () -> Unit,
    videoDisplayEnabled: Boolean = true,
    onToggleVideoDisplay: () -> Unit = {},
) {
    Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp)) {
        // 定时状态单独一行，绝不和排序抢宽度。
        // 倒计时每秒只改文字、行高固定（maxLines=1），不会随秒数抖动。
        // 文案只留「剩余 14:59」：字体 200% 时再多两个字就会把数字挤成省略号。
        if (timer != null) {
            FlowRow(
                Modifier.fillMaxWidth().heightIn(min = 48.dp).testTag(LibraryToolbarTags.TIMER),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                // 和右边的取消按钮同高（48dp），FlowRow 行内按顶对齐也就自然对齐了。
                Row(Modifier.heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically) {
                    Icon(
                        Icons.Default.Timer, null, Modifier.size(16.dp),
                        tint = MaterialTheme.colorScheme.primary,
                    )
                    Spacer(Modifier.width(6.dp))
                    Text(
                        text = if (timer.contains(":")) "剩余 $timer" else "定时：$timer",
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.primary,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                AreaButton(
                    onClick = onCancelTimer,
                    tone = ActionTone.TIMER,
                    // 视觉上只写「取消」省宽度，读屏仍然说清楚取消的是什么。
                    modifier = Modifier.semantics { contentDescription = "取消定时关闭" },
                ) { Text("取消") }
            }
        }
        // 一行布局：类型在左，中间一段弹性空白，后面「显示画面 · 排序 · 导入」右对齐，导入贴最右。
        // 顺序是刻意这样排的：切到视频只在空白段里多插一个「显示画面」，
        // 排序和导入因为是从右边算起，位置与音频模式完全一样，不抖也不换行。
        BoxWithConstraints(Modifier.fillMaxWidth().testTag(LibraryToolbarTags.ROOT)) {
            // 窄屏或大字体：四个控件按自然宽度加起来放不下，退回换行。
            // 宁可多占一行，也不能把「排序」挤出屏幕（320dp + 字体 200% 是历史的真实故障）。
            val stacked = maxWidth < 352.dp || LocalDensity.current.fontScale > 1.2f
            val gap = 6.dp
            if (stacked) {
                FlowRow(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(gap),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    KindPicker(kind = kind, onPickKind = onPickKind)
                    if (kind == MediaKind.VIDEO) {
                        VideoDisplayChip(enabled = videoDisplayEnabled, onToggle = onToggleVideoDisplay)
                    }
                    SortChip(
                        field = sortField,
                        ascending = sortAsc,
                        onToggleDirection = onToggleDirection,
                        onPickField = onPickField,
                    )
                    ImportChip(importing = importing, onImport = onImport)
                }
            } else {
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(gap),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    KindPicker(kind = kind, onPickKind = onPickKind)
                    // 弹性空白：吃掉中间所有余量，把后面三个推到右边；音频模式下这一段更长，
                    // 排序/导入的横向位置不变。
                    Spacer(Modifier.weight(1f))
                    if (kind == MediaKind.VIDEO) {
                        VideoDisplayChip(enabled = videoDisplayEnabled, onToggle = onToggleVideoDisplay)
                    }
                    SortChip(
                        field = sortField,
                        ascending = sortAsc,
                        onToggleDirection = onToggleDirection,
                        onPickField = onPickField,
                    )
                    ImportChip(importing = importing, onImport = onImport)
                }
            }
        }
    }
}

/** 导入本地媒体：把系统文件选择器里选中的音频或视频复制进库。 */
@Composable
private fun ImportChip(importing: Boolean, onImport: () -> Unit) {
    // 外面包一层 48dp 高的盒子，和排序控件同高、居中对齐。
    Box(Modifier.heightIn(min = 48.dp), contentAlignment = Alignment.Center) {
        AssistChip(
            onClick = onImport,
            enabled = !importing,
            label = { Text(if (importing) "导入中…" else "导入", style = MaterialTheme.typography.labelLarge) },
            leadingIcon = { Icon(Icons.Default.Add, null, Modifier.size(16.dp)) },
            shape = RoundedCornerShape(12.dp),
            modifier = Modifier.testTag(LibraryToolbarTags.IMPORT),
        )
    }
}

/** 视频模式专属：显示 / 不显示画面的全局开关。关掉后只出声不出画面。 */
@Composable
private fun VideoDisplayChip(enabled: Boolean, onToggle: () -> Unit) {
    Box(Modifier.heightIn(min = 48.dp), contentAlignment = Alignment.Center) {
        FilterChip(
            selected = !enabled,
            onClick = onToggle,
            label = {
                Text(
                    if (enabled) "显示画面" else "不显示画面",
                    style = MaterialTheme.typography.labelLarge,
                )
            },
            // 不放眼睛图标：图标 + 间距要占 26dp，384dp 宽的一行里正是差这一点。
            // 文案「显示画面 / 不显示画面」本身已经说得很清楚。
            modifier = Modifier.testTag(LibraryToolbarTags.VIDEO_DISPLAY),
        )
    }
}

/** 渲染回归用例用来定位节点的标记；改文案不影响这些断言。 */
internal object LibraryToolbarTags {
    const val ROOT = "library-toolbar"
    const val TIMER = "library-timer"
    const val SORT = "library-sort"
    const val SORT_MENU = "library-sort-menu"
    const val IMPORT = "library-import"
    const val KIND = "library-kind"
    const val VIDEO_DISPLAY = "library-video-display"
    /** 旧「类型下拉」里的选项标签。下拉已改成点击即切换，这个只留给用例断言「菜单不再出现」。 */
    fun kind(kind: MediaKind): String = "library-kind-option-${kind.name}"
    fun option(field: SortField): String = "sort-option-${field.name}"
    /** 菜单项里紧跟文字的勾，以及文字本身；用来量「勾和文字之间」的间距，别再被推回最右边。 */
    fun optionLabel(field: SortField): String = "sort-option-${field.name}-label"
    fun check(field: SortField): String = "sort-option-${field.name}-check"
}

@Composable
internal fun LibrarySearchField(
    query: String,
    onQueryChange: (String) -> Unit,
    kind: MediaKind,
    modifier: Modifier = Modifier,
) {
    OutlinedTextField(
        value = query,
        onValueChange = onQueryChange,
        placeholder = { Text(if (kind == MediaKind.AUDIO) "搜索音频名称" else "搜索视频名称", style = MaterialTheme.typography.bodyMedium) },
        leadingIcon = { Icon(Icons.Default.Search, null, Modifier.size(18.dp), tint = uiMuted()) },
        trailingIcon = if (query.isNotEmpty()) {
            {
                IconButton(
                    onClick = { onQueryChange("") },
                    modifier = Modifier.padding(end = 10.dp).size(48.dp),
                ) {
                    Icon(
                        Icons.Default.Close,
                        contentDescription = "清除搜索",
                        modifier = Modifier.size(20.dp),
                        tint = uiMuted(),
                    )
                }
            }
        } else null,
        singleLine = true,
        shape = RoundedCornerShape(14.dp),
        colors = OutlinedTextFieldDefaults.colors(
            focusedBorderColor = MaterialTheme.colorScheme.primary.copy(alpha = 0.45f),
            unfocusedBorderColor = Color.Transparent,
            focusedContainerColor = uiCardColor(),
            unfocusedContainerColor = uiAccentContainer(),
        ),
        modifier = modifier,
    )
}

@OptIn(ExperimentalFoundationApi::class, ExperimentalLayoutApi::class)
@Composable
fun LibraryScreenV2(openCategories: Boolean = false, onGoExtract: () -> Unit = {}) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val db = remember { AppDatabase.get(context) }
    val trackRepo = remember { TrackRepository(context) }
    val categoryRepo = remember { CategoryRepository(context) }
    val playlistRepo = remember { PlaylistRepository(context) }
    val allCategories by categoryRepo.observeAll().collectAsState(initial = emptyList())
    val frequent by categoryRepo.frequent().collectAsState(initial = emptyList())
    val playlists by playlistRepo.observeAll().collectAsState(initial = emptyList())
    val sourcePlaylistId by PlayerHolder.sourcePlaylistId.collectAsState()
    val currentPlaylistId = sourcePlaylistId?.takeIf { id -> playlists.any { it.id == id } } ?: playlists.firstOrNull { it.isDefault }?.id
    val currentListName = playlists.firstOrNull { it.id == currentPlaylistId }?.name ?: "播放列表"
    var selecting by remember { mutableStateOf(false) }
    var batchIds by remember { mutableStateOf(emptySet<Long>()) }
    var confirmBatchDelete by remember { mutableStateOf(false) }
    var deleting by remember { mutableStateOf(false) }
    fun exitSelection() { selecting = false; batchIds = emptySet(); confirmBatchDelete = false }
    fun selectTrack(id: Long) {
        selecting = true
        batchIds = if (id in batchIds) batchIds - id else batchIds + id
    }
    BackHandler(enabled = selecting && !deleting) { exitSelection() }
    var section by remember { mutableIntStateOf(0) }
    LaunchedEffect(openCategories) { if (openCategories) section = 1 }
    var categoryId by remember { mutableStateOf<Long?>(null) }
    var query by remember { mutableStateOf("") }
    var startMs by remember { mutableStateOf<Long?>(null) }
    var endTimeMs by remember { mutableStateOf<Long?>(null) }
    var dateDialog by remember { mutableStateOf(false) }
    var editTrack by remember { mutableStateOf<TrackEntity?>(null) }
    var notice by remember { mutableStateOf<String?>(null) }
    var target by remember { mutableStateOf<LibraryTarget?>(null) }
    var dialog by remember { mutableStateOf<String?>(null) }
    var editText by remember { mutableStateOf("") }
    var selectedParent by remember { mutableStateOf<Long?>(null) }
    var exportTrack by remember { mutableStateOf<TrackEntity?>(null) }
    // 批量导出：进入确认页前先把选择集拍成快照（ExportTrack），之后的库变化不影响本次
    var exportTracks by remember { mutableStateOf<List<ExportTrack>?>(null) }
    var playlistId by remember { mutableStateOf<Long?>(null) }
    val selectedListName = playlists.firstOrNull { it.id == playlistId }?.name ?: "播放列表"
    var deletePlaylistId by remember { mutableStateOf<Long?>(null) }
    var playlistSearch by remember { mutableStateOf("") }
    var playlistPickMode by remember { mutableIntStateOf(0) }
    var selectedTracks by remember { mutableStateOf(setOf<Long>()) }
    var selectedCategories by remember { mutableStateOf(setOf<Long>()) }
    val endMs = endTimeMs?.plus(59_999L)
    val mode by PlayerHolder.mode.collectAsState()
    val videoDisplayEnabled by com.getmedia.app.data.repo.VideoDisplayPrefs.showVideo.collectAsState()
    val timer = timerStatus()
    LaunchedEffect(Unit) { playlistRepo.ensureDefault() }
    // 曲库按账号隔离（0.1.49）：换账号时这三条查询要重新订阅，否则界面还挂在旧账号的
    // Flow 上，看起来就是"切了账号还是那一批条目"。
    val session by com.getmedia.app.account.SessionStore.current.collectAsState()
    val account = session?.loginName
    // **搜索词和日期区间也必须进 key**（0.1.58）：这条查询的 q / 起止时间是参数，
    // 只在 account 变化时重建 Flow 的话，打字只会改一个没人读的变量——界面一直显示
    // 第一次进页面时那次查询的结果，表现就是「搜索框输什么都没反应」。
    // 排序、类型筛选不走这条（它们在内存里过滤），所以只有搜索和日期坏掉。
    //
    // 用 produceState 而不是 `remember(...) { flow }.collectAsState(initial = emptyList())`：
    // 后者每次按键都会新建一个状态对象、先回一个空列表，列表会闪一下。
    val allTracks by produceState(initialValue = emptyList<TrackEntity>(), account, query, startMs, endMs) {
        db.trackDao().allWithTimeRange(account, query, startMs, endMs).collect { value = it }
    }
    val libraryTracks by remember(account) { db.trackDao().observeAll(account) }
        .collectAsState(initial = emptyList())
    val categoryTracks by remember(account) { db.trackDao().inCategory(account, categoryId ?: -1L) }
        .collectAsState(initial = emptyList())
    // 类型筛选：音频 / 视频，二选一且始终有一个被选中（默认音频，记住上次选择）。
    // 只改显示，不改库里顺序；手动排序仍只重排可见槽位。
    var kind by remember { mutableStateOf(LibraryPrefs.kind(context)) }
    fun matches(t: TrackEntity) = t.mediaType == kind.name
    val typedTracks = remember(allTracks, kind) { allTracks.filter(::matches) }
    // 类别页不按类型过滤：类型开关只在「媒体库」页，类别里的视频不能因为开关停在音频就消失。
    val visibleTracks = if (section == 0) typedTracks else categoryTracks
    // 排序：字段从按钮右侧的下拉里选，方向点按钮主体切换；默认「手动」= 拖动出来的顺序。
    var sortField by remember { mutableStateOf(SortField.MANUAL) }
    var sortAsc by remember { mutableStateOf(false) }
    val displayTracks = remember(typedTracks, sortField, sortAsc) { SortField.apply(sortField, sortAsc, typedTracks) }
    LaunchedEffect(visibleTracks, selecting) {
        if (selecting) batchIds = batchIds.intersect(visibleTracks.map { it.id }.toSet())
    }
    val snackbar = remember { SnackbarHostState() }
    val exportLauncher = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("*/*")) { uri: Uri? ->
        val track = exportTrack
        if (uri != null && track != null) scope.launch {
            trackRepo.download(track).onSuccess { file ->
                runCatching { context.contentResolver.openOutputStream(uri)?.use { out -> file.inputStream().use { it.copyTo(out) } } ?: error("无法打开文件") }
                    .onSuccess { notice = "已导出" }.onFailure { notice = it.message ?: "导出失败" }
            }.onFailure { notice = it.message ?: "下载失败" }
        }
        exportTrack = null
    }
    var importing by remember { mutableStateOf(false) }
    val importLauncher = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris: List<Uri> ->
        if (uris.isEmpty()) return@rememberLauncherForActivityResult
        scope.launch {
            importing = true
            runCatching { DiagnosticsStore.operation("导入本地媒体") { trackRepo.importAudio(uris).getOrThrow() } }
                .onSuccess { notice = if (it == 0) "没有新增（都已在库中）" else "已导入 $it 个" }
                .onFailure { notice = it.message ?: "导入失败" }
            importing = false
        }
    }
    LaunchedEffect(notice) { notice?.let { snackbar.showSnackbar(it); notice = null } }
    fun operate(block: suspend () -> Unit) {
        scope.launch {
            runCatching { DiagnosticsStore.operation("媒体库操作", block) }.onFailure {
                // 用户自己点了「取消」不是失败：别弹红色错误，说一句就够了
                notice = if (it is CancellationException) "已取消下载" else ErrorText.humanMessage(it)
            }
        }
    }
    fun queueItems(tracks: List<TrackEntity>, play: Boolean, sourceId: Long? = null) = operate {
        // 要点：**点播放不再把整张列表同步下载完**。
        // 以前这里对每个缺文件的条目当场 download()，列表越长等得越久，还容易撞平台风控。
        // 现在缺文件的条目照样入队（占位音源），播到它时播放器自动跳到下一首；
        // 单曲播放是例外——用户点的就是这一首，下载它本身是预期动作。
        //
        // 单曲这条路上「点播放」**已经就是一次下载**，所以失败原因必须留住（0.1.58）。
        // 以前它被 `runCatching {}.getOrNull()` 吞掉，界面只能笼统说「没下载到本机，
        // 去列表里点『下载缺的 N 项』」——可用户刚才点的就是下载入口，再让他去列表里
        // 点一次纯属绕圈，而且真正的失败原因（风控 / 作品不可见 / 地址缺失）一个字都没露。
        var failure: String? = null
        var cancelled = false
        val ready = tracks.map { track ->
            val local = track.localPath?.takeIf { File(it).isFile && File(it).length() > 0 }
            if (local != null) {
                PlayerHolder.QueueItem(track, local)
            } else {
                val downloaded = if (tracks.size == 1) {
                    runCatching {
                        if (cloudSync.repairOptions(track).canDownload) {
                            cloudSync.download(context, track).absolutePath
                        } else trackRepo.download(track).getOrThrow().absolutePath
                    }.onFailure { error ->
                        if (error is CancellationException) cancelled = true else {
                            failure = ErrorText.humanMessage(error)
                            // 提示条只停几秒，事后要对得上原因就得进诊断档案。
                            DiagnosticsStore.event(
                                "下载失败",
                                "${track.title}：${error.javaClass.simpleName}：$failure",
                                false,
                            )
                        }
                    }.getOrNull()
                } else null
                if (downloaded != null) PlayerHolder.QueueItem(track, downloaded)
                else PlayerHolder.QueueItem(track, PlayerHolder.placeholder(context), playable = false)
            }
        }
        val missing = ready.count { !it.playable }
        when {
            ready.isEmpty() -> notice = "这里还没有可播放的内容"
            // 只有「整批入队」时才是"去列表里点下载"；单曲是刚下过、下失败了，要报原因。
            play && ready.none { it.playable } -> notice = when {
                tracks.size > 1 ->
                    "这 ${ready.size} 个都没下载到本机，先在列表里点「下载缺的 ${ready.size} 项」"
                cancelled -> "已取消下载"
                failure != null -> "下载失败：$failure"
                else -> "这条没有可下载的内容"
            }
            play -> {
                if (missing > 0) notice = "其中 $missing 个本机未下载，播放时会跳过"
                if (sourceId == null) PlayerHolder.playSelection(context, ready)
                else PlayerHolder.playAll(context, ready, sourceId)
            }
            else -> {
                // 加入队列时**允许整批都是占位**：用户是在整理列表，不是要马上听。
                val count = PlayerHolder.append(context, ready)
                notice = when {
                    count == 0 -> "都已在播放列表中"
                    missing > 0 -> "已加入 ${MediaWording.counted(tracks.map { it.mediaType }, count)}，其中 $missing 个未下载"
                    else -> "已加入 ${MediaWording.counted(tracks.map { it.mediaType }, count)}"
                }
            }
        }
    }
    fun targetTracks(item: LibraryTarget) = operate {
        val tracks = when (item) {
            is LibraryTarget.Audio -> listOf(item.track)
            is LibraryTarget.Category -> categoryRepo.recursiveTracks(item.category.id).also { categoryRepo.recordAccess(item.category.id) }
        }
        queueItems(tracks, true)
    }

    // 类别视图也是一个子层级：返回键先退回上一层类别，而不是直接退出应用。
    BackHandler(enabled = section == 1 && categoryId != null && !selecting) {
        val parent = allCategories.firstOrNull { it.id == categoryId }?.parentId
        exitSelection()
        categoryId = parent
    }
    Scaffold(
        containerColor = Color.Transparent,
        // 提示条右上角带「×」，排序 / 显示画面的提示不用等它自己消失。
        snackbarHost = { NoticeHost(snackbar) },
    ) { padding ->
        Column(Modifier.fillMaxSize().padding(padding)) {
            Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp)
                .height(44.dp).clip(RoundedCornerShape(14.dp)).background(uiAccentContainer()).padding(4.dp),
                verticalAlignment = Alignment.CenterVertically) {
                listOf("媒体库", "类别").forEachIndexed { index, label ->
                    val selected = section == index
                    Box(Modifier.weight(1f).fillMaxHeight()
                        .clip(RoundedCornerShape(11.dp))
                        .background(if (selected) uiCardColor() else Color.Transparent)
                        .selectable(selected = selected, role = Role.Tab, onClick = {
                            if (deleting) return@selectable
                            exitSelection()
                            section = index
                            if (index == 1) categoryId = null
                        }), contentAlignment = Alignment.Center) {
                        Text(label, style = MaterialTheme.typography.titleSmall,
                            fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                            color = if (selected) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
            if (selecting) {
                // 顶栏按 FlowRow 排：320 dp + 字体 200% 时「导出 / 删除」换到第二行，不压缩按钮宽度
                Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp).regionFrame().padding(8.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        val visibleIds = visibleTracks.map { it.id }.toSet()
                        Checkbox(checked = visibleIds.isNotEmpty() && batchIds.containsAll(visibleIds), enabled = !deleting,
                            onCheckedChange = { batchIds = if (it) visibleIds else emptySet() })
                        Text("全选 · 已选 ${batchIds.size}", Modifier.weight(1f), style = MaterialTheme.typography.labelLarge)
                        TextButton(onClick = { exitSelection() }, enabled = !deleting) { Text("取消") }
                    }
                    FlowRow(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        AreaButton(
                            onClick = {
                                exportTracks = visibleTracks.filter { it.id in batchIds }.map(ExportTrack::of)
                            },
                            enabled = batchIds.isNotEmpty() && !deleting,
                        ) { Text("导出") }
                        AreaButton(onClick = { confirmBatchDelete = true }, enabled = batchIds.isNotEmpty() && !deleting, tone = ActionTone.DESTRUCTIVE) { Text("删除") }
                    }
                }
            }
            if (section == 0) {
                Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                    LibrarySearchField(
                        query = query,
                        onQueryChange = { query = it },
                        kind = kind,
                        modifier = Modifier.weight(1f),
                    )
                    Row(
                        Modifier
                            .height(56.dp)
                            .clip(RoundedCornerShape(14.dp))
                            .background(if (startMs != null || endTimeMs != null) MaterialTheme.colorScheme.primary.copy(alpha = 0.14f) else uiAccentContainer())
                            .clickable { dateDialog = true }
                            .padding(horizontal = 14.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Icon(
                            Icons.Default.DateRange, null, Modifier.size(17.dp),
                            tint = if (startMs != null || endTimeMs != null) MaterialTheme.colorScheme.primary else uiMuted(),
                        )
                        Spacer(Modifier.width(6.dp))
                        Text(
                            "日期",
                            style = MaterialTheme.typography.bodyMedium,
                            color = if (startMs != null || endTimeMs != null) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurface,
                        )
                    }
                }
                LibraryToolbar(
                    timer = timer,
                    sortField = sortField,
                    sortAsc = sortAsc,
                    importing = importing,
                    kind = kind,
                    onPickKind = { picked ->
                        if (picked != kind) {
                            kind = picked
                            LibraryPrefs.setKind(context, picked)
                            // 换类型后旧的勾选没有意义了：勾着音频去切视频，批量删除会删错东西。
                            if (selecting) exitSelection()
                        }
                    },
                    onToggleDirection = {
                        if (sortField == SortField.MANUAL) {
                            notice = "手动顺序：长按条目上下拖动即可调整"
                        } else {
                            sortAsc = !sortAsc
                            notice = "排序：" + sortField.describe(sortAsc)
                        }
                    },
                    onPickField = { f ->
                        sortField = f
                        sortAsc = f.defaultAsc
                        notice = "排序：" + f.describe(sortAsc)
                    },
                    onImport = { importLauncher.launch(arrayOf("audio/*", "video/*")) },
                    onCancelTimer = { PlayerHolder.cancelTimer(); notice = "已取消定时播放" },
                    videoDisplayEnabled = videoDisplayEnabled,
                    onToggleVideoDisplay = {
                        com.getmedia.app.data.repo.VideoDisplayPrefs.setShowVideo(context, !videoDisplayEnabled)
                        notice = if (!videoDisplayEnabled) "已开启视频画面" else "已关闭视频画面（只播声音）"
                    },
                )
                if (startMs != null || endTimeMs != null) {
                    AreaButton(onClick = { startMs = null; endTimeMs = null }) { Text("${startMs?.let { displayDateTime(it) } ?: "不限"} ~ ${endTimeMs?.let { displayDateTime(it) } ?: "不限"} ×") }
                }
                if (typedTracks.isEmpty()) EmptyLibrary(kind = kind, onGoExtract = onGoExtract)
                else LibraryTrackList(
                    tracks = displayTracks,
                    dragEnabled = sortField == SortField.MANUAL,
                    // 长按只有一种含义，按当前排序决定是哪个（0.1.58）：
                    // 「手动」时长按 = 拖动改顺序（列表上的手势）；一旦按字段排序，顺序由字段说了算，
                    // 拖动没有意义，长按就改成多选。以前这里默认 false，非手动排序下长按什么都不发生，
                    // 用户只能绕去「更多 → 多选」。
                    longPressSelects = sortField != SortField.MANUAL,
                    selecting = selecting,
                    batchIds = batchIds,
                    deleting = deleting,
                    onReorder = { ids -> trackRepo.reorderLibrary(typedTracks.map { it.id }, ids) },
                    onPlay = { track -> queueItems(listOf(track), true) },
                    onMore = { track -> target = LibraryTarget.Audio(track) },
                    onSelect = { id -> selectTrack(id) },
                    onReorderFailed = { notice = it },
                )
            } else {
                val parent = allCategories.firstOrNull { it.id == categoryId }
                if (parent != null) {
                    Row(
                        Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp, top = 4.dp, bottom = 2.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        SheetPill("返回", Icons.Default.ChevronLeft, { exitSelection(); categoryId = parent.parentId })
                        Text(
                            categoryPath(parent, allCategories),
                            modifier = Modifier.weight(1f).padding(start = 12.dp, end = 8.dp),
                            maxLines = 1, overflow = TextOverflow.Ellipsis,
                            fontSize = 15.sp, fontWeight = FontWeight.SemiBold,
                        )
                    }
                } else if (frequent.any { it.accessCount > 0 }) {
                    Text(
                        "常用类别",
                        Modifier.padding(start = 18.dp, top = 12.dp, bottom = 6.dp),
                        fontSize = 12.sp, fontWeight = FontWeight.Medium, color = uiMuted(),
                    )
                    Row(Modifier.horizontalScroll(rememberScrollState()).padding(horizontal = 12.dp)) {
                        frequent.filter { it.accessCount > 0 }.forEach { cat ->
                            AssistChip(
                                onClick = { exitSelection(); categoryId = cat.id; operate { categoryRepo.recordAccess(cat.id) } },
                                label = { Text(cat.name) },
                                shape = CircleShape,
                                modifier = Modifier.padding(end = 8.dp),
                            )
                        }
                    }
                }
                val children = allCategories.filter { it.parentId == categoryId }
                Row(
                    Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp, top = 8.dp, bottom = 10.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    if (categoryId == null) {
                        SheetPill("新建类别", Icons.Default.Add, { dialog = "newCategory"; editText = ""; selectedParent = null }, primary = true)
                        Spacer(Modifier.weight(1f))
                        SheetPill("播放列表", Icons.AutoMirrored.Filled.QueueMusic, { dialog = "playlists" })
                    } else {
                        if (parent?.kind != "LEAF") {
                            SheetPill("新建子类别", Icons.Default.Add, { dialog = "newCategory"; editText = ""; selectedParent = categoryId }, primary = true)
                        }
                        // 整表导出：类别递归全部作品，不在 sheet 里再造多选（export-plan §1.3）
                        SheetPill("导出此类", Icons.Default.Download, {
                            val id = categoryId
                            if (id != null) scope.launch {
                                runCatching { categoryRepo.recursiveTracks(id) }
                                    .onSuccess { list -> exportTracks = list.map(ExportTrack::of) }
                                    .onFailure { notice = it.message ?: "读取类别失败" }
                            }
                        })
                        Spacer(Modifier.weight(1f))
                    }
                }
                if (children.isEmpty() && categoryTracks.isEmpty()) EmptyCategory()
                LazyColumn(contentPadding = PaddingValues(bottom = 12.dp)) {
                    items(children, key = { "c${it.id}" }) { cat ->
                        val subCount = allCategories.count { it.parentId == cat.id }
                        val container = subCount > 0 || cat.kind == "CONTAINER"
                        val inCat = libraryTracks.filter { it.localCategoryId == cat.id }
                        val count = if (container) subCount else inCat.size
                        Box(Modifier.padding(horizontal = 12.dp, vertical = 5.dp)) {
                            CategoryCard(
                                name = cat.name,
                                countText = if (container) "$count 个类别" else MediaWording.categoryCount(inCat.map { it.mediaType }, count),
                                icon = if (container) Icons.Default.Folder else Icons.Default.FolderOpen,
                                container = container,
                                onOpen = { exitSelection(); categoryId = cat.id; operate { categoryRepo.recordAccess(cat.id) } },
                                onPlay = { targetTracks(LibraryTarget.Category(cat)) },
                                onMore = { target = LibraryTarget.Category(cat) },
                            )
                        }
                    }
                    itemsIndexed(categoryTracks, key = { _, track -> "t${track.id}" }) { index, track ->
                        LibraryAudioRow(track, number = index + 1, onPlay = { queueItems(listOf(track), true) }, onMore = { target = LibraryTarget.Audio(track) },
                        selecting = selecting, selected = track.id in batchIds, selectionEnabled = !deleting,
                        onSelect = { selectTrack(track.id) }, longPressSelects = true)
                    }
                }
            }
        }
    }

    // 多选可能跨类型（类别页把音视频放在一起），文案按**实际选中的条目**取词，不跟顶部开关走
    val batchKinds = visibleTracks.filter { it.id in batchIds }.map { it.mediaType }
    val batchSelected = visibleTracks.filter { it.id in batchIds }
    val batchSession by SessionStore.current.collectAsState()
    val batchCloud = batchSelected.filter { cloudSync.canQueueCloudDelete(it, batchSession) }
    val batchArchive = batchSelected.filter { cloudSync.isCloudArchive(it) }
    val batchLocalOnly = batchSelected.size - batchCloud.size - batchArchive.size
    if (confirmBatchDelete) BatchDeleteDialog(
        count = batchIds.size,
        kinds = batchKinds,
        deleting = deleting,
        cloudCount = batchCloud.size,
        archiveCount = batchArchive.size,
        localOnlyCount = batchLocalOnly,
        onConfirm = { removeFromCloud ->
            val ids = batchIds.toSet()
            val cloudIds = if (removeFromCloud) batchCloud.mapTo(HashSet()) { it.id } else emptySet()
            // 删完会清空选中，先留住类型：否则删完的提示只能按空集合算成"项"
            val kinds = batchKinds
            deleting = true
            scope.launch {
                try {
                    val count = DiagnosticsStore.operation("批量删除") { trackRepo.removeAll(ids, cloudIds) }
                    exitSelection()
                    notice = MediaWording.batchDeleteDone(kinds, count)
                } catch (error: Exception) { notice = ErrorText.humanMessage(error) }
                finally { deleting = false; confirmBatchDelete = false }
            }
        },
        onDismiss = { confirmBatchDelete = false },
    )

    editTrack?.let { track -> MediaEditScreen(track, onClose = { editTrack = null }, onSaved = { editTrack = null; notice = "剪辑已保存" }) }

    if (dateDialog) DateTimeRangeDialog(startMs, endTimeMs, onClose = { dateDialog = false }, onApply = { from, until ->
        startMs = from; endTimeMs = until; dateDialog = false
    })

    if (dialog == null) target?.let { item ->
        val audio = item as? LibraryTarget.Audio
        val category = (item as? LibraryTarget.Category)?.category
        MusicSheet(
            title = audio?.track?.title ?: category?.name.orEmpty(),
            onDismiss = { target = null },
            subtitle = audio?.let {
                listOfNotNull(
                    it.track.uploader?.takeIf { u -> u.isNotBlank() },
                    it.track.durationSec?.takeIf { s -> s > 0 }?.let { s -> formatDuration(s) },
                    platformLabel(it.track.platform),
                ).joinToString("  ·  ")
            } ?: category?.let { cat ->
                if (cat.kind == "CONTAINER") "包含子类别的分类"
                else MediaWording.categorySubtitle(libraryTracks.filter { it.localCategoryId == cat.id }.map { it.mediaType })
            },
            confirmText = "完成",
            onConfirm = { target = null },
        ) {
            // 阶段 6：缺文件的这一条要有一个点了能推进的地方。判定全在 full/free 的实现里
            //（free 恒为 NONE），这里只按它给出的选项画；有本机文件的行一个字都不多。
            audio?.let { row ->
                val track = row.track
                val repair = cloudSync.repairOptions(track)
                if (trackRepo.hasPreviousEdit(track)) {
                    SheetGroup("本机历史") {
                        SheetRow("恢复上一版本为副本", Icons.Default.LibraryMusic,
                            onClick = {
                                target = null
                                operate { trackRepo.recoverPreviousEdit(track); notice = "已恢复为新条目" }
                            })
                    }
                }
                if (cloudSync.canUploadEdited(track)) {
                    SheetGroup("剪辑文件") {
                        SheetRow("上传此版本到服务器", Icons.Default.CloudUpload, onClick = {
                            target = null
                            operate { cloudSync.uploadEdited(context, track, overwrite = false); notice = "已存到服务器" }
                        })
                        if (track.serverId != null && !track.serverContentSha256.isNullOrBlank() &&
                            track.audioSha256 != track.serverContentSha256) {
                            SheetDivider()
                            SheetRow("另存为本机副本", Icons.Default.ContentCopy, onClick = {
                                target = null
                                operate { trackRepo.keepEditedCopy(track); notice = "已另存本机副本" }
                            })
                            SheetDivider()
                            SheetRow("覆盖云端文件…", Icons.Default.CloudUpload, onClick = { dialog = "replaceCloudEdit" })
                        }
                    }
                }
                if (track.hasCloudRevisionToDownload() || track.hasPendingFileEdit()) {
                    SheetGroup("文件版本") {
                        if (track.hasPendingFileEdit()) {
                            SheetRow("另存本机副本", Icons.Default.LibraryMusic,
                                subtitle = "本机剪辑保留在新的条目里",
                                onClick = {
                                    target = null
                                    operate { trackRepo.keepEditedCopy(track); notice = "已另存本机副本" }
                                })
                        } else {
                            SheetRow("下载云端新版", Icons.Default.CloudDownload,
                                subtitle = "校验成功后替换，这之前仍可播放本机文件",
                                onClick = {
                                    target = null
                                    operate { cloudSync.updateRevision(context, track); notice = "已更新本机文件" }
                                })
                        }
                    }
                }
                if (repair.canDownload) {
                    SheetGroup("补齐文件") {
                        SheetRow(
                            "下载到本机", Icons.Default.CloudDownload,
                            featured = true,
                            subtitle = if (cloudSync.awaitingDownload(track)) {
                                "服务器上有这一条，这台手机还没有文件"
                            } else {
                                "这条是从清单恢复的，本机还没有文件"
                            },
                            onClick = {
                                target = null
                                operate {
                                    cloudSync.download(context, track)
                                    notice = "已下载到本机"
                                }
                            },
                        )
                        if (repair.canRemoveShell) {
                            SheetDivider()
                            SheetRow(
                                "移除这条", Icons.Default.DeleteSweep, destructive = true, chevron = false,
                                onClick = { dialog = "removeShell" },
                            )
                        }
                    }
                } else if (repair.canRemoveShell) {
                    // 取不回来（没有来源链接 / 身份信息不足）：不摆一个必然失败的按钮，只给移除。
                    SheetGroup("补齐文件") {
                        SheetRow(
                            "移除这条", Icons.Default.DeleteSweep, destructive = true, chevron = false,
                            subtitle = repair.note,
                            onClick = { dialog = "removeShell" },
                        )
                    }
                }
            }
            SheetGroup("播放") {
                SheetRow(
                    "加入当前播放列表", Icons.AutoMirrored.Filled.PlaylistAdd,
                    featured = true, status = currentListName,
                    onClick = {
                        target = null
                        operate {
                            val tracks = if (item is LibraryTarget.Audio) listOf(item.track)
                            else categoryRepo.recursiveTracks((item as LibraryTarget.Category).category.id)
                            queueItems(tracks, false)
                        }
                    },
                )
                SheetDivider()
                SheetRow("加入其他播放列表", Icons.AutoMirrored.Filled.QueueMusic, onClick = { dialog = "addToPlaylist" })
                SheetDivider()
                SheetRow("播放列表", Icons.Default.LibraryMusic, onClick = { target = null; dialog = "playlists" })
                SheetDivider()
                SheetRow("播放方式", Icons.Default.Repeat, status = mode.label, onClick = { target = null; dialog = "mode" })
                SheetDivider()
                SheetRow("定时播放", Icons.Default.Timer, status = timer ?: "未设置", onClick = { target = null; dialog = "timer" })
                if (timer != null) {
                    SheetDivider()
                    SheetRow("取消定时播放", Icons.Default.TimerOff, onClick = { PlayerHolder.cancelTimer(); target = null; notice = "已取消定时播放" })
                }
            }
            if (item !is LibraryTarget.Category || item.category.id != 1L || item is LibraryTarget.Audio) {
                SheetGroup("整理") {
                    if (item !is LibraryTarget.Category || item.category.id != 1L) {
                        SheetRow(
                            "重命名", Icons.Default.Edit,
                            onClick = {
                                editText = if (item is LibraryTarget.Audio) item.track.title else (item as LibraryTarget.Category).category.name
                                dialog = "rename"
                            },
                        )
                        SheetDivider()
                        SheetRow("移动到…", Icons.AutoMirrored.Filled.DriveFileMove, onClick = { selectedParent = null; dialog = "move" })
                        // 长按改成了拖动排序，多选就从这里进（进入时带上当前这条）。
                        if (item is LibraryTarget.Audio) {
                            SheetDivider()
                            SheetRow("多选", Icons.Default.Checklist, onClick = {
                                target = null
                                batchIds = batchIds + item.track.id
                                selecting = true
                            })
                        }
                    }
                    if (item is LibraryTarget.Category && item.category.kind != "LEAF") {
                        if (!(item is LibraryTarget.Category && item.category.id == 1L)) SheetDivider()
                        SheetRow(
                            "新建子类别", Icons.Default.CreateNewFolder,
                            onClick = { selectedParent = item.category.id; editText = ""; target = null; dialog = "newCategory" },
                        )
                    }
                }
            }
            if (item is LibraryTarget.Audio) {
                SheetGroup(MediaWording.noun(listOf(item.track.mediaType))) {
                    // 音频与视频都能剪（0.1.64）：同一套界面，视频多一块画面，导出 MP4。
                    SheetRow(
                        if (item.track.mediaType == MediaKind.VIDEO.name) "剪辑视频" else "剪辑音频",
                        Icons.Default.ContentCut,
                        status = if (item.track.locallyEdited) "本地剪辑版" else null,
                        onClick = { editTrack = item.track; target = null },
                    )
                    SheetDivider()
                    SheetRow(
                        "导出", Icons.Default.IosShare,
                        onClick = {
                            exportTrack = item.track; target = null
                            exportLauncher.launch("${item.track.title.take(60)}.${item.track.audioFormat}")
                        },
                    )
                }
            }
            if (item !is LibraryTarget.Category || item.category.id != 1L) {
                SheetGroup {
                    SheetRow(
                        "删除", Icons.Default.DeleteOutline, destructive = true, chevron = false,
                        onClick = { dialog = "delete" },
                    )
                }
            }
        }
    }
    when (dialog) {
        "replaceCloudEdit" -> {
            val edited = (target as? LibraryTarget.Audio)?.track
            AlertDialog(
                onDismissRequest = { dialog = null },
                title = { Text("覆盖云端文件？") },
                text = { Text("将「${edited?.title.orEmpty()}」的本机剪辑保存为当前云端版本。") },
                confirmButton = {
                    AreaButton(onClick = {
                        dialog = null
                        target = null
                        if (edited != null) operate {
                            cloudSync.uploadEdited(context, edited, overwrite = true)
                            notice = "已存到服务器"
                        }
                    }) { Text("确认覆盖") }
                },
                dismissButton = { AreaButton(onClick = { dialog = null }) { Text("取消") } },
            )
        }
        "newCategory", "rename", "newPlaylist", "renamePlaylist" -> AlertDialog(onDismissRequest = { dialog = null }, title = { Text(when (dialog) { "newCategory" -> "新建类别"; "newPlaylist" -> "新建播放列表"; else -> "重命名" }) },
            text = { Column {
                NameEditor(editText, { editText = it })
                if (dialog == "newPlaylist") Text("不填写名称时，自动命名为${com.getmedia.app.data.repo.playlistName("", playlists.map { it.name })}", style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 8.dp))
            } },
            confirmButton = { AreaButton(onClick = {
                val action = dialog; val item = target; val name = editText.trim(); dialog = null; target = null
                operate { when (action) {
                    "newCategory" -> categoryRepo.create(name, selectedParent)
                    "rename" -> when (item) { is LibraryTarget.Audio -> trackRepo.rename(item.track.id, name); is LibraryTarget.Category -> categoryRepo.rename(item.category.id, name); else -> Unit }
                    "newPlaylist" -> { playlistId = playlistRepo.create(name); dialog = "playlistEdit" }
                    "renamePlaylist" -> playlistId?.let { playlistRepo.rename(it, name) }
                } }
            }, tone = ActionTone.CONFIRM) { Text("保存") } }, dismissButton = { AreaButton(onClick = { dialog = null; target = null }) { Text("取消") } })
        "move" -> AlertDialog(onDismissRequest = { dialog = null; target = null }, title = { Text("移动到类别") },
            text = { Column(Modifier.heightIn(max = 360.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (target is LibraryTarget.Category) AreaAction(onClick = { selectedParent = null }) { Text("根目录 ${if (selectedParent == null) "✓" else ""}") }
                allCategories.filter { cat -> cat.id != (target as? LibraryTarget.Category)?.category?.id && (target is LibraryTarget.Category && cat.kind != "LEAF" || target is LibraryTarget.Audio && cat.kind != "CONTAINER") }.forEach { cat ->
                    AreaAction(onClick = { selectedParent = cat.id }) { Text("${categoryPath(cat, allCategories)} ${if (selectedParent == cat.id) "✓" else ""}") }
                }
            } }, confirmButton = { AreaButton(onClick = { val item = target; val dest = selectedParent; dialog = null; target = null; operate { when (item) {
                is LibraryTarget.Audio -> categoryRepo.moveTrack(item.track.id, dest ?: error("请选择目标类别"))
                is LibraryTarget.Category -> categoryRepo.moveCategory(item.category.id, dest)
                else -> Unit
            } } }) { Text("移动") } }, dismissButton = { AreaButton(onClick = { dialog = null; target = null }) { Text("取消") } })
        "delete" -> {
            val item = target
            val session by SessionStore.current.collectAsState()
            // 文案要按将被删除的这批条目的实际类型取词：类别里可能同时有音频和视频
            var doomed by remember(item) { mutableStateOf(if (item is LibraryTarget.Audio) listOf(item.track) else emptyList()) }
            LaunchedEffect(item) {
                if (item is LibraryTarget.Category) doomed = categoryRepo.recursiveTracks(item.category.id)
            }
            val removable = doomed.filter { cloudSync.canQueueCloudDelete(it, session) }
            val archive = doomed.filter { cloudSync.isCloudArchive(it) }
            var removeFromCloud by remember(item, removable.size) { mutableStateOf(removable.isNotEmpty()) }
            AlertDialog(onDismissRequest = { dialog = null; target = null }, title = { Text("确认删除") },
                text = {
                    Column {
                        Text(
                            if (item is LibraryTarget.Category) {
                                "删除该类别将同时删除其中的 ${MediaWording.categoryCount(doomed.map { it.mediaType }, doomed.size)}，是否继续？"
                            } else {
                                MediaWording.deleteOneQuestion(doomed.map { it.mediaType })
                            },
                        )
                        if (removable.isNotEmpty()) {
                            Row(
                                Modifier.fillMaxWidth().clickable { removeFromCloud = !removeFromCloud }.padding(top = 12.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Checkbox(checked = removeFromCloud, onCheckedChange = { removeFromCloud = it })
                                Text(
                                    "同时从云端曲库移除（其他设备也会同步到）",
                                    style = MaterialTheme.typography.bodyMedium,
                                )
                            }
                        }
                        if (archive.isNotEmpty()) {
                            Text(
                                if (archive.size == doomed.size) {
                                    "这是云端归档，云端归档会保留，只删除本机。"
                                } else {
                                    "其中 ${archive.size} 项是云端归档，云端归档会保留，只删除本机。"
                                },
                                style = MaterialTheme.typography.bodySmall,
                                color = com.getmedia.app.ui.components.uiMuted(),
                                modifier = Modifier.padding(top = 8.dp),
                            )
                        }
                    }
                },
                confirmButton = {
                    AreaButton(onClick = {
                        val cloudIds = if (removeFromCloud) removable.mapTo(HashSet()) { it.id } else emptySet()
                        dialog = null; target = null
                        operate {
                            when (item) {
                                is LibraryTarget.Audio -> trackRepo.remove(item.track.id, cloud = item.track.id in cloudIds)
                                is LibraryTarget.Category -> categoryRepo.delete(item.category.id, cloudIds)
                                else -> Unit
                            }
                        }
                    }, tone = ActionTone.DESTRUCTIVE) { Text("删除") }
                },
                dismissButton = { AreaButton(onClick = { dialog = null; target = null }) { Text("取消") } })
        }
        // 阶段 6：只对"清单恢复出来、没有服务器身份、这台手机也没有文件"的空壳开放。
        // 不走普通删除那条路（那里会问"要不要同时从云端移除"），也不写云端删除队列。
        "removeShell" -> {
            val shell = (target as? LibraryTarget.Audio)?.track
            AlertDialog(
                onDismissRequest = { dialog = null; target = null },
                title = { Text("移除这条？") },
                text = {
                    Text(
                        "「${shell?.title.orEmpty()}」是清单恢复出来的空壳：云端没有对应的记录（或已删除），" +
                            "这台手机也没有它的文件。移除只影响这台手机，云端记录不动，也不会删任何文件。",
                    )
                },
                confirmButton = {
                    AreaButton(onClick = {
                        val id = shell?.id
                        dialog = null; target = null
                        if (id != null) operate { trackRepo.removeShell(id); notice = "已移除这条" }
                    }, tone = ActionTone.DESTRUCTIVE) { Text("移除") }
                },
                dismissButton = { AreaButton(onClick = { dialog = null; target = null }) { Text("取消") } },
            )
        }
        "deletePlaylist" -> {
            val list = playlists.firstOrNull { it.id == deletePlaylistId }
            AlertDialog(onDismissRequest = { dialog = "playlists" }, title = { Text("删除播放列表？") },
                text = { Text("删除「${list?.name.orEmpty()}」及其列表记录，媒体库中的文件会保留。" +
                    if (list?.id == currentPlaylistId) "当前列表的播放会停止。" else "") },
                confirmButton = { TextButton(onClick = {
                    val id = deletePlaylistId
                    dialog = "playlists"
                    if (id != null) operate { PlayerHolder.deletePlaylist(context, id); notice = "已删除播放列表" }
                }) { Text("删除", color = MaterialTheme.colorScheme.error) } },
                dismissButton = { TextButton(onClick = { dialog = "playlists" }) { Text("取消") } })
        }
        "mode" -> PlaybackModeDialog(onClose = { dialog = null })
        "timer" -> TimerDialog(onClose = { dialog = null })
        "addToPlaylist" -> AlertDialog(onDismissRequest = { dialog = null; target = null }, containerColor = MaterialTheme.colorScheme.surface, tonalElevation = 0.dp, title = { Text("加入播放列表", fontSize = 20.sp, fontWeight = FontWeight.SemiBold) },
            text = { Column(Modifier.heightIn(max = 360.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                NewMusicPlaylist(onClick = { target = null; editText = ""; dialog = "newPlaylist" })
                playlists.forEach { list ->
                    val entries by playlistRepo.items(list.id).collectAsState(initial = emptyList())
                    MusicPlaylistCard(name = list.name, count = entries.size, current = list.id == currentPlaylistId, onOpen = {
                    val item = target
                    operate {
                        val tracks = when (item) {
                            is LibraryTarget.Audio -> listOf(item.track)
                            is LibraryTarget.Category -> categoryRepo.recursiveTracks(item.category.id)
                            else -> return@operate
                        }
                        if (list.id == currentPlaylistId) queueItems(tracks, false)
                        else {
                            playlistRepo.addTracks(list.id, tracks.map { it.id })
                            notice = "已加入${list.name}"
                        }
                    }
                    dialog = null; target = null
                }) }
            } }, confirmButton = { AreaButton(onClick = { dialog = null; target = null }) { Text("取消") } })
        "playlists", "playlistEdit", "playlistPick" -> MusicSheet(
            title = if (dialog == "playlists") "播放列表" else selectedListName,
            onDismiss = { dialog = null },
            subtitle = when (dialog) {
                "playlists" -> "新建、改名或删除列表"
                "playlistEdit" -> "调整列表内容，或直接播放这个列表"
                else -> "勾选要加入的内容"
            },
            badge = if (dialog == "playlists") "${playlists.size} 个" else null,
            confirmText = if (dialog == "playlists") "完成" else "返回列表",
            // 列表卡片与成员都可能很多，浮层要给足高度，否则内容被裁、滚动也不生效。
            tall = true,
            onConfirm = { dialog = if (dialog == "playlists") null else "playlists" },
        ) {
            if (dialog == "playlists") {
                NewMusicPlaylist(onClick = { editText = ""; dialog = "newPlaylist" })
                playlists.forEach { list ->
                    val entries by playlistRepo.items(list.id).collectAsState(initial = emptyList())
                    MusicPlaylistCard(name = list.name, count = entries.size, current = list.id == currentPlaylistId,
                        onOpen = { playlistId = list.id; dialog = "playlistEdit" },
                        onRename = { playlistId = list.id; editText = list.name; dialog = "renamePlaylist" },
                        onDelete = { deletePlaylistId = list.id; dialog = "deletePlaylist" })
                }
            } else if (dialog == "playlistEdit") {
                SheetPill("添加条目或类别", Icons.Default.Add, { selectedTracks = emptySet(); selectedCategories = emptySet(); dialog = "playlistPick" }, primary = true)
                val entries by playlistRepo.items(playlistId ?: -1L).collectAsState(initial = emptyList())
                val listTracks = entries.mapNotNull { entry -> libraryTracks.firstOrNull { it.id == entry.trackId } }
                val missingFiles = listTracks.filter { it.localPath?.let { p -> File(p).exists() } != true }
                entries.forEach { entry ->
                    val track = libraryTracks.firstOrNull { it.id == entry.trackId }
                    if (track != null) {
                        val waiting = cloudSync.awaitingDownload(track)
                        Surface(
                            shape = RoundedCornerShape(14.dp),
                            color = uiCardColor(),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Column(Modifier.padding(horizontal = 14.dp, vertical = 11.dp)) {
                                Text(track.title, fontSize = 14.sp, lineHeight = 19.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                Text(
                                    listOfNotNull(
                                        track.uploader?.takeIf { it.isNotBlank() },
                                        track.durationSec?.takeIf { it > 0 }?.let { formatDuration(it) },
                                        // 未下载的成员在这里必须说出来：它有位置、能点，但没文件。
                                        // 以前这类成员会被整条丢掉，用户看到的是"列表比他台少几条"。
                                        if (waiting) "未下载" else null,
                                    ).joinToString("  ·  ").ifBlank { MediaWording.noun(listOf(track.mediaType)) },
                                    fontSize = 11.sp, maxLines = 1,
                                    color = if (waiting) MaterialTheme.colorScheme.primary else uiMuted(),
                                )
                            }
                        }
                    } else {
                        // 成员指向的曲库行不在了（历史遗留）。同步会把行补回来，这里先给一条
                        // 可见的占位，避免卡片写着"6 项"、点进去只看到 2 条。
                        Surface(
                            shape = RoundedCornerShape(14.dp),
                            color = uiCardColor(),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Column(Modifier.padding(horizontal = 14.dp, vertical = 11.dp)) {
                                Text("条目缺失", fontSize = 14.sp, color = uiMuted())
                                Text(
                                    "本机曲库里暂时找不到这一条，下次同步会补回来",
                                    fontSize = 11.sp, color = uiMuted(), maxLines = 2,
                                )
                            }
                        }
                    }
                }
                // 条目先列、按钮后放：sheet 高度只够几行，按钮排在前面会把条目顶出屏幕
                // （6 条就溢出了，而且溢出部分连滚动手势都够不到）。
                if (entries.isNotEmpty()) {
                    SheetPill("播放此列表", Icons.Default.PlayArrow, {
                        queueItems(listTracks, true, playlistId)
                        dialog = null
                    })
                    SheetPill("导出此列表", Icons.Default.Download, {
                        exportTracks = listTracks.map(ExportTrack::of)
                        dialog = null
                    })
                }
                // "缺的 N 项"：另一台设备加进列表、这台还没下载的成员。**点了才下**，
                // 不在后台自动拉（同步每分钟一轮，自动下载会变成批量提取）。
                // 没有可下载来源的（列表占位条：作品还没被任何设备上传）如实说明，不假装能下。
                if (missingFiles.isNotEmpty()) {
                    val downloadable = missingFiles.filter { cloudSync.repairOptions(it).canDownload }
                    SheetPill(
                        if (downloadable.isEmpty()) "缺 ${missingFiles.size} 项，暂时下不了"
                        else "下载缺的 ${downloadable.size} 项",
                        Icons.Default.CloudDownload,
                        {
                            if (downloadable.isEmpty()) {
                                notice = "这 ${missingFiles.size} 项目前没有可下载的来源，等云端有文件后再试"
                            } else {
                                // 先收起面板：进度条挂在 bottomBar 上，面板挡着就看不见了
                                dialog = null
                                operate {
                                    notice = "正在补齐 ${downloadable.size} 项…"
                                    var done = 0
                                    var cancelled = false
                                    val failed = ArrayList<String>()
                                    for (item in downloadable) {
                                        try {
                                            cloudSync.download(context, item)
                                            done++
                                        } catch (stop: CancellationException) {
                                            // 取消是"整批停下"，不是"这一项失败、接着下下一项"
                                            cancelled = true
                                            break
                                        } catch (error: Throwable) {
                                            failed += item.title
                                        }
                                    }
                                    notice = when {
                                        cancelled -> "已取消，已补齐 $done 项"
                                        failed.isEmpty() -> "已补齐 $done 项"
                                        else -> "已补齐 $done 项，${failed.size} 项未完成：${failed.first()}"
                                    }
                                    if (cancelled) return@operate
                                    // 队列里这些条目原本是占位（播到会跳过），文件到手后原地转成可播，
                                    // 不用重新点一次"播放此列表"。
                                    runCatching { PlayerHolder.refreshFiles(context) }
                                }
                            }
                        },
                    )
                }
            } else {
                Row {
                    FilterChip(playlistPickMode == 0, { playlistPickMode = 0 }, { Text("按类别选择") }, shape = CircleShape)
                    Spacer(Modifier.width(8.dp))
                    FilterChip(playlistPickMode == 1, { playlistPickMode = 1 }, { Text("按文件选择") }, shape = CircleShape)
                }
                if (playlistPickMode == 0) {
                    allCategories.forEach { cat ->
                        SelectRow(
                            title = categoryPath(cat, allCategories),
                            checked = cat.id in selectedCategories,
                            onCheckedChange = { selectedCategories = if (it) selectedCategories + cat.id else selectedCategories - cat.id },
                        )
                    }
                } else {
                    OutlinedTextField(
                        playlistSearch, { playlistSearch = it },
                        placeholder = { Text("搜索名称", fontSize = 14.sp) },
                        singleLine = true,
                        shape = RoundedCornerShape(14.dp),
                        colors = OutlinedTextFieldDefaults.colors(
                            focusedBorderColor = MaterialTheme.colorScheme.primary.copy(alpha = 0.45f),
                            unfocusedBorderColor = Color.Transparent,
                            focusedContainerColor = uiCardColor(),
                            unfocusedContainerColor = uiCardColor(),
                        ),
                        modifier = Modifier.fillMaxWidth(),
                    )
                    libraryTracks.filter { it.title.contains(playlistSearch, ignoreCase = true) }.forEach { track ->
                        SelectRow(
                            title = track.title,
                            checked = track.id in selectedTracks,
                            onCheckedChange = { selectedTracks = if (it) selectedTracks + track.id else selectedTracks - track.id },
                        )
                    }
                }
                SheetPill(
                    "加入列表 · $selectedListName",
                    Icons.Default.PlaylistAdd,
                    {
                        val id = playlistId
                        operate {
                            if (id != null) {
                                val tracks = libraryTracks.filter { it.id in selectedTracks } +
                                    selectedCategories.flatMap { categoryRepo.recursiveTracks(it) }
                                if (id == sourcePlaylistId) queueItems(tracks, false)
                                else {
                                    playlistRepo.addTracks(id, tracks.map { it.id })
                                    notice = "已加入$selectedListName"
                                }
                                dialog = "playlistEdit"
                            }
                        }
                    },
                    primary = selectedTracks.isNotEmpty() || selectedCategories.isNotEmpty(),
                    enabled = selectedTracks.isNotEmpty() || selectedCategories.isNotEmpty(),
                )
            }
        }
    }
    exportTracks?.let { tracks ->
        ExportSheet(tracks = tracks, onDismiss = { exportTracks = null })
    }
}

/**
 * 批量删除的确认弹窗。
 *
 * 单独拆出来是为了能在 Robolectric 里直接渲染三种情况（只选音频 / 只选视频 / 混选），
 * 不必把整个媒体库连带数据库一起搭起来。文案全部经 [MediaWording] 取词。
 */
@Composable
internal fun BatchDeleteDialog(
    count: Int,
    kinds: List<String?>,
    deleting: Boolean,
    cloudCount: Int = 0,
    archiveCount: Int = 0,
    localOnlyCount: Int = 0,
    onConfirm: (removeFromCloud: Boolean) -> Unit,
    onDismiss: () -> Unit,
) {
    var removeFromCloud by remember(count, cloudCount) { mutableStateOf(cloudCount > 0) }
    AlertDialog(
        onDismissRequest = { if (!deleting) onDismiss() },
        title = { Text(MediaWording.batchDeleteTitle(kinds, count)) },
        text = {
            Column {
                Text(MediaWording.batchDeleteBody(kinds))
                MediaWording.batchCloudNote(cloudCount, archiveCount, localOnlyCount)?.let {
                    Text(it, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 8.dp))
                }
                if (cloudCount > 0) {
                    Row(
                        Modifier.fillMaxWidth().clickable(enabled = !deleting) { removeFromCloud = !removeFromCloud }
                            .padding(top = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Checkbox(checked = removeFromCloud, enabled = !deleting,
                            onCheckedChange = { removeFromCloud = it })
                        Text("同时从云端曲库移除（其他设备也会同步到）",
                            style = MaterialTheme.typography.bodyMedium)
                    }
                }
            }
        },
        confirmButton = {
            AreaButton(onClick = { onConfirm(removeFromCloud) }, enabled = !deleting, tone = ActionTone.DESTRUCTIVE) {
                Text(if (deleting) "删除中…" else "删除")
            }
        },
        dismissButton = { TextButton(onClick = onDismiss, enabled = !deleting) { Text("取消") } },
    )
}

private fun categoryPath(category: CategoryEntity, all: List<CategoryEntity>): String {
    val names = mutableListOf(category.name)
    var parentId = category.parentId
    while (parentId != null) {
        val parent = all.firstOrNull { it.id == parentId } ?: break
        names.add(parent.name)
        parentId = parent.parentId
    }
    return names.asReversed().joinToString(" / ")
}

/** 类别页空态：说明两类可行动作，避免只有一个「这里还没有内容」。 */
@Composable
private fun EmptyCategory() {
    Column(
        Modifier.fillMaxWidth().padding(vertical = 56.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Box(
            Modifier.size(68.dp).clip(RoundedCornerShape(22.dp)).background(uiAccentContainer()),
            contentAlignment = Alignment.Center,
        ) {
            Icon(Icons.Default.FolderOpen, null, Modifier.size(30.dp), tint = MaterialTheme.colorScheme.primary.copy(alpha = 0.72f))
        }
        Text(
            "这里还是空的",
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.Medium,
            color = MaterialTheme.colorScheme.onSurface,
        )
        Text(
            "新建类别给条目分组，比如「睡前」「通勤」\n也可以长按条目，用「移动到…」放进来",
            style = MaterialTheme.typography.bodySmall,
            color = uiMuted(),
            textAlign = TextAlign.Center,
            lineHeight = 19.sp,
        )
    }
}

/** 空库引导：文案跟着当前类型走，并直接给一个「去提取」的主操作，而不是只丢一句「暂无音频」。 */
@Composable
private fun EmptyLibrary(kind: MediaKind, onGoExtract: () -> Unit) {
    val audio = kind == MediaKind.AUDIO
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Box(
                Modifier.size(76.dp).clip(RoundedCornerShape(24.dp)).background(uiAccentContainer()),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    if (audio) Icons.Default.GraphicEq else Icons.Default.Movie,
                    null,
                    Modifier.size(34.dp),
                    tint = MaterialTheme.colorScheme.primary.copy(alpha = 0.75f),
                )
            }
            Text(
                if (audio) "还没有音频" else "还没有视频",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.Medium,
                // 不给颜色会继承 LocalContentColor 的默认黑，深色模式下一片糊。
                color = MaterialTheme.colorScheme.onSurface,
            )
            Text(
                if (audio) "去「提取」页粘贴 B 站或抖音链接\n就能把声音保存到这里"
                else "去「提取」页粘贴 B 站或抖音链接\n就能把视频保存到这里",
                style = MaterialTheme.typography.bodySmall,
                color = uiMuted(),
                textAlign = TextAlign.Center,
                lineHeight = 19.sp,
            )
            Spacer(Modifier.height(2.dp))
            Button(
                onClick = onGoExtract,
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier.heightIn(min = 48.dp).testTag(LibraryEmptyTags.GO_EXTRACT),
            ) {
                Icon(Icons.Default.Link, null, Modifier.size(18.dp))
                Spacer(Modifier.width(6.dp))
                Text("去提取", style = MaterialTheme.typography.labelLarge)
            }
        }
    }
}

/** 空态按钮的定位标记，供渲染回归用。 */
internal object LibraryEmptyTags {
    const val GO_EXTRACT = "library-empty-go-extract"
}

@OptIn(ExperimentalFoundationApi::class)
/**
 * 音频列表：左侧序号 + 卡片内容。
 *
 * 拖动靠**长按**整行触发（不再单独放把手），松手时把新顺序交给 [onReorder] 落库；
 * 按字段排序时（[dragEnabled] = false）拖动无意义，自动关掉——这时长按改成多选
 * （[longPressSelects]），保证「长按」永远有一个用户能预期的结果。
 *
 * 三条规则是 2026-10-28 三次真机复现后定下来的（此前分别出现过「第一个往下拖立刻跳到最后」
 * 「拖到 7、8 之间画面还停在最上面、顶部空一大块」）：
 *  1. **被拖行移出列表**，画在浮层里；原位放等高的 `Spacer` 占位。列表的
 *     `translationY` 补偿在换位当帧必然按旧槽位算，会先跳出去再跳回来。
 *  2. 落位基准 = **手指在视口里的真实纵坐标**，直接跟槽位比。
 *  3. 占位项的 key 必须**每次换位都不一样**（`gap-$index`）。LazyColumn 换位时会把
 *     「第一个可见项」按 key 钉回原像素 —— 拖第一条时第一个可见项正是被拖行，于是每换
 *     一格列表就自己滚一行，画面停在原处而内容被推走，还留下大片空白。key 钉不住就不会滚。
 */
@Composable
private fun LibraryTrackList(
    tracks: List<TrackEntity>,
    selecting: Boolean,
    batchIds: Set<Long>,
    deleting: Boolean,
    onReorder: suspend (List<Long>) -> Unit,
    onPlay: (TrackEntity) -> Unit,
    onMore: (TrackEntity) -> Unit,
    onSelect: (Long) -> Unit,
    onReorderFailed: (String) -> Unit,
    dragEnabled: Boolean = true,
    /** 长按整行 = 进入多选。与拖动互斥：拖动开着时这个必须关掉，否则长按会同时起两个手势。 */
    longPressSelects: Boolean = false,
) {
    val state = rememberLazyListState()
    val scope = rememberCoroutineScope()
    val haptics = LocalHapticFeedback.current
    val density = LocalDensity.current
    val edge = with(density) { 56.dp.toPx() }
    val maxSpeed = with(density) { 9.dp.toPx() }
    val inset = with(density) { 2.dp.toPx() }
    var draft by remember { mutableStateOf(tracks) }
    var draggedId by remember { mutableStateOf<Long?>(null) }
    // 被拖行中心的屏幕坐标（相对列表视口），只跟手指走，用来画浮层。
    var pointerY by remember { mutableFloatStateOf(0f) }
    var dragHeight by remember { mutableFloatStateOf(0f) }
    // 上一次换位时的手指位置和方向，用来给「反向换位」加死区（见下面的循环）。
    var lastSwapY by remember { mutableFloatStateOf(0f) }
    var lastSwapDir by remember { mutableIntStateOf(0) }
    var boxHeight by remember { mutableIntStateOf(0) }
    var saving by remember { mutableStateOf(false) }
    val latest by rememberUpdatedState(tracks)
    val latestReorder by rememberUpdatedState(onReorder)

    // 库数据刷新时同步草稿；正在拖动时不要打断。
    LaunchedEffect(tracks) { if (draggedId == null) draft = tracks }

    fun commit() {
        val ids = draft.map { it.id }
        if (ids == latest.map { it.id } || saving) return
        saving = true
        scope.launch {
            try { latestReorder(ids) }
            catch (cancelled: CancellationException) { throw cancelled }
            catch (_: Exception) { onReorderFailed("顺序未保存，请重试") }
            finally { saving = false }
        }
    }
    fun beginDrag(index: Int) {
        val info = state.layoutInfo.visibleItemsInfo.firstOrNull { it.index == index } ?: return
        val track = draft.getOrNull(index) ?: return
        draggedId = track.id
        pointerY = info.offset + info.size / 2f
        dragHeight = info.size.toFloat()
        lastSwapY = pointerY
        lastSwapDir = 0
        haptics.performHapticFeedback(HapticFeedbackType.LongPress)
    }
    // 每一帧：先按贴边程度滚列表，再按「手指落在哪一行」落位。
    LaunchedEffect(draggedId) {
        val id = draggedId ?: return@LaunchedEffect
        while (true) {
            withFrameNanos { }
            if (draggedId != id) break
            val viewport = state.layoutInfo
            val top = viewport.viewportStartOffset.toFloat()
            val bottom = viewport.viewportEndOffset.toFloat()
            if (bottom <= top) continue
            val speed = when {
                pointerY < top + edge -> -(((top + edge - pointerY) / edge).coerceIn(0f, 1f)) * maxSpeed
                pointerY > bottom - edge -> (((pointerY - bottom + edge) / edge).coerceIn(0f, 1f)) * maxSpeed
                else -> 0f
            }
            if (speed != 0f) state.scrollBy(speed)
            val from = draft.indexOfFirst { it.id == id }
            if (from < 0) break
            // 滚完重新取一次布局：滚动过的槽位坐标才是这一帧真正的位置。
            val layout = state.layoutInfo
            val slots = layout.visibleItemsInfo.map {
                QueueSlot(it.index, it.offset.toFloat(), it.size.toFloat())
            }
            // 手指在视口里的真实位置就是判定基准：列表自己不会因为换位而滚动（见下方 key 的说明），
            // 所以不需要再记「自上次换位以来的位移」。
            val target = dropTarget(from, pointerY, slots, inset) ?: continue
            val dir = if (target > from) 1 else -1
            // 反向换位的死区：相邻两行高度不一样（两行标题 vs 三行标题），换位后布局会重排，
            // 手指正好落在「换回去也说得通」的重叠区里 —— 没有死区就每帧来回换，画面疯狂抖。
            val step = 0.5f * minOf(
                dragHeight,
                slots.firstOrNull { it.index == target }?.height ?: dragHeight,
            )
            // 第一次换位不受限制（lastSwapDir 还是 0），否则从行尾开始拖会觉得发涩。
            if (lastSwapDir != 0 && dir != lastSwapDir && abs(pointerY - lastSwapY) < step) continue
            draft = draft.toMutableList().apply { add(target, removeAt(from)) }
            lastSwapY = pointerY
            lastSwapDir = dir
        }
    }

    Box(Modifier.fillMaxSize().onSizeChanged { boxHeight = it.height }) {
        LazyColumn(
            state = state,
            contentPadding = PaddingValues(bottom = 12.dp),
            // 手势挂在列表上，而不是挂在某一行上：拖动开始后被拖行会换成等高的占位 Spacer，
            // 挂在行上会在第一次换位时随节点一起销毁，拖动当场中断（表现为「拖一下就自己停了」）。
            modifier = Modifier.pointerInput(dragEnabled, selecting, deleting, saving) {
                if (dragEnabled && !selecting && !deleting) {
                    detectDragGesturesAfterLongPress(
                        onDragStart = { offset ->
                            val infos = state.layoutInfo.visibleItemsInfo
                            val hit = infos.firstOrNull { offset.y >= it.offset && offset.y < it.offset + it.size }
                                ?: infos.minByOrNull { abs(it.offset + it.size / 2f - offset.y) }
                            if (!saving) hit?.let { beginDrag(it.index) }
                        },
                        onDrag = { change, amount ->
                            if (draggedId != null) {
                                change.consume()
                                // 一次事件只挪位置，换位交给每帧的循环。
                                pointerY += amount.y
                            }
                        },
                        onDragEnd = {
                            if (draggedId != null) {
                                draggedId = null
                                commit()
                            }
                        },
                        onDragCancel = { draggedId = null; draft = latest },
                    )
                }
            },
        ) {
            // 故意不给 itemsIndexed 传 key：有 key 时 LazyColumn 换位会把「第一个可见项」按 key
            // 钉回原像素，于是列表自己滚一格 —— 拖第一条时第一个可见项正是被拖行，每换一格
            // 列表就整体上移一行，表现就是「拖到 7、8 之间画面还停在最上面」「顶部空一大块」。
            // 不传 key 时 key 就是下标，换位后下标不变，列表永远不会自己滚，视口稳住不动。
            itemsIndexed(draft) { index, track ->
                if (draggedId == track.id) {
                    // 占位：保住原来的高度，上下行原地不动。
                    Spacer(Modifier.fillMaxWidth().height(with(density) { dragHeight.toDp() }))
                } else {
                    LibraryAudioRow(
                        track = track,
                        number = index + 1,
                        onPlay = { onPlay(track) },
                        onMore = { onMore(track) },
                        selecting = selecting,
                        selected = track.id in batchIds,
                        selectionEnabled = !deleting && draggedId == null,
                        onSelect = { onSelect(track.id) },
                        longPressSelects = longPressSelects,
                    )
                }
            }
        }
        // 浮起来的被拖行：位置只跟手指走，不跟列表布局纠缠，所以不会抖。
        val dragged = draft.firstOrNull { it.id == draggedId }
        if (dragged != null && dragHeight > 0f) {
            val limit = (boxHeight - dragHeight).coerceAtLeast(0f)
            val topPx = (pointerY - dragHeight / 2f).coerceIn(0f, limit)
            LibraryAudioRow(
                track = dragged,
                number = draft.indexOfFirst { it.id == dragged.id } + 1,
                onPlay = { },
                onMore = { },
                selecting = selecting,
                selected = dragged.id in batchIds,
                selectionEnabled = false,
                onSelect = { },
                modifier = Modifier
                    .zIndex(2f)
                    .offset { IntOffset(0, topPx.roundToInt()) }
                    .graphicsLayer {
                        scaleX = 1.02f
                        scaleY = 1.02f
                        shadowElevation = 16f
                    },
            )
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
internal fun LibraryAudioRow(track: TrackEntity, onPlay: () -> Unit, onMore: () -> Unit,
    selecting: Boolean = false, selected: Boolean = false, selectionEnabled: Boolean = true, onSelect: () -> Unit = {},
    number: Int = 0, modifier: Modifier = Modifier,
    longPressSelects: Boolean = false) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val queue by PlayerHolder.queue.collectAsState()
    val index by PlayerHolder.currentIndex.collectAsState()
    val playing by PlayerHolder.isPlaying.collectAsState()
    val isCurrent = queue.getOrNull(index)?.track?.id == track.id
    val highlighted = if (selecting) selected else isCurrent
    val shape = RoundedCornerShape(16.dp)
    // 这一条正在从远端下载 / 正在往云端备份吗（进度条就长在它自己身上，见 DownloadLine / UploadLine）
    val downloading = DownloadProgress.state.collectAsState().value?.trackId == track.id
    val uploading = UploadProgress.state.collectAsState().value?.trackId == track.id

    Row(
        modifier
            .fillMaxWidth()
            .padding(horizontal = 8.dp, vertical = 3.dp)
            .clip(shape)
            .background(if (highlighted) uiAccentContainer() else uiCardColor())
            .border(
                1.dp,
                if (highlighted) MaterialTheme.colorScheme.primary.copy(alpha = 0.35f) else uiHairline(),
                shape,
            )
            .padding(start = 4.dp, end = 2.dp, top = 9.dp, bottom = 9.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        // 长按整行 = 拖动排序（由列表上的长按手势处理），所以这里不再挂 onLongClick；
        // 多选改从「更多 → 多选」进入。只有类别视图的小列表保留长按多选（longPressSelects）。
        Row(
            Modifier.weight(1f).combinedClickable(
                enabled = selectionEnabled,
                onClick = { if (selecting) onSelect() },
                onLongClick = if (longPressSelects) onSelect else null,
                onLongClickLabel = if (longPressSelects) "选择${MediaWording.noun(listOf(track.mediaType))}" else null,
            ),
            verticalAlignment = Alignment.CenterVertically,
        ) {
        if (number > 0 && !selecting) {
            // 序号做成小圆标：贴左边缘、和内容只隔一点，比裸数字更好认也更整齐。
            // 两端统一用主色实底 —— 之前「正在播放用实底、其余用 10% 淡底」会让两端看起来不一致。
            Box(
                Modifier
                    .height(22.dp)
                    .widthIn(min = 22.dp)
                    .clip(CircleShape)
                    .background(MaterialTheme.colorScheme.primary),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    "$number",
                    Modifier.padding(horizontal = 6.dp),
                    textAlign = TextAlign.Center,
                    maxLines = 1,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onPrimary,
                )
            }
            Spacer(Modifier.width(8.dp))
        }
        if (selecting) {
            Checkbox(checked = selected, enabled = selectionEnabled, onCheckedChange = { onSelect() })
            Spacer(Modifier.width(4.dp))
        }
        Column(Modifier.weight(1f)) {
            Text(
                track.title,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
                style = MaterialTheme.typography.bodyLarge,
                lineHeight = 20.sp,
                fontWeight = FontWeight.Medium,
                color = if (isCurrent) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurface,
            )
            // 云端行（服务器有、本机没文件）要一眼看出来：不然"点了没反应"像是应用坏了。
            // 判定在 full/free 的实现里（free 恒 false），这里只管画。
            // 正在下载这一条时不画它：那一行下面会换成实时进度，两个标签同时出现只会自相矛盾。
            if (!downloading && cloudSync.awaitingDownload(track)) {
                Spacer(Modifier.height(4.dp))
                Text(
                    "云端未下载",
                    Modifier
                        .clip(RoundedCornerShape(6.dp))
                        .background(MaterialTheme.colorScheme.primary.copy(alpha = 0.12f))
                        .padding(horizontal = 6.dp, vertical = 2.dp),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.primary,
                )
            }
            // 本机导入的文件没能备份 / 云端那份被清理：原因一直只写在 `archive_note` 里，
            // 任何界面都不显示，用户只能看到"同步过"却不知道换手机时取不回这个文件。
            // 现在直接把原因说在这一行上（完整清单在「设置 → 曲库同步」）。
            if (track.hasCloudRevisionToDownload()) {
                Text("云端有新版", style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.primary)
            }
            val archive = ArchiveState.of(track.archiveState)
            val archiveIssue = archive == ArchiveState.UNABLE || archive == ArchiveState.EVICTED
            val archiveText = if (archiveIssue) {
                track.archiveNote?.takeIf { it.isNotBlank() } ?: when (archive) {
                    ArchiveState.UNABLE -> "没能备份到云端，重试也没用"
                    ArchiveState.EVICTED -> "云端那份已被清理，手机上的文件还在"
                    else -> null
                }
            } else {
                null
            }
            if (archiveText != null && !uploading) {
                Spacer(Modifier.height(4.dp))
                Text(
                    "未备份 · $archiveText",
                    Modifier
                        .clip(RoundedCornerShape(6.dp))
                        .background(MaterialTheme.colorScheme.error.copy(alpha = 0.10f))
                        .padding(horizontal = 6.dp, vertical = 2.dp),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.error,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            Spacer(Modifier.height(3.dp))
            // 作者 · 时长一行；入库时间单独一行 —— 一行塞不下完整的「年-月-日 时:分」，
            // 之前被 maxLines=1 截成了「2026-10-27 16:4」。
            val uploader = track.uploader?.takeIf { it.isNotBlank() }
            val meta = buildList {
                if (uploader != null) add(uploader)
                track.durationSec?.takeIf { it > 0 }?.let { add(formatDuration(it)) }
                if (track.locallyEdited) add("已剪辑")
            }.joinToString("  ·  ")
            if (meta.isNotBlank()) {
                Text(
                    meta,
                    Modifier.fillMaxWidth(),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = MaterialTheme.typography.bodySmall,
                    color = uiMuted(),
                )
            }
            Text(
                if (track.addedAtMs > 0) shortAddedTime(track.addedAtMs) else "时间未记录",
                Modifier.fillMaxWidth(),
                maxLines = 1,
                style = MaterialTheme.typography.bodySmall,
                color = uiMuted(),
            )
            // 导入之后到真正开始传之间有一段空档（同步轮次要先传元数据拿到 serverId，
            // 再回头备份文件）。这段时间界面上什么都不显示，用户就会以为"它没在上传"，
            // 所以先把"排队中"说出来——`archiveNote` 有值就带上原因（退避中/稍后重试）。
            if (!uploading && archive == ArchiveState.PENDING) {
                Spacer(Modifier.height(4.dp))
                Text(
                    "等待备份到云端" + (track.archiveNote?.takeIf { it.isNotBlank() }?.let { " · $it" } ?: ""),
                    style = MaterialTheme.typography.labelSmall,
                    color = uiMuted(),
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            // 进度长在条目自己的下半部分：哪一条在传就显示在哪一条里，不用去页面上找
            DownloadLine(track.id, Modifier.padding(top = 6.dp))
            UploadLine(track.id, Modifier.padding(top = 6.dp))
        }
        Box(
            Modifier
                .size(38.dp)
                .clip(CircleShape)
                .background(if (isCurrent) MaterialTheme.colorScheme.primary else uiAccentContainer())
                .clickable(enabled = !selecting) {
                    if (isCurrent) scope.launch { PlayerHolder.toggle(context) } else onPlay()
                },
            contentAlignment = Alignment.Center,
        ) {
            Icon(
                if (isCurrent && playing) Icons.Default.Pause else Icons.Default.PlayArrow,
                if (isCurrent && playing) "暂停${MediaWording.noun(listOf(track.mediaType))}" else "播放${MediaWording.noun(listOf(track.mediaType))}",
                Modifier.size(21.dp),
                tint = if (isCurrent) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.primary,
            )
        }
        }
        if (!selecting) {
            Box(
                Modifier.size(34.dp).clip(CircleShape).clickable(onClick = onMore),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    Icons.Default.MoreVert,
                    "更多",
                    Modifier.size(19.dp),
                    tint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.7f),
                )
            }
        }
    }
}

/** 入库时间：一律显示「yyyy-MM-dd HH:mm」，不用「今天/昨天」这类相对时间。 */
private fun shortAddedTime(ms: Long): String {
    if (ms <= 0) return "时间未记录"
    return java.text.SimpleDateFormat("yyyy-MM-dd HH:mm", java.util.Locale.getDefault()).format(java.util.Date(ms))
}

@Composable
internal fun TimerDialog(onClose: () -> Unit) {
    val context = LocalContext.current
    val status = timerStatus()
    var minutes by remember { mutableStateOf("15") }
    var finish by remember { mutableStateOf(true) }
    AlertDialog(onDismissRequest = onClose, title = { Text("定时播放") }, text = { Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        status?.let { Text("当前定时：$it", style = MaterialTheme.typography.titleSmall) }
        Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp)) { listOf(15L, 30L, 60L).forEach { value -> AreaButton(onClick = { minutes = value.toString() }, tone = ActionTone.TIMER) { Text(if (value == 60L) "1小时" else "${value}分钟") } } }
        OutlinedTextField(minutes, { minutes = it.filter(Char::isDigit) }, label = { Text("自定义分钟") })
        Row(verticalAlignment = Alignment.CenterVertically) { Switch(checked = finish, onCheckedChange = { finish = it }); Text("播完整个内容再停") }
        Text(if (finish) "计时结束后，播放完当前内容再停止。" else "计时结束后立即停止播放。", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        if (status != null) AreaButton(onClick = { PlayerHolder.cancelTimer(); onClose() }, modifier = Modifier.fillMaxWidth(), tone = ActionTone.TIMER) { Text("取消定时播放") }
    } }, confirmButton = { AreaButton(onClick = { val duration = minutes.toLongOrNull(); if (duration != null && duration in 1..1440) { PlayerHolder.setTimer(context, duration, finish); onClose() } }, tone = ActionTone.TIMER) { Text("开始计时") } }, dismissButton = { AreaButton(onClick = onClose) { Text("关闭") } })
}

@Composable
private fun NameEditor(initialName: String, onNameChange: (String) -> Unit) {
    var value by remember { mutableStateOf(androidx.compose.ui.text.input.TextFieldValue(
        initialName, androidx.compose.ui.text.TextRange(0, initialName.length)
    )) }
    val focusRequester = remember { androidx.compose.ui.focus.FocusRequester() }
    LaunchedEffect(Unit) { focusRequester.requestFocus() }
    OutlinedTextField(
        value = value,
        onValueChange = { value = it; onNameChange(it.text) },
        label = { Text("名称") },
        singleLine = true,
        modifier = Modifier.fillMaxWidth().focusRequester(focusRequester),
    )
}
