#!/usr/bin/env bash
set -Eeuo pipefail
cd "$(dirname "$0")"
for mod in input caddy ui; do source "deployment/modules/$mod.sh"; done
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
die(){ echo "$*" >&2; exit 1; }
getent(){
    case $2 in
        none.example.org) return 2 ;;
        multi.example.org) echo '192.0.2.3 STREAM multi' ;;
    esac
    echo '192.0.2.1 STREAM example'
}
prompt ip source <<< $'none.example.org\nmulti.example.org\ntest.example.org'
[[ $REPLY == 192.0.2.1 ]]
CURRENT_IP=192.0.2.1
prompt admin ssh <<< $'192.0.2.5\nadmin.example.org'
[[ $REPLY == 192.0.2.1 ]]
collect_input <<< $'2\n\n\npanel.example.org\n\n\nbridge.example.org\nn'
[[ $PANEL_IP == 192.0.2.1 && $VPN_SOURCE == 192.0.2.1 ]]
collect_input <<< $'1\n\n\npanel.example.org\nru02.example.org\n\n\n\nn'
echo "Domain input tests passed"
(
    curl(){ return 1; }
    sleep(){ :; }
    docker(){ echo "$SITE_DOMAIN retry after 2030-01-02 12:34:56 UTC: limit"; }
    if verify_site >"$tmp/tls" 2>&1; then exit 1; fi
    grep -Fq '2030-01-02 12:34:56 UTC' "$tmp/tls"
)
