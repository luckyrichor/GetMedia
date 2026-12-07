package com.getmedia.app.data.repo

import com.getmedia.app.data.local.ArchiveState
import com.getmedia.app.data.local.SyncState
import com.getmedia.app.data.local.TrackEntity
import java.io.File
import java.util.UUID

/** Keep pre-edit bytes separately from the active media. */
internal class EditFileHistory(private val directory: File, private val capBytes: Long = MAX_BYTES) {
    fun preserve(previous: File, now: Long, trackId: Long? = null): File {
        check(directory.isDirectory || directory.mkdirs()) { "无法保留上一版本" }
        prune(now)
        val bytes = previous.length()
        val retained = directory.listFiles().orEmpty().filter(File::isFile).sumOf(File::length)
        check(bytes <= capBytes - retained && bytes <= directory.usableSpace) {
            "本机编辑历史空间不足，请另存新文件"
        }
        val prefix = trackId?.let { "track_${it}_" }.orEmpty()
        val saved = File(directory, "$now-${UUID.randomUUID()}-$prefix${previous.name}")
        try {
            previous.copyTo(saved)
            check(saved.length() == previous.length()) { "上一版本复制不完整" }
            return saved
        } catch (e: Exception) {
            saved.delete()
            throw e
        }
    }

    fun latest(trackId: Long, now: Long): File? =
        directory.listFiles().orEmpty()
            .filter { file ->
                val stamp = file.name.substringBefore('-').toLongOrNull()
                stamp != null && now - stamp < KEEP_MS && file.isFile &&
                    "-track_${trackId}_" in file.name
            }
            .maxByOrNull { it.name.substringBefore('-').toLong() }

    fun prune(now: Long) {
        directory.listFiles().orEmpty().forEach { file ->
            val stamp = file.name.substringBefore('-').toLongOrNull() ?: return@forEach
            if (now - stamp >= KEEP_MS) file.delete()
        }
    }

    companion object {
        private const val MAX_BYTES = 2L * 1024 * 1024 * 1024
        const val KEEP_MS = 7 * 24 * 60 * 60 * 1000L
    }
}

internal fun editSyncState(edited: TrackEntity, original: TrackEntity, overwrite: Boolean): TrackEntity {
    if (!overwrite) {
        return edited.copy(
            platform = "local", sourceUrl = "", coverUrl = null,
            serverId = null, serverSeq = null, serverPage = 1, serverUpdatedAtMs = null,
            serverStorage = null, serverEntryUuid = null, serverContentRev = null,
            serverContentSha256 = null, serverMetaRev = null, localContentRev = null, syncState = SyncState.LOCAL_ONLY.name, confirmedTitle = null,
            pendingTitle = null, pendingTitleBaseSeq = null, pendingTitleGen = null, metaDirty = false,
            metaBaseRev = null, metaEditVersion = 0, metaEditFields = 0,
            archiveState = ArchiveState.PENDING.name, archiveTries = 0, archiveNextAt = 0, archiveNote = null,
        )
    }
    if (!original.hasPendingFileEdit() && original.hasCloudRevisionToDownload()) {
        return edited.copy(
            archiveState = ArchiveState.UNABLE.name, archiveTries = 0, archiveNextAt = 0,
            archiveNote = "云端已有新版，请另存或确认覆盖",
        )
    }
    val seq = ArchiveState.replacementSeq(original.archiveState) ?: original.serverSeq
    if (original.serverId == null || seq == null || seq <= 0) {
        return edited.copy(archiveState = ArchiveState.PENDING.name, archiveTries = 0,
            archiveNextAt = 0, archiveNote = null)
    }
    return edited.copy(
        pendingTitle = edited.title.takeIf { it != original.confirmedTitle },
        pendingTitleBaseSeq = seq.takeIf { edited.title != original.confirmedTitle },
        pendingTitleGen = edited.updatedAtMs.takeIf { edited.title != original.confirmedTitle },
        archiveState = ArchiveState.replacing(seq,
            ArchiveState.replacementContentRev(original.archiveState) ?: original.localContentRev ?: original.serverContentRev), archiveTries = 0, archiveNextAt = 0, archiveNote = null,
    )
}
