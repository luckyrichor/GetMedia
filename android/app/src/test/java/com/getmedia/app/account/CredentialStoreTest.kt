package com.getmedia.app.account

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

/**
 * 记住的账号（0.1.55）：登录名、可选的密码、前缀筛选、容量上限、坏文件不崩。
 *
 * 跑在 Robolectric 上：真实密钥在 Android Keystore 里，JVM 造不出来（同 `SessionStore`），
 * 所以这里换一个"原样返回"的 [CredentialStore.Codec]，测的是**存什么、怎么取**，
 * 不是加解密本身（那部分与 `SessionStore` 是同一套代码，已在真机上跑过）。
 */
@RunWith(AndroidJUnit4::class)
class CredentialStoreTest {

    private val context: Context = ApplicationProvider.getApplicationContext()

    private object Plain : CredentialStore.Codec {
        override fun encrypt(plain: ByteArray): ByteArray = plain
        override fun decrypt(sealed: ByteArray): ByteArray = sealed
    }

    private val file get() = File(context.filesDir, "saved-accounts.enc")

    @Before
    fun setUp() {
        CredentialStore.resetForTest()
        CredentialStore.setCodecForTest(Plain)
        CredentialStore.initialize(context)
    }

    @After
    fun tearDown() {
        CredentialStore.resetForTest()
    }

    /** 重启 App：重新 initialize，从文件里读回来。 */
    private fun restart() {
        CredentialStore.initialize(context)
    }

    @Test
    fun loginNameAndPasswordSurviveARestart() {
        CredentialStore.remember("luckyrichor", "pw-123456", keepPassword = true)
        restart()

        val one = CredentialStore.accounts.value.single()
        assertEquals("luckyrichor", one.loginName)
        assertEquals("勾了「记住密码」才存密码", "pw-123456", one.password)
    }

    @Test
    fun uncheckingRememberPasswordDropsTheOldOne() {
        CredentialStore.remember("luckyrichor", "old-pw", keepPassword = true)

        CredentialStore.remember("luckyrichor", "new-pw", keepPassword = false)
        restart()

        val one = CredentialStore.accounts.value.single()
        assertEquals("登录名还在（下拉还要用）", "luckyrichor", one.loginName)
        assertNull("取消勾选 = 别再替我记密码", one.password)
    }

    @Test
    fun newestFirst() {
        CredentialStore.remember("owner1", "p1", keepPassword = true)
        Thread.sleep(2)
        CredentialStore.remember("luckyrichor", "p2", keepPassword = true)

        assertEquals(listOf("luckyrichor", "owner1"), CredentialStore.accounts.value.map { it.loginName })
        restart()
        assertEquals("顺序也要能从文件里还原", listOf("luckyrichor", "owner1"), CredentialStore.accounts.value.map { it.loginName })
    }

    @Test
    fun sameNameDifferentCaseIsOneEntry() {
        CredentialStore.remember("Luckyrichor", "p1", keepPassword = true)
        CredentialStore.remember("luckyrichor", "p2", keepPassword = true)

        assertEquals("登录名不区分大小写，不能出现两条", 1, CredentialStore.accounts.value.size)
        assertEquals("以后写的那次为准", "p2", CredentialStore.accounts.value.single().password)
    }

    @Test
    fun prefixFilterIgnoresCase() {
        CredentialStore.remember("luckyrichor", "p1", keepPassword = true)
        CredentialStore.remember("owner1", "p2", keepPassword = true)

        assertEquals(listOf("luckyrichor"), CredentialStore.matches("LUCK").map { it.loginName })
        assertEquals(listOf("owner1"), CredentialStore.matches("ow").map { it.loginName })
        assertEquals("空输入给全部", 2, CredentialStore.matches("").size)
        assertTrue("中间匹配不算（前缀才填得快）", CredentialStore.matches("rich").isEmpty())
        assertEquals("前后空格不该影响", 1, CredentialStore.matches("  luck ").size)
    }

    @Test
    fun forgettingOnlyThePasswordKeepsTheName() {
        CredentialStore.remember("luckyrichor", "p1", keepPassword = true)

        CredentialStore.forgetPassword("luckyrichor")

        assertEquals("luckyrichor", CredentialStore.accounts.value.single().loginName)
        assertNull(CredentialStore.accounts.value.single().password)
        assertNull(CredentialStore.passwordOf("luckyrichor"))
    }

    @Test
    fun forgettingTheAccountRemovesIt() {
        CredentialStore.remember("luckyrichor", "p1", keepPassword = true)
        CredentialStore.remember("owner1", "p2", keepPassword = true)

        CredentialStore.forget("LUCKYRICHOR")

        assertEquals(listOf("owner1"), CredentialStore.accounts.value.map { it.loginName })
        restart()
        assertEquals("文件里也要真的没了", listOf("owner1"), CredentialStore.accounts.value.map { it.loginName })
    }

    @Test
    fun changingThePasswordUpdatesTheRememberedOne() {
        CredentialStore.remember("luckyrichor", "old-pw", keepPassword = true)

        CredentialStore.updatePassword("luckyrichor", "new-pw")

        assertEquals("new-pw", CredentialStore.passwordOf("luckyrichor"))
        restart()
        assertEquals("否则下拉一填就是个错密码", "new-pw", CredentialStore.passwordOf("luckyrichor"))
    }

    @Test
    fun keepsAtMostTenAndDropsTheOldest() {
        repeat(CredentialStore.MAX_ACCOUNTS + 2) { i ->
            CredentialStore.remember("user$i", "p$i", keepPassword = true)
            Thread.sleep(2)
        }

        val names = CredentialStore.accounts.value.map { it.loginName }
        assertEquals(CredentialStore.MAX_ACCOUNTS, names.size)
        assertTrue("最早的两条被挤掉", "user0" !in names && "user1" !in names)
        assertEquals("最新的排最前", "user${CredentialStore.MAX_ACCOUNTS + 1}", names.first())
    }

    /** 密钥被系统清掉 / 文件被写坏：当作什么都没记住，不能让登录页崩。 */
    @Test
    fun brokenFileMeansNothingRemembered() {
        file.writeBytes(byteArrayOf(1, 2, 3, 4, 5))

        CredentialStore.initialize(context)

        assertTrue(CredentialStore.accounts.value.isEmpty())
        // 还能继续正常用
        CredentialStore.remember("luckyrichor", "p1", keepPassword = true)
        assertEquals(1, CredentialStore.accounts.value.size)
    }
}
