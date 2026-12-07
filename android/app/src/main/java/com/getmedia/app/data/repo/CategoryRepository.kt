package com.getmedia.app.data.repo

import android.content.Context
import androidx.room.withTransaction
import com.getmedia.app.account.SessionStore
import com.getmedia.app.data.backup.BackupManager
import com.getmedia.app.data.backup.MetadataSnapshot
import com.getmedia.app.data.cloud.cloudSync
import com.getmedia.app.data.local.AccountScope
import com.getmedia.app.data.local.AppDatabase
import com.getmedia.app.data.local.CategoryEntity
import com.getmedia.app.data.local.TrackEntity
import java.io.File
import com.getmedia.app.player.PlayerHolder
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext

class CategoryRepository(private val context: Context) {
    private val db = AppDatabase.get(context)
    private val categories = db.categoryDao()
    private val tracks = db.trackDao()
    private val playlists = db.playlistDao()

    @OptIn(ExperimentalCoroutinesApi::class)
    fun observeAll() = SessionStore.current.flatMapLatest { categories.observeAccount(it?.loginName) }

    @OptIn(ExperimentalCoroutinesApi::class)
    fun frequent() = SessionStore.current.flatMapLatest { categories.frequentAccount(it?.loginName) }

    suspend fun allNow() = categories.accountCategories(AccountScope.current())

    private suspend fun byId(id: Long) = categories.byId(id)?.takeIf {
        it.id == 1L || it.accountKey == AccountScope.current()
    }

    suspend fun create(name: String, parentId: Long? = null): Long = db.withTransaction {
        require(name.isNotBlank()) { "类别名称不能为空" }
        if (parentId != null) {
            val parent = byId(parentId) ?: error("上级类别不存在")
            require(parent.kind != "LEAF") { "该类别已装有音频，不能再建子类别" }
            if (parent.kind == null) categories.update(parent.copy(kind = "CONTAINER"))
        }
        categories.insert(CategoryEntity(name = name.trim(), parentId = parentId, accountKey = AccountScope.current()))
    }.also { BackupManager.noteWrite() }

    suspend fun rename(id: Long, name: String) = db.withTransaction {
        require(id != 1L) { "不能重命名系统类别" }
        require(name.isNotBlank()) { "类别名称不能为空" }
        val category = byId(id) ?: error("类别不存在")
        categories.update(category.copy(name = name.trim()))
    }.also { BackupManager.noteWrite() }

    suspend fun moveCategory(id: Long, parentId: Long?) = db.withTransaction {
        require(id != 1L) { "不能移动系统类别" }
        val category = byId(id) ?: error("类别不存在")
        if (parentId != null) {
            var current: Long? = parentId
            while (current != null) {
                require(current != id) { "不能把类别移到自身或子类别下" }
                current = (byId(current) ?: error("上级类别不存在")).parentId
            }
            val parent = byId(parentId) ?: error("上级类别不存在")
            require(parent.kind != "LEAF") { "目标类别已装有音频" }
            if (parent.kind == null) categories.update(parent.copy(kind = "CONTAINER"))
        }
        categories.update(category.copy(parentId = parentId))
    }.also { BackupManager.noteWrite() }

    suspend fun moveTrack(trackId: Long, categoryId: Long) = db.withTransaction {
        require(tracks.byId(trackId)?.let { it.accountKey == AccountScope.current() } == true) { "音频不存在" }
        val target = byId(categoryId) ?: error("目标类别不存在")
        require(target.kind != "CONTAINER") { "目标类别装有子类别，不能放音频" }
        if (target.kind == null) categories.update(target.copy(kind = "LEAF"))
        // 标脏：这个条目的类别还没推上去，拉取时不能被云端的旧类别顶回来
        tracks.moveDirty(trackId, categoryId, System.currentTimeMillis())
    }.also {
        BackupManager.noteWrite()
        cloudSync.onLocalChange(context)
    }

    suspend fun recordAccess(id: Long) = categories.recordAccess(id, System.currentTimeMillis())

    suspend fun recursiveTracks(id: Long): List<TrackEntity> {
        val ids = descendants(id, allNow())
        // 类别是整台设备共用的（没有账号列），但"这个类别里有哪些条目"必须按账号回答：
        // 不然在 A 账号里点"播放整个类别"会把 B 的条目一起播了。
        return tracks.allOf(AccountScope.current()).filter { it.localCategoryId in ids }
    }

    suspend fun delete(id: Long, cloudIds: Set<Long> = emptySet()): Int {
        require(id != 1L) { "不能删除系统类别" }
        val files = mutableListOf<File>()
        val deletedIds = mutableSetOf<Long>()
        val count = db.withTransaction {
            val all = allNow()
            require(all.any { it.id == id }) { "类别不存在" }
            val ids = descendants(id, all)
            val mine = AccountScope.current()
            val affected = tracks.allOf(mine).filter { it.localCategoryId in ids }
            deletedIds.addAll(affected.map { it.id })
            // 别的账号在这个类别下的行**不能删**（它们的文件是别人导入的），
            // 但类别要没了，只能把它们放回「未分类」——只改归属，不动文件与其它字段。
            val stranded = tracks.allNow().filter { it.localCategoryId in ids && it.id !in deletedIds }
            stranded.forEach { tracks.moveDirty(it.id, MetadataSnapshot.DEFAULT_CATEGORY_ID, System.currentTimeMillis()) }
            // 条目被删掉后，含它的播放列表内容也变了：这些列表要重推一次，
            // 否则云端的成员里会留着一串对不上任何条目的引用。
            val touchedLists = playlists.itemsAll()
                .filter { it.trackId in deletedIds }
                .mapTo(HashSet()) { it.playlistId }
            // 与删行同一事务：用户勾了"同时从云端移除"的条目先入队
            val account = SessionStore.current.value?.loginName
            if (account != null && cloudIds.isNotEmpty()) {
                cloudSync.queueRemovals(db, account, affected, cloudIds, System.currentTimeMillis())
            }
            affected.forEach { track ->
                playlists.removeTrack(track.id)
                tracks.delete(track.id)
                track.localPath?.let { files.add(File(it)) }
            }
            touchedLists.forEach { playlists.markDirty(it) }
            // 子类别先删，避免以后加入外键时出现父子顺序问题。
            ids.reversed().forEach { categories.delete(it) }
            affected.size
        }
        withContext(NonCancellable + Dispatchers.Main) { PlayerHolder.removeTracks(context, deletedIds) }
        files.forEach(File::delete)
        BackupManager.noteWrite()
        return count
    }

    private fun descendants(id: Long, all: List<CategoryEntity>): List<Long> {
        val result = mutableListOf<Long>()
        fun walk(current: Long) {
            result.add(current)
            all.filter { it.parentId == current }.forEach { walk(it.id) }
        }
        walk(id)
        return result
    }
}
