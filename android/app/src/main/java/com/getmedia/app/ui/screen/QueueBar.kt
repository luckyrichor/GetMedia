package com.getmedia.app.ui.screen

import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.List
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.SkipNext
import androidx.compose.material.icons.filled.Timer
import androidx.compose.material.icons.filled.TimerOff
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.getmedia.app.data.local.MediaKind
import com.getmedia.app.player.PlayerHolder
import com.getmedia.app.data.repo.PlaylistRepository
import com.getmedia.app.ui.components.uiCardColor
import kotlinx.coroutines.launch

@Composable
fun QueueBar() {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val queue by PlayerHolder.queue.collectAsState()
    val sourceId by PlayerHolder.sourcePlaylistId.collectAsState()
    val playlists by remember(context) { PlaylistRepository(context).observeAll() }.collectAsState(initial = emptyList())
    val listName = playlists.firstOrNull { it.id == sourceId }?.name ?: playlists.firstOrNull { it.isDefault }?.name ?: "播放列表"
    val index by PlayerHolder.currentIndex.collectAsState()
    val playing by PlayerHolder.isPlaying.collectAsState()
    val mode by PlayerHolder.mode.collectAsState()
    val timer = timerStatus()
    var showTimer by remember { mutableStateOf(false) }
    var showMode by remember { mutableStateOf(false) }
    var showQueue by remember { mutableStateOf(false) }
    // 当前曲目是视频时，在播放条上方展开画面；同一个 Media3 会话，不重新加载。
    var showVideo by remember { mutableStateOf(false) }
    val current = queue.getOrNull(index)?.track
    val isVideo = current?.mediaType == MediaKind.VIDEO.name
    val missingCount = queue.count { !it.playable }
    // 队列跟随来源列表：另一台设备加/删/调序后，正在播放的这一份最多一分钟内对齐。
    LaunchedEffect(sourceId) { sourceId?.let { PlayerHolder.follow(context, it) } }
    // 全局「显示画面」开关：关闭时即使选中视频也不出画面，只有声音。
    val videoDisplayEnabled by com.getmedia.app.data.repo.VideoDisplayPrefs.showVideo.collectAsState()
    LaunchedEffect(current?.id) { showVideo = isVideo }
    if (queue.isNotEmpty()) {
        Column {
            if (isVideo && showVideo && videoDisplayEnabled) VideoPlaybackPanel { showVideo = false }
            HorizontalDivider()
            Row(Modifier.fillMaxWidth().height(88.dp).padding(start = 16.dp, end = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f).padding(end = 8.dp).clickable(enabled = isVideo && videoDisplayEnabled) { showVideo = true }) {
                    Text(queue.getOrNull(index)?.track?.title ?: queue.first().track.title,
                        style = MaterialTheme.typography.titleSmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    key(queue.getOrNull(index)?.track?.id) {
                        PlaybackProgress(queue.getOrNull(index)?.track?.id ?: queue.first().track.id)
                    }
                }
                Column(Modifier.width(64.dp).height(56.dp).clickable { showMode = true }, horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
                    Icon(playbackModeIcon(mode), mode.label, Modifier.size(20.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
                    Text(mode.label, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 3.dp))
                }
                IconButton(onClick = { scope.launch { PlayerHolder.next(context) } }) {
                    Icon(Icons.Default.SkipNext, "下一首")
                }
                FilledIconButton(onClick = { scope.launch { PlayerHolder.toggle(context) } }) {
                    Icon(if (playing) Icons.Default.Pause else Icons.Default.PlayArrow, if (playing) "暂停" else "继续")
                }
                IconButton(onClick = { showQueue = true }) { Icon(Icons.AutoMirrored.Filled.List, "播放列表：$listName") }
            }

        }
    }
    if (showTimer) TimerDialog(onClose = { showTimer = false })
    if (showMode) PlaybackModeDialog(onClose = { showMode = false })
    if (showQueue) QueueSheet(
        title = listName,
        queue = queue,
        currentId = queue.getOrNull(index)?.track?.id,
        playing = playing,
        onDismiss = { showQueue = false },
        subtitle = when {
            timer != null -> "定时停止：$timer"
            missingCount > 0 -> "$missingCount 个本机未下载，播放时会跳过"
            else -> "长按拖动调整播放顺序"
        },
        header = if (timer != null) {
            {
                // 定时相关的两个 pill 单独一行；大字体/窄屏放不下时可以横向滑动，不会被裁掉。
                Row(
                    Modifier.horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    SheetPill("查看定时", Icons.Default.Timer, { showQueue = false; showTimer = true })
                    SheetPill("取消定时", Icons.Default.TimerOff, { PlayerHolder.cancelTimer() })
                }
            }
        } else null,
        onReorder = { ids -> PlayerHolder.reorder(context, sourceId, ids) },
        onPlay = { id -> scope.launch {
            val position = PlayerHolder.queue.value.indexOfFirst { it.track.id == id }
            if (position >= 0) {
                if (position == PlayerHolder.currentIndex.value) PlayerHolder.toggle(context)
                else PlayerHolder.jump(context, position)
            }
        } },
        onRemove = { id -> scope.launch {
            val position = PlayerHolder.queue.value.indexOfFirst { it.track.id == id }
            if (position >= 0) PlayerHolder.remove(context, position)
        } },
    )
}

/**
 * 播放列表面板（迷你播放条右侧三横线打开的那个）。
 *
 * 从 [QueueBar] 里拆出来只为可测：队列条数与「正在播放」对不对得上是用户直接看得见的那一面，
 * 一旦队列里同一个音频出现两次（历史上有过），面板里的行数就会跟"点了几首"对不上，
 * 而且因为序号重复，看起来像"少了一条"。这里在正常列表**之后**另起一段把可疑条目列出来，
 * 不再让它们混在正常行里冒充正常条目。
 */
@Composable
internal fun QueueSheet(
    title: String,
    queue: List<PlayerHolder.QueueItem>,
    currentId: Long?,
    playing: Boolean,
    onDismiss: () -> Unit,
    subtitle: String?,
    header: (@Composable () -> Unit)?,
    onReorder: suspend (List<Long>) -> Boolean,
    onPlay: (Long) -> Unit,
    onRemove: (Long) -> Unit,
) {
    // 同一个 id 出现多次 = 队列被写坏了：只保留第一次出现的位置，其余放进「重复项」。
    val (uniqueIds, repeatIds) = com.getmedia.app.player.splitQueueRepeats(queue.map { it.track.id })
    val unique = uniqueIds.mapNotNull { id -> queue.firstOrNull { it.track.id == id } }
    val repeats = queue.filter { it.track.id in repeatIds }
    MusicSheet(
        title = title,
        onDismiss = onDismiss,
        subtitle = subtitle,
        badge = if (unique.size == 1) "1 个" else "${unique.size} 个",
        scroll = false,
        confirmText = "完成",
        onConfirm = onDismiss,
        header = header,
    ) {
        if (unique.isEmpty()) return@MusicSheet
        if (repeats.isEmpty()) {
            // 正常路径：队列就是列表本身，按 id 重排（与队列的顺序一一对应）。
            ReorderableQueue(
                queue = unique, currentId = currentId, playing = playing,
                onReorder = onReorder, onPlay = onPlay, onRemove = onRemove,
            )
        } else {
            LazyColumn(
                Modifier.heightIn(max = 430.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                items(unique, key = { "q${it.track.id}" }) { item ->
                    QueueRepeatRow(
                        title = item.track.title,
                        current = item.track.id == currentId,
                        uploaded = item.track.uploader,
                        durationSec = item.track.durationSec,
                        onPlay = { onPlay(item.track.id) },
                        onRemove = { onRemove(item.track.id) },
                    )
                }
                // 重复项单独一段，可以逐条移除；列表本身只认 id，所以移除即一并清掉。
                item(key = "repeats-head") {
                    Text(
                        "另外还列着 ${repeats.size} 条重复条目（同一个音频出现了两次），移除后就与播放列表一致了",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.error,
                        modifier = Modifier.padding(top = 4.dp, start = 4.dp),
                    )
                }
                val repeatTracks = repeatIds.distinct().mapNotNull { id -> repeats.firstOrNull { it.track.id == id }?.track }
                items(repeatTracks, key = { "r${it.id}" }) { track ->
                    QueueRepeatRow(
                        title = track.title,
                        current = false,
                        uploaded = track.uploader,
                        durationSec = track.durationSec,
                        onPlay = { onPlay(track.id) },
                        onRemove = {
                            onRemove(track.id)
                            onRemove(track.id)
                        },
                    )
                }
            }
        }
    }
}

/** 队列行（重复项那段用的简化行，不支持拖动）。 */
@Composable
private fun QueueRepeatRow(
    title: String,
    current: Boolean,
    uploaded: String?,
    durationSec: Double?,
    onPlay: () -> Unit,
    onRemove: () -> Unit,
) {
    Surface(
        shape = RoundedCornerShape(16.dp),
        color = uiCardColor(),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Row(
            Modifier.padding(start = 14.dp, end = 4.dp, top = 10.dp, bottom = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Text(
                    title, fontSize = 14.sp, maxLines = 2, overflow = TextOverflow.Ellipsis,
                    color = if (current) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurface,
                )
                val sub = listOfNotNull(
                    uploaded?.takeIf { it.isNotBlank() },
                    durationSec?.takeIf { it > 0 }?.let { com.getmedia.app.ui.formatDuration(it) },
                ).joinToString("  ·  ")
                if (sub.isNotBlank()) Text(sub, fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1)
            }
            IconButton(onClick = onPlay) {
                Icon(Icons.Default.PlayArrow, "播放：$title", Modifier.size(20.dp), tint = MaterialTheme.colorScheme.primary)
            }
            IconButton(onClick = onRemove) {
                Icon(Icons.Default.Close, "从列表移除：$title", Modifier.size(17.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}
