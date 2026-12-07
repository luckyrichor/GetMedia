package com.getmedia.app.data.repo

import com.getmedia.app.data.local.ArchiveState
import com.getmedia.app.data.local.SyncState
import com.getmedia.app.data.local.TrackEntity
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

class EditFileHistoryTest {
    @get:Rule val temp = TemporaryFolder()

    private val original = TrackEntity(
        id = -1, platform = "bilibili", videoId = "BV1", title = "same",
        uploader = null, durationSec = 3.0, audioBytes = 128, audioFormat = "m4a",
        sourceUrl = "https://www.bilibili.com/video/BV1", localPath = "old.m4a",
        serverId = 17, serverSeq = 41, serverPage = 3, serverUpdatedAtMs = 9,
        syncState = SyncState.SYNCED.name, confirmedTitle = "same", serverStorage = "archive",
        pendingTitle = "draft", pendingTitleBaseSeq = 39, pendingTitleGen = 2, metaDirty = true,
        archiveState = ArchiveState.DONE.name, archiveTries = 2, archiveNextAt = 100, archiveNote = "old",
    )

    @Test fun sameNameCopyIsAnIndependentUpload() {
        val rendered = original.copy(id = -2, videoId = "edit-unique", localPath = "new.m4a")
        val copy = editSyncState(rendered, original, overwrite = false)
        assertEquals("edit-unique", copy.videoId)
        assertEquals("same", copy.title)
        assertEquals("local", copy.platform)
        assertEquals("", copy.sourceUrl)
        assertNull(copy.serverId)
        assertNull(copy.serverSeq)
        assertEquals(1, copy.serverPage)
        assertNull(copy.serverStorage)
        assertNull(copy.confirmedTitle)
        assertNull(copy.pendingTitle)
        assertNull(copy.pendingTitleBaseSeq)
        assertNull(copy.pendingTitleGen)
        assertFalse(copy.metaDirty)
        assertEquals(SyncState.LOCAL_ONLY.name, copy.syncState)
        assertEquals(ArchiveState.PENDING.name, copy.archiveState)
        assertEquals(0, copy.archiveTries)
        assertNull(copy.archiveNote)
    }

    @Test fun fullHistoryRejectsOverwriteWithoutDiscardingExistingVersions() {
        val previous = temp.newFile("original.m4a").apply { writeText("original") }
        val history = EditFileHistory(File(temp.root, "history"), capBytes = 8)
        val saved = history.preserve(previous, 100, original.id)
        val newer = temp.newFile("newer.m4a").apply { writeText("another") }

        assertTrue(runCatching { history.preserve(newer, 101, original.id) }.isFailure)
        assertEquals("original", saved.readText())
        assertEquals("another", newer.readText())
        val replaced = history.preserve(newer, 100 + EditFileHistory.KEEP_MS, original.id)
        assertFalse(saved.exists())
        assertEquals("another", replaced.readText())
    }

    @Test fun overwriteFreezesBaseAndPreservesPreviousFileForSevenDays() {
        val replacement = editSyncState(original.copy(localPath = "new.m4a"), original, overwrite = true)
        assertEquals(original.id, replacement.id)
        assertEquals(original.serverId, replacement.serverId)
        assertEquals(41L, ArchiveState.replacementSeq(replacement.archiveState))
        val nextEdit = editSyncState(replacement.copy(serverSeq = 42), replacement, overwrite = true)
        assertEquals(41L, ArchiveState.replacementSeq(nextEdit.archiveState))
        val previous = temp.newFile("old.m4a").apply { writeText("old audio") }
        val history = EditFileHistory(File(temp.root, "history"))
        val retained = history.preserve(previous, 10)
        previous.delete()
        history.prune(10 + EditFileHistory.KEEP_MS - 1)
        assertEquals("old audio", retained.readText())
        history.prune(10 + EditFileHistory.KEEP_MS)
        assertFalse(retained.exists())
    }
}
