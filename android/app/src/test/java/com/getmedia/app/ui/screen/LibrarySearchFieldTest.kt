package com.getmedia.app.ui.screen

import androidx.activity.ComponentActivity
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertHeightIsAtLeast
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsFocused
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.click
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.test.assertWidthIsAtLeast
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.unit.dp
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.getmedia.app.data.local.MediaKind
import com.getmedia.app.ui.theme.GetMediaTheme
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** 媒体库搜索框的清除按钮：只作用于 section == 0 的真实输入组件。 */
@RunWith(AndroidJUnit4::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class LibrarySearchFieldTest {

    @get:Rule
    val rule = createAndroidComposeRule<ComponentActivity>()

    private fun render(initialQuery: String = "") {
        rule.setContent {
            GetMediaTheme {
                var query by remember { mutableStateOf(initialQuery) }
                Row(
                    Modifier.fillMaxWidth().padding(12.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    LibrarySearchField(
                        query = query,
                        onQueryChange = { query = it },
                        kind = MediaKind.AUDIO,
                        modifier = Modifier.weight(1f),
                    )
                    Text("日期")
                }
            }
        }
    }

    private fun field() = rule.onNode(hasSetTextAction())
    private fun clearButton() = rule.onNodeWithContentDescription("清除搜索")

    @Test
    @Config(sdk = [33], qualifiers = "w360dp-h740dp-xhdpi")
    fun clearButtonShowsForQueryClearsItAndHides() {
        render()
        rule.onAllNodesWithContentDescription("清除搜索").assertCountEquals(0)

        field().performClick()
        field().performTextInput("夜航")
        clearButton().assertIsDisplayed()
        clearButton().assertWidthIsAtLeast(48.dp)
        clearButton().assertHeightIsAtLeast(48.dp)

        clearButton().performTouchInput { click() }
        field().assert(SemanticsMatcher.expectValue(SemanticsProperties.EditableText, AnnotatedString("")))
        rule.onAllNodesWithContentDescription("清除搜索").assertCountEquals(0)
    }

    @Test
    @Config(sdk = [33], qualifiers = "w360dp-h740dp-xhdpi")
    fun clearingQueryKeepsSearchFieldFocused() {
        render(initialQuery = "夜航")
        field().performClick()
        field().assertIsFocused()

        clearButton().performTouchInput { click() }

        field().assertIsFocused()
        field().assert(SemanticsMatcher.expectValue(SemanticsProperties.EditableText, AnnotatedString("")))
    }
}
