package com.getmedia.app.data.backup

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.getmedia.app.account.SessionStore
import com.getmedia.app.data.local.AppDatabase
import com.getmedia.app.data.local.FreshLibraryDatabase
import com.getmedia.app.data.local.TrackEntity
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.util.zip.GZIPInputStream

/**
 * 备份快照只装**当前账号**的条目。
 *
 * 起因（0.1.50 真机实测）：手机上升级后库里躺着 owner1 的 4 条，登录着 luckyrichor
 * 触发了一次自动备份，服务端 `metadata_backups` 里 luckyrichor 那份快照的 `tracks`
 * 就是 `老友记 / 诺言 / 出山 / pretty boy`——全是 owner1 的。原因是
 * `MetadataSnapshot.build(tracks = db.trackDao().allNow())`：0.1.49 之前"一台手机一个库"，
 * 全库就是"我的库"；按账号隔离之后这句话不再成立。
 *
 * 漏出去的后果不是显示问题：拿这份备份在新设备上恢复，owner1 的条目会以 luckyrichor
 * 的身份重建一遍，等于把隔离又抹平了。
 */
@RunWith(AndroidJUnit4::class)
class BackupAccountScopeTest {

    /** 每条用例一条新库（单例是进程级的，上一条用例的库文件已经不存在了）。 */
    @get:Rule
    val freshDatabase = FreshLibraryDatabase()

    private val context: Context = ApplicationProvider.getApplicationContext()
    private val bodies = mutableListOf<ByteArray>()

    private inner class CapturingTransport : BackupTransport {
        override suspend fun upload(body: ByteArray, appVersion: String, device: String): BackupUpload {
            bodies.add(body)
            return BackupUpload("bkp_scope", emptyList())
        }

        override suspend fun list(): List<BackupItem> = emptyList()
        override suspend fun download(backupId: String): BackupPayload = BackupPayload(ByteArray(0), null)
        override suspend fun delete(backupId: String): Boolean = true
        override suspend fun deleteAll(): Int = 0
    }

    private fun session(login: String) = SessionStore.Session(
        loginName = login, token = "tok", expiresAt = 0, deviceId = null, consentRequired = false,
    )

    private fun track(id: Long, account: String, title: String) = TrackEntity(
        id = id, platform = "local", videoId = "loc_$id", title = title, uploader = null,
        durationSec = 1.0, audioBytes = 10, audioFormat = "m4a", sourceUrl = "",
        localPath = "/files/$id.m4a", favorite = false, localCategoryId = 1,
        addedAtMs = 1, sortIndex = 0, mediaType = "AUDIO", accountKey = account,
    )

    private suspend fun clear() {
        val dao = AppDatabase.get(context).trackDao()
        val ids = dao.allNow().map { it.id }
        if (ids.isNotEmpty()) dao.deleteByIds(ids)
    }

    @After
    fun tearDown() = runBlocking {
        clear()
        BackupManager.resetForTest()
        SessionStore.setForTest(null)
    }

    private fun titlesOf(body: ByteArray): List<String> {
        val text = GZIPInputStream(ByteArrayInputStream(body)).use {
            val out = ByteArrayOutputStream(); it.copyTo(out); out.toString(Charsets.UTF_8.name())
        }
        val arr = JSONObject(text).getJSONArray("tracks")
        return (0 until arr.length()).map { arr.getJSONObject(it).getString("title") }
    }

    @Test
    fun snapshotCarriesOnlyTheSignedInAccountsRows() = runBlocking {
        val dao = AppDatabase.get(context).trackDao()
        dao.upsertAll(
            listOf(
                track(-101, "owner1", "老友记第五季第14集"),
                track(-102, "owner1", "诺言"),
                track(-103, "luckyrichor", "我的新音频"),
            ),
        )
        val me = session("luckyrichor")
        BackupManager.resetForTest()
        BackupPrefs(context).write(me.loginName, BackupPrefs.State(enabled = true, lastAtMs = 0))
        BackupManager.transportOverride = CapturingTransport()
        BackupManager.sessionOverride = me
        BackupManager.initialize(context)

        BackupManager.onBackground()
        val deadline = System.currentTimeMillis() + 5_000
        while (bodies.isEmpty() && System.currentTimeMillis() < deadline) Thread.sleep(50)

        assertEquals("应当发出一次上传", 1, bodies.size)
        assertEquals(listOf("我的新音频"), titlesOf(bodies.first()))
        assertTrue("别的账号的标题一个都不能出现", titlesOf(bodies.first()).none { it == "诺言" })
    }

    @Test
    fun anotherAccountsRowsDoNotCountAsMyContent() = runBlocking {
        val dao = AppDatabase.get(context).trackDao()
        dao.upsertAll(listOf(track(-201, "owner1", "别人的音频")))
        val me = session("luckyrichor")
        BackupManager.resetForTest()
        BackupPrefs(context).write(me.loginName, BackupPrefs.State(enabled = true, lastAtMs = 0))
        BackupManager.transportOverride = CapturingTransport()
        BackupManager.sessionOverride = me
        BackupManager.initialize(context)

        // 我的库里一条都没有 → 自动备份不该上传（否则会用空清单挤掉云端那份）
        BackupManager.onBackground()
        Thread.sleep(600)
        assertEquals("别人有内容不等于我有内容", 0, bodies.size)
    }
}
