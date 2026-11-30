package com.getmedia.app.data.library

import android.content.Context
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.getmedia.app.data.local.AppDatabase
import com.getmedia.app.data.local.MediaKind
import com.getmedia.app.data.local.SyncState
import com.getmedia.app.data.local.TrackEntity
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

/**
 * 上传队列（P0-2 阶段 3）。
 *
 * 重点不在"能传上去"，而在**不该传的一个都不传、传完不覆盖本机整理痕迹**：
 *
 * - 准入：`LOCAL_ONLY` + 本地文件在 + 不是别的账号的行；
 * - 写回：`existing.copy(...)`，收藏/类别/入库时间必须原样保留（`upsertAll` 是 REPLACE）；
 * - 失败：409 不删文件、400 跳过继续、429/5xx/网络整批停并保留 `LOCAL_ONLY`。
 */
@RunWith(AndroidJUnit4::class)
class LibraryUploaderTest {

    private lateinit var db: AppDatabase
    private val account = "boss"
    private val files = mutableListOf<File>()

    @Before fun setUp() {
        db = Room.inMemoryDatabaseBuilder(
            ApplicationProvider.getApplicationContext<Context>(), AppDatabase::class.java,
        ).allowMainThreadQueries().build()
    }

    @After fun tearDown() {
        db.close()
        files.forEach { it.delete() }
    }

    // ---------- 夹具 ----------

    private var nextId = -1L

    private fun file(name: String = "a"): File {
        val f = File.createTempFile("gm-upload-", ".audio").apply { writeBytes(ByteArray(64) { 1 }) }
        files += f
        return f
    }

    private fun track(
        title: String = "本机的一条",
        localPath: String? = null,
        state: String = SyncState.LOCAL_ONLY.name,
        serverId: Long? = null,
        // 0.1.49 起曲库按账号筛：本机新增的行也带登录名（升级时由迁移认领）
        accountKey: String? = account,
        videoId: String = "BVupload${nextId}",
        sourceUrl: String = "https://www.bilibili.com/video/$videoId?p=1",
        localTitleOverride: String? = null,
        favorite: Boolean = false,
        category: Long = 1,
    ) = TrackEntity(
        id = nextId--,
        platform = "bilibili",
        videoId = videoId,
        title = title,
        uploader = "某UP",
        durationSec = 12.5,
        audioBytes = 64,
        audioFormat = "m4a",
        sourceUrl = sourceUrl,
        localPath = localPath,
        favorite = favorite,
        localCategoryId = category,
        addedAtMs = 1_700_000_000_000,
        mediaType = MediaKind.AUDIO.name,
        serverId = serverId,
        syncState = state,
        accountKey = accountKey,
        localTitleOverride = localTitleOverride,
    )

    private class FakeUploader(private val replies: Map<String, Any>) : LibraryUploadTransport {
        val sent = mutableListOf<UploadEntry>()
        override suspend fun create(entry: UploadEntry): CreatedTrack {
            sent += entry
            return when (val r = replies[entry.title] ?: replies["*"]) {
                is LibrarySyncException -> throw r
                is CreatedTrack -> r
                else -> error("没有为 ${entry.title} 准备回复")
            }
        }
    }

    private fun created(title: String = "", created: Boolean = true, id: Long = 900) = CreatedTrack(
        created = created,
        track = CloudTrack(
            id = id, platform = "bilibili", videoId = "BVx", page = 1,
            title = title.ifBlank { "服务器上的标题" }, uploader = "某UP", durationSec = 12.5,
            sourceUrl = "https://x", mediaType = "audio", deleted = false,
            updatedSeq = 77, updatedAtSec = 1_700_000_500,
        ),
    )

    private suspend fun insert(vararg rows: TrackEntity) = db.trackDao().upsertAll(rows.toList())

    // ---------- 准入 ----------

