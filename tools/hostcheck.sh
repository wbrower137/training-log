#!/usr/bin/env bash
# Read-only security checkup of forge: what a foothold here could reach. Changes nothing.
# Prints settings and names, never keys, tokens or file contents, so the output is safe to paste.
#
#   bash ~/training-log/tools/hostcheck.sh > ~/hostcheck.txt 2>&1
#
# A few checks need sudo; they're skipped (and say so) if sudo would ask for a password.
set -uo pipefail

sec() { printf '\n== %s ==\n' "$1"; }
S() { if sudo -n true 2>/dev/null; then sudo -n "$@"; else echo "(skipped: needs sudo)"; fi; }

sec "who"
echo "user $(id -un), groups: $(id -Gn)"
echo "(being in the docker group is the same as being root on forge)"
uname -sr; grep PRETTY_NAME /etc/os-release

sec "tailscale: this machine"
command -v tailscale >/dev/null || echo "(tailscale not installed here)"
tailscale version 2>/dev/null | head -1
tailscale status --json 2>/dev/null | python3 -c '
import json, sys
d = json.loads(sys.stdin.read() or "{}"); s = d.get("Self", {})
print("name", s.get("HostName"), "| tags", s.get("Tags"), "| key expiry", s.get("KeyExpiry", "none (disabled)"))
print("advertised subnet routes", s.get("PrimaryRoutes"), "| offers exit node", s.get("ExitNodeOption"))
print("tailnet lock", (d.get("TailnetLock") or {}).get("Enabled"), "| MagicDNS suffix", d.get("MagicDNSSuffix"))
'
tailscale debug prefs 2>/dev/null | python3 -c '
import json, sys
p = json.loads(sys.stdin.read() or "{}")
for k in ("RouteAll", "ExitNodeID", "AdvertiseRoutes", "AdvertiseTags", "RunSSH", "ShieldsUp", "RunWebClient", "AppConnector", "NoSNAT"):
    print(k, p.get(k))
' || echo "(tailscale debug prefs unavailable)"

sec "tailscale serve and funnel"
tailscale serve status 2>&1 | sed 's/^/  /'
echo "-- on the public internet (Funnel):"
tailscale serve status --json 2>/dev/null | python3 -c 'import json,sys; d=json.loads(sys.stdin.read() or "{}"); f=[k for k,v in (d.get("AllowFunnel") or {}).items() if v]; print("  " + (", ".join(f) if f else "nothing"))'

sec "tailscale: the rest of the tailnet"
tailscale status --json 2>/dev/null | python3 -c '
import json, sys
d = json.loads(sys.stdin.read() or "{}")
for p in (d.get("Peer") or {}).values():
    print("%-22s %-8s online=%-5s tags=%s routes=%s exit=%s shared=%s" % (p.get("HostName"), p.get("OS"), p.get("Online"),
          p.get("Tags"), p.get("PrimaryRoutes"), p.get("ExitNodeOption"), bool(p.get("ShareeNode"))))
'

sec "listening ports (0.0.0.0 or [::] means every network, including the tailnet)"
echo "-- TCP:"
S ss -tlnpH | awk '{print "  " $4, $6}' | sort -u
echo "-- UDP (cups-browsed on 631 has had remote-code bugs):"
S ss -ulnpH | awk '{print "  " $4, $6}' | sort -u

sec "firewall"
S ufw status verbose
echo "-- the container's egress table (tools/egress.sh):"
S nft list table inet tl_egress
systemctl is-enabled training-log-egress.service 2>&1 | sed 's/^/egress service at boot: /'
echo "-- first rules in FORWARD and INPUT (order matters for iptables-based rules):"
S iptables -S FORWARD | head -6
S iptables -S INPUT | head -6
echo "-- DNS servers forge uses:"
grep -h '^nameserver' /run/systemd/resolve/resolv.conf /etc/resolv.conf 2>/dev/null | sort -u

sec "docker containers"
docker ps --format '{{.Names}}  {{.Image}}  {{.Ports}}' 2>&1
for c in $(docker ps -q 2>/dev/null); do
  docker inspect "$c" --format '{{.Name}}: user={{.Config.User}} privileged={{.HostConfig.Privileged}} network={{.HostConfig.NetworkMode}} capadd={{.HostConfig.CapAdd}} pid={{.HostConfig.PidMode}} restart={{.HostConfig.RestartPolicy.Name}}
{{range .Mounts}}    mount {{.Source}} -> {{.Destination}} rw={{.RW}}
{{end}}'
done
docker info --format 'docker {{.ServerVersion}}, security options {{.SecurityOptions}}' 2>/dev/null | head -1
echo "(Docker 28 or later closes an old hole where LAN devices could reach ports published on 127.0.0.1)"
docker network inspect training-log_tl --format 'network tl: {{range .IPAM.Config}}{{.Subnet}}{{end}} ipv6={{.EnableIPv6}} bridge={{index .Options "com.docker.network.bridge.name"}}' 2>/dev/null

sec "ssh server"
S sshd -T | grep -Ei '^(port|listenaddress|permitrootlogin|passwordauthentication|kbdinteractiveauthentication|pubkeyauthentication|allowusers|x11forwarding|allowtcpforwarding|permittunnel|gatewayports) '
f=~/.ssh/authorized_keys
if [ -f "$f" ]; then
  echo "$f: $(grep -cv '^\s*\(#\|$\)' "$f") keys"
  # option names only (command, restrict, from...), never their values, which can hold secrets
  awk '!/^[[:space:]]*(#|$)/ { line = $0; gsub(/"[^"]*"/, "", line); gsub(/=/, "", line); split(line, w, /[[:space:]]+/)
       if (w[1] ~ /^(ssh-|ecdsa-|sk-)/) print "  (no restrictions)"; else print "  options: " w[1] }' "$f"
fi

sec "updates"
systemctl is-enabled unattended-upgrades 2>&1 | sed 's/^/unattended-upgrades: /'
[ -f /var/run/reboot-required ] && echo "a reboot is pending" || echo "no reboot pending"
apt list --upgradable 2>/dev/null | tail -n +2 | wc -l | sed 's/^/upgradable packages: /'

sec "files with secrets (permissions only)"
for f in ~/training-log/.env ~/training-log/data/*.json ~/training-log/data/*_key* ~/projects/*/.env; do
  [ -e "$f" ] && stat -c '%A %U %n' "$f"
done
ls -ld ~/training-log/data 2>/dev/null
echo "-- the container can write to data/: git settings there that would run code if you used git in it on forge:"
for g in ~/training-log/data/*/.git/config; do
  [ -f "$g" ] || continue
  hits=$(grep -iE '^\s*(fsmonitor|hookspath|sshcommand|pager|editor|askpass|gitproxy|textconv|helper|filter|external)\b' "$g" | sed 's/=.*/= (set)/' || true)
  echo "$g: ${hits:-nothing that runs code}"
done
for h in ~/training-log/data/*/.git/hooks/*; do
  [ -e "$h" ] && [[ "$h" != *.sample ]] && echo "  active hook: $h"
done

sec "other services on forge"
systemctl list-units --type=service --state=running --no-pager --plain --no-legend 2>/dev/null | awk '{print $1}' | grep -Ev '^(systemd-|dbus|getty|user@|cron|rsyslog|polkit|udisks|upower|ModemManager|NetworkManager|wpa_|accounts-daemon|snapd|multipathd|packagekit)' | head -40
echo
echo "done. Nothing was changed."
