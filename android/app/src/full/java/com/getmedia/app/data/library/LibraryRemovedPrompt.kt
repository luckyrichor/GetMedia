package com.getmedia.app.data.library

import com.getmedia.app.data.cloud.CloudRemovedAsk
import com.getmedia.app.data.local.RemoteMarkEntity
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

/**
 * "云端已移除 N 项"的批量确认，一次只摆一个。
 *
 * 0.1.58 起没有"稍后处理"这个出口：用户要么保留（脱钩留文件）、要么删除（连同文件移除），
 * 两条路都会清标记，所以问过一次就不会再问。这里只管"摆哪个"，决定本身由调用方写库。
 */
internal class LibraryRemovedPrompt {
    private val pending = MutableStateFlow<CloudRemovedAsk?>(null)

    val state = pending.asStateFlow()

    @Synchronized
    fun request(account: String, titles: List<String>, count: Int) {
        if (count <= 0) return
        pending.value = CloudRemovedAsk(account, count, titles.take(MAX_TITLES))
    }

    fun clear() = pending.update { null }

    /** 换账号/退出：弹窗状态清掉，免得把上一个账号的条目名摆给下一个账号看。 */
    @Synchronized
    fun reset() {
        pending.value = null
    }

    @Synchronized
    fun clearFor(account: String) {
        pending.update { it?.takeIf { ask -> ask.account != account } }
    }

    private companion object {
        const val MAX_TITLES = 20
    }
}

/**
 * 标记表按 `remote_id` 记，**删行不会连带删标记**——所以在问用户之前必须先分一次：
 * 只问本机还真的有这一行的标记，其余（用户已经删掉的、作为纯镜像被静默移除的、脱钩后
 * `serverId` 清空的）都是孤儿，直接清掉。
 *
 * 不这么做就会出现 0.1.58 之前那个循环：条目早删了，标记还在，于是每次启动都拿它再问一遍，
 * 而且问的还是「保留本机文件」——一个根本无从保留的选项。
 *
 * @return 第一个是要问的，第二个是该清掉的孤儿标记。
 */
internal fun splitMarksByLiveRows(
    marks: List<RemoteMarkEntity>,
    liveRemoteIds: Set<Long>,
): Pair<List<RemoteMarkEntity>, List<RemoteMarkEntity>> = marks.partition { it.remoteId in liveRemoteIds }
