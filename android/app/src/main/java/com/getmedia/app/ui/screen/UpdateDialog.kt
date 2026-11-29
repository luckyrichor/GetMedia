package com.getmedia.app.ui.screen

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.getmedia.app.update.UpdatePrompt

/**
 * 「有新版本」提示（免费版与完整版共用）。
 *
 * 只有两个按钮：**更新**（打开下载页）与**忽略**（这个版本不再自动提示）。
 * 原来还有第三个「稍后」，但它和「忽略」的区别只在"下次启动要不要再问一遍"——
 * 用户看不出这个差别，只会觉得选项太多。
 *
 * - 「忽略」不等于放弃更新：设置页的「检查更新」不受它影响（`checkNow` 忽略忽略标记），
 *   下次出更新的版本也会重新提示。
 * - 服务端把 `min_version` 抬到当前之上时（`mandatory`），不提供「忽略」——
 *   这类版本通常带有服务端不兼容的改动，留着旧版只会一直报错。
 *
 * 更新说明原样展示服务端给的文本（最多几行），不做二次加工，避免措辞与 Release 不一致。
 */
@Composable
fun UpdateDialog(
    prompt: UpdatePrompt,
    onDownload: () -> Unit,
    onIgnore: () -> Unit,
) {
    AlertDialog(
        // 点空白/返回键与「忽略」同义：界面上既然只有这一个退出口，手势就该和它一致。
        onDismissRequest = { if (!prompt.mandatory) onIgnore() },
        title = { Text("GetMedia ${prompt.version} 可以更新了") },
        text = {
            Column {
                if (prompt.notes.isBlank()) {
                    Text("有新版本可用，建议更新后再继续使用。")
                } else {
                    Text(prompt.notes.take(1200))
                }
                if (prompt.mandatory) {
                    Text(
                        "这个版本需要更新后才能继续使用。",
                        style = MaterialTheme.typography.bodySmall,
                        modifier = Modifier.padding(top = 12.dp),
                    )
                }
            }
        },
        confirmButton = { TextButton(onClick = onDownload) { Text("更新") } },
        dismissButton = {
            if (!prompt.mandatory) TextButton(onClick = onIgnore) { Text("忽略") }
        },
    )
}
