package com.getmedia.app.update

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class UpdateGateTest {

    private val minute = 60 * 1000L
    private val hour = 60 * minute

    @Test
    fun neverCheckedYetIsAlwaysDue() {
        assertTrue(UpdateGate.shouldCheck(now = 1_000L, lastCheckAt = 0L, checkedVersion = null, currentVersion = "0.1.31"))
    }

    /** App 一直开着：一小时一次（对应「每隔 1 小时自己去检测一下」）。 */
    @Test
    fun sameVersionWaitsOneHour() {
        val last = 10 * hour
        assertFalse(UpdateGate.shouldCheck(last + 59 * minute, last, "0.1.31", "0.1.31"))
        assertFalse(UpdateGate.shouldCheck(last + hour - 1, last, "0.1.31", "0.1.31"))
        assertTrue(UpdateGate.shouldCheck(last + hour, last, "0.1.31", "0.1.31"))
        assertTrue(UpdateGate.shouldCheck(last + 2 * hour, last, "0.1.31", "0.1.31"))
    }

    /**
     * 冷启动 / 回前台：只挡 5 分钟。
     *
     * 旧逻辑是 6 小时——用户打开 App 想知道有没有新版，却要等上一个版本留下的
     * 计时器走完，这正是"只有点检查更新才看得到提示"的一半原因。
     */
    @Test
    fun foregroundChecksAfterFiveMinutes() {
        val last = 10 * hour
        assertFalse(UpdateGate.shouldCheckOnForeground(last + 4 * minute, last, "0.1.31", "0.1.31"))
        assertTrue(UpdateGate.shouldCheckOnForeground(last + 5 * minute, last, "0.1.31", "0.1.31"))
        assertTrue(UpdateGate.shouldCheckOnForeground(last + 30 * minute, last, "0.1.31", "0.1.31"))
    }

    /** 0.1.31 发布时踩到的那个坑：刚装上新版要能立刻查，不能等满一个间隔。 */
    @Test
    fun newVersionIgnoresTheTimerLeftByTheOldOne() {
        val last = 10 * hour
        assertTrue(UpdateGate.shouldCheck(last + 60_000L, last, "0.1.30", "0.1.31"))
        assertTrue(UpdateGate.shouldCheckOnForeground(last + 60_000L, last, "0.1.30", "0.1.31"))
    }

    /** 计时器属于"上一次成功查询"，版本号没记录时按没查过处理。 */
    @Test
    fun missingVersionRecordIsAlwaysDue() {
        val last = 10 * hour
        assertTrue(UpdateGate.shouldCheck(last + 60_000L, last, null, "0.1.31"))
    }

    /** 系统时间被往回调：不额外补一次请求，等它自然到点。 */
    @Test
    fun clockMovingBackwardsDoesNotTrigger() {
        val last = 10 * hour
        assertFalse(UpdateGate.shouldCheck(now = last - 3 * hour, lastCheckAt = last, checkedVersion = "0.1.31", currentVersion = "0.1.31"))
    }

    @Test
    fun firstSightingOfAVersionAlwaysNotifies() {
        assertTrue(UpdateGate.shouldNotify(now = 1_000L, notifiedVersion = null, notifiedAt = 0L, latestVersion = "0.1.63"))
    }

    @Test
    fun aNewerVersionNotifiesEvenRightAfterTheOldOne() {
        val now = 10 * hour
        assertTrue(UpdateGate.shouldNotify(now, notifiedVersion = "0.1.62", notifiedAt = now - minute, latestVersion = "0.1.63"))
    }

    /**
     * 同一个版本一天只提醒一次：划掉了不烦人，但第二天还在——
     * 而不是旧逻辑那样"发过一次就永远不再出现在任务栏"。
     */
    @Test
    fun sameVersionNotifiesAgainAfterADay() {
        val sentAt = 10 * hour
        assertFalse(UpdateGate.shouldNotify(sentAt + 23 * hour, "0.1.63", sentAt, "0.1.63"))
        assertTrue(UpdateGate.shouldNotify(sentAt + 24 * hour, "0.1.63", sentAt, "0.1.63"))
        assertTrue(UpdateGate.shouldNotify(sentAt + 30 * hour, "0.1.63", sentAt, "0.1.63"))
    }

    /** 老版本留下的记录只有版本号、没有时间戳：按"该再提醒一次"处理。 */
    @Test
    fun legacyRecordWithoutTimestampNotifies() {
        val now = 10 * hour
        assertTrue(UpdateGate.shouldNotify(now, notifiedVersion = "0.1.63", notifiedAt = 0L, latestVersion = "0.1.63"))
    }
}
