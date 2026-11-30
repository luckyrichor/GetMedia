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
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/**
 * 「本次备份和上次完全一样就不用备份」（0.1.54，用户要求）。
 *
 * 之前 `force = true`（用户点「立即备份」）会跳过指纹判断，于是同一个曲库被反复传上去：
 * 服务端每账号只留 3 份，多传几份相同的就把更早的、可能有内容的备份挤掉了。
 *
 * 规矩：**内容一样且云端那份还在**才跳过。云端那份被删掉时 `reconcileLastBackup` 只清
 * `lastId`、保留 `lastHash`，这时"一样"并不代表有备份可用，必须重传——否则用户删完备份
 * 再点「立即备份」会什么都不发生。
 */
@RunWith(AndroidJUnit4::class)
class BackupUnchangedTest {

    /** 每条用例一条新库（单例是进程级的，上一条用例的库文件已经不存在了）。 */
    @get:Rule
    val freshDatabase = FreshLibraryDatabase()

    private val context: Context = ApplicationProvider.getApplicationContext()
    private val uploads = AtomicInteger()

    private inner class CountingTransport : BackupTransport {
        override suspend fun upload(body: ByteArray, appVersion: String, device: String): BackupUpload {
            uploads.incrementAndGet()
            return BackupUpload("bkp_same", emptyList())
        }

        override suspend fun list(): List<BackupItem> = emptyList()
        override suspend fun download(backupId: String): BackupPayload = BackupPayload(ByteArray(0), null)
        override suspend fun delete(backupId: String): Boolean = true
        override suspend fun deleteAll(): Int = 0
    }

    private fun start() {
        val session = SessionStore.Session(
            loginName = "u1", token = "tok", expiresAt = 0, deviceId = null, consentRequired = false,
        )
        BackupManager.resetForTest()
        // 决策早落地（真机常态），否则 runCheck 会先走一遍恢复决策、顺带查一次云端。
        BackupPrefs(context).write(
            session.loginName,
            BackupPrefs.State(enabled = true, restoreDecision = BackupPrefs.RESTORE_KEEP_LOCAL),
        )
        BackupManager.transportOverride = CountingTransport()
        BackupManager.sessionOverride = session
        BackupManager.initialize(context)
    }

    private fun awaitUploads(count: Int, timeoutMs: Long = 5_000) {
        val deadline = System.currentTimeMillis() + timeoutMs
        while (uploads.get() < count && System.currentTimeMillis() < deadline) Thread.sleep(50)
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
                    id = -9101, platform = "bilibili", videoId = "BVsame", title = "一模一样的一首",
                    uploader = null, durationSec = 1.0, audioBytes = 10, audioFormat = "m4a",
                    sourceUrl = "https://www.bilibili.com/video/BVsame", favorite = false,
                    localPath = "/files/-9101.m4a",
                    localCategoryId = 1, addedAtMs = 1, sortIndex = 0, mediaType = "AUDIO",
                ),
            ),
        )
    }

    @After
    fun tearDown() {
        runBlocking {
            val dao = AppDatabase.get(context).trackDao()
            val ids = dao.allNow().map { it.id }
            if (ids.isNotEmpty()) dao.deleteByIds(ids)
        }
        BackupManager.resetForTest()
    }

    @Test
    fun identicalContentIsNotUploadedTwice() {
        seedTrack()
        start()

        BackupManager.onBackground()
        awaitUploads(1)
        assertEquals("第一次该传", 1, uploads.get())

        // 用户点「立即备份」，内容一点没变
        BackupManager.backupNow()
        val hint = awaitHint()
        Thread.sleep(300)

        assertEquals("内容一样就不再传一份", 1, uploads.get())
        assertEquals("点了要说话，否则像没反应", "内容和上次一样，不用备份", hint)
    }

    /** 自动触发（进前台 / 退后台 / 写操作防抖）时内容没变：静默，别在用户没看这一页时弹提示。 */
    @Test
    fun automaticTriggersStaySilentWhenNothingChanged() {
        seedTrack()
        start()

        BackupManager.onBackground()
        awaitUploads(1)

        BackupManager.onBackground()
        Thread.sleep(600)

        assertEquals(1, uploads.get())
        assertNull("自动路径不该给提示", BackupManager.state.value.hint)
    }

    /**
     * 云端那份被删了（`lastId` 清空、`lastHash` 还在）：内容虽然一样，备份却不存在了。
     * 这时点「立即备份」必须真的传一份，否则用户删完备份就再也传不上来。
     */
    @Test
    fun identicalContentIsUploadedAgainAfterTheCloudCopyIsDeleted() {
        seedTrack()
        start()

        BackupManager.onBackground()
        awaitUploads(1)
        // 登录后 1.5 秒还有一次检查（`onSessionSettled`）。等它跑完再动手：
        // 它会因为"内容一样、云端还在"跳过上传——顺带验证了这条规则。
        Thread.sleep(1_800)
        assertEquals("登录后那次检查不该再传一份", 1, uploads.get())
        val backupId = BackupPrefs(context).read("u1").lastId!!
        val done = CountDownLatch(1)
        BackupManager.deleteOne(backupId) { done.countDown() }
        done.await(5, TimeUnit.SECONDS)
        assertNull("删掉后 lastId 清空", BackupPrefs(context).read("u1").lastId)
        assertTrue("lastHash 不动（刚删掉的不该被自动传回来）", BackupPrefs(context).read("u1").lastHash != null)

        BackupManager.backupNow()
        awaitUploads(2)

        assertEquals("云端没有那份了，一样的清单也要重传", 2, uploads.get())
        assertEquals("传完记回新的一份", "bkp_same", BackupPrefs(context).read("u1").lastId)
    }
}
