package com.getmedia.app.data.repo

import com.getmedia.app.data.local.ArchiveState
import com.getmedia.app.data.local.SyncState
import com.getmedia.app.data.local.TrackEntity
import java.io.File
import java.util.UUID

/** Keep pre-edit bytes separately from the active media. */
internal class EditFileHistory(private val directory: File) {
    fun preserve(previous: File, now: Long): File {
        check(directory.isDirectory || directory.mkdirs()) { "无法保留上一版本" }
        val saved = File(directory, "$now-${UUID.randomUUID()}-${previous.name}")
        try {
            previous.copyTo(saved)
            check(saved.length() == previous.length()) { "上一版本复制不完整" }
            return saved
        } catch (e: Exception) {
            saved.delete()
            throw e
        }
    }

    fun prune(now: Long) {
        directory.listFiles().orEmpty().forEach { file ->
            val stamp = file.name.substringBefore('-').toLongOrNull() ?: return@forEach
            if (now - stamp >= KEEP_MS) file.delete()
        }
    }

    companion object {
        const val KEEP_MS = 7 * 24 * 60 * 60 * 1000L
    }
}

internal fun editSyncState(edited: TrackEntity, original: TrackEntity, overwrite: Boolean): TrackEntity {
    if (!overwrite) {
        return edited.copy(
            platform = "local", sourceUrl = "", coverUrl = null,
            serverId = null, serverSeq = null, serverPage = 1, serverUpdatedAtMs = null,
            serverStorage = null, syncState = SyncState.LOCAL_ONLY.name, confirmedTitle = null,
            pendingTitle = null, pendingTitleBaseSeq = null, pendingTitleGen = null, metaDirty = false,
            archiveState = ArchiveState.PENDING.name, archiveTries = 0, archiveNextAt = 0, archiveNote = null,
        )
    }
    val seq = ArchiveState.replacementSeq(original.archiveState) ?: original.serverSeq
    if (original.serverId == null || seq == null || seq <= 0) return edited
    return edited.copy(
        pendingTitle = null, pendingTitleBaseSeq = null, pendingTitleGen = null,
        archiveState = ArchiveState.replacing(seq), archiveTries = 0, archiveNextAt = 0, archiveNote = null,
    )
}
