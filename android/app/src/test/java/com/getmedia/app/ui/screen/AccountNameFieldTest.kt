package com.getmedia.app.ui.screen

import android.graphics.Bitmap
import android.graphics.Canvas
import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.getmedia.app.account.CredentialStore
import com.getmedia.app.ui.theme.GetMediaTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File
import java.io.FileOutputStream

/**
 * 登录名输入框的下拉（0.1.55）。
 *
 * 用户要的三件事，逐条钉住：点输入框列出记住的账号、打字按前缀筛、点一条自动填充。
 * 渲染真实组件（不注入假列表逻辑），所以 `CredentialStore.matches` 的筛选也一起被验到。
 */
@RunWith(AndroidJUnit4::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class AccountNameFieldTest {

    @get:Rule
    val rule = createAndroidComposeRule<ComponentActivity>()

    private val saved = listOf(
        CredentialStore.SavedAccount("luckyrichor", "pw-123456", 2_000),
        CredentialStore.SavedAccount("owner1", null, 1_000),
    )

    private fun render(onPick: (CredentialStore.SavedAccount) -> Unit = {}) {
        rule.setContent {
            GetMediaTheme {
                var value by remember { mutableStateOf("") }
                Column(Modifier.fillMaxSize().padding(16.dp)) {
                    AccountNameField(
                        value = value,
                        onChange = { value = it },
                        enabled = true,
                        saved = saved,
                        onPick = { onPick(it); value = it.loginName },
                    )
                    Text("页面其它内容")
                }
            }
        }
    }

    private fun field() = rule.onNode(hasSetTextAction())

    /** 留一张图，改版式时肉眼对比（不入库）。 */
    private fun saveShot(name: String) {
        runCatching {
            val dir = File("build/reports/account-shots").apply { mkdirs() }
            val view = rule.activity.window.decorView
            val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
            view.draw(Canvas(bitmap))
            FileOutputStream(File(dir, "$name.png")).use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
        }.onFailure { println("[shot] $name 截图失败：$it") }
    }

    @Test
    @Config(sdk = [33], qualifiers = "w360dp-h740dp-xhdpi")
    fun tappingTheFieldListsEveryRememberedAccount() {
        render()

        field().performClick()
        rule.waitForIdle()

        rule.onNodeWithText("luckyrichor").assertIsDisplayed()
        rule.onNodeWithText("owner1").assertIsDisplayed()
        rule.onNodeWithText("已存密码").assertIsDisplayed()
        saveShot("login-saved-accounts")
    }

    @Test
    @Config(sdk = [33], qualifiers = "w360dp-h740dp-xhdpi")
    fun typingFiltersByPrefix() {
        render()

        field().performClick()
        field().performTextInput("luck")
        rule.waitForIdle()

        rule.onNodeWithText("luckyrichor").assertIsDisplayed()
        rule.onAllNodesWithText("owner1").assertCountEquals(0)
    }

    @Test
    @Config(sdk = [33], qualifiers = "w360dp-h740dp-xhdpi")
    fun noPrefixMatchShowsNoMenu() {
        render()

        field().performClick()
        field().performTextInput("zzz")
        rule.waitForIdle()

        rule.onAllNodesWithText("luckyrichor").assertCountEquals(0)
        rule.onAllNodesWithText("owner1").assertCountEquals(0)
    }

    @Test
    @Config(sdk = [33], qualifiers = "w360dp-h740dp-xhdpi")
    fun pickingAnAccountFillsTheName() {
        var picked: CredentialStore.SavedAccount? = null
        render { picked = it }

        field().performClick()
        rule.waitForIdle()
        rule.onNodeWithText("luckyrichor").performClick()
        rule.waitForIdle()

        assertEquals("luckyrichor", picked?.loginName)
        assertEquals("密码也要一起带出来（由页面填进密码框）", "pw-123456", picked?.password)
        // 点完之后菜单要收起来，否则挡住下面的密码框
        rule.onAllNodesWithText("owner1").assertCountEquals(0)
    }

    /** 只记住登录名的那条：点它不该把密码框清空/覆盖（页面按 password == null 判断）。 */
    @Test
    @Config(sdk = [33], qualifiers = "w360dp-h740dp-xhdpi")
    fun nameOnlyAccountHasNoPassword() {
        var picked: CredentialStore.SavedAccount? = null
        render { picked = it }

        field().performClick()
        rule.waitForIdle()
        rule.onNodeWithText("owner1").performClick()
        rule.waitForIdle()

        assertEquals("owner1", picked?.loginName)
        assertNull(picked?.password)
    }
}
