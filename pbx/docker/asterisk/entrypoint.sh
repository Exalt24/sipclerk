#!/bin/sh
# Applies the directory modes the generated config declares (modes.txt: "<octal mode> <path>"), points sendmail at the
# mail catcher, then runs Asterisk as the asterisk user.
set -e
if [ -d /lab-conf ]; then
  cp -r /lab-conf/. /etc/asterisk/
fi
if [ -f /etc/asterisk/modes.txt ]; then
  while read -r mode path; do
    case "$mode" in ''|\#*) continue ;; esac
    mkdir -p "$path"
    chown asterisk:asterisk "$path"
    chmod "$mode" "$path"
  done < /etc/asterisk/modes.txt
fi
for net in $BLACKHOLE_NETS; do
  ip route replace blackhole "$net"
done
if [ -n "$SMTP_HOST" ]; then
  cat > /etc/msmtprc <<MS
defaults
auth off
tls off
logfile /var/log/msmtp.log
account default
host $SMTP_HOST
port ${SMTP_PORT:-1025}
from pbx@pbx.test
MS
fi
exec asterisk -f -U asterisk -G asterisk -vvv -g
