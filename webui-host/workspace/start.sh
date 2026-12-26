#!/bin/bash
# Runs as root inside the container: set network limits, then drop the right to change them.
set -euo pipefail
DNS=${DNS_SERVER:?}
iptables -F OUTPUT
iptables -A OUTPUT -o lo -j ACCEPT
iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
for p in udp tcp; do iptables -A OUTPUT -d $DNS -p $p --dport 53 -j ACCEPT; done
for n in 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 169.254.0.0/16 172.16.0.0/12 192.168.0.0/16 224.0.0.0/3; do iptables -A OUTPUT -d $n -j REJECT; done
if [ -e /proc/net/if_inet6 ]; then
  ip6tables -F OUTPUT
  ip6tables -A OUTPUT -o lo -j ACCEPT
  ip6tables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
  ip6tables -A OUTPUT -j REJECT
fi
echo "network limits active"
export HOME=/home/user
exec capsh --drop=cap_net_admin,cap_net_raw --user=user -- -c 'exec /usr/bin/tini -- /app/entrypoint.sh run'
