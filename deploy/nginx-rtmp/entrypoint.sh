#!/bin/sh
set -e

if [ -n "$TWITCH_STREAM_KEY" ]; then
  export TWITCH_PUSH_LINE="push rtmp://live.twitch.tv/app/${TWITCH_STREAM_KEY};"
else
  export TWITCH_PUSH_LINE="# Twitch stream key not configured"
fi

if [ -n "$YOUTUBE_STREAM_KEY" ]; then
  export YOUTUBE_PUSH_LINE="push rtmp://a.rtmp.youtube.com/live2/${YOUTUBE_STREAM_KEY};"
else
  export YOUTUBE_PUSH_LINE="# YouTube stream key not configured"
fi

envsubst '${TWITCH_PUSH_LINE} ${YOUTUBE_PUSH_LINE}' < /etc/nginx/nginx.conf.template > /etc/nginx/nginx.conf
exec nginx -g 'daemon off;'
