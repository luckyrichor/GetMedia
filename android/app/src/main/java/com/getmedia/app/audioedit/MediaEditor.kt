package com.getmedia.app.audioedit

import android.content.Context
import android.media.MediaMetadataRetriever
import androidx.media3.common.MimeTypes
import androidx.media3.transformer.Composition
import androidx.media3.transformer.EditedMediaItem
import androidx.media3.transformer.EditedMediaItemSequence
import androidx.media3.transformer.ExportException
import androidx.media3.transformer.ExportResult
import androidx.media3.transformer.Transformer
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import java.io.File
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

/**
 * 把选中的片段导出成一个新文件。
 *
 * 音频与视频走同一条路（Media3 Transformer + 同样的 [AudioSegment] 切分），区别只有两点：
 * - 视频保留画面（`setRemoveVideo(false)`，输出 H.264 + AAC 的 MP4）；
 * - 音频只留音轨（输出 AAC 的 M4A）。
 *
 * 剪辑页面（`MediaEditScreen`）两类媒体共用一套界面与交互，所以这里也只留一个入口，
 * 免得"音频能剪、视频剪出来没画面"这种只在某一条分支上出现的差异。
 */
object MediaEditor {

    /** 视频画面的宽高比（宽 / 高）；读不出来返回 null，界面退回 16:9。 */
    fun videoAspect(file: File): Float? = runCatching {
        val reader = MediaMetadataRetriever()
        try {
            reader.setDataSource(file.absolutePath)
            val w = reader.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH)?.toFloatOrNull()
            val h = reader.extractMetadata(MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT)?.toFloatOrNull()
            if (w != null && h != null && w > 0f && h > 0f) w / h else null
        } finally {
            reader.release()
        }
    }.getOrNull()

    @androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
    suspend fun export(
        context: Context,
        file: File,
        segments: List<AudioSegment>,
        durationMs: Long,
        output: File,
        keepVideo: Boolean = false,
    ) = withContext(Dispatchers.Main) {
        val clips = validatedSegments(segments, durationMs).map {
            EditedMediaItem.Builder(AudioEditor.clippedItem(file, it))
                .setRemoveVideo(!keepVideo)
                .build()
        }
        output.delete()
        suspendCancellableCoroutine<Unit> { continuation ->
            val builder = Transformer.Builder(context).setAudioMimeType(MimeTypes.AUDIO_AAC)
            // 视频重编码成 H.264：源可能是 H.265/AV1，转一份兼容性最好的，播放器与分享都不挑。
            if (keepVideo) builder.setVideoMimeType(MimeTypes.VIDEO_H264)
            val transformer = builder
                .addListener(object : Transformer.Listener {
                    override fun onCompleted(composition: Composition, exportResult: ExportResult) {
                        if (continuation.isActive) continuation.resume(Unit)
                    }
                    override fun onError(
                        composition: Composition, exportResult: ExportResult, exportException: ExportException,
                    ) {
                        if (continuation.isActive) continuation.resumeWithException(exportException)
                    }
                }).build()
            continuation.invokeOnCancellation {
                android.os.Handler(android.os.Looper.getMainLooper()).post {
                    transformer.cancel()
                    output.delete()
                }
            }
            try {
                transformer.start(Composition.Builder(EditedMediaItemSequence(clips)).build(), output.absolutePath)
            } catch (e: Exception) {
                if (continuation.isActive) continuation.resumeWithException(e)
            }
        }
    }
}
