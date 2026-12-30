#!/usr/bin/env bash
# Keep the training-log container to the public internet.
#
# The app only talks to Peloton, Withings, Oura, Healthchecks and GitHub. If someone ever ran code
# inside the container, this stops them using it to reach your LAN (192.168.x), the tailnet
# (100.64/10), link-local addresses (169.254/16) or forge's own services (Uptime Kuma, heatwatch,
# Bifrost, ssh): the pivot. Replies to connections the container opened still pass, and so does
# forge connecting in to the app's port.
#
#   sudo tools/egress.sh install   copy this script to /usr/local/sbin and apply it at every boot
#   sudo tools/egress.sh apply     (re)apply the rules now
#   sudo tools/egress.sh remove    take them out
#   sudo tools/egress.sh show      print the rules and their counters
#   tools/egress.sh test           try connections from inside the container (no sudo needed)
#
# Why nftables, in a table of its own: a drop in any nftables base chain is final, whatever accept
# rules Docker, ufw or Tailscale add elsewhere, and none of them flush this table. (iptables rules
# in DOCKER-USER lose to Tailscale, which re-inserts its own accept for the tailnet above them each
# time tailscaled starts.)
#
# DNS: compose.yaml gives the container public resolvers, because Docker sends a container's DNS
# from inside the container, and your router's DNS is on the LAN, which is blocked.
#
# The boot copy in /usr/local/sbin is root's, so a later change to the repo can't change what runs
# as root. After reading a change to this file, run install again.
set -euo pipefail

SUBNET=172.30.95.0/24          # compose.yaml's network "tl"
BRIDGE=br-tl                   # its bridge, named in compose.yaml
TABLE=tl_egress
# private, shared, loopback, link-local, special-purpose, benchmarking, multicast/reserved, broadcast
BLOCK="10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.0.0.0/24, 192.168.0.0/16, 198.18.0.0/15, 224.0.0.0/3"

need_root() { [ "$(id -u)" = 0 ] || { echo "run with sudo" >&2; exit 1; }; }
need_nft() { command -v nft >/dev/null || { echo "nft not found: sudo apt install nftables" >&2; exit 1; }; }

apply() {
  need_root; need_nft
  nft -f - <<NFT
table inet $TABLE
delete table inet $TABLE
table inet $TABLE {
  set blocked {
    type ipv4_addr; flags interval
    elements = { $BLOCK }
  }
  chain forward {
    type filter hook forward priority -10; policy accept
    ip saddr $SUBNET ct state established,related accept
    ip saddr $SUBNET ip daddr @blocked counter drop
    iifname "$BRIDGE" meta nfproto ipv6 counter drop
  }
  chain input {
    type filter hook input priority -10; policy accept
    ip saddr $SUBNET ct state established,related accept
    ip saddr $SUBNET counter drop
    iifname "$BRIDGE" meta nfproto ipv6 counter drop
  }
}
NFT
  echo "egress rules applied for $SUBNET"
}

remove() {
  need_root; need_nft
  nft delete table inet "$TABLE" 2>/dev/null || true
  echo "egress rules removed"
}

show() { need_root; need_nft; nft list table inet "$TABLE"; }

do_install() {
  need_root; need_nft
  install -m 755 -o root -g root "$0" /usr/local/sbin/training-log-egress
  cat > /etc/systemd/system/training-log-egress.service <<'UNIT'
[Unit]
Description=Keep the training-log container off the LAN and tailnet
# Before Docker, so the container never runs without it; after nftables.service, and again whenever
# that restarts, because loading /etc/nftables.conf usually starts by flushing every table.
Before=docker.service
After=nftables.service
PartOf=nftables.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/training-log-egress apply
ExecStop=/usr/local/sbin/training-log-egress remove

[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable training-log-egress.service
  systemctl restart training-log-egress.service
  echo "installed; it applies at every boot, before Docker starts"
}

test_() {
  # -i: without it docker exec doesn't pass the script below to python, which then runs nothing
  docker inspect training-log >/dev/null 2>&1 || { echo "no container called training-log is running" >&2; exit 1; }
  docker exec -i training-log python3 - <<'PY'
import socket
def try_(host, port):
    # The rules drop packets, so blocked means a timeout. "Refused" means the packet got there and
    # nothing was listening: that counts as reachable.
    try:
        socket.create_connection((host, port), timeout=3).close(); return "reachable"
    except (socket.timeout, TimeoutError):
        return "blocked (no reply)"
    except ConnectionRefusedError:
        return "reachable (got there; nothing listening)"
    except OSError as e:
        return "blocked (%s)" % (e.strerror or type(e).__name__)
try:
    socket.getaddrinfo("api.ouraring.com", 443); dns = "works"
except OSError as e:
    dns = "FAILS (%s)" % e
print(("ok   " if dns == "works" else "FAIL ") + "DNS " + dns)
for name, host, port, want in [
    ("Oura API", "api.ouraring.com", 443, "reachable"),
    ("GitHub ssh", "github.com", 22, "reachable"),
    ("your router", "192.168.1.1", 80, "blocked"),
    ("forge on the LAN", "192.168.1.87", 22, "blocked"),
    ("forge via Docker", "172.30.95.1", 3001, "blocked"),
    ("Tailscale DNS", "100.100.100.100", 53, "blocked"),
]:
    got = try_(host, port)
    print(("ok   " if got.startswith(want) else "FAIL ") + f"{name} {host}:{port} {got}")
print("done")
PY
}

case "${1:-}" in
  apply) apply ;;
  remove) remove ;;
  show) show ;;
  install) do_install ;;
  test) test_ ;;
  *) echo "usage: $0 install|apply|remove|show|test" >&2; exit 2 ;;
esac
