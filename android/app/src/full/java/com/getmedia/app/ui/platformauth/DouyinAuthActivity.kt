package com.getmedia.app.ui.platformauth

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.graphics.Color
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.WebChromeClient
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.Toast
import androidx.core.view.WindowCompat

/**
 * 抖音授权：把「在 App 内登录抖音」这件事做成一个只有网页的页面。
 *
 * 屏幕上**只有抖音自己的网页**，没有任何标题栏、提示文字或按钮——用户看到的和在浏览器里
 * 打开 douyin.com 完全一样。登录成功后这个页面自己关掉，把登录态交回「平台授权」页。
 *
 * 为什么非要在 App 里做（而不是服务端出码扫码）：
 * 1. 抖音的网页登录只有**桌面 UA** 能用。移动 UA 打开首页会被重定向到「下载 App」落地页，
 *    `/passport/web/login/` 直接返回「非法应用」（error_code 22），m.douyin.com 是 404。
 * 2. 扫码登录要 Argus 签名（X-Bogus / a_bogus），服务端算不出来；而 WebView 里跑的是
 *    抖音自己的 JS，签名自然是对的。
 * 3. 真机 WebView 不会触发无头浏览器那套 MFA（那是无头指纹带来的），用户用手机号 +
 *    验证码就能一次登进去。
 *
 * 几个必须保持的设置（改动前先想清楚，这些是踩出来的）：
 * - `userAgentString` 伪装桌面 Chrome：见上。
 * - `useWideViewPort = true` + `loadWithOverviewMode = false`：按 1:1 原尺寸渲染。
 *   打开 overview 会把 980px 宽的桌面页整体压进手机屏（约 0.42 倍），字小到看不清、
 *   登录按钮小到点不中；关掉之后字体正常，代价是要往右滑才看到右上角的登录按钮——
 *   而下面的脚本会直接把「登录」入口和登录面板滚到屏幕中间，所以不用用户自己找。
 * - `CookieManager.getCookie()` 能读到 httpOnly 的 `sessionid`：这是系统级 API，
 *   不受 `document.cookie` 限制，所以不需要让 JS 去读，也不需要 bookmarklet。
 *
 * 进入页面时会**先清掉抖音的旧 Cookie**：否则上次留下的过期 sessionid 会被当成
 * 「已登录」立刻交回服务器，存进去是一份死的凭据，批量提取照样失败。清掉之后语义也清楚：
 * 授权 = 现在登录一次。
 */
class DouyinAuthActivity : Activity() {

    companion object {
        /** 登录态的原始 Cookie 串（`k=v; k=v; …`）。只在这两个 Activity 之间传，不落盘。 */
        const val EXTRA_COOKIE = "com.getmedia.app.extra.DOUYIN_COOKIE"
        private const val HOME = "https://www.douyin.com/"
    }

    private lateinit var web: WebView
    private val ui = Handler(Looper.getMainLooper())
    private var watch: Runnable? = null
    private var finishing = false

    private val desktopUa =
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " +
            "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36"

    /** 把「登录」入口滚进视野：1:1 渲染下它在页面右上角，不滚过去用户根本看不见。 */
    private val scrollToLoginEntry = """
        (function(){
          if (window.__gmLoginEntry) return 'skip';
          var nodes = document.querySelectorAll('div,span,a,button');
          for (var i = 0; i < nodes.length; i++) {
            var e = nodes[i];
            if ((e.innerText || '').trim() === '登录' && e.getBoundingClientRect().width > 0) {
              e.scrollIntoView({block: 'center', inline: 'center'});
              window.__gmLoginEntry = 1;
              return 'ok';
            }
          }
          return 'none';
        })()
    """.trimIndent()

    /** 登录面板出现后把它滚到屏幕中间（面板是浮层，1:1 下容易落在视野外）。 */
    private val scrollToPanel = """
        (function(){
          if (window.__gmPanel) return 'skip';
          var p = document.querySelector(
            "#login-panel-new, [id^='login-full-panel'], [id^='login-panel']");
          if (p) { p.scrollIntoView({block: 'center', inline: 'center'}); window.__gmPanel = 1; return 'ok'; }
          return 'none';
        })()
    """.trimIndent()

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // 状态栏用白底黑字：网页本身是浅色的，深色状态栏会在顶上压一条黑边
        window.statusBarColor = Color.WHITE
        runCatching { WindowCompat.getInsetsController(window, window.decorView).isAppearanceLightStatusBars = true }