    @Test fun onlyLocalRowsWithRealFileAreCandidates() = runBlocking {
        val good = track(localPath = file().absolutePath)
        insert(
            good,
            track(state = LibraryMark.CLOUD_ONLY),
            track(state = LibraryMark.DETACHED, localPath = file().absolutePath),
            track(state = LibraryMark.PENDING_UP, localPath = file().absolutePath),
            track(state = SyncState.SYNCED.name, localPath = file().absolutePath, serverId = 5),
            track(state = SyncState.RESTORED.name, localPath = file().absolutePath),
            track(localPath = File("/nonexistent/never.audio").absolutePath),
            track(localPath = file().absolutePath, accountKey = "someone-else"),
        )
        val candidates = LibraryUploader(db, FakeUploader(emptyMap()), account).candidates()
        assertEquals(listOf(good.id), candidates.map { it.id })
    }

    /**
     * 旧快照读取把 JSON `null` 读成字面量 `"null"`（已在 [com.getmedia.app.data.backup.SnapshotReader]
     * 修掉）。存量行还带着它：传上去会让网页端"用来源链接现解析"拿着 `"null"` 去请求。
     */
    @Test fun literalNullSourceUrlIsNotUploaded() = runBlocking {
        insert(track(localPath = file().absolutePath, sourceUrl = "null"))
        val transport = FakeUploader(mapOf("*" to created()))

        LibraryUploader(db, transport, account).upload()

        assertEquals("", transport.sent.single().sourceUrl)
    }

    /**
     * 脱钩行（`LIB_DETACHED`）即使没有 `accountKey`，也绝不能进入自动或手动候选；
     * 换成另一个账号登录后同样不行。这是阶段 5 "保留本机文件、不再上传"的底线。
     */
    @Test fun detachedRowsNeverBecomeCandidatesEvenWithoutAccountOrAfterAccountSwitch() = runBlocking {
        val path = file()
        val detached = track(
            state = LibraryMark.DETACHED,
            localPath = path.absolutePath,
            accountKey = null,
        )
        insert(detached)
        val transport = FakeUploader(mapOf("*" to created()))

        // 原账号：自动候选为空
        assertEquals(0, LibraryUploader(db, transport, account).candidates().size)
        // 换账号：同样为空
        assertEquals(0, LibraryUploader(db, transport, "another").candidates().size)
        // 手动入口（allowCandidate 放行所有 id）：仍然为空
        assertEquals(0,
            LibraryUploader(db, transport, "another", allowCandidate = { true }).candidates().size)

        // 真正跑一轮上传：一个请求都不发，行也不变
        val summary = LibraryUploader(db, transport, "another", allowCandidate = { true }).upload()
        assertEquals(0, summary.attempted)
        assertTrue("不允许发任何 POST", transport.sent.isEmpty())
        val after = requireNotNull(db.trackDao().byId(detached.id))
        assertEquals(LibraryMark.DETACHED, after.syncState)
        assertNull(after.serverId)
        assertNull(after.accountKey)
        assertTrue(path.exists())
    }

    // ---------- 写回 ----------

    @Test fun uploadWritesBackWithoutLosingLocalEdits() = runBlocking {
        val row = track(localPath = file().absolutePath, favorite = true, category = 7)
        insert(row)
        val transport = FakeUploader(mapOf("本机的一条" to created()))
        val summary = LibraryUploader(db, transport, account).upload()

        assertEquals(1, summary.uploaded)
        val after = requireNotNull(db.trackDao().byId(row.id))
        assertEquals(SyncState.SYNCED.name, after.syncState)
        assertEquals(900L, after.serverId)
        assertEquals(77L, after.serverSeq)
        assertEquals(account, after.accountKey)
        // 本机整理痕迹一个都不能丢
        assertTrue(after.favorite)
        assertEquals(7L, after.localCategoryId)
        assertEquals(1_700_000_000_000, after.addedAtMs)
        assertEquals(row.localPath, after.localPath)
        assertEquals("本机的一条", after.title)
        // 只发 8 个字段里的键：视频页码 1、媒体类型按小写线上值
        assertEquals("audio", transport.sent.single().mediaType)
        assertEquals(1, transport.sent.single().page)
    }

