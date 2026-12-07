package com.getmedia.app.data.local

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import androidx.room.Transaction
import androidx.room.Update
import kotlinx.coroutines.flow.Flow

/**
 * 曲库读写。
 *
 * **读一律带账号**（0.1.49）：`accountKey IS :account` —— `IS` 与 `=` 的区别只在 NULL，
 * 正好对上"未登录 = `accountKey IS NULL`"这个作用域。少写一个参数就等于把别人的库
 * 读出来给当前用户看，所以下面所有 `Flow` 查询的第一个参数都是 [account]。
 *
 * 按 id 取单行（[byId]）不带账号：主键已经含账号（见 [LocalIds]），不会串库。
 */
@Dao
interface TrackDao {

    @Query("SELECT * FROM tracks WHERE accountKey IS :account AND title LIKE '%' || :q || '%' AND (:startMs IS NULL OR addedAtMs >= :startMs) AND (:endMs IS NULL OR addedAtMs <= :endMs) ORDER BY sortIndex ASC, addedAtMs DESC, id DESC")
    fun allWithTimeRange(account: String?, q: String, startMs: Long?, endMs: Long?): Flow<List<TrackEntity>>

    @Query("SELECT * FROM tracks WHERE accountKey IS :account AND localCategoryId = :categoryId ORDER BY sortIndex ASC, addedAtMs DESC, id DESC")
    fun inCategory(account: String?, categoryId: Long): Flow<List<TrackEntity>>

    @Query("UPDATE tracks SET sortIndex = :index WHERE id = :id")
    suspend fun setSortIndex(id: Long, index: Long)

    /**
     * 全库读取（**不分账号**）。
     *
     * 只给"这台手机上到底有哪些行"这类场景用：账号迁移、测试。
     * 业务逻辑一律用 [allOf]——拿全库去做上传/推送/判重就是把别人的数据带走。
     */
    @Query("SELECT * FROM tracks")
    suspend fun allNow(): List<TrackEntity>

    /** 某个账号的全部行（严格：不含未归属的）。 */
    @Query("SELECT * FROM tracks WHERE accountKey IS :account")
    suspend fun allOf(account: String?): List<TrackEntity>

    /**
     * 这个账号的行 **+ 还没归属的行**。
     *
     * 「还没归属」= 升级上来还没被 [AccountScopeMigration] 认领的老行，以及未登录时
     * 导入的条目。它们本来就该归当前账号，只是还没来得及写上去；判重、上传、归档
     * 都要把它们算进来，否则迁移跑完之前会出现"同一个作品插成两条"或"上传数为 0"。
     * **别的账号的行一个都不包含**——那是隔离的底线。
     */
    @Query("SELECT * FROM tracks WHERE accountKey IS :account OR accountKey IS NULL")
    suspend fun allVisible(account: String?): List<TrackEntity>

    @Query("UPDATE tracks SET title = :title, localTitleOverride = :title, updatedAtMs = :now WHERE id = :id")
    suspend fun rename(id: Long, title: String, now: Long)

    @Query("UPDATE tracks SET localCategoryId = :categoryId, updatedAtMs = :now WHERE id = :id")
    suspend fun move(id: Long, categoryId: Long, now: Long)

    @Query("DELETE FROM tracks WHERE id = :id")
    suspend fun delete(id: Long)

    @Query("SELECT * FROM tracks WHERE accountKey IS :account AND (:platform IS NULL OR platform = :platform) AND (:favoritesOnly = 0 OR favorite = 1) AND (title LIKE '%' || :q || '%' OR uploader LIKE '%' || :q || '%') ORDER BY addedAtMs DESC, id DESC")
    fun filtered(account: String?, q: String, platform: String?, favoritesOnly: Boolean): Flow<List<TrackEntity>>

    @Query("SELECT * FROM tracks WHERE accountKey IS :account ORDER BY addedAtMs DESC, id DESC")
    fun observeAll(account: String?): Flow<List<TrackEntity>>

    @Query("SELECT * FROM tracks WHERE accountKey IS :account AND (title LIKE '%' || :q || '%' OR uploader LIKE '%' || :q || '%') ORDER BY addedAtMs DESC, id DESC")
    fun search(account: String?, q: String): Flow<List<TrackEntity>>

    @Query("SELECT * FROM tracks WHERE accountKey IS :account AND platform = :platform ORDER BY addedAtMs DESC, id DESC")
    fun byPlatform(account: String?, platform: String): Flow<List<TrackEntity>>

    @Query("SELECT * FROM tracks WHERE accountKey IS :account AND favorite = 1 ORDER BY addedAtMs DESC, id DESC")
    fun favorites(account: String?): Flow<List<TrackEntity>>

    @Query("SELECT * FROM tracks WHERE id = :id")
    suspend fun byId(id: Long): TrackEntity?

    @Update
    suspend fun updateExisting(track: TrackEntity): Int

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun upsertAll(items: List<TrackEntity>)

    /**
     * 只补缺失：主键已存在就整行丢弃，**绝不覆盖**。
     *
     * 同步写回必须走这个，不能走 [upsertAll]：`REPLACE` 会先删后插，把本地收藏、类别、
     * 重命名、`localPath` 一起抹成新值。返回插入成功的 rowid，已存在的不在里面。
     */
    @Insert(onConflict = OnConflictStrategy.IGNORE)
    suspend fun insertIgnore(items: List<TrackEntity>): List<Long>

    @Query("DELETE FROM tracks WHERE id IN (:ids)")
    suspend fun deleteByIds(ids: List<Long>)

