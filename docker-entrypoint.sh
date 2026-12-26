#!/bin/sh
# Runs as whoever owns the folder with bots.toml, never as root.
set -e
if [ "$(id -u)" = 0 ]; then
	uid=$(stat -c %u /config) gid=$(stat -c %g /config)
	if [ "$uid" = 0 ]; then
		uid=1000 gid=1000
		# Only what's ours: the folder itself, the config and the bots' data.
		mkdir -p /config/state
		chown 1000:1000 /config
		chown -R 1000:1000 /config/state
		if [ -f /config/bots.toml ]; then chown 1000:1000 /config/bots.toml; fi
	fi
	exec setpriv --reuid="$uid" --regid="$gid" --clear-groups "$@"
fi
exec "$@"
