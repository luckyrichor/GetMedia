package com.getmedia.app.ui.screen

import android.graphics.Bitmap
import android.graphics.Canvas
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.getmedia.app.data.cloud.CloudRemovedAsk
import com.getmedia.app.ui.theme.GetMediaTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File
import java.io.FileOutputStream
import kotlin.math.abs

/**
 * 「云端已移除 N 项」弹窗的两个按钮在视觉上必须分得出主次（0.1.14）。
 *
 * 之前两个都是 `TextButton`：源码里「保留」是 `confirmButton`（靠右），
 * 但两键同色同字重、都没有填充色，用户看不出哪个是默认项——真机验收时就是这么记的。
 * 现在主操作是填充底色的 `Button`，这里把主色像素占比钉住：主按钮必须有一块底色，
 * 次要按钮必须一点底色都没有。0.1.58 起次要按钮从「稍后处理」换成「删除」——
 * "稍后"不改任何状态，标记留着，于是每次启动都再问一遍。
 *
 * 用 `decorView.draw(Canvas)` 取像素：`captureToImage` 在 Robolectric 下会卡在
 * forceRedraw 超时（弹窗又是独立窗口，抓不到），这条路线和 `BackupCardRenderTest` 一致。
 */
@RunWith(AndroidJUnit4::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [33], qualifiers = "w400dp-h800dp-xhdpi")
class CloudRemovedDialogTest {

    @get:Rule
    val rule = createAndroidComposeRule<ComponentActivity>()

    private val ask = CloudRemovedAsk(
        account = "owner1",
        count = 3,
        titles = listOf("这次小棉袄要挨打了", "另一条", "第三条"),
    )

    private var primary: Color = Color.Unspecified

    private fun renderButtons(which: String) {
        rule.setContent {
            GetMediaTheme(darkTheme = false) {
                primary = MaterialTheme.colorScheme.primary
                Column(Modifier.padding(24.dp)) {
                    when (which) {
                        "keep" -> CloudRemovedKeepButton {}
                        else -> CloudRemovedDeleteButton {}
                    }
                }
            }
        }
        rule.waitForIdle()
    }

    private fun screen(): Bitmap {
        val view = rule.activity.window.decorView
        val bmp = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
        view.draw(Canvas(bmp))
        return bmp
    }

    /** 画面上"主按钮底色"的像素占比。 */
    private fun primaryRatio(): Float {
        val bmp = screen()
        val target = primary
        var hit = 0
        for (x in 0 until bmp.width) {
            for (y in 0 until bmp.height) {
                val c = bmp.getPixel(x, y)
                val r = ((c shr 16) and 0xFF) / 255f
                val g = ((c shr 8) and 0xFF) / 255f
                val b = (c and 0xFF) / 255f
                if (abs(r - target.red) < 0.06f && abs(g - target.green) < 0.06f && abs(b - target.blue) < 0.06f) hit++
            }
        }
        return hit.toFloat() / (bmp.width * bmp.height).toFloat()
    }

    private fun saveShot(name: String) {
        runCatching {
            val dir = File("build/reports/cloud-removed-shots").apply { mkdirs() }
            val bmp = screen()
            FileOutputStream(File(dir, name)).use { bmp.compress(Bitmap.CompressFormat.PNG, 100, it) }
        }.onFailure { println("[shot] $name 截图失败：$it") }
    }

    @Test
    fun keepButtonIsFilledWithPrimaryColor() {
        renderButtons("keep")
        saveShot("keep-primary.png")
        val ratio = primaryRatio()
        println("[fill] keep=$ratio")
        rule.onNodeWithText("保留").assertExists()
        // 0.1.58 起文案从「保留本机文件」缩到「保留」，按钮变窄、填充像素跟着少了一半，
        // 阈值从 0.01 放到 0.003（纯文字按钮那边实测 < 0.001，仍然分得开）。
        assertTrue("主按钮应当有填充底色，实测主色占比 $ratio", ratio > 0.003f)
    }

    @Test
    fun deleteButtonHasNoFilledBackground() {
        renderButtons("remove")
        saveShot("remove-secondary.png")
        val ratio = primaryRatio()
        println("[fill] remove=$ratio")
        rule.onNodeWithText("删除").assertExists()
        assertTrue("次要按钮不该有填充底色，实测主色占比 $ratio", ratio < 0.001f)
    }

    @Test
    fun dialogKeepsWordingAndBothActions() {
        rule.setContent {
            GetMediaTheme(darkTheme = false) {
                CloudRemovedDialog(ask = ask, onKeep = {}, onRemove = {})
            }
        }
        rule.onNodeWithText("云端已移除 3 项").assertExists()
        rule.onNodeWithText("这些条目已在网页端删除", substring = true).assertExists()
        rule.onNodeWithText("这次小棉袄要挨打了", substring = true).assertExists()
        rule.onNodeWithText("本机独有", substring = true).assertExists()
        rule.onNodeWithText("保留").assertExists()
        rule.onNodeWithText("删除").assertExists()
    }

    @Test
    fun clickingEachButtonCallsItsOwnCallback() {
        val kept = mutableListOf<String>()
        val removed = mutableListOf<String>()
        rule.setContent {
            GetMediaTheme(darkTheme = false) {
                CloudRemovedDialog(
                    ask = ask,
                    onKeep = { kept += "keep" },
                    onRemove = { removed += "remove" },
                )
            }
        }

        rule.onNodeWithText("保留").performClick()
        assertEquals(listOf("keep"), kept)
        assertTrue("点主按钮不该触发删除", removed.isEmpty())

        rule.onNodeWithText("删除").performClick()
        assertTrue(removed.isEmpty())
        rule.onNodeWithText("取消").performClick()
        rule.onNodeWithText("删除").performClick()
        rule.onNodeWithText("永久删除").performClick()
        assertEquals(listOf("remove"), removed)
        assertEquals(1, kept.size)
    }
}
