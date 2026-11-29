package com.getmedia.app.ui.screen

import androidx.activity.ComponentActivity
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.getmedia.app.ui.theme.GetMediaTheme
import com.getmedia.app.update.UpdatePrompt
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * 「有新版本」弹窗的渲染回归：**只有两个按钮**——「更新」与「忽略」。
 *
 * 用户明确要求过：原来那三个（稍后 / 去下载 / 不再提示这个版本）里，
 * 「稍后」和「不再提示」的差别用户看不出来，只显得选项多。
 * 这条用例就是钉住"别再长出第三个按钮"。
 */
@RunWith(AndroidJUnit4::class)
@Config(sdk = [34])
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class UpdateDialogRenderTest {

    @get:Rule
    val compose = createAndroidComposeRule<ComponentActivity>()

    private fun prompt(mandatory: Boolean = false) = UpdatePrompt(
        version = "0.1.50",
        notes = "账号隔离：换账号后看不到上一个账号的条目。",
        apkUrl = "https://example.com/GetMedia-full-0.1.50.apk",
        sha256 = "0".repeat(64),
        mandatory = mandatory,
    )

    private fun show(prompt: UpdatePrompt, onDownload: () -> Unit = {}, onIgnore: () -> Unit = {}) {
        compose.setContent {
            GetMediaTheme {
                UpdateDialog(prompt = prompt, onDownload = onDownload, onIgnore = onIgnore)
            }
        }
    }

    @Test
    fun ordinaryUpdateOffersExactlyTwoChoices() {
        show(prompt())
        compose.onNodeWithText("更新").assertIsDisplayed()
        compose.onNodeWithText("忽略").assertIsDisplayed()
        // 旧的三个选项一个都不能回来
        compose.onAllNodesWithText("稍后").assertCountEquals(0)
        compose.onAllNodesWithText("去下载").assertCountEquals(0)
        compose.onAllNodesWithText("不再提示 0.1.50").assertCountEquals(0)
    }

    @Test
    fun ignoreIsTheOnlyWayOutAndItCallsBack() {
        var ignored = 0
        show(prompt(), onIgnore = { ignored++ })
        compose.onNodeWithText("忽略").performClick()
        assertEquals(1, ignored)
    }

    @Test
    fun updateButtonOpensTheDownload() {
        var downloads = 0
        show(prompt(), onDownload = { downloads++ })
        compose.onNodeWithText("更新").performClick()
        assertEquals(1, downloads)
    }

    @Test
    fun mandatoryUpdateHasNoWayToDismiss() {
        show(prompt(mandatory = true))
        compose.onNodeWithText("更新").assertIsDisplayed()
        compose.onAllNodesWithText("忽略").assertCountEquals(0)
        compose.onNodeWithText("这个版本需要更新后才能继续使用。").assertIsDisplayed()
    }
}
