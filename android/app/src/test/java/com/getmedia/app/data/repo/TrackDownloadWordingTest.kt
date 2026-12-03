package com.getmedia.app.data.repo

import android.app.Application
import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.getmedia.app.data.local.AppDatabase
import com.getmedia.app.data.local.FreshLibraryDatabase
import com.getmedia.app.data.local.PlaylistEntity
import com.getmedia.app.data.local.PlaylistItemEntity
import com.getmedia.app.data.local.TrackEntity
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.security.MessageDigest

/**
 * `TrackRepository.download()` 的**说法分流**（P0-2 阶段 3 硬性验收 ③）。
 *
 * 三种"拿不到文件"必须说三种话，说错会让人白做一遍：
 *
 * - 云端行还没下载过（`serverId` 有值、`localPath` 为 null）→ "尚未下载到本机，请先下载"；
 * - 本机产物真的丢了（有 `localPath` 但文件不在）→ "本机音频文件已丢失，请重新提取"；
 * - 剪辑副本丢了 → "本地剪辑文件已丢失，请重新剪辑"（既有规则，不能被上面两条挤掉）。
 */
@RunWith(AndroidJUnit4::class)
// Keep the app's asynchronous account migration from rewriting the fixture IDs.
@org.robolectric.annotation.Config(application = Application::class)
class TrackDownloadWordingTest {

    /** 每条用例一条新库（单例是进程级的，上一条用例的库文件已经不存在了）。 */
    @get:Rule
    val freshDatabase = FreshLibraryDatabase()

    private val context: Context = ApplicationProvider.getApplicationContext()
    // 用属性访问器而不是字段：字段初始化发生在 Rule 之前，那时单例还指着**上一条用例**的库，
    // 等 Rule 把单例清掉，手里这个就成了已关闭的库。每次取一遍，拿到的永远是本例的新库。
    private val repo get() = TrackRepository(context)
    private val db get() = AppDatabase.get(context)

    private fun row(
        id: Long,
        serverId: Long? = null,
        localPath: String? = null,
        locallyEdited: Boolean = false,
    ) = TrackEntity(
        id = id, platform = "bilibili", videoId = "BVdl$id", title = "第 $id 条",
        uploader = null, durationSec = 10.0, audioBytes = null, audioFormat = "m4a",
        sourceUrl = "https://x", localPath = localPath, locallyEdited = locallyEdited,
        serverId = serverId,
    )

    private fun seed(track: TrackEntity) = runBlocking { db.trackDao().upsertAll(listOf(track)) }

    @Test
    fun cloudRowSaysNotDownloadedYet() = runBlocking {
        val track = row(id = -9001L, serverId = 41L)
        seed(track)
        val error = repo.download(track).exceptionOrNull()
        assertEquals("尚未下载到本机，请先下载", error?.message)
    }

    @Test
    fun lostLocalFileKeepsOldWording() = runBlocking {
        val track = row(id = -9002L, localPath = File(context.cacheDir, "gone-9002.audio").absolutePath)
        seed(track)
        val error = repo.download(track).exceptionOrNull()
        assertEquals("本机音频文件已丢失，请重新提取", error?.message)
    }

    /**
     * 从云端清单恢复出来的空壳：它**从来没有过**文件，说"已丢失"会让人以为被系统清了。
     */
    @Test
    fun restoredShellSaysItNeverHadAFile() = runBlocking {
        val track = row(id = -9007L).copy(syncState = "RESTORED")
        seed(track)
        val error = repo.download(track).exceptionOrNull()
        assertEquals("这条是从云端清单恢复的，本机还没有文件", error?.message)
    }

    @Test
    fun lostEditCopyKeepsItsOwnWording() = runBlocking {
        val track = row(id = -9003L, localPath = File(context.cacheDir, "gone-edit.audio").absolutePath, locallyEdited = true)
        seed(track)
        val error = repo.download(track).exceptionOrNull()
        assertEquals("本地剪辑文件已丢失，请重新剪辑", error?.message)
    }

    @Test
    fun realFileIsReturnedNoMatterWhatState() = runBlocking {
        val file = File(context.cacheDir, "present-9004.audio").apply { writeBytes(ByteArray(16) { 2 }) }
        val track = row(id = -9004L, serverId = 41L, localPath = file.absolutePath)
        seed(track)
        assertNull(repo.download(track).exceptionOrNull())
        assertEquals(file.absolutePath, repo.download(track).getOrThrow().absolutePath)
    }

    @Test fun refillUpdatesOriginalAndRetainsLatestLocalOrganization() = runBlocking {
        val original = row(id = -9005L, serverId = 6L).copy(
            favorite = true, localCategoryId = 8, accountKey = "owner",
        )
        seed(original)
        val playlist = db.playlistDao().insert(PlaylistEntity(name = "refill test"))
        val listItem = PlaylistItemEntity(playlistId = playlist, trackId = original.id, orderIndex = 7)
        db.playlistDao().add(listOf(listItem))
        db.trackDao().rename(original.id, "renamed during download", 123)
        val bytes = "P3 audio".toByteArray()
        val hash = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
        val staged = File.createTempFile("refill-9005-", ".part", context.cacheDir).apply { writeBytes(bytes) }
        val saved = repo.fillExistingFile(original, staged, bytes.size.toLong(), hash, 10, 11) { true }
        assertEquals(original.id, saved.id)
        assertEquals(original.serverId, saved.serverId)
        assertEquals("renamed during download", saved.title)
        assertEquals(saved.title, saved.localTitleOverride)
        assertTrue(saved.favorite)
        assertEquals(8L, saved.localCategoryId)
        assertEquals(listOf(listItem), db.playlistDao().itemsNow(playlist))
        assertEquals(saved, db.trackDao().byId(original.id))
        assertTrue(File(requireNotNull(saved.localPath)).readBytes().contentEquals(bytes))
    }

    @Test fun refillAfterAccountChangeLeavesOriginalUntouched() = runBlocking {
        val original = row(id = -9006L, serverId = 6L).copy(accountKey = "owner")
        seed(original)
        val staged = File.createTempFile("refill-9006-", ".part", context.cacheDir).apply { writeText("P3") }
        val failure = runCatching {
            repo.fillExistingFile(original, staged, 2, "unused", 10, 11) { false }
        }
        assertTrue(failure.isFailure)
        assertEquals(original, db.trackDao().byId(original.id))
        assertTrue(staged.isFile)
    }
}
