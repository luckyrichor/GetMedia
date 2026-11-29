package com.getmedia.app.data.local

import android.content.Context
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

/**
 * 0.1.49 的账号隔离：**行属于谁** + **文件放哪个目录** + **升级时怎么把老数据搬过去**。
 *
 * 用户看到的故障是"切账号后还是原来那些条目"。根因有三层，这里逐层钉住：
 * 1. 老数据没有归属（`accountKey` 全为 null）→ 认领；
 * 2. 行 id 不含账号，两个账号同一个作品会撞主键 → 重算 id；
 * 3. 媒体文件全放在一个公共目录 → 挪进 `accounts/<账号>/`。
 */
@RunWith(AndroidJUnit4::class)
class AccountScopeMigrationTest {

    private lateinit var context: Context
    private lateinit var db: AppDatabase

    @Before fun setUp() {
        context = ApplicationProvider.getApplicationContext()
        db = Room.inMemoryDatabaseBuilder(context, AppDatabase::class.java)
            .allowMainThreadQueries().build()
    }

    @After fun tearDown() = db.close()

    // ---------- 夹具 ----------

    /** 一条 0.1.48 形态的老行：没有归属，id 是旧公式（不含账号），文件在公共目录。 */
    private fun legacyRow(
        platform: String = "douyin",
        videoId: String = "7412",
        title: String = "出山",
        video: Boolean = false,
        withFile: Boolean = true,
    ): TrackEntity {
        val id = LocalIds.localId(null, platform, videoId, 1)
        val dir = AccountScope.legacyDir(context, video).apply { mkdirs() }
        val file = File(dir, if (video) "$id.mp4" else "$id.audio")
        if (withFile) file.writeBytes(ByteArray(32) { it.toByte() })
        return TrackEntity(
            id = id, platform = platform, videoId = videoId, title = title,
            uploader = null, durationSec = 12.0, audioBytes = if (withFile) 32 else null,
            audioFormat = if (video) "mp4" else "m4a",
            sourceUrl = if (platform == "local") "" else "https://x/$videoId",
            localPath = if (withFile) file.absolutePath else null,
            mediaType = (if (video) MediaKind.VIDEO else MediaKind.AUDIO).name,
        )
    }

    private fun migrate(account: String?) = runBlocking {
        AccountScopeMigration.run(context, db, account)
    }

    // ---------- 认领 ----------

    @Test fun unclaimedRowsAreClaimedByTheSignedInAccount() = runBlocking {
        val row = legacyRow()
        db.trackDao().upsertAll(listOf(row))

        migrate("owner1")

        val saved = db.trackDao().allNow().single()
        assertEquals("老行要归到当前登录的账号", "owner1", saved.accountKey)
    }

    @Test fun signedOutRunClaimsNothing() = runBlocking {
        db.trackDao().upsertAll(listOf(legacyRow()))

        migrate(null)

        assertNull("没登录就没有「归给谁」这回事", db.trackDao().allNow().single().accountKey)
    }

    @Test fun claimedRowKeepsItsContent() = runBlocking {
        val row = legacyRow(title = "出山")
        db.trackDao().upsertAll(listOf(row))

        migrate("owner1")

        val saved = db.trackDao().allNow().single()
        assertEquals("出山", saved.title)
        assertEquals(row.audioSha256, saved.audioSha256)
        assertEquals(row.mediaType, saved.mediaType)
        assertEquals("收藏不能被迁移抹掉", false, saved.favorite)
    }

    // ---------- 重算 id ----------

    @Test fun claimedRowGetsTheAccountScopedId() = runBlocking {
        db.trackDao().upsertAll(listOf(legacyRow()))

        migrate("owner1")

        val saved = db.trackDao().allNow().single()
        assertEquals(LocalIds.localId("owner1", "douyin", "7412", 1), saved.id)
    }

    @Test fun playlistMembershipFollowsTheNewId() = runBlocking {
        val row = legacyRow()
        db.trackDao().upsertAll(listOf(row))
        val playlistId = db.playlistDao().insert(PlaylistEntity(name = "默认", isDefault = true))
        db.playlistDao().add(listOf(PlaylistItemEntity(playlistId, row.id, orderIndex = 0)))

        migrate("owner1")

        val newId = LocalIds.localId("owner1", "douyin", "7412", 1)
        val items = db.playlistDao().itemsNow(playlistId)
        assertEquals("列表成员要跟着改主键，否则列表里那条会变成「条目缺失」", listOf(newId), items.map { it.trackId })
    }

    @Test fun anotherAccountsRowIsLeftAlone() = runBlocking {
        // 已经是别人账号的行：不许认领、不许改 id
        val id = LocalIds.localId("someone-else", "douyin", "7412", 1)
        db.trackDao().upsertAll(
            listOf(
                TrackEntity(
                    id = id, platform = "douyin", videoId = "7412", title = "别人的",
                    uploader = null, durationSec = 1.0, audioBytes = 1, audioFormat = "m4a",
                    sourceUrl = "", localPath = null, accountKey = "someone-else",
                ),
            ),
        )

        migrate("owner1")

        val saved = db.trackDao().allNow().single()
        assertEquals("someone-else", saved.accountKey)
        assertEquals("别人的 id 不能被重算成我的", id, saved.id)
    }

    // ---------- 搬文件 ----------

