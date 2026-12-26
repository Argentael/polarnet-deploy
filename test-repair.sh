#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")"
ROOT=$PWD
for mod in input caddy remnanode firewall ui; do source "deployment/modules/$mod.sh"; done
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
checkpoint=$tmp/plan
mkdir -m 700 "$checkpoint"
die(){ echo "$*" >&2; exit 1; }
ufw(){ if [[ $1 == status ]]; then echo "Status: active"; else echo fixed; fi; }
getent(){
    case $2 in
        none.example.org) return 2 ;;
        multi.example.org) echo '192.0.2.3 STREAM multi' ;;
    esac
    echo '192.0.2.1 STREAM example'
}
ip(){ echo "1: eth0 inet 192.0.2.1/24"; }
docker(){ echo "$*" >> "$tmp/calls"; }
ask(){ local answer; read -r answer && [[ $answer == y ]]; }
preflight(){ check_deployment; }
check_ssh(){ [[ $1 == deployed ]]; }
diagnostics(){ [[ $SITE_DOMAIN == ru03.example.org ]]; check_deployment; }
source <(declare -f deploy_node check_deployment repair_site | sed -e 's/\$EUID == 0 \&\& -t 0/1 == 1/' -e "s|/opt/|$tmp/|g")
prompt ip source <<< $'none.example.org\nmulti.example.org\ntest.example.org'
[[ $REPLY == 192.0.2.1 ]]
CURRENT_IP=192.0.2.1
prompt admin ssh <<< $'192.0.2.5\nadmin.example.org'
[[ $REPLY == 192.0.2.1 ]]
collect_input <<< $'2\n\n\npanel.example.org\n\n\nbridge.example.org\nn'
[[ $PANEL_IP == 192.0.2.1 && $VPN_SOURCE == 192.0.2.1 ]]
collect_input <<< $'1\n\n\npanel.example.org\nru02.example.org\n\n\n\nn'
save_plan
touch "$checkpoint/confirmed"
node_secret=dummy
deploy_node
sha256sum .env compose.yaml > "$tmp/before"
cd "$ROOT"
repair_site <<< $'ru03.example.org\nn'
cd "$ROOT"
grep -Fxq ru02.example.org "$checkpoint/plan"
repair_site <<< $'ru03.example.org\ny'
grep -Fq ru03.example.org Caddyfile
grep -Fq ru03.example.org site/index.html
grep -Fq -- '--force-recreate --no-deps caddy' "$tmp/calls"
sha256sum -c "$tmp/before"
[[ ! -e $checkpoint/plan ]]
echo 'Domain and pending repair tests passed'
(
    curl(){ return 1; }
    sleep(){ :; }
    docker(){ echo "$SITE_DOMAIN retry after 2030-01-02 12:34:56 UTC: limit"; }
    if verify_site >"$tmp/tls" 2>&1; then exit 1; fi
    grep -Fq '2030-01-02 12:34:56 UTC' "$tmp/tls"
)
