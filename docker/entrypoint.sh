#!/bin/sh
# Apply per-destination egress delay, then become cockroach.
#
# NETEM_RULES is "ip=delay_ms;ip=delay_ms;...". Each entry is ONE DIRECTION:
# netem shapes egress only, so a round trip of r between two nodes needs r/2
# configured on each side. scripts/gen_cluster.py already halves it.
#
# NETEM_JITTER_PCT (of each delay, normally distributed) and NETEM_LOSS_PCT make the
# network unstable; both default to 0, a constant delay. With jitter a netem rate is
# set too, because without one netem reorders packets, which a WAN path seldom does.
set -e

shape() {
  awk -v d="$1" -v j="${NETEM_JITTER_PCT:-0}" -v l="${NETEM_LOSS_PCT:-0}" 'BEGIN {
    printf "delay %sms", d
    if (j > 0) printf " %.3fms distribution normal", d * j / 100
    if (l > 0) printf " loss %s%%", l
    if (j > 0) printf " rate 1000mbit"
  }'
}

if [ -n "$NETEM_RULES" ]; then
  DEV="${NETEM_DEV:-eth0}"
  # htb with an unshaped default class, so traffic we did not name is untouched.
  tc qdisc add dev "$DEV" root handle 1: htb default 99
  tc class add dev "$DEV" parent 1: classid 1:99 htb rate 1000mbit
  i=1
  echo "$NETEM_RULES" | tr ';' '\n' | while IFS='=' read -r peer delay; do
    [ -z "$peer" ] && continue
    i=$((i + 1))
    tc class  add dev "$DEV" parent 1: classid "1:$i" htb rate 1000mbit
    tc qdisc  add dev "$DEV" parent "1:$i" handle "$((i * 10)):" netem $(shape "$delay")
    tc filter add dev "$DEV" protocol ip parent 1:0 prio 1 u32 \
        match ip dst "$peer/32" flowid "1:$i"
    echo "netem: -> $peer  $(shape "$delay") egress"
  done
else
  echo "netem: NETEM_RULES unset, no shaping applied" >&2
fi

exec /usr/local/bin/cockroach "$@"
