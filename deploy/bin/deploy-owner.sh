#!/bin/sh
# 管理台静态产物发布：web/owner-app/dist → /var/www/getmedia/owner/
#
# 用法：
#   sh deploy-owner.sh [SSH别名]        默认 tx
#
# 为什么要这个脚本：在 macOS 上直接手敲 rsync 会把 AppleDouble 文件（`._index.html`、
# `._assets` 这种 163 字节的垃圾）带到生产——构建产物本身没有，是 rsync 传输扩展属性
# （dist 里的 `com.apple.provenance`）时生成的。2026-11-30 那次部署就在
# /var/www/getmedia/owner/ 留了 6 个，页面能跑但目录很脏。这里固定排除规则。
#
# 不做的事：不构建（先自己跑 `npm run build:owner`）、不 reload nginx（静态文件不需要）、
# 不动 API release。匿名访问 /getmedia/owner/ 回 302 并跳公开登录页是 auth_request 的预期行为，
# 不是发布失败；API 与静态资源仍回 404。
set -u
SSH_ALIAS="${1:-tx}"
DIST="web/owner-app/dist"
REMOTE="/var/www/getmedia/owner"
BACKUP_ROOT="/var/www/getmedia"
STAMP="$(date +%Y%m%d-%H%M%S)"

cd "$(dirname "$0")/../.." || exit 2

[ -f "$DIST/index.html" ] || { echo "找不到 $DIST/index.html，先跑 npm run build:owner" >&2; exit 2; }

# 产物自检：index.html 必须引用到实际存在的 assets 文件
for f in $(grep -o 'assets/[A-Za-z0-9._-]*' "$DIST/index.html" | sort -u); do
    [ -f "$DIST/$f" ] || { echo "index.html 引用了不存在的 $f" >&2; exit 2; }
done

echo "== 本地产物 =="
find "$DIST" -type f | sed "s|^$DIST/||" | sort | while read -r f; do
    printf '  %-42s %s\n' "$f" "$(md5 -q "$DIST/$f" 2>/dev/null || md5sum "$DIST/$f" | cut -d' ' -f1)"
done

echo "== 远端备份 =="
BAK="${BACKUP_ROOT}/_owner-bak-${STAMP}"
ssh -n "$SSH_ALIAS" "sudo rm -rf '$BAK' && sudo cp -a ${REMOTE} '$BAK' && echo '  备份 $BAK'" || exit 1

echo "== 上传 =="
# -rlpt 不带 -a：-a 含 -D 与扩展属性相关行为，是产生 ._ 文件的来源之一。
# 显式排除 macOS 垃圾，双保险。
rsync -rlpt --delete \
    --rsync-path="sudo rsync" \
    --exclude='._*' --exclude='.DS_Store' \
    "$DIST/" "$SSH_ALIAS:$REMOTE/" || exit 1

ssh -n "$SSH_ALIAS" "sudo chown -R www-data:www-data ${REMOTE}" || exit 1

echo "== 双端校验 =="
# ssh 必须带 -n：不加的话它会读走 while read 的 stdin，循环只跑第一个文件就结束
find "$DIST" -type f | sed "s|^$DIST/||" | sort | while read -r f; do
    local_md5="$(md5 -q "$DIST/$f" 2>/dev/null || md5sum "$DIST/$f" | cut -d' ' -f1)"
    remote_md5="$(ssh -n "$SSH_ALIAS" "sudo md5sum ${REMOTE}/'$f'" 2>/dev/null | cut -d' ' -f1)"
    if [ "$local_md5" = "$remote_md5" ]; then
        printf '  一致  %s\n' "$f"
    else
        printf '  不一致 %s（本地 %s / 远端 %s）\n' "$f" "$local_md5" "$remote_md5"
    fi
done

echo "== 残留垃圾检查 =="
leftover="$(ssh -n "$SSH_ALIAS" "sudo find ${REMOTE} -name '._*' -o -name '.DS_Store' 2>/dev/null | head -5")"
if [ -n "$leftover" ]; then
    echo "  仍有垃圾文件："
    echo "$leftover" | sed 's/^/    /'
else
    echo "  干净"
fi

echo
echo "完成。匿名管理页回 302 并跳登录；API 与静态资源回 404。"
