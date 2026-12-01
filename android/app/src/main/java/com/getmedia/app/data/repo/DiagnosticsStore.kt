package com.getmedia.app.data.repo

import android.content.Context
import android.os.SystemClock
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import java.io.File
import java.util.UUID
import java.util.concurrent.Executors
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

object DiagnosticsStore {
    var lines by mutableStateOf<List<String>>(emptyList())
        private set
    var failureCount by mutableStateOf(0)
        private set
    private var archive: DiagnosticArchive? = null
    private var current: String? = null
    private val writer = Executors.newSingleThreadExecutor()
    private fun enqueue(block: () -> Unit) { writer.execute { runCatching(block); refresh() } }

    fun initialize(context: Context) {
        val directory = File(context.filesDir, "diagnostics")
        enqueue { if (archive == null) archive = DiagnosticArchive(directory) }
    }
    fun beginLocal(version: String) = begin("手机直提取", version)
    fun beginServer(version: String) = begin("服务器提取", version)
    private fun begin(kind: String, version: String) {
        val id = UUID.randomUUID().toString()
        current = id
        enqueue { archive?.begin(kind, version, id) }
        lines = listOf("GetMedia $version · $kind")
    }
    fun record(startedAt: Long, message: String) {
        val line = "[+${(SystemClock.elapsedRealtime() - startedAt) / 1000}s] $message"
        lines = (lines + line).takeLast(60)
        current?.let { id -> enqueue { archive?.record(id, line) } }
    }
    fun finish(success: Boolean) {
        current?.let { id -> enqueue { archive?.finish(id, success) } }
        current = null
    }
    /** Independently logged operations do not overwrite an extraction in progress. */
    suspend fun <T> operation(kind: String, block: suspend () -> T): T {
        val id = UUID.randomUUID().toString()
        enqueue { archive?.begin(kind, com.getmedia.app.BuildConfig.VERSION_NAME, id) }
        try {
            val result = block()
            enqueue { archive?.record(id, "操作完成"); archive?.finish(id, true) }
            return result
        } catch (error: Exception) {
            val message = "${error.javaClass.simpleName}：${ErrorText.humanMessage(error)}"
            enqueue { archive?.record(id, message); archive?.finish(id, false) }
            throw error
        }
    }
    /**
     * 把一段过程的每一行都记进诊断档案，结束时按成败收尾。
     *
     * 与 [operation] 的区别：这条**要的是过程**。`operation` 只在异常冒出来时记一条失败，
     * 而"所有下载地址都 403"这种问题，光看最后那句"下载失败"分不清是哪个域名、第几个候选、
     * 访客凭证有没有拿到——[report] 的每一行才是证据。失败收尾才进 `exportFailures`，
     * 所以成功那次不会污染用户的诊断导出。
     */
    suspend fun <T> trace(kind: String, block: suspend (report: (String) -> Unit) -> T): T {
        val id = UUID.randomUUID().toString()
        enqueue { archive?.begin(kind, com.getmedia.app.BuildConfig.VERSION_NAME, id) }
        try {
            val result = block { line -> enqueue { archive?.record(id, line) } }
            enqueue { archive?.finish(id, true) }
            return result
        } catch (error: Exception) {
            enqueue { archive?.record(id, "${error.javaClass.simpleName}：${ErrorText.humanMessage(error)}") }
            enqueue { archive?.finish(id, false) }
            throw error
        }
    }
    fun event(kind: String, message: String, success: Boolean) {
        enqueue {
            archive?.let { store ->
                val id = store.begin(kind, com.getmedia.app.BuildConfig.VERSION_NAME)
                store.record(id, message)
                store.finish(id, success)
            }
        }
    }
    suspend fun exportFailures(): String = withContext(Dispatchers.IO) {
        // Queue behind pending records so a just-finished failure is present in the export.
        writer.submit<String> { archive?.exportFailures().orEmpty() }.get()
    }

    /**
     * 当前这次过程的全部行（还没写盘的那几行也在里面）。
     *
     * 失败上报时随日志一起回传：`exportFailures()` 是**历史归档**，会把以前成功/失败的
     * 记录全带上；这里只要眼下这一次，服务端一条上报对应一份日志才对得上。
     * 必须在 `begin*()` 之后、下一次开始之前取——`finish()` 不清空它，但它会被下一轮覆盖。
     */
    fun snapshot(): String = lines.joinToString("\n")
    private fun refresh() { failureCount = runCatching { archive?.failureCount() ?: 0 }.getOrDefault(0) }
}
