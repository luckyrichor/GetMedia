package com.getmedia.app.data.backup

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.getmedia.app.account.SessionStore
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * 「上次备份：4 个 · 某天」这条记录必须跟云端对得上。
 *
 * 起因（真机）：luckyrichor 名下三份被污染的备份在服务端删掉之后，卡片仍然写着
 * 「上次备份：4 个 · 11月29日 14:11」，而「管理云端备份」里已经空空如也——
 * 用户会以为备份还在。这条记录是 `BackupPrefs` 里的本机历史，云端没了它不会自己消失
 * （本机没内容也就不会再传一次来刷新）。
 *
 * 规矩：**只清显示用的 id/条数/时间，不动 `lastHash`**——用户刚删掉的东西
 * 不该在下一个窗口被自动传回来（与 `deleteOne` / `deleteCloud` 同一条理由）。
 */
@RunWith(AndroidJUnit4::class)
class BackupStaleRecordTest {

    private val context: Context = ApplicationProvider.getApplicationContext()

    private inner class ListTransport(private val items: List<BackupItem>) : BackupTransport {
        @Volatile var lists = 0

        override suspend fun upload(body: ByteArray, appVersion: String, device: String): BackupUpload =
            BackupUpload("bkp_new", emptyList())

        override suspend fun list(): List<BackupItem> {
            lists++
            return items
        }

        override suspend fun download(backupId: String): BackupPayload = BackupPayload(ByteArray(0), null)
        override suspend fun delete(backupId: String): Boolean = true
        override suspend fun deleteAll(): Int = items.size
    }

    private fun item(id: String, tracks: Int) =
        BackupItem(id = id, bytes = 800, tracks = tracks, createdAt = 1_700_000_000_000, device = "phone")

    private fun start(items: List<BackupItem>, state: BackupPrefs.State): ListTransport {
        val session = SessionStore.Session(
            loginName = "luckyrichor", token = "tok", expiresAt = 0, deviceId = null, consentRequired = false,
        )
        BackupManager.resetForTest()
        BackupPrefs(context).write(session.loginName, state)
        val transport = ListTransport(items)
        BackupManager.transportOverride = transport
        BackupManager.sessionOverride = session
        BackupManager.initialize(context)
        return transport
    }

    private fun waitUntil(timeoutMs: Long = 3000, cond: () -> Boolean) {
        val end = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < end) {
            if (cond()) return
            Thread.sleep(20)
        }
    }

    private fun state() = BackupPrefs(context).read("luckyrichor")

    /**
     * 真机上就是这个状态：决策早就落地了（`RESTORE_KEEP_LOCAL`），本机内容没变，
     * `runCheck` 在 `shouldUpload` 就返回、根本不查云端——那行过期记录只能靠卡片自己核。
     */
    private val stale = BackupPrefs.State(
        enabled = true,
        lastHash = "hash-abc",
        lastAtMs = 1_795_932_665_000,
        lastId = "bkp_gone",
        lastTracks = 4,
        restoreDecision = BackupPrefs.RESTORE_KEEP_LOCAL,
    )

    @After
    fun tearDown() {
        BackupManager.resetForTest()
    }

    @Test
    fun cloudNoLongerHasTheBackupSoTheLineGoesAway() = runBlocking {
        start(items = emptyList(), state = stale)

        BackupManager.listCloud()

        val now = state()
        assertNull("云端没有了，id 也该清掉", now.lastId)
        assertEquals("条数要归零", 0, now.lastTracks)
        assertEquals("时间要归零（卡片才回落到「还没备份过」）", 0L, now.lastAtMs)
        assertEquals("指纹不动：用户删掉的东西不该被自动传回来", "hash-abc", now.lastHash)
    }

    @Test
    fun otherBackupsExistingDoesNotKeepAStaleLastId() = runBlocking {
        // 云端还有别的备份（不是这一份）：本机那条记录仍然过期
        start(items = listOf(item("bkp_other", 2)), state = stale)

        BackupManager.listCloud()

        assertNull(state().lastId)
        assertEquals(0, state().lastTracks)
    }

    @Test
    fun theRecordSurvivesWhenTheBackupIsStillThere() = runBlocking {
        start(items = listOf(item("bkp_gone", 4)), state = stale)

        BackupManager.listCloud()

        val now = state()
        assertEquals("还在就别动它", "bkp_gone", now.lastId)
        assertEquals(4, now.lastTracks)
        assertEquals(1_795_932_665_000, now.lastAtMs)
    }

    @Test
    fun deletingItInsideTheAppClearsTheSameFields() {
        start(items = listOf(item("bkp_gone", 4)), state = stale)
        val done = CountDownLatch(1)

        BackupManager.deleteOne("bkp_gone") { done.countDown() }
        done.await(5, TimeUnit.SECONDS)

        val now = state()
        assertNull(now.lastId)
        assertEquals("删掉的那份就是「上次备份」，条数也要清", 0, now.lastTracks)
        assertEquals(0L, now.lastAtMs)
        assertEquals("指纹照旧", "hash-abc", now.lastHash)
    }

    /**
     * 真机上的那条路：用户不会去点「管理云端备份」，他只是一进设置页就看见那行字。
     * 所以核对必须挂在卡片显示上，不能只挂在两个手动入口上。
     */
    @Test
    fun openingTheCardClearsTheLineWithoutAnyUserAction() {
        val transport = start(items = emptyList(), state = stale)

        BackupManager.verifyLastBackup()
        // 等界面看到的那份状态，不只是 prefs：两者之间隔着一次 publish()。
        waitUntil { BackupManager.state.value.lastAtMs == 0L }

        assertEquals("确实查了一次云端", 1, transport.lists)
        assertNull("云端没有了，id 清掉", state().lastId)
        assertEquals(0, state().lastTracks)
        assertEquals(0L, state().lastAtMs)
        assertEquals(
            "卡片读的是 state，不重新发布的话界面还写着旧的",
            0L,
            BackupManager.state.value.lastAtMs,
        )
    }

    @Test
    fun theSameRecordIsCheckedOnlyOnce() {
        val transport = start(items = listOf(item("bkp_gone", 4)), state = stale)

        BackupManager.verifyLastBackup()
        waitUntil { transport.lists >= 1 }
        BackupManager.verifyLastBackup()
        Thread.sleep(300)

        assertEquals("同一条记录重复查没有新信息", 1, transport.lists)
        assertEquals("还在就别动", "bkp_gone", state().lastId)
        assertEquals(4, state().lastTracks)
    }
}
