#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
source deployment/modules/input.sh
source deployment/modules/caddy.sh
source deployment/modules/remnanode.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
die(){ exit 1; }
hint(){ :; }
alert(){ :; }
ok(){ :; }
for bad in localhost 'a..org' '-a.org' 'a-.org' 'a.org:443' '127.0.0.1' 'a.org{}'; do
    if valid_domain "$bad"; then exit 1; fi
done
getent(){ echo "192.0.2.1 STREAM example"; }
ip(){ echo "1: eth0 inet ${address:-192.0.2.1}/24"; }
ss(){ if [[ $* == *":${busy:-none}" ]]; then echo LISTEN; fi; }
SITE_DOMAIN=ru.example.com VPN_PORT=443 NODE_PORT=2222
check_site
if (address=192.0.2.2 check_site </dev/null); then exit 1; fi
(
    getent(){ [[ $2 == corrected.example.com ]] || return 2; echo "192.0.2.1 STREAM example"; }
    check_site <<< $'1\ninvalid\ncorrected.example.com'
    [[ $SITE_DOMAIN == corrected.example.com && $VPN_PORT == 443 ]]
)
(
    getent(){
        if [[ ! -e tried ]]; then touch tried; echo "192.0.2.2 STREAM example"
        else echo "192.0.2.1 STREAM example"; fi
    }
    check_site <<< ""
    [[ -e tried && $SITE_DOMAIN == ru.example.com ]]
)
( address=192.0.2.2 check_site <<< 0; exit 1 )
for busy in 80 9443; do
    if (check_site); then exit 1; fi
done
docker(){ echo "$*" >> calls; }
for profile in ru eu; do
    mkdir "$profile"
    (
        cd "$profile"
        plugins=yes
        if [[ $profile == eu ]]; then SITE_DOMAIN=''; plugins=no; fi
        node_secret=dummy
        checkpoint=$tmp/$profile/checkpoint
        mkdir "$checkpoint"
        source <(declare -f deploy_node check_deployment | sed "s|/opt/|$tmp/$profile/|g")
        deploy_node
        check_deployment
        echo changed >> compose.yaml
        if (check_deployment); then exit 1; fi
        sed -i '$d' compose.yaml
        check_deployment
        grep -q 'up -d' calls
        grep -q 'soft: 1048576' compose.yaml
        if [[ $plugins == yes ]]; then grep -q NET_ADMIN compose.yaml; else ! grep -q NET_ADMIN compose.yaml || exit 1; fi
        if [[ $profile == ru ]]; then
            grep -q 'caddy validate' calls
            grep -q 'bind 127.0.0.1' Caddyfile
            grep -q 'ru.example.com' site/index.html
            grep -q 'caddy_data:/data' compose.yaml
        else
            [[ ! -e Caddyfile ]]
            if grep -q caddy compose.yaml calls; then exit 1; fi
        fi
    )
done
echo 'Caddy template tests passed'
