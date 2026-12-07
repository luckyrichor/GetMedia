package com.getmedia.app.ui.screen

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.getmedia.app.data.cloud.CloudRemovedAsk

/**
 * 「云端已移除 N 项，本机文件还在」的批量确认（P0-2 阶段 5）。
 *
 * 同步只发现墓碑，**从不自己删本机文件**——删不删由用户在这里定，两个动作都要有结果：
 *
 * - **保留**：这些行脱钩（`DETACHED`）、文件与整理信息一概不动，之后标为「本机独有」；
 * - **删除**：连同本机文件一起移除，和逐项删除等价。
 *
 * 0.1.58 之前这里是「保留本机文件 / 稍后处理」：`稍后处理` 什么都没做、标记还留着，
 * 于是每次启动都拿同一批条目再问一遍（用户已经把条目删掉了也照问）。现在没有"稍后"这个
 * 出口：两个按钮都会把标记清掉，问过就不会再问。返回键/点外面按**保留**处理（非破坏性）。
 */
@Composable
internal fun CloudRemovedDialog(ask: CloudRemovedAsk, onKeep: () -> Unit, onRemove: () -> Unit) {
    val confirmRemoval = remember(ask) { mutableStateOf(false) }
    if (confirmRemoval.value) {
        AlertDialog(
            onDismissRequest = { confirmRemoval.value = false },
            title = { Text("永久删除本机文件？") },
            text = { Text("本机文件可能是唯一副本。确认后无法从此设备恢复。") },
            confirmButton = { TextButton(onClick = onRemove) { Text("永久删除") } },
            dismissButton = { TextButton(onClick = { confirmRemoval.value = false }) { Text("取消") } },
        )
        return
    }
    AlertDialog(
        onDismissRequest = onKeep,
        title = { Text("云端已移除 ${ask.count} 项") },
        text = {
            Column {
                Text("这些条目已在网页端删除，这台手机上的文件还在。")
                Column(
                    Modifier.heightIn(max = 220.dp).verticalScroll(rememberScrollState())
                        .padding(top = 10.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    ask.titles.forEach { title ->
                        Text(
                            "· $title",
                            style = MaterialTheme.typography.bodySmall,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
                Text(
                    "保留：这些条目变成「本机独有」，不会再自动上传。删除：连同本机文件一起移除。",
                    style = MaterialTheme.typography.bodySmall,
                    modifier = Modifier.padding(top = 10.dp),
                )
            }
        },
        // 主操作必须看得出来：填充底色的胶囊 + 加粗，和右侧的纯文字「删除」一眼能分。
        // 之前两个都是 TextButton，源码里 confirm 在右、视觉上却完全对等，用户不知道该点哪个（0.1.14）。
        confirmButton = { CloudRemovedKeepButton(onKeep) },
        dismissButton = { CloudRemovedDeleteButton { confirmRemoval.value = true } },
    )
}

/**
 * 主按钮：「保留」。填充底色 + 半粗，是弹窗里唯一的强调项。
 *
 * 单独抽出来是为了能在 JVM 测试里截图比对填充占比——`AlertDialog` 是独立窗口，
 * Robolectric 下 `captureToImage` 抓不到它（forceRedraw 超时），只能把按钮本身放进普通布局里测。
 */
@Composable
internal fun CloudRemovedKeepButton(onKeep: () -> Unit) {
    Button(
        onClick = onKeep,
        contentPadding = PaddingValues(horizontal = 18.dp, vertical = 10.dp),
    ) {
        Text("保留", fontWeight = FontWeight.SemiBold)
    }
}

/** 次要按钮：「删除」。纯文字、不加粗，视觉上刻意比主按钮轻——它是破坏性操作，不该是默认项。 */
@Composable
internal fun CloudRemovedDeleteButton(onRemove: () -> Unit) {
    TextButton(onClick = onRemove) {
        Text("删除", fontWeight = FontWeight.Normal)
    }
}
