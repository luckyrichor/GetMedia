package com.getmedia.app.data.localextract

import android.content.Context
import android.media.MediaCodec
import android.media.MediaExtractor
import android.media.MediaFormat
import android.media.MediaMetadataRetriever
import android.media.MediaMuxer
import com.getmedia.app.data.local.AccountScope
import com.getmedia.app.data.local.LocalIds
import com.getmedia.app.data.local.MediaKind
import com.getmedia.app.data.local.TrackEntity
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.File
import java.nio.ByteBuffer
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.concurrent.TimeUnit
import kotlin.random.Random

/** Public-link extraction on the phone. No GetMedia server is involved. */
class DirectExtractor(
    private val context: Context,
    /** 这次提取落在哪个账号的库里。默认取当前会话，测试里可以显式指定。 */
    private val account: String? = AccountScope.current(),
    private val report: suspend (String) -> Unit = {},
) {
    // 批量下载共用同一套访客凭证与连接池：每条都新建实例 = 每条都重新注册 ttwid，
    // 这是最容易被风控盯上的信号（"前 N 条成功、后面全 403" 就是这么来的）。
    // 这里只存 ttwid/msToken/buvid 这类访客值，不涉及任何登录凭据。
    private val cookies: MemoryCookies = sharedCookies
    private val client: OkHttpClient = sharedClient

    suspend fun extract(text: String, kind: MediaKind = MediaKind.AUDIO): TrackEntity =
        extractTo(text, kind, null)

    internal suspend fun extractTo(
        text: String, kind: MediaKind, destination: File?, verifyIdentity: Boolean = destination != null,
    ): TrackEntity = withContext(Dispatchers.IO) {
        report("开始解析分享内容")
        val link = resolve(text)
        report("已识别平台：${if (link.platform == "douyin") "抖音" else "B 站"}")
        val id = LocalIds.preferredId(
            com.getmedia.app.data.local.AppDatabase.get(context).trackDao(),
            account, link.platform, link.key, kind,
        )
        val video = kind == MediaKind.VIDEO
        val audioDir = destination?.parentFile ?: AccountScope.mediaDir(context, account, video)
        val dest = destination ?: File(audioDir, if (video) "$id.mp4" else "$id.audio")
        val media = when (link.platform) {
            "douyin" -> douyin(link, kind, verifyIdentity)
            else -> bilibili(link, kind, verifyIdentity)
        }
        report("已取得媒体信息，可尝试地址 ${media.urls.size} 个")
        // 从「拿到地址」到「真正发起下载」之间的间隔，是判断"地址被认出/已过期"还是
        // "地址本身被拒"的分水岭：间隔极短仍 403 → 地址形态或作品权限问题；
        // 间隔很久才 403 → 先怀疑时效。
        val mediaReadyAt = android.os.SystemClock.elapsedRealtime()
        val work = File.createTempFile("getmedia-", ".source", context.cacheDir)
        val output = File.createTempFile("getmedia-", if (video) ".mp4" else ".m4a", context.cacheDir)
        val staged = File(audioDir, dest.name + ".part")
        val sound = File.createTempFile("getmedia-", ".sound", context.cacheDir)
        try {
            download(media.urls, work, media.referer, mediaReadyAt)
            report("媒体下载完成：${work.length()} 字节")
            val format: String
            if (video) {
                if (media.audioUrls.isNotEmpty()) download(media.audioUrls, sound, media.referer, mediaReadyAt)
                VideoMuxer.remux(work, output, sound.takeIf { media.audioUrls.isNotEmpty() })
                format = "mp4"
                report("视频封装完成：$format")
            } else {
                format = audioOnly(work, output)
                report("音轨处理完成：$format")
            }
            val remuxed = output.length() > if (verifyIdentity) 0 else 1024
            val ready = if (video || remuxed) output else work
            check(!verifyIdentity || (ready.length() > 0 && (format != "m4a" || ready == output))) {
                "没有得到完整的媒体文件"
            }
            val hash = sha256(ready)
            // Replace only after the complete audio has been downloaded and validated.
            ready.copyTo(staged, overwrite = true)
            if (!staged.renameTo(dest)) {
                staged.delete()
                error(if (video) "无法保存视频" else "无法保存音频")
            }
            report("${if (video) "视频" else "音频"}文件已保存：${dest.length()} 字节")
            TrackEntity(
                id = id, platform = link.platform, videoId = link.key,
                title = media.title, uploader = media.uploader,
                durationSec = duration(dest), audioBytes = dest.length(),
                coverUrl = media.coverUrl,
                audioFormat = format,
                mediaType = kind.name,
                sourceUrl = link.url,
                audioSha256 = hash, localPath = dest.absolutePath,
                accountKey = account,
            )
        } finally {
            work.delete()
            output.delete()
            sound.delete()
            staged.delete()
        }
    }

    private data class Media(
        val title: String, val uploader: String?, val urls: List<String>,
        val referer: String, val audioUrls: List<String> = emptyList(),
        val coverUrl: String? = null,
    )

    private suspend fun resolve(text: String): DirectLink {
        val raw = DirectLinkParser.find(text)
        val rawHost = raw.toHttpUrlOrNull()?.host ?: error("分享链接无效")
        val isShort = rawHost in setOf("b23.tv", "bili2233.cn", "v.douyin.com", "v.iesdouyin.com")
        report("分享地址域名：$rawHost")
        val url = if (isShort) client.newCall(Request.Builder().url(raw)
            .header("User-Agent", BROWSER_UA).get().build()).execute().use {
            report("短链展开：HTTP ${it.code}，最终域名 ${it.request.url.host}")
            if (!it.isSuccessful) throw PlatformHttpException("短链展开", it.code)
            it.request.url.toString()
        } else raw
        return DirectLinkParser.parse(url)
    }

    private suspend fun douyin(link: DirectLink, kind: MediaKind, verifyIdentity: Boolean): Media {
        val shareItem = fetchSharePageItem(link)
        if (shareItem != null) {
            report("公开分享页：取得目标作品数据")
            val media = douyinMedia(shareItem, link, "https://www.iesdouyin.com/", kind)
            // 分享页 SSR 是**精简**数据，个别作品的 `play_addr.url_list` 只留一条
            // （「可能」那条就是：视频候选 1 个）。一条被拒就整条失败，没有 B 计划。
            // 少于 2 个候选时进浏览器补一次：页面里由抖音自己的 JS 算签名，能拿到完整
            // detail（多档码率 + 多个 CDN 域名），通常能多出几条不同节点的地址。
            if (media.urls.size >= MIN_CANDIDATES) return media
            report("候选只有 ${media.urls.size} 个，进浏览器补候选")
            val extra = browserDetailMedia(link, kind)
            if (extra == null) {
                report("补候选：没拿到更多地址，按原来的 ${media.urls.size} 个继续")
                return media
            }
            val merged = (media.urls + extra.urls).distinct()
            report("补候选：${media.urls.size} → ${merged.size} 个")
            return media.copy(urls = merged)
        }
        report("公开分享页：未取得作品数据，尝试作品详情接口")
        val ua = BROWSER_UA
        // The home page can be blocked even when the detail API is available.
        try {
            get("https://www.douyin.com/", ua = ua, stage = "抖音首页")
            report("抖音首页：请求成功")
        } catch (e: Exception) {
            report("抖音首页：${failureKind(e)}（继续尝试）")
        }
        refreshGuestTicket(ua)
        val url = douyinDetailApiUrl(link.videoId)
        report("实际请求：${RequestDigest.of(url)}")
        var response: JSONObject? = null
        var directError: Exception? = null
        for (attempt in 0..1) {
            try {
                val json = get(url, ua = ua, referer = link.url, stage = "抖音作品详情")
                report("作品详情直连：请求成功，响应 ${json.length} 字符")
                response = JSONObject(json)
                break
            } catch (e: Exception) {
                directError = e
                report("作品详情直连：${failureKind(e)}")
                val retryable = (e is PlatformHttpException && e.code == 403) || e is org.json.JSONException
                if (!retryable) throw e
                if (attempt == 0) {
                    // 403 多是访客身份被渐进限流：先退避、换一张访客凭证再试一次，
                    // 比立刻进 WebView 更有效（WebView 同样在被限流的出口上 403）。
                    val wait = 1_500L + Random.nextLong(0, 1_200)
                    report("作品详情直连：退避 ${wait}ms 后重试一次")
                    delay(wait)
                    refreshGuestTicket(ua, force = true)
                    continue
                }
            }
        }
        val direct = response ?: run {
            val e = directError ?: IllegalStateException("抖音作品详情请求失败")
            val browserCookies = cookies.loadForRequest("https://www.douyin.com/".toHttpUrlOrNull()!!)
            val credentialHint = if (browserCookies.none { it.name == "ttwid" }) "；未取得抖音访客凭证" else ""
            report("浏览器重试：开始，ttwid ${if (browserCookies.any { it.name == "ttwid" }) "有" else "无"}")
            val browser = runCatching {
                DouyinBrowserDetail.fetch(context, link.videoId, url, ua, browserCookies, report)
            }
            if (browser.isSuccess) browser.getOrThrow() else {
                report("浏览器重试：${failureKind(browser.exceptionOrNull()!!)}")
                error("抖音作品详情请求失败（${e.message}$credentialHint），浏览器重试也失败：${browser.exceptionOrNull()?.message}")
            }
        }
        report("作品详情内容：status_code=${direct.optInt("status_code", -1)}，作品数据${if (direct.optJSONObject("aweme_detail") == null) "缺失" else "存在"}")
        val detail = direct.optJSONObject("aweme_detail")
            ?: error("抖音没有返回作品信息；可能需要登录，或该作品不可见")
        if (verifyIdentity) require(detail.optString("aweme_id") == link.videoId) { "抖音返回的作品编号不符" }
        return douyinMedia(detail, link, "https://www.douyin.com/", kind)
    }

    /** 作品详情接口的地址。两个调用点（直连与浏览器补候选）必须用同一条，否则会拿到两份不同的数据。 */
    private fun douyinDetailApiUrl(videoId: String): String =
        "https://www.douyin.com/aweme/v1/web/aweme/detail/?device_platform=webapp&aid=6383" +
            "&channel=channel_pc_web&pc_client_type=1&version_code=170400&version_name=17.4.0" +
            "&cookie_enabled=true&platform=PC&downlink=10&aweme_id=$videoId"

    /**
     * 只在浏览器里要一次作品详情，解析成候选地址。
     *
     * 用在「分享页给的候选太少」的时候（见 [MIN_CANDIDATES]）：分享页 SSR 是精简数据，
     * 个别作品只留一条播放地址；而作品页里的请求由抖音自己的 JS 算签名（`a_bogus`），
     * 拿得到完整 detail——多档码率、多个 CDN 域名，正好补上缺的那几条退路。
     *
     * **失败返回 null，绝不抛**：补候选是尽力而为，不能把一个原本能成的提取拖成失败。
     */
    private suspend fun browserDetailMedia(link: DirectLink, kind: MediaKind): Media? {
        val ua = BROWSER_UA
        // 浏览器里那条请求同样要访客身份；分享页已经写过一次，这里只补缺的。
        if (!cookies.has("ttwid")) refreshGuestTicket(ua)
        val browserCookies = cookies.loadForRequest("https://www.douyin.com/".toHttpUrlOrNull()!!)
        report("浏览器补候选：开始，ttwid ${if (browserCookies.any { it.name == "ttwid" }) "有" else "无"}")
        val detail = runCatching {
            DouyinBrowserDetail.fetch(context, link.videoId, douyinDetailApiUrl(link.videoId), ua, browserCookies, report)
        }.onFailure {
            report("浏览器补候选：${failureKind(it)}")
        }.getOrNull() ?: return null
        val aweme = detail.optJSONObject("aweme_detail") ?: run {
            report("浏览器补候选：响应里没有作品数据")
            return null
        }
        return runCatching { douyinMedia(aweme, link, "https://www.douyin.com/", kind) }
            .onFailure { report("浏览器补候选：解析失败（${it.message}）") }
            .getOrNull()
    }

    /**
     * 注册访客 ttwid，并顺手换一枚 msToken。
     *
     * 会写进**共享** Cookie 罐：批量下载时后续条目直接复用，不必每条都重新注册一次新访客——
     * 高频注册新访客是抖音风控最先盯上的行为。失败不抛错，交给调用方继续尝试。
     *
     * @param force 仅在收到 403、需要换一张凭证时传 true；平时已有 ttwid 就直接复用。
     */
    private suspend fun refreshGuestTicket(ua: String, force: Boolean = false) {
        if (!force && cookies.has("ttwid")) return
        val token = ByteArray(81).also(SecureRandom()::nextBytes)
        val msToken = java.util.Base64.getUrlEncoder().withoutPadding().encodeToString(token)
        cookies.put("www.douyin.com", "msToken", msToken)
        val body = """{"region":"cn","aid":1768,"needFid":false,"service":"www.ixigua.com","migrate_info":{"ticket":"","source":"node"},"cbUrlProtocol":"https","union":true}"""
        try {
            val request = Request.Builder().url("https://ttwid.bytedance.com/ttwid/union/register/")
                .header("User-Agent", ua).post(body.toRequestBody("application/json".toMediaType())).build()
            client.newCall(request).execute().use { response ->
                Cookie.parseAll(response.request.url, response.headers)
                    .firstOrNull { it.name == "ttwid" }?.let { cookies.put("www.douyin.com", "ttwid", it.value) }
                report("访客凭证：HTTP ${response.code}，ttwid ${if (cookies.has("ttwid")) "已取得" else "未取得"}")
            }
        } catch (e: Exception) {
            report("访客凭证：${failureKind(e)}（继续尝试）")
        }
    }

    private suspend fun fetchSharePageItem(link: DirectLink): JSONObject? {
        val url = "https://www.iesdouyin.com/share/video/${link.videoId}/"
        report("实际请求：${RequestDigest.of(url)}")
        repeat(5) { attempt ->
            try {
                val request = Request.Builder().url(url)
                    .header("User-Agent", MOBILE_UA)
                    .header("Accept", "text/html,application/xhtml+xml")
                    .header("Accept-Language", "zh-CN,zh;q=0.9")
                    .build()
                val item = client.newCall(request).execute().use { response ->
                    val html = response.body?.string().orEmpty()
                    val found = if (response.isSuccessful) DouyinSharePageParser.findItem(html, link.videoId) else null
                    report("公开分享页 ${attempt + 1}/5：HTTP ${response.code}，访客 Cookie ${if (cookies.has("ttwid")) "有" else "无"}，作品数据${if (found == null) "无" else "有"}")
                    found
                }
                if (item != null) return item
            } catch (e: Exception) {
                report("公开分享页 ${attempt + 1}/5：${failureKind(e)}")
            }
            if (attempt < 4) delay(300)
        }
        return null
    }

    private suspend fun douyinMedia(detail: JSONObject, link: DirectLink, referer: String, kind: MediaKind): Media {
        val video = detail.optJSONObject("video")
        if (kind == MediaKind.VIDEO) {
            val picked = VideoSources.douyin(detail)
            report("视频候选：${picked.size} 个；保留完整画面和声音")
            val vTitle = detail.optString("desc").take(60).ifBlank { "抖音 ${link.videoId}" }
            val vCover = video?.optJSONObject("cover")?.optJSONArray("url_list")?.optString(0)?.takeIf(String::isNotBlank)
                ?: video?.optJSONObject("origin_cover")?.optJSONArray("url_list")?.optString(0)?.takeIf(String::isNotBlank)
            return Media(vTitle, detail.optJSONObject("author")?.optString("nickname"),
                picked.distinct(), referer, coverUrl = vCover)
        }
        val music = detail.optJSONObject("music")
        val videoSeconds = detail.optDouble("duration", 0.0) / 1000.0
        val musicSeconds = music?.optDouble("duration", 0.0) ?: 0.0
        val musicUrls = (urls(music?.optJSONObject("play_url")) + douyinNoteAudioUrls(detail)).distinct()
        val videoUrls = listOf("play_addr_h264", "play_addr_265", "play_addr", "download_addr")
            .flatMap { urls(video?.optJSONObject(it)) } +
            (video?.optJSONArray("bit_rate")?.let { arr ->
                (0 until arr.length()).flatMap { urls(arr.optJSONObject(it)?.optJSONObject("play_addr")) }
            } ?: emptyList())
        val useMusic = musicUrls.isNotEmpty() && (videoSeconds <= 0 || musicSeconds <= 0 ||
            musicSeconds >= videoSeconds * 0.9 || videoUrls.isEmpty())
        val selected = if (useMusic) musicUrls else videoUrls.ifEmpty { musicUrls }
        report("媒体候选：音乐 ${musicUrls.size} 个，视频 ${videoUrls.size} 个；使用${if (useMusic) "音乐" else "视频音轨"}")
        // 候选域名分布：手机端拿到 `douyinstatic.com/obj/ies-music/`（原声静态对象）与
        // `douyinvod.com`（正片 CDN）是两条完全不同的取流路径，失败时要一眼看出走的哪条。
        val families = selected.mapNotNull { it.toHttpUrlOrNull()?.host }
            .groupingBy { it }.eachCount()
            .entries.sortedByDescending { it.value }
            .joinToString("，") { "${it.key}×${it.value}" }
        report("候选域名：$families")
        require(selected.isNotEmpty()) { "抖音没有返回可下载地址" }
        val title = music?.optString("title")?.takeIf(String::isNotBlank)
            ?: detail.optString("desc").take(60).ifBlank { "抖音 ${link.videoId}" }
        val cover = video?.optJSONObject("cover")?.optJSONArray("url_list")?.optString(0)?.takeIf(String::isNotBlank)
            ?: video?.optJSONObject("origin_cover")?.optJSONArray("url_list")?.optString(0)?.takeIf(String::isNotBlank)
        return Media(title, detail.optJSONObject("author")?.optString("nickname"),
            selected.distinct(), referer, coverUrl = cover)
    }

    private suspend fun bilibili(link: DirectLink, kind: MediaKind, verifyIdentity: Boolean): Media {
        report(if (kind == MediaKind.VIDEO) "B 站：开始请求作品、画面与声音信息" else "B 站：开始请求作品与音轨信息")
        withOptionalBilibiliWarmup(
            warmup = { get("https://www.bilibili.com/", ua = BROWSER_UA, stage = "B 站首页预热"); report("B 站首页预热：成功") },
            onFailure = { report("B 站首页预热：${failureKind(it)}，继续请求作品接口") },
            required = {},
        )
        report("B 站：访客凭证 ${if (refreshBiliCredentials(link.url)) "已取得" else "未取得"}")
        val param = if (link.videoId.startsWith("av", true)) "aid=${link.videoId.drop(2)}" else "bvid=${link.videoId}"
        val view = JSONObject(biliGet("https://api.bilibili.com/x/web-interface/view?$param", "B 站作品信息", link.url))
        report("B 站作品信息：HTTP 200")
        require(view.optInt("code") == 0) { "B 站作品不可访问：${view.optString("message")}" }
        val item = view.getJSONObject("data")
        if (verifyIdentity) {
            val confirmed = if (link.videoId.startsWith("av", true)) "av${item.optString("aid")}" else item.optString("bvid")
            require(confirmed == link.videoId) { "B 站返回的作品编号不符" }
        }
        val pages = item.optJSONArray("pages")
        require(link.page == 1 || (pages != null && link.page <= pages.length())) { "作品没有 P${link.page}" }
        val partInfo = pages?.optJSONObject(link.page - 1)
        if (verifyIdentity && (partInfo != null || link.page > 1)) {
            require(partInfo?.optInt("page") == link.page && partInfo.optLong("cid") > 0) { "B 站返回的分 P 与请求不符" }
        }
        val cid = partInfo?.optLong("cid")?.takeIf { it > 0 } ?: item.optLong("cid")
        require(cid > 0) { "B 站没有返回视频分 P 编号" }
        val nav = JSONObject(biliGet("https://api.bilibili.com/x/web-interface/nav", "B 站播放签名", link.url))
        val wbi = nav.getJSONObject("data").getJSONObject("wbi_img")
        val key = mixinKey(wbi.getString("img_url"), wbi.getString("sub_url"))
        val params = sortedMapOf(
            "bvid" to item.optString("bvid", link.videoId), "cid" to cid.toString(),
            "fnval" to "4048", "fnver" to "0", "fourk" to "1", "platform" to "pc",
            "wts" to (System.currentTimeMillis() / 1000).toString(),
        )
        val query = params.entries.joinToString("&") { "${it.key}=${it.value}" }
        val signature = MessageDigest.getInstance("MD5").digest((query + key).toByteArray())
            .joinToString("") { "%02x".format(it) }
        val playUrl = "https://api.bilibili.com/x/player/wbi/playurl?$query&w_rid=$signature"
        val play = try {
            JSONObject(biliGet(playUrl, "B 站播放地址", link.url))
        } catch (error: PlatformHttpException) {
            if (!shouldUseBilibiliBrowser(error.code)) throw error
            report("B 站播放地址：HTTP 412，尝试浏览器请求同一播放信息")
            BilibiliBrowserAudio.fetch(context, link.url, playUrl, BROWSER_UA, report)
        }
        require(play.optInt("code") == 0) { "B 站没有返回播放地址：${play.optString("message")}" }
        val dash = play.getJSONObject("data").getJSONObject("dash")
        val selected: List<String>
        var audioUrls: List<String> = emptyList()
        if (kind == MediaKind.VIDEO) {
            val streams = VideoSources.bilibili(dash)
            selected = streams.video
            audioUrls = streams.audio
            report("B 站：画面 ${selected.size} 个地址，声音 ${audioUrls.size} 个地址")
        } else {
            val audio = dash.getJSONArray("audio")
            val track = (0 until audio.length()).map { audio.getJSONObject(it) }
                .maxByOrNull { it.optLong("bandwidth") } ?: error("B 站没有可用音轨")
            selected = listOfNotNull(track.optString("baseUrl").takeIf(String::isNotBlank)) +
                strings(track.optJSONArray("backupUrl"))
            report("B 站音轨：取得 ${selected.size} 个候选地址")
        }
        val part = pages?.optJSONObject(link.page - 1)?.optString("part").orEmpty()
        val title = item.optString("title").ifBlank { "B 站 ${link.videoId}" } +
            if (link.page > 1) " - P${link.page} $part" else ""
        // 封面可能是协议相对或 http 地址，统一转 https 以便直接加载。
        val cover = item.optString("pic").takeIf(String::isNotBlank)?.let {
            when {
                it.startsWith("//") -> "https:$it"
                it.startsWith("http://") -> "https://" + it.removePrefix("http://")
                else -> it
            }
        }
        return Media(title, item.optJSONObject("owner")?.optString("name"), selected,
            "https://www.bilibili.com/", audioUrls, cover)
    }

    /**
     * 取 buvid3/buvid4 写进 Cookie。缺这两个值时 api.bilibili.com 极易返回 412，
     * 而 spi 接口本身几乎不会被拦，所以它是 B 站链路最可靠的起点。
     */
    private fun refreshBiliCredentials(referer: String?): Boolean {
        val body = runCatching {
            get(
                "https://api.bilibili.com/x/frontend/finger/spi",
                referer = referer, origin = "https://www.bilibili.com", stage = "B 站访客凭证",
            )
        }.getOrNull() ?: return cookies.has("buvid3")
        val data = runCatching { JSONObject(body).optJSONObject("data") }.getOrNull() ?: return cookies.has("buvid3")
        val buvid3 = data.optString("b_3").takeIf(String::isNotBlank)
        val buvid4 = data.optString("b_4").takeIf(String::isNotBlank)
        listOf("api.bilibili.com", "www.bilibili.com").forEach { host ->
            buvid3?.let { cookies.put(host, "buvid3", it) }
            buvid4?.let { cookies.put(host, "buvid4", it) }
        }
        return cookies.has("buvid3")
    }

    /** B 站接口对凭证敏感，412 时刷新一次访客凭证再重试，避免一次风控就整条链路失败。 */
    private suspend fun biliGet(url: String, stage: String, referer: String): String = try {
        get(url, referer = referer, origin = "https://www.bilibili.com", stage = stage)
    } catch (e: PlatformHttpException) {
        if (e.code != 412) throw e
        report("$stage：HTTP 412，刷新访客凭证后重试")
        delay(500)
        refreshBiliCredentials(referer)
        get(url, referer = referer, origin = "https://www.bilibili.com", stage = stage)
    }

    private fun get(
        url: String, ua: String = BROWSER_UA, referer: String? = null, origin: String? = null,
        stage: String = "平台",
    ): String {
        val builder = Request.Builder().url(url).header("User-Agent", ua)
            .header("Accept", "application/json, text/plain, */*")
            .header("Accept-Language", ACCEPT_LANGUAGE)
        if (referer != null) builder.header("Referer", referer)
        if (origin != null) {
            builder.header("Origin", origin)
                .header("Sec-Fetch-Site", "same-site")
                .header("Sec-Fetch-Mode", "cors")
                .header("Sec-Fetch-Dest", "empty")
        }
        client.newCall(builder.build()).execute().use { response ->
            if (!response.isSuccessful) throw PlatformHttpException(stage, response.code)
            return response.body?.string() ?: error("平台返回空内容")
        }
    }

    private class PlatformHttpException(stage: String, val code: Int) :
        IllegalStateException("$stage 请求失败：HTTP $code")

    private suspend fun download(urls: List<String>, dest: File, referer: String, since: Long = 0L) {
        var last: Exception? = null
        for ((index, url) in urls.withIndex()) {
            // 每条候选地址在**第一次请求前**记一次"实际请求的是什么形态"：只留域名、路径与
            // 参数名，不带签名与参数值。抖音失败时"请求的是 playwm 还是 play、带的是
            // video_id 还是 item_id"就是定性证据，而这些值本身不能进诊断档案。
            report("实际请求 ${index + 1}/${urls.size}：${RequestDigest.of(url)}")
            if (since > 0) {
                report("地址到手到发起请求：${android.os.SystemClock.elapsedRealtime() - since}ms")
            }
            // CDN 常常在响应头之后直接 RST，Android 上表现为 "Software caused connection abort"。
            // 换一条连接重来通常立刻就好，所以每个地址先自留两次重试，全部用完再换下一个地址。
            for (attempt in 0..2) {
                var received = 0L
                try {
                    val request = Request.Builder().url(url).header("User-Agent", BROWSER_UA)
                        .header("Referer", referer)
                        .header("Accept-Encoding", "identity")
                        .header("Connection", "close")
                        .build()
                    client.newCall(request).execute().use { response ->
                        // 上面那行记的是**跳转前**的地址（playwm/play 这类跳转端点）；
                        // 真正回 403 的可能是跳转后的 CDN，所以这里再记一次落地地址与状态码，
                        // 加上少量响应头——抖音业务层会带 X-Tt-Logid，CDN 拦截则带 Server/Via。
                        report(
                            "媒体下载 ${index + 1}/${urls.size}${if (attempt == 0) "" else " 第 ${attempt + 1} 次"}：" +
                                "HTTP ${response.code}，落地 ${RequestDigest.of(response.request.url.toString())}，" +
                                "跳转 ${response.priorResponseCount()} 次，${responseFacts(response)}",
                        )
                        // 光有域名与状态码还差最后一步：403 是**抖音业务层**给的还是**CDN 边缘**给的。
                        // 业务层回 JSON（status_code/status_msg），CDN 回自己的错误页，两者一看就分得开。
                        if (!response.isSuccessful) report("失败响应体：${failureBodyHint(response)}")
                        require(response.isSuccessful) { "下载失败：HTTP ${response.code}" }
                        dest.outputStream().use { out ->
                            val body = response.body ?: error("下载内容为空")
                            val input = body.byteStream()
                            val buffer = ByteArray(64 * 1024)
                            while (true) {
                                val count = input.read(buffer)
                                if (count < 0) break
                                out.write(buffer, 0, count)
                                received += count
                            }
                        }
                    }
                    require(dest.length() > 1024) { "下载内容过小" }
                    if (attempt > 0) report("媒体下载 ${index + 1}/${urls.size}：重试成功，${dest.length()} 字节")
                    return
                } catch (cancelled: kotlinx.coroutines.CancellationException) {
                    throw cancelled
                } catch (e: Exception) {
                    last = e
                    report("媒体下载 ${index + 1}/${urls.size}：${hostOf(url)} ${failureKind(e)}（已收 $received 字节）")
                    dest.delete()
                    if (attempt == 2 || e !is java.io.IOException) break
                    delay(400L * (attempt + 1))
                }
            }
        }
        throw IllegalStateException("所有下载地址均失败：${describeFailure(last)}", last)
    }

    /** 给用户看的中文原因；原始异常类型和 message 已由失败报告带到服务器。 */
    private fun describeFailure(error: Throwable?): String = when (error) {
        null -> "未知错误"
        is java.net.SocketTimeoutException -> "下载超时"
        is java.net.SocketException -> "网络连接被中断"
        is java.io.EOFException -> "下载中断"
        is java.io.IOException -> "网络读写失败（${error.javaClass.simpleName}）"
        else -> error.message ?: error.javaClass.simpleName
    }

    /**
     * 这条媒体里是否带画面。
     *
     * 服务器兜底回来的是整段 mp4 时，用它判断要不要在手机上抽出纯音轨。
     * 取不到就按"没有画面"处理：宁可不抽，也不要把一份好文件判成"需要重做"。
     */
    internal fun hasVideoTrack(source: File): Boolean = runCatching {
        val extractor = MediaExtractor()
        try {
            extractor.setDataSource(source.absolutePath)
            (0 until extractor.trackCount).any {
                extractor.getTrackFormat(it).getString(MediaFormat.KEY_MIME)?.startsWith("video/") == true
            }
        } finally { extractor.release() }
    }.getOrDefault(false)

    /** Remux AAC without re-encoding; preserve non-AAC audio-only sources. */
    internal fun audioOnly(source: File, output: File): String {
        val extractor = MediaExtractor()
        try {
            extractor.setDataSource(source.absolutePath)
            val audio = (0 until extractor.trackCount).firstOrNull {
                extractor.getTrackFormat(it).getString(MediaFormat.KEY_MIME)?.startsWith("audio/") == true
            } ?: error("文件中没有音轨")
            val hasVideo = (0 until extractor.trackCount).any {
                extractor.getTrackFormat(it).getString(MediaFormat.KEY_MIME)?.startsWith("video/") == true
            }
            val format = extractor.getTrackFormat(audio)
            val mime = format.getString(MediaFormat.KEY_MIME)
            if (!hasVideo && mime != MediaFormat.MIMETYPE_AUDIO_AAC) {
                return when (mime) {
                    MediaFormat.MIMETYPE_AUDIO_MPEG -> "mp3"
                    MediaFormat.MIMETYPE_AUDIO_FLAC -> "flac"
                    else -> "audio"
                }
            }
            require(mime == MediaFormat.MIMETYPE_AUDIO_AAC) {
                "手机暂不支持抽取此视频的音频编码"
            }
            extractor.selectTrack(audio)
            val delay = if (format.containsKey(MediaFormat.KEY_ENCODER_DELAY)) format.getInteger(MediaFormat.KEY_ENCODER_DELAY) else 0
            if (hasDeclaredAudioPreroll(extractor.sampleTime, delay)) {
                // Seek only when the source explicitly marks encoder priming; never drop a fixed number of AAC frames.
                extractor.seekTo(0, MediaExtractor.SEEK_TO_CLOSEST_SYNC)
                if (extractor.sampleTime >= 0) format.setInteger(MediaFormat.KEY_ENCODER_DELAY, 0)
            }
            val buffer = ByteBuffer.allocateDirect(2 * 1024 * 1024)
            require(extractor.readSampleData(buffer, 0) >= 0) { "音轨没有可读取的数据" }
            // Undeclared negative timestamps are retained, with a common offset to satisfy MediaMuxer.
            val timeOffset = if (extractor.sampleTime < 0) -extractor.sampleTime else 0L
            // 创建封装器前检查首帧，避免 stop() 的空文件错误覆盖明确的失败原因。
            muxerSampleFlags(extractor.sampleFlags)
            val muxer = MediaMuxer(output.absolutePath, MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4)
            var started = false
            try {
                val outTrack = muxer.addTrack(format)
                muxer.start()
                started = true
                val info = MediaCodec.BufferInfo()
                while (true) {
                    buffer.clear()
                    val size = extractor.readSampleData(buffer, 0)
                    if (size < 0) break
                    info.set(0, size, extractor.sampleTime + timeOffset, muxerSampleFlags(extractor.sampleFlags))
                    muxer.writeSampleData(outTrack, buffer, info)
                    extractor.advance()
                }
            } finally {
                if (started) muxer.stop()
                muxer.release()
            }
            require(output.length() > 1024) { "抽取音轨失败" }
            return "m4a"
        } finally { extractor.release() }
    }

    private fun duration(file: File): Double? = runCatching {
        val retriever = MediaMetadataRetriever()
        try {
            retriever.setDataSource(file.absolutePath)
            retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toDouble()?.div(1000)
        } finally { retriever.release() }
    }.getOrNull()

    private fun sha256(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(65536)
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                digest.update(buffer, 0, n)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }

    private fun urls(obj: JSONObject?): List<String> = strings(obj?.optJSONArray("url_list"))
    private fun failureKind(error: Throwable): String = when (error) {
        is PlatformHttpException -> "HTTP ${error.code}"
        else -> Regex("HTTP (\\d{3})").find(error.message.orEmpty())?.value
            ?: error.javaClass.simpleName
    }

    /** 只报域名：直链里带签名与时效参数，整条打进诊断档案既没用也不该外传。 */
    private fun hostOf(url: String): String = url.toHttpUrlOrNull()?.host ?: "未知域名"

    /**
     * 失败那次究竟是谁拒的：抖音业务层会在响应里带 `X-Tt-Logid`，
     * CDN 边缘拦截通常是 `Server`/`Via`/`X-Cache` 这套（还可能带自己的错误页）。
     * 只挑少量短字段，避免一行几百字符把诊断档案撑爆。
     */
    private fun responseFacts(response: okhttp3.Response): String {
        val wanted = listOf(
            "Content-Type", "Content-Length", "Content-Range",
            "X-Tt-Logid", "X-Server-Time", "Server", "Via", "X-Cache",
        )
        val present = wanted.mapNotNull { name ->
            response.header(name)?.takeIf(String::isNotBlank)?.let { "$name=$it" }
        }
        return if (present.isEmpty()) "无关键响应头" else present.joinToString("，")
    }

    /** 经过了几次跳转：0 次说明直连 CDN，≥1 次说明先打了 play/playwm 这类跳转端点。 */
    private fun okhttp3.Response.priorResponseCount(): Int {
        var hops = 0
        var prior = priorResponse
        while (prior != null) {
            hops++
            prior = prior.priorResponse
        }
        return hops
    }
    /**
     * 403 究竟是「抖音业务层拒的」还是「CDN 边缘拒的」，响应体是最快的判据：
     * 业务层回 JSON（`status_code` / `status_msg`），CDN 回自己的错误页（nginx 或厂商模板）。
     *
     * 只读前 512 字节并压掉空白，避免整页 HTML 灌进诊断档案；读之前先把敏感词换成 `***`，
     * 否则 `DiagnosticArchive.sanitize()` 会命中关键词把**整行**抹掉，反而丢了证据。
     */
    private fun failureBodyHint(response: okhttp3.Response): String = runCatching {
        val body = response.body ?: return@runCatching "无响应体"
        val buffer = okio.Buffer()
        body.source().read(buffer, 512L)
        val flat = buffer.readUtf8().replace(Regex("\\s+"), " ").trim()
            .replace(Regex("(?i)cookie|authorization|password|密码|token|session|api[_-]?key|secret|凭据"), "***")
        when {
            flat.isEmpty() -> "空（0 字符）"
            flat.startsWith("{") || flat.startsWith("[") -> "JSON ${flat.take(180)}"
            flat.contains("nginx", ignoreCase = true) -> "CDN 错误页（nginx）${flat.take(180)}"
            else -> "${flat.length}+ 字符 ${flat.take(180)}"
        }
    }.getOrElse { "无法读取（${it.javaClass.simpleName}）" }

    private fun strings(arr: org.json.JSONArray?): List<String> = if (arr == null) emptyList() else
        (0 until arr.length()).mapNotNull { arr.optString(it).takeIf { s -> s.startsWith("http") } }

    private fun mixinKey(img: String, sub: String): String {
        val raw = listOf(img, sub).joinToString("") { it.substringAfterLast('/').substringBefore('.') }
        return MIXIN_TABLE.map { raw[it] }.joinToString("").take(32)
    }

    private class MemoryCookies : CookieJar {
        private val jar = mutableListOf<Cookie>()
        @Synchronized override fun saveFromResponse(url: HttpUrl, cookies: List<Cookie>) {
            cookies.forEach { fresh ->
                jar.removeAll { it.name == fresh.name && it.domain == fresh.domain }
                jar.add(fresh)
            }
        }
        @Synchronized override fun loadForRequest(url: HttpUrl): List<Cookie> = jar.filter { it.matches(url) }
        fun put(domain: String, name: String, value: String) {
            // OkHttp 不接受 ".bilibili.com" 这类带点前缀的域，逐个具体 host 写入即可覆盖子域。
            val host = domain.trimStart('.')
            val cookie = Cookie.Builder().name(name).value(value).domain(host).build()
            saveFromResponse("https://$host".toHttpUrlOrNull()!!, listOf(cookie))
        }
        @Synchronized fun has(name: String): Boolean = jar.any { it.name == name }
    }

    companion object {
        /**
         * 进程内共用。抖音的风控按「访客身份 + 出口 IP + 请求频率」累计，批量下载若每条都新建
         * 一套 Cookie 罐，等于连续注册几十个新访客；共用一套凭证能明显推后 403 出现的条数。
         *
         * 只放 ttwid / msToken / buvid3 / buvid4 这类访客值，从不写入登录凭据，跨账号共用安全。
         */
        private val sharedCookies = MemoryCookies()
        private val sharedClient: OkHttpClient by lazy {
            OkHttpClient.Builder()
                .cookieJar(sharedCookies)
                .followRedirects(true)
                .connectTimeout(20, TimeUnit.SECONDS)
                .readTimeout(60, TimeUnit.SECONDS)
                .build()
        }

        private const val ACCEPT_LANGUAGE = "zh-CN,zh;q=0.9,en;q=0.8"
        /**
         * 少于这个数就去浏览器补候选。
         *
         * 2 是能"换一次"的最小值：只有 1 条时，那条被 CDN 边缘节点拒掉就没有任何退路
         * （见「可能」那条的诊断：`视频候选 1 个` → 403 → 整条失败）。
         */
        private const val MIN_CANDIDATES = 2
        private const val BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        private const val MOBILE_UA = "Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36"
        private val MIXIN_TABLE = intArrayOf(
            46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
            27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
            37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
            22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
        )
    }
}
