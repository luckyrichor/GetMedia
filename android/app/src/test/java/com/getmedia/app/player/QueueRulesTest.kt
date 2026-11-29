package com.getmedia.app.player

import com.getmedia.app.data.local.TrackEntity
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class QueueRulesTest {
    // 用命名参数：TrackEntity 以后再插字段也不会把这里的位置参数挤错位。
    private fun track(id: Long, video: String = "$id", hash: String? = null) = TrackEntity(
        id = id,
        platform = "douyin",
        videoId = video,
        title = "音频$id",
        uploader = null,
        durationSec = 30.0,
        audioBytes = 100L,
        audioFormat = "m4a",
        sourceUrl = "",
        audioSha256 = hash,
    )
    @Test fun sameIdCannotBeAddedAgainAfterRename() {
        val old = track(1)
        assertEquals(emptyList<TrackEntity>(), newQueueTracks(listOf(old), listOf(old.copy(title = "新名称"))))
    }
    @Test fun repeatedItemsInOneBatchAreDeduplicated() {
        assertEquals(listOf(track(1), track(2)), newQueueTracks(emptyList(), listOf(track(1), track(1), track(2))))
    }
    @Test fun sameFileHashWithDifferentIdsIsDeduplicated() {
        assertEquals(emptyList<TrackEntity>(), newQueueTracks(listOf(track(1, hash = "abc")), listOf(track(2, hash = "ABC"))))
    }
    @Test fun samePlatformSourceIsDeduplicatedWithoutHash() {
        assertEquals(emptyList<TrackEntity>(), newQueueTracks(listOf(track(1, "video")), listOf(track(2, "video"))))
    }
    @Test fun differentFilesWithSameTitleAreKept() {
        val other = track(2).copy(title = "音频1")
        assertEquals(listOf(other), newQueueTracks(listOf(track(1)), listOf(other)))
    }

    // ---------- 播放列表预载（0.1.13：一条空壳不能拖死整次播放） ----------

    @Test fun seedSkipsRowsWithoutUsableFileInsteadOfThrowing() = runBlocking {
        val good = track(1)
        val shell = track(2)
        val seeds = seedQueueItems(listOf(good, shell)) { t ->
            if (t.id == 2L) error("这条是从云端清单恢复的，本机还没有文件") else "/files/1.m4a"
        }
        assertEquals(listOf(good to "/files/1.m4a"), seeds)
    }

    @Test fun seedKeepsPlaylistOrderAndDropsBlankPaths() = runBlocking {
        val a = track(1); val b = track(2); val c = track(3)
        val seeds = seedQueueItems(listOf(a, b, c)) { t ->
            when (t.id) {
                1L -> "/files/1.m4a"
                2L -> ""
                else -> "/files/3.m4a"
            }
        }
        assertEquals(listOf(a to "/files/1.m4a", c to "/files/3.m4a"), seeds)
    }

    /** 取消不是"这条放不了"，是整次播放被取消：必须继续抛。 */
    @Test fun seedRethrowsCancellation() = runBlocking {
        val failure = runCatching {
            seedQueueItems(listOf(track(1))) { throw CancellationException("stop") }
        }
        assertTrue(failure.exceptionOrNull() is CancellationException)
    }

    // ---------- 未下载条目跳过（0.1.34：队列条数要跟列表一致） ----------

    @Test fun skipsConsecutiveMissingItemsInOneStep() {
        // 第 1 条有文件，2/3 没有 → 从 1 往后第一次能播的是 4。
        assertEquals(3, nextPlayableIndex(listOf(true, false, false, true), 0))
    }

    @Test fun wrapsAroundWhenMissingItemsAreAtTheEnd() {
        // 最后两条没有文件，循环回第一首，而不是停在那里。
        assertEquals(0, nextPlayableIndex(listOf(true, true, false, false), 1))
    }

    @Test fun returnsNullWhenNothingIsPlayable() {
        // 全都没下载：调用方要暂停，不能无限 seek。
        assertEquals(null, nextPlayableIndex(listOf(false, false), 0))
        assertEquals(null, nextPlayableIndex(emptyList(), 0))
    }

    @Test fun startingBeforeZeroFindsTheFirstPlayable() {
        // -1 表示"还没开始播"，用来给新队列挑起点：跳过开头的占位项。
        assertEquals(2, nextPlayableIndex(listOf(false, false, true), -1))
    }

    // ---------- 播放列表面板：重复条目不再冒充正常条目 ----------

    @Test fun queueWithoutRepeatsIsLeftUntouched() {
        assertEquals(listOf(1L, 2L, 3L, 4L, 5L, 6L) to emptyList<Long>(), splitQueueRepeats(listOf(1, 2, 3, 4, 5, 6)))
        assertEquals(emptyList<Long>() to emptyList<Long>(), splitQueueRepeats(emptyList()))
    }

    /** 同一个音频进了两次：面板只该显示一份，"少一条"的错觉来自重复序号。 */
    @Test fun repeatedIdKeepsFirstOccurrenceOnly() {
        assertEquals(listOf(1L, 2L, 3L, 4L) to listOf(2L), splitQueueRepeats(listOf(1, 2, 3, 2, 4)))
    }

    @Test fun multipleRepeatsAreAllReportedInOrder() {
        assertEquals(listOf(1L, 2L, 3L) to listOf(3L, 1L), splitQueueRepeats(listOf(1, 2, 3, 3, 1)))
    }

    // ---------- 启动自检：按位置删重复份 ----------

    @Test fun cleanQueueHasNoIndicesToDrop() {
        assertEquals(emptyList<Int>(), repeatQueueIndices(listOf(1, 2, 3)))
        assertEquals(emptyList<Int>(), repeatQueueIndices(listOf(7)))
        assertEquals(emptyList<Int>(), repeatQueueIndices(emptyList()))
    }

    /** 保留第一次出现的位置：`1 2 3 2 4` 里要删的是下标 3，不是 1。 */
    @Test fun repeatedPositionsKeepTheFirstCopy() {
        assertEquals(listOf(3), repeatQueueIndices(listOf(1, 2, 3, 2, 4)))
        assertEquals(listOf(3, 4), repeatQueueIndices(listOf(1, 2, 3, 3, 1)))
    }

    /** 三份同一首：只留第一份，后两个下标都要交回（升序，调用方倒着删）。 */
    @Test fun tripleOccurrenceDropsTheLaterTwo() {
        assertEquals(listOf(1, 2), repeatQueueIndices(listOf(9, 9, 9)))
    }
}
