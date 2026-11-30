package com.getmedia.app.data.local

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import org.junit.rules.ExternalResource

/**
 * 每条用例开始前丢掉进程级的库单例，让它按**本条用例**的 files 目录重建。
 *
 * 为什么需要：`AppDatabase.get()` 的 `instance` 是进程级（整个测试 JVM 一份），
 * 而 Robolectric 每条用例都给一个新的 files 目录。上一条用例建的 `getmedia.db`
 * 已经不在了，单例却还握着那条连接——后面的用例读到的是「已被删掉的库」，
 * 于是同一份代码每次跑挂的用例都不一样（`TrackDownloadWordingTest` 报
 * 「账号或原条目已变化，其实是刚 seed 的行读不回来」、
 * `BackupAccountScopeTest` 报快照里少了刚写进去的行，都是这个原因）。
 *
 * 为什么是 Rule 而不是 `@Before`：JUnit 保证 Rule 先于**所有** `@Before` 执行，
 * 所以类里自己的 `@Before` 拿到的已经是新库；两个 `@Before` 之间没有先后保证，
 * 用 `@Before` 有可能在「已经取过库、灌过数据」之后才把库关掉。
 *
 * 用法：`@get:Rule val freshDatabase = FreshLibraryDatabase()`。
 * 注意：**不要在字段初始化时** `AppDatabase.get(context)` 并长期持有（构造发生在
 * Rule 之前，拿到的会是上一条用例的库），要么用 `get()` 属性访问器，要么放到 `@Before` 里。
 */
class FreshLibraryDatabase : ExternalResource() {

    override fun before() {
        AppDatabase.resetForTest()
        // 先建一次：`onCreate` 会把「未分类」写回去，用例第一次访问时不会看到空目录表。
        AppDatabase.get(ApplicationProvider.getApplicationContext<Context>())
    }
}