    @Query("DELETE FROM playlist_items WHERE trackId IN (:ids)")
    suspend fun removePlaylistReferences(ids: List<Long>)

    @Query("UPDATE tracks SET localPath = :path WHERE id = :id")
    suspend fun setLocalPath(id: Long, path: String?)

    /**
     * 磁盘上已经有文件、库字段还没跟上时，把字段补齐到与磁盘一致（0.1.16）。
     *
     * 只改 [replaceStates] 里列出的状态值：待推送草稿、已脱钩这类状态不能被 "SYNCED" 覆盖。
     * 两个状态字面量由调用方传进来——它们只允许出现在 full 源码集，不进 `main`。
     */
    @Query(
        "UPDATE tracks SET localPath = :path, audioBytes = :bytes, " +
            "syncState = CASE WHEN syncState IN (:replaceStates) THEN :state ELSE syncState END, " +
            "updatedAtMs = :now WHERE id = :id",
    )
    suspend fun markFilePresent(
        id: Long, path: String, bytes: Long, state: String,
        replaceStates: List<String>, now: Long,
    ): Int

    @Query("UPDATE tracks SET favorite = :fav WHERE id = :id")
    suspend fun setFavorite(id: Long, fav: Boolean)

    // ---------- 整理信息推送（v5 起） ----------

    /** 本机改过、还没推上去的收藏/类别；只挑已绑定服务器 id 的行（没绑的推了也没处放）。 */
    @Query("SELECT * FROM tracks WHERE metaDirty = 1 AND serverId IS NOT NULL AND accountKey = :account ORDER BY id")
    suspend fun metaDirty(account: String): List<TrackEntity>

    @Query("UPDATE tracks SET favorite=:fav, metaDirty=1, metaEditFields=metaEditFields|1, metaEditVersion=metaEditVersion+1, metaBaseRev=CASE WHEN metaDirty=1 THEN metaBaseRev ELSE serverMetaRev END WHERE id=:id")
    suspend fun setFavoriteDirty(id: Long, fav: Boolean)

    @Query("UPDATE tracks SET localCategoryId=:categoryId, metaDirty=1, updatedAtMs=:now, metaEditFields=metaEditFields|2, metaEditVersion=metaEditVersion+1, metaBaseRev=CASE WHEN metaDirty=1 THEN metaBaseRev ELSE serverMetaRev END WHERE id=:id")
    suspend fun moveDirty(id: Long, categoryId: Long, now: Long)

    /** 推送成功：清脏位，同时把服务器回来的一行记下来（版本号要跟上，否则下一轮又白推）。 */
    @Query("UPDATE tracks SET metaDirty = 0, serverSeq = :seq, serverUpdatedAtMs = :updatedAtMs WHERE id = :id")
    suspend fun markMetaClean(id: Long, seq: Long, updatedAtMs: Long)

    @Query("UPDATE tracks SET metaDirty=0, metaBaseRev=NULL, metaEditFields=0, serverSeq=:seq, " +
        "serverMetaRev=:metaRev, serverUpdatedAtMs=:at WHERE id=:id AND metaEditVersion=:version")
    suspend fun confirmMeta(id: Long, version: Long, seq: Long, metaRev: Long?, at: Long): Int

    @Query("UPDATE tracks SET metaDirty = 0 WHERE id = :id")
    suspend fun clearMetaDirty(id: Long)

    /** 本机提取/导入入库：保留已有的收藏、分类、重命名与入库时间。 */
    @Transaction
    suspend fun upsertLocal(track: TrackEntity) {
        val existing = byId(track.id)
        upsertAll(listOf(track.copy(favorite = existing?.favorite ?: false,
            localCategoryId = existing?.localCategoryId ?: track.localCategoryId,
            title = existing?.localTitleOverride ?: track.title,
            localTitleOverride = existing?.localTitleOverride,
            addedAtMs = existing?.addedAtMs?.takeIf { it > 0 } ?: System.currentTimeMillis(),
            sortIndex = existing?.sortIndex ?: track.sortIndex,
            // 归属不能因为重新提取/导入被抹掉：`REPLACE` 是整行替换，这里不显式带上
            // 就会把已有行的账号清成 null，那一行随即从当前账号的列表里消失。
            accountKey = existing?.accountKey ?: track.accountKey,
            updatedAtMs = System.currentTimeMillis())))
    }

    // ---------- 账号作用域迁移（0.1.49）----------
    //
    // 老版本没有"行属于谁"这个概念，所有行的 accountKey 都是 null。升级后要按
    // "当前登录账号"认领一次，再按新公式重算 id（账号进了哈希）。这三条只由
    // `AccountScopeMigration` 调用，跑完一次就不会再命中。

    /** 认领：把还没归属的行划给当前账号。返回认领的行数。 */
    @Query("UPDATE tracks SET accountKey = :account WHERE accountKey IS NULL")
    suspend fun claimUnassigned(account: String): Int

    /** 改主键（id 是主键，只能 UPDATE；调用前必须确认 [newId] 没被占）。 */
    @Query("UPDATE tracks SET id = :newId, localPath = :path WHERE id = :oldId")
    suspend fun rewriteId(oldId: Long, newId: Long, path: String?)

    /**
     * 播放列表里的引用跟着改。
     *
     * `OR IGNORE`：极端情况下新 id 已经在同一个列表里（历史上重复添加过），
     * 硬改会撞主键报错，宁可丢掉这一条引用也不让整次迁移失败。
     */
    @Query("UPDATE OR IGNORE playlist_items SET trackId = :newId WHERE trackId = :oldId")
    suspend fun remapPlaylistItems(oldId: Long, newId: Long)
}
