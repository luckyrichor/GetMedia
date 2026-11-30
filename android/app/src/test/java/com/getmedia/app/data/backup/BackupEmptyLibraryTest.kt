package com.getmedia.app.data.backup

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.getmedia.app.account.SessionStore
import com.getmedia.app.data.local.AppDatabase
import com.getmedia.app.data.local.FreshLibraryDatabase
import com.getmedia.app.data.local.TrackEntity
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.atomic.AtomicInteger

/**
 * 本地库为空（0 首）时不上传。
 *
 * 空清单是合法快照，但没有恢复价值，却会占掉云端 3 份里的一份；够 3 份之后
 * 每传一份就把最旧的一份挤掉。新设备 / 重装后先登录，正好是空库，
 * 所以自动触发点（进前台、退后台、写操作防抖、前台周期）都必须一个请求都不发，
 * 而且**不能写 lastHash**——写了会把"已备份"记成空清单，之后真有内容时反而可能被判成没变。
 *
 * 「立即备份」也一样不传（0.1.54，用户要求「空备份也不用备份」）：以前是弹确认、
 * 用户点「仍要上传」就放行，现在连确认框都没有——空清单本来就没有恢复价值。
 * 点了要有一句回应（[BackupManager.UiState.hint]），否则像没反应。
 */
@RunWith(AndroidJUnit4::class)
class BackupEmptyLibraryTest {

    /** 每条用例一条新库（单例是进程级的，上一条用例的库文件已经不存在了）。 */
    @get:Rule
    val freshDatabase = FreshLibraryDatabase()

    private val context: Context = ApplicationProvider.getApplicationContext()
    private val uploads = AtomicInteger()
    private val listed = AtomicInteger()

    private inner class CountingTransport : BackupTransport {
        override suspend fun upload(body: ByteArray, appVersion: String, device: String): BackupUpload {
            uploads.incrementAndGet()
            return BackupUpload("bkp_empty", emptyList())
        }

        override suspend fun list(): List<BackupItem> {
            listed.incrementAndGet()
            return emptyList()
        }

        override suspend fun download(backupId: String): BackupPayload = BackupPayload(ByteArray(0), null)
        override suspend fun delete(backupId: String): Boolean = true
        override suspend fun deleteAll(): Int = 0
    }

    private fun start(state: BackupPrefs.State) {
        val session = SessionStore.Session(
            loginName = "u1", token = "tok", expiresAt = 0, deviceId = null, consentRequired = false,
        )
        BackupManager.resetForTest()
        BackupPrefs(context).write(session.loginName, state)
        BackupManager.transportOverride = CountingTransport()
        BackupManager.sessionOverride = session
        BackupManager.initialize(context)
    }

    private fun awaitUploads(timeoutMs: Long = 5_000) {
        val deadline = System.currentTimeMillis() + timeoutMs
        while (uploads.get() == 0 && System.currentTimeMillis() < deadline) Thread.sleep(50)
    }

    private fun awaitHint(timeoutMs: Long = 5_000): String? {
        val deadline = System.currentTimeMillis() + timeoutMs
        while (BackupManager.state.value.hint == null && System.currentTimeMillis() < deadline) Thread.sleep(50)
        return BackupManager.state.value.hint
    }

    private fun seedTrack() = runBlocking {
        AppDatabase.get(context).trackDao().upsertAll(
            listOf(
                TrackEntity(
                    id = -9001, platform = "bilibili", videoId = "BVempty", title = "有内容的一首",
                    uploader = null, durationSec = 1.0, audioBytes = 10, audioFormat = "m4a",
                    sourceUrl = "https://www.bilibili.com/video/BVempty", favorite = false,
                    localPath = "/files/-9001.m4a",
                    localCategoryId = 1, addedAtMs = 1, sortIndex = 0, mediaType = "AUDIO",
                ),
            ),
        )
    }

    private fun clearLibrary() = runBlocking {
        val dao = AppDatabase.get(context).trackDao()
        val ids = dao.allNow().map { it.id }
        if (ids.isNotEmpty()) dao.deleteByIds(ids)
    }

