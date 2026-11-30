package com.getmedia.app.data.library

import com.getmedia.app.data.local.RemoteMarkEntity
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 「云端已移除 N 项」的标记必须先跟本机行对一次（0.1.58）。
 *
 * 真机踩到的循环：条目在列表里被删掉之后，`remote_marks` 里那一行还在，于是每次启动都拿它
 * 再问一次「保留本机文件 / 稍后处理」——一个根本无从保留的选项，而且点"稍后"不会清标记，
 * 下次照样弹。这里把"只问本机还真的有的行"这条钉死。
 */
class LibraryRemovedMarksTest {

    private fun mark(remoteId: Long, title: String = "春涧") = RemoteMarkEntity(
        account = "owner1",
        remoteId = remoteId,
        platform = "douyin",
        videoKey = "key-$remoteId",
        title = title,
        seq = remoteId,
        seenAt = 0L,
    )

    @Test
    fun markWithoutLocalRowIsTreatedAsOrphan() {
        val marks = listOf(mark(116), mark(117))
        val (alive, orphans) = splitMarksByLiveRows(marks, setOf(117L))

        assertEquals(listOf(117L), alive.map { it.remoteId })
        assertEquals(listOf(116L), orphans.map { it.remoteId })
    }

    /** 全都没了就不该再摆弹窗：一个空的「云端已移除 0 项」比不问更糟。 */
    @Test
    fun allOrphansLeavesNothingToAsk() {
        val (alive, orphans) = splitMarksByLiveRows(listOf(mark(1), mark(2)), emptySet())

        assertTrue(alive.isEmpty())
        assertEquals(2, orphans.size)
    }

    /** 本机还真的有这一行：照常问，别把正常情况也当成孤儿清掉。 */
    @Test
    fun liveMarkIsKept() {
        val (alive, orphans) = splitMarksByLiveRows(listOf(mark(116)), setOf(116L))

        assertEquals(1, alive.size)
        assertEquals("春涧", alive.single().title)
        assertTrue(orphans.isEmpty())
    }
}
