#!/usr/bin/with-contenv bashio
# run.sh: reads the add-on options into the environment and starts the server.

ACCESS_TOKEN=$(bashio::config 'access_token')
if [ "${#ACCESS_TOKEN}" -lt 16 ]; then
    bashio::log.fatal "access_token must be set to at least 16 characters"
    exit 1
fi
export ACCESS_TOKEN
SLIDESHOW_SECONDS=$(bashio::config 'slideshow_seconds')
SLEEP_START=$(bashio::config 'sleep_start')
SLEEP_END=$(bashio::config 'sleep_end')
JPG_QUALITY=$(bashio::config 'jpg_quality')
# The album link is a secret: read into the environment, never printed. Empty = the album source is off.
ALBUM_URL=$(bashio::config 'album_url')
ALBUM_SYNC_MINUTES=$(bashio::config 'album_sync_minutes')
export SLIDESHOW_SECONDS SLEEP_START SLEEP_END JPG_QUALITY ALBUM_URL ALBUM_SYNC_MINUTES
export DATA_DIR=/data
export PHOTO_DIR=/media/snapframe
export CACHE_DIR=/data/cache
mkdir -p "${PHOTO_DIR}" "${CACHE_DIR}"

exec python3 /usr/bin/snapframe.py
