#!/bin/sh
# DETHROTTLED_TOR=0 switches the Tor door off: no Tor process runs and nothing
# connects to the Tor network. The container idles so Compose and the stack
# manager see a stable service rather than a restart loop.
set -e
if [ "${DETHROTTLED_TOR:-1}" = "0" ]; then
    echo "Tor door switched off (DETHROTTLED_TOR=0); not connecting to Tor."
    exec sleep infinity
fi
rm -f /run/tor-control/control
exec tor -f /etc/tor/dethrottled.torrc
