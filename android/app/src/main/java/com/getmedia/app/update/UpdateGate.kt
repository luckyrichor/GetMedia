package com.getmedia.app.update

/**
 * 「这一次要不要查新版本」「这一次要不要发通知」的判断。
 *
 * 抽成纯函数（时间戳进、布尔出），是因为它同时管着几件容易出错的事：
 * 1. **回前台/冷启动**用的短间隔——用户打开 App 就该知道有没有新版，
 *    不能因为"半小时前刚查过"而装作不知道；
 * 2. **App 一直开着**用的 1 小时定时检查；
 * 3. **刚装上新版就放行**——上一版留下的计时器不该压在新版头上；
 * 4. **同一条通知不要每查一次就弹一遍**，但用户滑掉之后过一天要能再看到。
 *
 * 第 3 条是 0.1.31 发布时暴露的问题：0.1.30 装完启动那次把计时器点亮，
 * 之后 6 小时内无论怎么进前台都不会再查，于是「已经发了新版」这件事
 * 要等到下一轮才能被看见。
 */
object UpdateGate {

    /** App 一直开着时，两次自动检查的最小间隔：1 小时（对应「每小时自己检测一下」）。 */
    const val AUTO_INTERVAL_MS = 60 * 60 * 1000L

    /**
     * 冷启动 / 回前台用的间隔：5 分钟。
     *
     * 用户「打开 App 就该查一次」——但锁屏解锁、切出去看一眼再切回来都会走一次
     * onStart，用 5 分钟兜住这种抖动，不至于每次切页都打一次接口。
     */
    const val FOREGROUND_INTERVAL_MS = 5 * 60 * 1000L

    /**
     * 同一个版本重复提醒的最小间隔：24 小时。
     *
     * 原来的做法是「一个版本只通知一次」，用户手一滑把通知划掉，这个版本就再也不会
     * 在任务栏出现——这正是「只有点检查更新才有提示」的一半原因。改成一天一次：
     * 划掉了不烦人，第二天还在。
     */
    const val NOTIFY_REPEAT_MS = 24 * 60 * 60 * 1000L

    /**
     * @param now 当前时间（毫秒）
     * @param lastCheckAt 上次**成功**查询的时间；0 表示从没查过
     * @param checkedVersion 上次查询时 App 自己的版本号；null 表示没有记录
     * @param currentVersion 当前 App 版本号
     * @param intervalMs 最小间隔，默认 [AUTO_INTERVAL_MS]
     */
    fun shouldCheck(
        now: Long,
        lastCheckAt: Long,
        checkedVersion: String?,
        currentVersion: String,
        intervalMs: Long = AUTO_INTERVAL_MS,
    ): Boolean {
        // 版本变了（刚升级）：上一次查询属于另一个版本，直接作废。
        if (checkedVersion != currentVersion) return true
        val elapsed = now - lastCheckAt
        // 系统时间被往回调时 elapsed 为负，按"还没到点"处理，不额外发请求。
        return elapsed >= intervalMs
    }

    /** 冷启动 / 回前台：间隔放宽到 [FOREGROUND_INTERVAL_MS]。 */
    fun shouldCheckOnForeground(
        now: Long,
        lastCheckAt: Long,
        checkedVersion: String?,
        currentVersion: String,
    ): Boolean = shouldCheck(now, lastCheckAt, checkedVersion, currentVersion, FOREGROUND_INTERVAL_MS)

    /**
     * 这次查到新版本，要不要再发一条系统通知。
     *
     * @param notifiedVersion 上次为哪个版本发过通知；null 表示还没发过
     * @param notifiedAt 上次发通知的时间；0 表示没有记录
     * @param latestVersion 这次查到的最新版本号
     */
    fun shouldNotify(
        now: Long,
        notifiedVersion: String?,
        notifiedAt: Long,
        latestVersion: String,
    ): Boolean {
        if (notifiedVersion != latestVersion) return true
        // 老版本留下的记录只有版本号、没有时间：按"该再提醒一次"处理。
        if (notifiedAt <= 0L) return true
        return now - notifiedAt >= NOTIFY_REPEAT_MS
    }
}
