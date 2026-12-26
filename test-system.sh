#!/usr/bin/env bash
# Run in Bash on Linux without privileges. No real APT, firewall or swap activation.
set -euo pipefail
cd "$(dirname "$0")"
source deployment/modules/system.sh
# Load the installer version alongside the OS fields just as preflight does.
(
    source <(grep "^readonly POLARNET_VERSION=" install.sh)
    source /etc/os-release
    [[ -n $POLARNET_VERSION && -n $ID ]]
)
source deployment/modules/ssh.sh
source deployment/modules/firewall.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
allocate_swap "$tmp/swap" 1
[[ $(stat -c '%s:%a' "$tmp/swap") == 1048576:600 ]]
printf sentinel > "$tmp/existing"
if allocate_swap "$tmp/existing" 1 2>/dev/null; then exit 1; fi
[[ $(cat "$tmp/existing") == sentinel ]]
die(){ exit 1; }
ss(){ if [[ $* == *:22 || $* == *":${busy:-none}" ]]; then echo LISTEN; fi; }
CURRENT_IP=192.0.2.1 ADMIN_IP=192.0.2.1 CURRENT_PORT=22 SSH_PORT=22 NODE_PORT=2222 VPN_PORT=443
check_ssh
if (ADMIN_IP=192.0.2.2 check_ssh); then exit 1; fi
if (SSH_PORT=2222 check_ssh); then exit 1; fi
if (busy=443 check_ssh); then exit 1; fi
PANEL_IP=192.0.2.10 VPN_SOURCE=192.0.2.11 PROFILE_NAME='EU Exit'
ufw(){ echo "$*"; }
actual=$(rules allow_rule)
grep -q '^allow from 192.0.2.10 to any port 2222 proto tcp comment POLARNET Panel API$' <<< "$actual"
grep -q '^allow from 192.0.2.11 to any port 443 proto tcp comment POLARNET EU Exit$' <<< "$actual"
echo 'System tests passed'
(
    source <(declare -f upgrade_system | sed '/EUID/d; /source \/etc\/os-release/d; /VERSION_ID/d; s|/run/reboot-required|/nonexistent-polarnet-test|')
    checkpoint=$tmp/state
    apt-get(){ echo "$*"; }
    ok(){ :; }
    hint(){ :; }
    ask(){ return 1; }
    [[ -z $(upgrade_system) ]]
    ask(){ return 0; }
    actions=$(upgrade_system)
    grep -q ' upgrade -y' <<< "$actions"
    grep -q ' update$' <<< "$actions"
    ! grep -q ' install ' <<< "$actions" || exit 1
)
SSH_PORT=22222 NODE_PORT=2222 VPN_PORT=443 LOCAL_PORT=8443 SITE_DOMAIN=test.example.org
VPN_SOURCE=any PROFILE_NAME="RU Bridge"
ports=$(rules allow_rule | awk '{print $7}' | paste -sd,)
[[ $ports == 80,443,2222,8443,22222 ]]
(
    checkpoint=$tmp/state
    source <(declare -f upgrade_system | sed '/EUID/d; /source \/etc\/os-release/d; /VERSION_ID/d; s|/run/reboot-required|"$tmp/reboot-needed"|g')
    apt-get(){ :; }
    systemctl(){ echo "$*" >>"$tmp/reboot-calls"; }
    ask(){ local answer; read -r answer && [[ $answer == y ]]; }
    ok(){ :; }
    hint(){ :; }
    alert(){ :; }
    (upgrade_system <<< $'y\ny')
    [[ ! -e $tmp/reboot-calls ]]
    touch "$tmp/reboot-needed"
    rc=0
    (upgrade_system <<< $'y\nn') || rc=$?
    [[ $rc == 2 && ! -e $tmp/reboot-calls ]]
    (upgrade_system <<< $'y\ny')
    [[ $(cat "$tmp/reboot-calls") == reboot ]]
    echo pending > "$checkpoint/plan"
    rc=0
    (upgrade_system <<< $'y\ny') || rc=$?
    [[ $rc == 2 && $(wc -l < "$tmp/reboot-calls") == 1 ]]
)
