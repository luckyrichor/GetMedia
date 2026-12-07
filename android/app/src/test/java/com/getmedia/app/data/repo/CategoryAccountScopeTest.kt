package com.getmedia.app.data.repo

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.getmedia.app.account.SessionStore
import com.getmedia.app.data.local.AppDatabase
import com.getmedia.app.data.local.FreshLibraryDatabase
import com.getmedia.app.data.local.CategoryEntity
import com.getmedia.app.data.local.MediaKind
import com.getmedia.app.data.local.TrackEntity
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/**
 * 类别是整台设备共用的（表里没有账号列），但"类别里有哪些条目"必须按账号回答。
 *
 * 起因：`recursiveTracks` / `delete` 都在用 `allNow()`。0.1.49 之前这是对的
 * （一台手机一个库）；按账号隔离之后，A 账号点"播放整个类别"会把 B 的条目一起播，
 * 删类别更糟——B 的文件会被真删掉。
 *
 * 这里的规矩：**只动自己的行**；别人的行还在这个类别里的话，把它们放回「未分类」，
 * 文件与其它字段一个都不动。
 */
@OptIn(ExperimentalCoroutinesApi::class)
@RunWith(AndroidJUnit4::class)
class CategoryAccountScopeTest {

    /** 每条用例一条新库（单例是进程级的，上一条用例的库文件已经不存在了）。 */
    @get:Rule
    val freshDatabase = FreshLibraryDatabase()

    private val context: Context = ApplicationProvider.getApplicationContext()
    private lateinit var db: AppDatabase
    private lateinit var repo: CategoryRepository

    private fun track(id: Long, account: String, categoryId: Long, title: String) = TrackEntity(
        id = id, platform = "local", videoId = "loc_$id", title = title, uploader = null,
        durationSec = 1.0, audioBytes = 1, audioFormat = "m4a", sourceUrl = "",
        localPath = null, localCategoryId = categoryId, addedAtMs = 1,
        mediaType = MediaKind.AUDIO.name, accountKey = account,
    )

    @Before
    fun setUp() = runBlocking {
        Dispatchers.setMain(UnconfinedTestDispatcher())
        db = AppDatabase.get(context)
        val dao = db.trackDao()
        val ids = dao.allNow().map { it.id }
        if (ids.isNotEmpty()) dao.deleteByIds(ids)
        // 真实库由 onCreate 回调插 id=1；这里补上，并且允许重复跑（用例之间共用同一个库文件）
        if (db.categoryDao().byId(1) == null) {
            db.categoryDao().insert(CategoryEntity(1, "未分类", null, "LEAF", 0))
        }
        if (db.categoryDao().byId(77) == null) {
            db.categoryDao().insert(CategoryEntity(77, "音乐", null, "LEAF", 1, accountKey = "owner1"))
        }
        SessionStore.setForTest(
            SessionStore.Session("owner1", "tok", 0, null, consentRequired = false),
        )
        repo = CategoryRepository(context)
    }

    @After
    fun tearDown() = runBlocking {
        Dispatchers.resetMain()
        SessionStore.setForTest(null)
        val dao = db.trackDao()
        val ids = dao.allNow().map { it.id }
        if (ids.isNotEmpty()) dao.deleteByIds(ids)
    }

    @Test
    fun playingACategoryStaysInsideTheCurrentAccount() = runBlocking {
        db.trackDao().upsertAll(
            listOf(
                track(-11, "owner1", 77, "我的"),
                track(-12, "luckyrichor", 77, "别人的"),
            ),
        )

        val rows = repo.recursiveTracks(77)
        assertEquals(listOf("我的"), rows.map { it.title })
    }

    @Test
    fun deletingACategoryNeverTouchesAnotherAccountsRows() = runBlocking {
        db.trackDao().upsertAll(
            listOf(
                track(-21, "owner1", 77, "我的"),
                track(-22, "luckyrichor", 77, "别人的"),
            ),
        )

        val removed = repo.delete(77)

        assertEquals("只删自己那一条", 1, removed)
        val left = db.trackDao().allNow().associateBy { it.title }
        assertNull("自己的行确实没了", left["我的"])
        val other = left["别人的"]
        assertTrue("别人的行还在", other != null)
        assertEquals("别人的行被放回未分类", 1L, other!!.localCategoryId)
        assertEquals("别人的账号不变", "luckyrichor", other.accountKey)
    }
}
