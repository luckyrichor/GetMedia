package com.getmedia.app.player

import com.getmedia.app.data.local.TrackEntity
import kotlinx.coroutines.CancellationException

/** ID protects renamed entries; hash and source identify the same audio across imports. */
internal fun newQueueTracks(existing: List<TrackEntity>, incoming: List<TrackEntity>): List<TrackEntity> {
    val ids = existing.map { it.id }.toMutableSet()
    val hashes = existing.mapNotNull { it.audioSha256?.trim()?.takeIf(String::isNotEmpty)?.lowercase() }.toMutableSet()
    val sources = existing.filter { it.videoId.isNotBlank() }.map { it.platform to it.videoId }.toMutableSet()
    return incoming.filter { track ->
        val hash = track.audioSha256?.trim()?.takeIf(String::isNotEmpty)?.lowercase()
        val source = (track.platform to track.videoId).takeIf { track.videoId.isNotBlank() }
        val fresh = track.id !in ids && (hash == null || hash !in hashes) && (source == null || source !in sources)
        ids.add(track.id)
        if (hash != null) hashes.add(hash)
        if (source != null) sources.add(source)
        fresh
    }
}

internal fun queueRemovalIndices(ids: List<Long>, deletedIds: Set<Long>): List<Int> =
    ids.indices.filter { ids[it] in deletedIds }.reversed()

/**
 * 队列去重：同一个 id 只保留**第一次**出现的那一份，其余按"重复项"交回。
 *
 * 队列本来是"一个 id 只该出现一次"的（入队前都过 [newQueueTracks]），但历史上存在
 * 两条写路会绕过它：① 0.1.5x 之前 `appendLocked` 先把新成员写进 Room、之后才补内存队列，
 * 这中间若 `QueueBar` 的跟随（`LaunchedEffect` → `follow`）把列表对齐进内存队列，
 * 新成员就在内存里出现两次、而列表里只有一份；② `align()` 按列表里重复的成员重建队列
 * （列表本身带唯一主键，但它先被清空再重写时，云端那份若重复就会写进两条）。
 * 结果就是用户在播放列表面板里看到重复的序号、点第五首却只看到第三行。
 *
 * 去重放在**渲染层**而不是写进队列的原因：写进队列要动 Media3 的 timeline，而 Media3 的
 * 下标与 [com.getmedia.app.player.PlayerHolder] 的 `currentIndex` 是一一对应的，中途裁剪会让
 * 正在播的那一首发生错位。渲染层裁剪的代价是重复项要先从队列里移除才能调序，所以界面上
 * 直接把重复项单独列出来让用户删。
 *
 * @return 去重后的队列 + 被去掉的那几份（顺序保留）
 */
internal fun splitQueueRepeats(items: List<Long>): Pair<List<Long>, List<Long>> {
    if (items.size == items.toSet().size) return items to emptyList()
    val seen = HashSet<Long>(items.size)
    val unique = ArrayList<Long>(items.size)
    val repeats = ArrayList<Long>()
    items.forEach { if (seen.add(it)) unique += it else repeats += it }
    return unique to repeats
}

/**
 * 需要从队列里删掉的下标：每个 id 保留**第一次**出现的位置，其余都是重复份。
 *
 * 与 [splitQueueRepeats] 同一套判据，区别是这里交回下标而不是 id——启动自检要按位置
 * 从 Media3 的 timeline 里删，光有 id 不够（同一个 id 有两个位置，得知道删哪个）。
 * 返回升序；调用方**从后往前删**，否则删前面的项会让后面的下标整体前移。
 */
internal fun repeatQueueIndices(ids: List<Long>): List<Int> {
    if (ids.size < 2) return emptyList()
    val seen = HashSet<Long>(ids.size)
    val repeats = ArrayList<Int>()
    ids.forEachIndexed { index, id -> if (!seen.add(id)) repeats += index }
    return repeats
}

/**
 * 从 [from] 往后找第一个**有文件**的条目，找不到再从头绕一圈（默认列表是循环播放）。
 *
 * 返回 null 表示整条队列都没有可播的（例如全都没下载）——调用方应暂停并如实提示，
 * 而不是继续 seek 造成死循环。
 */
internal fun nextPlayableIndex(playable: List<Boolean>, from: Int): Int? {
    if (playable.isEmpty()) return null
    val start = from.coerceIn(-1, playable.lastIndex)
    for (step in 1..playable.size) {
        val index = (start + step).mod(playable.size)
        if (playable[index]) return index
    }
    return null
}

/**
 * 播放列表预载：逐条解析本地文件，解析不出来的**跳过**，绝不因为一条坏行拖死整批。
 *
 * 0.1.13 之前 `appendLocked` 在这里直接 `getOrThrow()`。恢复出来的空壳行（
 * `RESTORED`、没有文件）一旦进了默认列表，点**任意**一首播放都会失败，
 * 提示还是"本机音频文件已丢失，请重新提取"——点的那一首文件其实是好的。
 *
 * 取消必须继续抛：那不是"这条播不了"，是整次播放被取消。
 */
internal suspend fun seedQueueItems(
    tracks: List<TrackEntity>,
    resolve: suspend (TrackEntity) -> String?,
): List<Pair<TrackEntity, String>> = tracks.mapNotNull { track ->
    val path = try {
        resolve(track)
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (_: Throwable) {
        // 缺文件、账号变了、云端行还没下载 —— 都只是"这条现在放不了"。
        null
    }
    path?.takeIf { it.isNotBlank() }?.let { track to it }
}