    @After
    fun tearDown() {
        clearLibrary()
        BackupManager.resetForTest()
    }

    @Test
    fun emptyLibraryNeverUploadsOnAutomaticTriggers() {
        clearLibrary()
        start(BackupPrefs.State(enabled = true))

        // 退到后台是立即执行的那条触发点；另外三条要等 5 秒 / 30 秒 / 10 分钟，
        // 但都走同一个 runCheck，这里用最短的一条把结论钉住。
        BackupManager.onBackground()
        BackupManager.backupNow()   // 未确认的空库手动备份也先不发
        Thread.sleep(600)

        assertEquals("空库不应发出上传", 0, uploads.get())
        // 读请求只允许一次：登录后要问"云端有没有可恢复的备份"（见 BackupRestoreDecisionTest），
        // 落成"以本机为准"之后就不再查。以前空库点「立即备份」还要查一次份数给确认框用，
        // 0.1.54 没有确认框了，这一次也省掉。除此之外不许轮询——这条断言防的是"反复查"。
        assertTrue("空库只允许登录决策那一次读", listed.get() <= 1)
        assertNull("空库上传被拦后不能写 lastHash", BackupPrefs(context).read("u1").lastHash)
    }

    /** 反向对照：库里有内容时同一条触发点会真的发出去，说明上面不是因为假实现没接上。 */
    @Test
    fun nonEmptyLibraryStillUploads() {
        seedTrack()
        start(BackupPrefs.State(enabled = true, lastAtMs = 0))

        BackupManager.onBackground()
        awaitUploads()

        assertEquals("有内容时应当上传", 1, uploads.get())
        assertEquals(1, BackupPrefs(context).read("u1").lastTracks)
    }

    // ---------- 手动「立即备份」：空库什么都不传，只说一句 ----------

    @Test
    fun manualBackupOnEmptyLibrarySendsNothingAndSaysWhy() {
        clearLibrary()
        start(BackupPrefs.State(enabled = true))

        BackupManager.backupNow()
        val hint = awaitHint()
        Thread.sleep(300)

        assertEquals("空库不上传", 0, uploads.get())
        assertEquals("本机没有内容，不用备份", hint)
        assertNull("空库上传被拦后不能写 lastHash", BackupPrefs(context).read("u1").lastHash)
    }

    /**
     * 库里只有同步拉下来的"云端未下载"行时，本机其实一首都没有。
     *
     * 以前这里数的是 `tracks` 总行数：35 条云端行 → 判定"不是空库" → 不提示；
     * 紧接着 `runCheck` 又按快照的 0 首把上传拦掉，于是点「立即备份」什么都不会发生。
     * 0.1.13 把两处口径统一成"本机有内容的条目数"（[MetadataSnapshot.keepInSnapshot]）。
     */
    @Test
    fun onlyCloudRowsCountAsEmpty() {
        clearLibrary()
        seedCloudOnlyRows(3)
        start(BackupPrefs.State(enabled = true))

        BackupManager.backupNow()
        val hint = awaitHint()
        Thread.sleep(300)

        assertEquals("只有云端行也算空清单", "本机没有内容，不用备份", hint)
        assertEquals("一条都不许传", 0, uploads.get())
    }

    private fun seedCloudOnlyRows(count: Int) = runBlocking {
        AppDatabase.get(context).trackDao().upsertAll(
            (1L..count).map { i ->
                TrackEntity(
                    id = -9600 - i, platform = "bilibili", videoId = "BVcloud$i", title = "云端第 $i 条",
                    uploader = null, durationSec = 1.0, audioBytes = null, audioFormat = "m4a",
                    sourceUrl = "https://www.bilibili.com/video/BVcloud$i", favorite = false,
                    localPath = null, serverId = i, syncState = "CLOUD_ONLY",
                    localCategoryId = 1, addedAtMs = 1, sortIndex = 0, mediaType = "AUDIO",
                )
            },
        )
    }
}
