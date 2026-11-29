package com.getmedia.app.ui

/** 秒 → m:ss。时长可能缺失，缺就显示占位。 */
fun formatDuration(sec: Double?): String {
    if (sec == null || sec <= 0) return "--:--"
    val total = sec.toInt()
    return "%d:%02d".format(total / 60, total % 60)
}

fun formatSize(bytes: Long?): String = when {
    bytes == null || bytes <= 0 -> "-"
    bytes >= 1024L * 1024 * 1024 -> "%.1f GB".format(bytes / 1024.0 / 1024.0 / 1024.0)
    bytes >= 1024 * 1024 -> "%.1f MB".format(bytes / 1024.0 / 1024.0)
    else -> "%d KB".format(bytes / 1024)
}

/**
 * 容量总览用（「我的 → 本机存储」）：整数不写小数位，`1.0 GB` 显示成「1 GB」。
 *
 * 只有这一处这么干：[formatSize] 是下载进度、导出预估共用的，那里的 `.0` 与
 * 旁边的 `77.5 MB` 是一套口径，改了会让整行看着不齐。
 */
fun formatCapacity(bytes: Long?): String = formatSize(bytes).replace(".0 ", " ")

fun platformLabel(platform: String): String = when (platform) {
    "bilibili" -> "B站"
    "douyin" -> "抖音"
    else -> platform
}
