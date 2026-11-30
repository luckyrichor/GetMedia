#!/usr/bin/env bash
# Run as root with the backup directory recorded during the TTS deployment.
set -euo pipefail

if [[ $# != 1 || ${EUID} != 0 ]]; then
    printf 'Usage: sudo bash deploy/rollback-tts.sh /opt/getmedia/tts-rollback/<release>\n' >&2
    exit 2
fi
backup=$(realpath -e -- "$1")
case "$backup" in
    /opt/getmedia/tts-rollback/*) ;;
    *) printf 'Unexpected rollback directory\n' >&2; exit 2 ;;
esac
release=${backup##*/}
old=$(<"$backup/previous-release")
case "$old" in
    /opt/getmedia/releases/*) ;;
    *) printf 'Unexpected previous release\n' >&2; exit 2 ;;
esac
test -d "$old"
test -s "$backup/nginx.conf"
test -s "$backup/owner/index.html"
test "$(readlink -f /opt/getmedia/current)" = "/opt/getmedia/releases/$release"

systemctl disable --now getmedia-tts-transport.service
mv /etc/systemd/system/getmedia-tts-transport.service "$backup/disabled-tts-transport.service"
mv /etc/systemd/system/getmedia-api.service.d/getmedia-tts.conf "$backup/disabled-tts-api.conf"
mv /etc/getmedia/tts.env "$backup/disabled-tts.env"
cp -a "$backup/nginx.conf" /etc/nginx/snippets/getmedia-prefix.conf
mv /etc/nginx/snippets/getmedia-tts-page.conf "$backup/disabled-tts-page.conf"
nginx -t

ln -s "$old" "/opt/getmedia/.tts-rollback-$$"
mv -Tf "/opt/getmedia/.tts-rollback-$$" /opt/getmedia/current
systemctl daemon-reload
systemctl restart getmedia-api

index=/var/www/getmedia/owner/index.html
cp -a "$backup/owner/index.html" "$index.tts-rollback"
mv -Tf "$index.tts-rollback" "$index"
systemctl reload nginx

if [[ -f "$backup/new-owner-assets" ]]; then
    while IFS= read -r asset; do
        case "$asset" in
            ''|*/*|.|..) continue ;;
        esac
        work=/var/www/getmedia/owner/assets/"$asset"
        if [[ -f "$work" ]]; then
            mv -- "$work" "$backup/"
        fi
    done < "$backup/new-owner-assets"
fi

curl -fsS --retry 10 --retry-connrefused --retry-delay 1 http://127.0.0.1:8700/v2/config >/dev/null
printf 'GetMedia restored to %s. Windows files and the separate TTS database are preserved.\n' "$old"