    /** 服务器已有同键（`created=false`）：标题以服务器为准，但本机改过名的不动。 */
    @Test fun existingServerRowWinsOnTitleUnlessLocallyRenamed() = runBlocking {
        val plain = track(title = "手机标题", localPath = file().absolutePath)
        val renamed = track(title = "手机标题", localPath = file().absolutePath, localTitleOverride = "我改的名字")
        insert(plain, renamed)
        LibraryUploader(
            db,
            FakeUploader(
                mapOf(
                    "手机标题" to created(title = "网页标题", created = false),
                    "我改的名字" to created(title = "网页标题", created = false),
                ),
            ),
            account,
        ).upload()

        assertEquals("网页标题", requireNotNull(db.trackDao().byId(plain.id)).title)
        // 改过名的那条：显示名（localTitleOverride）不动，原始标题也没被服务器的覆盖
        assertEquals("我改的名字", requireNotNull(db.trackDao().byId(renamed.id)).localTitleOverride)
        assertEquals("手机标题", requireNotNull(db.trackDao().byId(renamed.id)).title)
    }

    // ---------- 失败 ----------

    /** 云端已删（409）：不删本机文件、不改行，攒着给阶段 5 的批量确认。 */
    @Test fun trackDeletedKeepsLocalFileAndRow() = runBlocking {
        val path = file()
        val row = track(localPath = path.absolutePath)
        insert(row)
        val summary = LibraryUploader(
            db,
            FakeUploader(mapOf("本机的一条" to LibrarySyncException(LibrarySyncProblem.TRACK_DELETED, "云端已删"))),
            account,
        ).upload()

        assertEquals(1, summary.conflicted)
        assertEquals(0, summary.uploaded)
        assertTrue(path.exists())
        val after = requireNotNull(db.trackDao().byId(row.id))
        assertEquals(SyncState.LOCAL_ONLY.name, after.syncState)
        assertNull(after.serverId)
    }

    /** 4xx 业务错：跳过这一条，后面的照常传。 */
    @Test fun badInputSkipsOnlyThatRow() = runBlocking {
        val bad = track(title = "坏标题", localPath = file().absolutePath)
        val good = track(title = "好标题", localPath = file().absolutePath)
        insert(bad, good)
        val transport = FakeUploader(
            mapOf(
                "坏标题" to LibrarySyncException(LibrarySyncProblem.INPUT, "标题不能为空"),
                "好标题" to created(),
            ),
        )
        val summary = LibraryUploader(db, transport, account).upload()
        assertEquals(1, summary.failed)
        assertEquals(1, summary.uploaded)
        assertEquals(2, transport.sent.size)
    }

    /** 429：退避后重试一次；再撞就整批停，剩下的保持 LOCAL_ONLY 等下一轮。 */
    @Test fun rateLimitStopsTheBatchAfterOneRetry() = runBlocking {
        val first = track(title = "第一条", localPath = file().absolutePath)
        val second = track(title = "第二条", localPath = file().absolutePath)
        insert(first, second)
        var attempts = 0
        val transport = object : LibraryUploadTransport {
            val sent = mutableListOf<String>()
            override suspend fun create(entry: UploadEntry): CreatedTrack {
                sent += entry.title
                attempts++
                throw LibrarySyncException(LibrarySyncProblem.RATE_LIMITED, "太快了", retryAfterSeconds = 1)
            }
        }
        val summary = LibraryUploader(db, transport, account, sleep = { }).upload()

        assertEquals(LibrarySyncProblem.RATE_LIMITED, summary.stopped)
        assertEquals(2, attempts)  // 第一条 + 一次重试
        assertEquals(0, summary.uploaded)
        assertEquals(SyncState.LOCAL_ONLY.name, requireNotNull(db.trackDao().byId(first.id)).syncState)
        assertEquals(SyncState.LOCAL_ONLY.name, requireNotNull(db.trackDao().byId(second.id)).syncState)
    }

