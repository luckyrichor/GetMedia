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
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.io.IOException

/**
 * 「内容变了、只差 10 秒窗口」**不是失败**。
 *
 * 以前这一种情况也写 `dirty`，卡片一律显示「上次备份失败，将在下次打开时重试」，
 * 于是用户刚删完一首歌就看到红字"失败"，点「立即备份」又好了——反馈里的
 * 「一直是无法备份，只有点立即备份才有用」就是这么来的（0.1.58 修）。
 *
 * 现在：等窗口记 `pendingMs`（中性文案「有改动待备份，稍后自动上传」），
 * `dirty` 只留给真正的上传失败，并且带上原因。
 */
@RunWith(AndroidJUnit4::class)
class BackupPendingWindowTest {

    /** 每条用例一条新库（单例是进程级的，上一条用例的库文件已经不存在了）。 */
    @get:Rule
    val freshDatabase = FreshLibraryDatabase()

    private val context: Context = ApplicationProvider.getApplicationContext()
    private lateinit var prefs: BackupPrefs

    private class OkTransport : BackupTransport {
        override suspend fun upload(body: ByteArray, appVersion: String, device: String): BackupUpload =
            BackupUpload(id = "bkp_new", pruned = emptyList())

        override suspend fun list(): List<BackupItem> = emptyList()
        override suspend fun download(backupId: String): BackupPayload = BackupPayload(ByteArray(0), null)
        override suspend fun delete(backupId: String): Boolean = false
        override suspend fun deleteAll(): Int = 0
    }

    private class BrokenTransport : BackupTransport {
        override suspend fun upload(body: ByteArray, appVersion: String, device: String): BackupUpload =
            throw IOException("offline")

        override suspend fun list(): List<BackupItem> = emptyList()
        override suspend fun download(backupId: String): BackupPayload = BackupPayload(ByteArray(0), null)
        override suspend fun delete(backupId: String): Boolean = false
        override suspend fun deleteAll(): Int = 0
    }

    private fun start(transport: BackupTransport, state: BackupPrefs.State) {
        val session = SessionStore.Session(
            loginName = "u1", token = "tok", expiresAt = 0, deviceId = null, consentRequired = false,
        )
        BackupManager.resetForTest()
        // 空库一律不上传（见 BackupEmptyLibraryTest），这里要验的是窗口与失败的处理，
        // 所以先放一首让请求真的走到上传那一步。
        runBlocking {
            AppDatabase.get(context).trackDao().upsertAll(
                listOf(
                    TrackEntity(
                        id = -9101, platform = "bilibili", videoId = "BVpending", title = "待备份",
                        uploader = null, durationSec = 1.0, audioBytes = 10, audioFormat = "m4a",
                        sourceUrl = "https://www.bilibili.com/video/BVpending", favorite = false,
                        localPath = "/files/-9101.m4a",
                        localCategoryId = 1, addedAtMs = 1, sortIndex = 0, mediaType = "AUDIO",
                    ),
                ),
            )
        }
        prefs = BackupPrefs(context)
        prefs.write(session.loginName, state)
        BackupManager.transportOverride = transport
        BackupManager.sessionOverride = session
        BackupManager.initialize(context)
    }

    private fun awaitUntil(what: String, condition: () -> Boolean) {
        val deadline = System.currentTimeMillis() + 5_000
        while (!condition() && System.currentTimeMillis() < deadline) Thread.sleep(20)
        assertTrue("等不到：$what（当前状态 ${BackupManager.state.value}）", condition())    }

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
    fun automaticUploadWaitsForTheSharedInterval() {
        assertPendingDuringCooldown(manual = false)
    }

    @Test
    fun manualUploadWaitsForTheSharedInterval() {
        assertPendingDuringCooldown(manual = true)
    }

    private fun assertPendingDuringCooldown(manual: Boolean) {
        val lastAt = System.currentTimeMillis()
        start(
            OkTransport(),
            BackupPrefs.State(
                enabled = true, lastHash = "旧指纹", lastAtMs = lastAt, lastTracks = 34,
                lastId = "bkp_1", dirty = false,
                // 决策已经做过：不然这一轮会先去问"云端有备份要不要恢复"，
                // 而假实现返回空列表会让 reconcileLastBackup 把"上次备份"整条清掉
                restoreDecision = BackupPrefs.RESTORE_KEEP_LOCAL,
            ),
        )

        if (manual) BackupManager.backupNow() else BackupManager.setEnabled(true)
        assertEquals("前提：上次成功时间已经写进偏好", lastAt, BackupPrefs(context).read("u1").lastAtMs)
        awaitUntil("记下等窗口") { BackupManager.state.value.pendingMs > 0 }

        val state = BackupManager.state.value
        assertFalse("等窗口不是失败，不能标脏", state.dirty)
        assertEquals("上次成功时间不能被改写", lastAt, state.lastAtMs)
        assertTrue("窗口应在 10 秒内到点", state.pendingMs > System.currentTimeMillis())
        assertTrue(
            "到点时间 = 上次成功 + 窗口",
            state.pendingMs <= lastAt + BackupRules.WINDOW_MS,
        )

        // 跨进程也要记得，否则下次进设置页又变成"还没备份过"
        val stored = BackupPrefs(context).read("u1")
        assertTrue(stored.pendingMs > 0)
        assertFalse(stored.dirty)
    }

    @Test
    fun realFailureKeepsReasonAndDirty() {
        start(
            BrokenTransport(),
            BackupPrefs.State(
                enabled = true, lastHash = "旧指纹", lastAtMs = System.currentTimeMillis() - 60_000,
                lastTracks = 34, lastId = "bkp_1", dirty = false,
                restoreDecision = BackupPrefs.RESTORE_KEEP_LOCAL,
            ),
        )

        // 「立即备份」是 force：绕过窗口，直接撞上传失败
        BackupManager.backupNow()
        awaitUntil("标成失败") { BackupManager.state.value.dirty }

        val state = BackupManager.state.value
        assertEquals("失败原因要留着给状态行用", "网络不可用", state.lastError)
        assertEquals("失败不占用「等窗口」那一位", 0L, state.pendingMs)
        assertEquals("上次成功的那一份仍在", "bkp_1", state.lastId)
        assertNotNull(BackupPrefs(context).read("u1").lastError)
    }
}