    @Test fun mediaFileMovesIntoTheAccountDirectory() = runBlocking {
        val row = legacyRow(video = false)
        db.trackDao().upsertAll(listOf(row))
        val legacy = File(requireNotNull(row.localPath))
        assertTrue("前提：老文件在公共目录里", legacy.isFile)

        migrate("owner1")

        val saved = db.trackDao().allNow().single()
        val moved = File(requireNotNull(saved.localPath))
        val expectedDir = AccountScope.mediaDir(context, "owner1", video = false)
        assertEquals("文件要进这个账号自己的目录", expectedDir.absolutePath, moved.parentFile?.absolutePath)
        assertEquals("文件名跟着新 id 走", "${saved.id}.audio", moved.name)
        assertTrue("搬完之后文件要在", moved.isFile)
        assertEquals(32L, moved.length())
        assertFalse("老位置不能留着同一份", legacy.exists())
    }

    @Test fun videoGoesToTheVideoDirectory() = runBlocking {
        val row = legacyRow(video = true)
        db.trackDao().upsertAll(listOf(row))

        migrate("owner1")

        val saved = db.trackDao().allNow().single()
        assertEquals(
            AccountScope.mediaDir(context, "owner1", video = true).absolutePath,
            File(requireNotNull(saved.localPath)).parentFile?.absolutePath,
        )
    }

    @Test fun missingFileKeepsItsPathInsteadOfPointingNowhere() = runBlocking {
        // 历史行指向一个已经不存在的文件：迁移不能把 localPath 改成一个同样不存在的路径，
        // 否则界面就从"文件缺失"变成"路径莫名其妙"。
        val row = legacyRow(withFile = false)
        db.trackDao().upsertAll(listOf(row))

        migrate("owner1")

        val saved = db.trackDao().allNow().single()
        assertNull(saved.localPath)
    }

    // ---------- 幂等 ----------

    @Test fun secondRunChangesNothing() = runBlocking {
        db.trackDao().upsertAll(listOf(legacyRow(), legacyRow(videoId = "7413", title = "诺言")))

        val first = migrate("owner1")
        val second = migrate("owner1")

        assertEquals("第一次要动两行", 2, first)
        assertEquals("第二次一行都不该动", 0, second)
        assertEquals(2, db.trackDao().allOf("owner1").size)
    }

    @Test fun newUnclaimedRowsAfterFirstRunAreStillClaimed() = runBlocking {
        // 用户退出登录后导入了一条，再登录：这一条也要归到账号名下（否则它永远不可见）
        migrate("owner1")
        val late = TrackEntity(
            id = LocalIds.localId(null, "douyin", "9999", 1), platform = "douyin", videoId = "9999",
            title = "退出登录时导入的", uploader = null, durationSec = 1.0, audioBytes = null,
            audioFormat = "", sourceUrl = "", localPath = null,
        )
        db.trackDao().upsertAll(listOf(late))

        migrate("owner1")

        val saved = db.trackDao().allNow().single()
        assertEquals("owner1", saved.accountKey)
        assertEquals(LocalIds.localId("owner1", "douyin", "9999", 1), saved.id)
    }

    // ---------- 读隔离 ----------

    @Test fun eachAccountOnlySeesItsOwnRows() = runBlocking {
        val mine = legacyRow(videoId = "1", title = "我的")
        val other = legacyRow(videoId = "2", title = "别人的").copy(
            id = LocalIds.localId("luckyrichor", "douyin", "2", 1),
            accountKey = "luckyrichor",
        )
        db.trackDao().upsertAll(listOf(mine, other))
        migrate("owner1")

        assertEquals(listOf("我的"), db.trackDao().observeAll("owner1").first().map { it.title })
        assertEquals(listOf("别人的"), db.trackDao().observeAll("luckyrichor").first().map { it.title })
        assertEquals("未登录看不到任何账号的条目", 0, db.trackDao().observeAll(null).first().size)
    }

    @Test fun sameVideoInTwoAccountsIsTwoRows() = runBlocking {
        // 这是 0.1.49 最核心的一条：两个账号都收藏同一个抖音作品时，不能撞成一行
        val a = LocalIds.localId("owner1", "douyin", "7412", 1)
        val b = LocalIds.localId("luckyrichor", "douyin", "7412", 1)
        assertTrue(a != b)
        db.trackDao().insertIgnore(
            listOf(
                TrackEntity(
                    id = a, platform = "douyin", videoId = "7412", title = "A 的",
                    uploader = null, durationSec = 1.0, audioBytes = null, audioFormat = "",
                    sourceUrl = "", localPath = null, accountKey = "owner1",
                ),
                TrackEntity(
                    id = b, platform = "douyin", videoId = "7412", title = "B 的",
                    uploader = null, durationSec = 1.0, audioBytes = null, audioFormat = "",
                    sourceUrl = "", localPath = null, accountKey = "luckyrichor",
                ),
            ),
        )
        assertEquals(2, db.trackDao().allNow().size)
        assertEquals("A 的", db.trackDao().allOf("owner1").single().title)
        assertEquals("B 的", db.trackDao().allOf("luckyrichor").single().title)
    }

    @Test fun accountDirectoryNameIsSafe() {
        assertEquals("local", AccountScope.dirName(null))
        assertEquals("local", AccountScope.dirName("  "))
        assertEquals("a_owner1", AccountScope.dirName("owner1"))
        assertEquals("a_owner1", AccountScope.dirName("Owner1"))
        // 目录名会被拼进路径：斜杠、点、空格一律换成下划线
        assertEquals("a_a_b_c_d", AccountScope.dirName("a/b.c d"))
        assertNotNull(AccountScope.dirName("../../etc"))
        assertFalse(AccountScope.dirName("../../etc").contains(".."))
    }
}