        web = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.databaseEnabled = true
            settings.userAgentString = desktopUa
            settings.useWideViewPort = true
            settings.loadWithOverviewMode = false
            settings.setSupportZoom(true)
            settings.builtInZoomControls = true
            settings.displayZoomControls = false
            settings.loadsImagesAutomatically = true
            webViewClient = object : WebViewClient() {
                override fun onPageFinished(view: WebView?, url: String?) {
                    super.onPageFinished(view, url)
                    view?.evaluateJavascript(scrollToLoginEntry, null)
                }

                // 所有 http(s) 都留在本页面里；`douyin://` 这类唤起 App 的链接直接忽略，
                // 免得点一下跳到抖音客户端，回来时这个页面已经不在了。
                override fun shouldOverrideUrlLoading(view: WebView?, url: String?): Boolean {
                    val u = url.orEmpty()
                    return !(u.startsWith("http://") || u.startsWith("https://"))
                }
            }
            webChromeClient = WebChromeClient()
        }
        CookieManager.getInstance().apply {
            setAcceptCookie(true)
            setAcceptThirdPartyCookies(web, true)
        }

        setContentView(FrameLayout(this).apply {
            setBackgroundColor(Color.WHITE)
            addView(web, ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        })
        // 先有 WebView 再动 Cookie：CookieManager 的存储是 WebView 提供者初始化的，
        // 提前调 getCookie 可能读到空、清了个寂寞，旧 sessionid 就留在那儿了。
        clearDouyinCookies()
        web.loadUrl(HOME)
        startWatching()
    }

    /**
     * 清掉抖音的登录态。只动 douyin.com 自己的 Cookie，不碰其它站点
     * （提取流程里还有别的 WebView，全清会影响它们）。
     */
    private fun clearDouyinCookies() {
        val cm = CookieManager.getInstance()
        for (url in listOf("https://www.douyin.com", "https://douyin.com")) {
            val raw = cm.getCookie(url).orEmpty()
            for (pair in raw.split(";")) {
                val key = pair.substringBefore('=', "").trim()
                if (key.isEmpty()) continue
                cm.setCookie(url, "$key=; Max-Age=0; Path=/")
                cm.setCookie(url, "$key=; Max-Age=0; Path=/; Domain=.douyin.com")
            }
        }
        cm.flush()
    }

    private fun startWatching() {
        val r = object : Runnable {
            override fun run() {
                if (!::web.isInitialized || finishing) return
                // 登录面板是后来才挂上去的，每次轮询都试着把它滚进视野（脚本自己有一次性标记）
                web.evaluateJavascript(scrollToPanel, null)
                if (looksLoggedIn()) {
                    onLoggedIn()
                    return
                }
                ui.postDelayed(this, 1200)
            }
        }
        watch = r
        ui.postDelayed(r, 1200)
    }

    /** 有 `sessionid` / `sessionid_ss` 才算登录：匿名访问只会拿到 ttwid、__ac_nonce 这些。 */
    private fun looksLoggedIn(): Boolean = readCookie().split(';').any { pair ->
        val key = pair.substringBefore('=', "").trim()
        val value = pair.substringAfter('=', "").trim()
        (key == "sessionid" || key == "sessionid_ss") && value.isNotEmpty()
    }

    private fun readCookie(): String =
        CookieManager.getInstance().getCookie("https://www.douyin.com").orEmpty()

    /**
     * 登录态刚种上时 Cookie 还在陆续写入（sessionid 之后还有 sid_guard、uid_tt 等），
     * 立刻读会拿到半截。等 800ms 再读一次，把完整的一份交回去。
     */
    private fun onLoggedIn() {
        if (finishing) return
        finishing = true
        watch?.let { ui.removeCallbacks(it) }
        ui.postDelayed({
            val cm = CookieManager.getInstance()
            cm.flush()
            val cookie = cm.getCookie("https://www.douyin.com").orEmpty()
            Toast.makeText(this, "抖音已登录，正在保存授权…", Toast.LENGTH_SHORT).show()
            setResult(RESULT_OK, Intent().putExtra(EXTRA_COOKIE, cookie))
            finish()
        }, 800)
    }

    override fun onBackPressed() {
        // 先按网页的历史回退，退到头才关页面：用户可能只是点进了某个视频页
        if (::web.isInitialized && web.canGoBack()) web.goBack() else super.onBackPressed()
    }

    override fun onPause() {
        if (::web.isInitialized) web.onPause()
        super.onPause()
    }

    override fun onResume() {
        super.onResume()
        if (::web.isInitialized) web.onResume()
    }

    override fun onDestroy() {
        watch?.let { ui.removeCallbacks(it) }
        if (::web.isInitialized) {
            CookieManager.getInstance().flush()
            web.destroy()
        }
        super.onDestroy()
    }
}
