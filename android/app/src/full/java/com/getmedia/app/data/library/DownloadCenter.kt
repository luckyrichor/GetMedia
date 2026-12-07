package com.getmedia.app.data.library

import android.content.Context
import com.getmedia.app.account.SessionStore
import com.getmedia.app.data.backup.withPage
import com.getmedia.app.data.local.MediaKind
import com.getmedia.app.data.local.SyncState
import com.getmedia.app.data.local.TrackEntity
import com.getmedia.app.data.localextract.DirectExtractor
import com.getmedia.app.data.repo.ErrorText
import com.getmedia.app.data.repo.TrackRepository
import com.getmedia.app.data.repo.DiagnosticsStore
import com.getmedia.app.data.serverextract.DownloadedFile
import com.getmedia.app.data.serverextract.ServerDownload
import com.getmedia.app.data.serverextract.ServerMediaApi
import com.getmedia.app.data.serverextract.serverExtractClient
import java.io.File

/**
 * 唯一的「下载到本机」实现（阶段 6）。条目菜单、恢复条目页、导出确认页的「先下载这 N 项」、
 * 批量重新下载都走 [download]，差异只在 [RepairRules] 的分派：
 *
 * 1. 本机已经有文件 → 直接返回，**不发任何请求**；
 * 2. B 站云端行 → 服务器已存文件直取，没有就让服务器按 target 提取；
 * 3. 抖音等非 B 站云端行 → 本机提取（复用现有授权通道，不碰任何 Cookie 内容）；
 * 4. 恢复空壳 → 本机提取 + 身份核对 + 按原 id 回填。
 *
 * 三条硬规矩：
 * - **下载前没有任何隐式网络动作**：不预先拉清单、不预先做云端匹配、不触发同步；
 * - **身份不一致一律拒绝**：作品 / 分集 / 媒体类型任一项对不上就抛错，行保持不变；
 * - **永远不新增行**：落库只走 `fillExistingFile` / `fillRestoredFile`（按原主键 UPDATE）。
 */