    /** 网络抖动：整批停，一条都不写回（下一轮幂等重跑）。 */
    @Test fun networkFailureStopsImmediately() = runBlocking {
        val row = track(localPath = file().absolutePath)
        insert(row)
        var calls = 0
        val transport = object : LibraryUploadTransport {
            override suspend fun create(entry: UploadEntry): CreatedTrack {
                calls++
                throw LibrarySyncException(LibrarySyncProblem.NETWORK, "网络不可用")
            }
        }
        val summary = LibraryUploader(db, transport, account).upload()
        assertEquals(LibrarySyncProblem.NETWORK, summary.stopped)
        assertEquals(1, calls)
        assertNotNull(db.trackDao().byId(row.id))
        assertNull(requireNotNull(db.trackDao().byId(row.id)).serverId)
    }

    // ---------- 边传边删（0.1.58 真机：本机 34 / 云端 35）----------

    /**
     * 候选是整批开始时拍的快照，一次批量几十条、每条还要躲 429 退避，窗口能拖到几十秒。
     * 用户在这期间删掉一条时，**不能再把它创建上去**：删的时候它还没有 `serverId`，
     * 进不了云端删除队列，一旦建上去就变成"本机没有、云端有"的孤儿。
     */
    @Test fun rowDeletedDuringBatchIsNotCreated() = runBlocking {
        val first = track(title = "第一条", localPath = file().absolutePath, videoId = "BV1aa411c7mD")
        val second = track(title = "第二条", localPath = file().absolutePath, videoId = "BV1bb411c7mD")
        insert(first, second)
        val transport = object : LibraryUploadTransport {
            val sent = mutableListOf<String>()
            override suspend fun create(entry: UploadEntry): CreatedTrack {
                sent += entry.title
                // 这一条上传期间，用户删掉了另一条（DAO 不保证顺序，删"另一条"才稳）
                db.trackDao().delete(if (entry.title == first.title) second.id else first.id)
                return created(title = entry.title, id = 901)
            }
        }

        LibraryUploader(db, transport, account).upload()

        assertEquals("已经删掉的那条不能再发创建请求", 1, transport.sent.size)
    }

    /**
     * 更窄的那个窗口：create 已经发出去、服务器也建好了，行才被删。
     *
     * 这种时候云端那一行必须跟着删——以前 `writeBack` 发现行没了就直接 return，
     * 云端那一行于是永远留着，另一台手机和网页都会把它拉回来。
     */
    @Test fun rowDeletedWhileCreateIsInFlightQueuesCloudRemoval() = runBlocking {
        val row = track(title = "春涧", localPath = file().absolutePath, videoId = "BV1cc411c7mD")
        insert(row)
        val transport = object : LibraryUploadTransport {
            override suspend fun create(entry: UploadEntry): CreatedTrack {
                // 服务器已经建好（created=true, id=900, seq=77），本机行此刻被删
                db.trackDao().delete(row.id)
                return created(title = entry.title, id = 900)
            }
        }

        LibraryUploader(db, transport, account).upload()

        assertNull("行确实已经删了", db.trackDao().byId(row.id))
        val key = com.getmedia.app.data.local.LocalIds.key("bilibili", "BV1cc411c7mD", 1)
        val queued = requireNotNull(db.libraryAuxDao().removal(account, "bilibili", key)) {
            "云端刚建出来的那一行必须排进删除队列，否则它会永远留在云端"
        }
        assertEquals(900L, queued.remoteId)
        assertEquals(77L, queued.expectedSeq)
        assertEquals(LibraryMark.REMOVAL_QUEUED, queued.state)
    }

    /** 服务器本来就有同键行（`created=false`）：那不是我们造出来的孤儿，不排删除。 */
    @Test fun adoptedRowIsNotQueuedForRemovalWhenDeletedMidFlight() = runBlocking {
        val row = track(title = "别人的行", localPath = file().absolutePath, videoId = "BV1dd411c7mD")
        insert(row)
        val transport = object : LibraryUploadTransport {
            override suspend fun create(entry: UploadEntry): CreatedTrack {
                db.trackDao().delete(row.id)
                return created(title = entry.title, created = false, id = 902)
            }
        }

        LibraryUploader(db, transport, account).upload()

        val key = com.getmedia.app.data.local.LocalIds.key("bilibili", "BV1dd411c7mD", 1)
        assertNull(db.libraryAuxDao().removal(account, "bilibili", key))
    }
}