internal class DownloadCenter(
    private val app: Context,
    private val repo: TrackRepository,
    private val api: ServerMediaApi,
    private val prefs: LibrarySyncPrefs,
    private val session: SessionStore.Session,
    private val sameSession: () -> Boolean,
) {

    suspend fun download(
        track: TrackEntity,
        onProgress: (downloaded: Long, total: Long?) -> Unit = { _, _ -> },
        cancelled: () -> Boolean = { false },
        updateRevision: Boolean = false,
    ): File {
        if (updateRevision) {
            check(track.hasCloudRevisionToDownload() && !track.hasPendingFileEdit()) { "请先保留本机剪辑副本" }
            val id = track.serverId ?: error("没有云端媒体编号")
            val detail = api.track(id)
            val rev = detail.contentRev ?: error("云端缺少文件版本")
            val hash = detail.sha256 ?: error("云端没有可校验的文件")
            check(detail.id == id && !detail.deleted && rev >= (track.serverContentRev ?: 0) &&
                detail.platform == track.platform && detail.mediaType.equals(track.mediaType, true)) {
                "云端条目已变化，请重新同步"
            }
            val file = serverExtractClient(repo, api, app.cacheDir).fetchStored(detail, onProgress, cancelled)
            val installed = repo.installCloudRevision(track, file.file, hash, rev, sameSession)
            return File(requireNotNull(installed.localPath))
        }
        // ① 本机已有 → 直接给文件。这一步只读磁盘，不碰网络。
        repo.download(track).getOrNull()?.let { file ->
            // 0.1.16：字段与磁盘对齐。列表标签读库字段、菜单读磁盘，早返回不写库就会出现
            // "报了已下载、列表还标着云端未下载"，也会让批量计数看起来虚高。
            alignFields(track.id, file)
            return file
        }
        val row = repo.byId(track.id) ?: error("这条已被移除")
        return when (RepairRules.route(row, hasFile = false)) {
            DownloadRoute.NONE -> throw IllegalStateException(
                RepairRules.options(row, hasFile = false).note ?: "这条没有可下载的内容",
            )
            DownloadRoute.SERVER_TARGET -> refillFromServer(row, onProgress, cancelled)
            DownloadRoute.SERVER_ARCHIVE -> refillArchived(row, onProgress, cancelled)
            DownloadRoute.SERVER_LOCAL -> extractInto(row, asShell = false, onProgress, cancelled)
            DownloadRoute.SHELL_LOCAL -> extractInto(row, asShell = true, onProgress, cancelled)
        }
    }

    /**
     * 磁盘上已经有文件时，把库里的 `localPath` / `audioBytes` / 同步状态补成一致。
     * 只修显示口径，失败不影响这次下载（调用方仍会回读磁盘再判成败）。
     */
    private suspend fun alignFields(id: Long, file: File) {
        val row = repo.byId(id) ?: return
        runCatching {
            repo.markFilePresent(
                id, file,
                state = if (row.serverId != null) SyncState.SYNCED.name else SyncState.LOCAL_ONLY.name,
                replaceStates = listOf(LibraryMark.CLOUD_ONLY, SyncState.SYNCED.name),
            )
        }
    }

    /**
     * B 站云端行：服务器已存文件直取；缓存被清掉了才让服务器带 target 重新提取。
     *
     * 也是抖音兜底的落点（见 [extractInto]）：服务器可能只给回整段 mp4，
     * 这时由 [trimToAudio] 在手机上抽出纯音轨再落库。
     */
    private suspend fun refillFromServer(
        row: TrackEntity,
        onProgress: (downloaded: Long, total: Long?) -> Unit,
        cancelled: () -> Boolean,
        report: (String) -> Unit = {},
    ): File {
        val id = row.serverId ?: throw IllegalStateException("这条没有服务器身份，服务器上没有它")
        // 记下实际打的是哪个接口：只留路径与参数名，不含 id 之外的值。
        report("服务端取流：GET /v2/media/{id} 参数[stored_only]，id=$id")
        val saved = serverExtractClient(repo, api, app.cacheDir).refillOriginal(row, onProgress, cancelled) { original, detail, file ->
            val ready = trimToAudio(original, file, report)
            repo.fillExistingFile(
                original, ready.file, ready.bytes, ready.sha256, detail.updatedSeq,
                detail.updatedAtSec?.times(1000), sameSession,
            )
        }
        return saved.localPath?.let(::File) ?: throw IllegalStateException("下载完成但没有落成本地文件")
    }

    /**
     * 服务器给回来的是**带画面的整段 mp4**、而这条要的是音频 → 在手机上抽出纯音轨。
     *
     * 服务器按 `kind` 提取时一般已经是纯音频，这一步是防"服务器把 `aweme/v1/play`
     * 的整段视频直接存成 audio 行"：那种文件能播，但体积翻几倍、`audioFormat` 也会说谎。
     * 判据（[LocalExtractFallback.needsAudioTrack]）是纯函数，抽轨本身才是 IO。
     */
    private fun trimToAudio(
        row: TrackEntity,
        file: DownloadedFile,
        report: (String) -> Unit,
    ): DownloadedFile {
        val extractor = DirectExtractor(app, row.accountKey)
        if (!LocalExtractFallback.needsAudioTrack(row.mediaType, extractor.hasVideoTrack(file.file))) return file
        val output = File.createTempFile("server-audio-${row.id}-", ".m4a", app.cacheDir)
        try {
            val format = extractor.audioOnly(file.file, output)
            val bytes = output.length()
            check(bytes > 0) { "从服务器文件里没有抽出音轨" }
            report("服务器给的是整段视频：已抽出纯音轨 $format，$bytes 字节（原 ${file.bytes} 字节）")
            return DownloadedFile(output, bytes, ServerDownload.sha256(output))
        } catch (error: Exception) {
            output.delete()
            throw error
        }
    }

    /** 服务器已归档的非 B 站行（本机导入/本机提取的作品）：直取服务器文件，不再本机提取。 */
    private suspend fun refillArchived(
        row: TrackEntity,
        onProgress: (downloaded: Long, total: Long?) -> Unit,
        cancelled: () -> Boolean,
    ): File {
        val saved = serverExtractClient(repo, api, app.cacheDir).refillArchived(row, onProgress, cancelled) { original, detail, file ->
            repo.fillExistingFile(
                original, file.file, file.bytes, file.sha256, detail.updatedSeq,
                detail.updatedAtSec?.times(1000), sameSession,
            )
        }
        return saved.localPath?.let(::File) ?: throw IllegalStateException("下载完成但没有落成本地文件")
    }

    /**
     * 本机提取后按原 id 回填。两条路只差"回填到哪种行"：
     * - [asShell] = true：清单恢复出来的空壳（`RESTORED`、无服务器身份）→ `fillRestoredFile`；
     * - [asShell] = false：服务器有身份的抖音行 → `fillExistingFile`（保留 serverId/seq）。
     *
     * 分 P 的页码必须补进链接：服务器写的 `sourceUrl` 不带 `?p=`，漏了就会把 P2 下成 P1。
     *
     * **本机提取失败时改走服务端**（0.1.59）：抖音的直链带签名、按客户端返回不同内容，
     * 个别作品在手机上必被 403，而服务器有独立的 Playwright 链路。换不换路由
     * [LocalExtractFallback.decide] 这个纯函数决定——取消和"取到的不是这条"不换。
     */
    private suspend fun extractInto(
        row: TrackEntity,
        asShell: Boolean,
        onProgress: (downloaded: Long, total: Long?) -> Unit,
        cancelled: () -> Boolean,
    ): File {
        val expected = row.restoredKey() ?: throw IllegalStateException("这条缺少作品、分集或媒体类型，无法核对身份")
        val kind = runCatching { MediaKind.valueOf(row.mediaType) }.getOrDefault(MediaKind.AUDIO)
        val url = withPage(row.sourceUrl, row.serverPage)
        val staged = File.createTempFile(
            "repair-", if (kind == MediaKind.VIDEO) ".mp4" else ".audio", app.cacheDir,
        )
        try {
            // 整段都进诊断档案（0.1.58）：抖音这类平台失败时，「走的是分享页还是作品详情」
            // 「用的是音乐直链还是视频音轨」「第几个候选 403」「身份核对差在哪」才是能定性的证据，
            // 光一句「所有下载地址均失败」什么都查不出来。成功那次不留在导出里。
            return DiagnosticsStore.trace("本机提取") { report ->
                val extractor = DirectExtractor(app, row.accountKey) { report(it) }
                val result = try {
                    extractor.extractTo(url, kind, staged).also { verify(it, expected, staged) }
                } catch (error: Exception) {
                    if (LocalExtractFallback.decide(error, row.serverId) == FallbackAction.FAIL) throw error
                    report("本机提取失败：${ErrorText.humanMessage(error)}")
                    report("改走服务端：这条在手机上不再重试")
                    return@trace refillFromServer(row, onProgress, cancelled, report)
                }
                // [verify] 已经钉住这两项非空，这里的兜底只是让类型对上，实际走不到。
                val bytes = result.audioBytes ?: error("这次取到的文件不完整，已保留原样")
                val hash = result.audioSha256 ?: error("这次取到的文件不完整，已保留原样")

                val saved = if (asShell) {
                    check(prefs.requireManualUpload(session.loginName, row.id)) { "无法保存此项的手动上传设置" }
                    repo.fillRestoredFile(row, staged, bytes, hash, result.audioFormat, session.loginName, sameSession)
                } else {
                    repo.fillExistingFile(row, staged, bytes, hash, row.serverSeq, row.serverUpdatedAtMs, sameSession)
                }
                saved.localPath?.let(::File)
                    ?: throw IllegalStateException("下载完成但没有落成本地文件")
            }
        } finally {
            staged.delete()
        }
    }

    /**
     * 取到的东西是不是这条。
     *
     * 身份不符抛 [IdentityMismatch]（换服务器也拿不到别的，只会覆盖用户的行）；
     * 长度/校验值不对抛普通 `IllegalStateException`（手机端这次没取好，值得换条路）。
     */
    private fun verify(result: TrackEntity, expected: RestoredIdentity, staged: File) {
        if (result.restoredKey() != expected) {
            throw IdentityMismatch("这次取到的作品、分集或媒体类型与这条不符，已保留原样")
        }
        val bytes = result.audioBytes
        val hash = result.audioSha256
        check(
            result.localPath == staged.absolutePath && bytes != null && bytes > 0 &&
                staged.length() == bytes && !hash.isNullOrBlank() && result.audioFormat.isNotBlank(),
        ) { "这次取到的文件不完整，已保留原样" }
    }
}
