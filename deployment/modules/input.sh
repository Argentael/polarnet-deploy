ipv4(){
    local n
    local -a parts
    [[ $1 =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || return 1
    IFS=. read -ra parts <<< "$1"
    for n in "${parts[@]}"; do
        [[ $n =~ ^(0|[1-9][0-9]{0,2})$ ]] && ((10#$n <= 255)) || return 1
    done
    (( parts[0] > 0 && parts[0] < 224 && parts[0] != 127 ))
}
resolve_source(){
    local domain=${1%.} records
    domain=${domain,,}
    valid_domain "$domain" || return 1
    command -v getent >/dev/null || { alert 'Use IPv4 here. Domain lookup requires getent.'; return 1; }
    records=$(getent ahostsv4 "$domain" | awk '{print $1}' | sort -u) || records=
    if [[ -z $records || $records == *$'\n'* ]] || ! ipv4 "$records"; then
        alert "Expected one usable IPv4 for $domain. Check DNS or enter the IP."
        return 1
    fi
    REPLY=$records
    hint "$domain -> $REPLY (fixed UFW address)"
}
prompt(){
    local kind=$1 label=$2 default=${3:-}
    while :; do
        if [[ -t 0 ]]; then
        printf '  %-24s %s%-17s%s %s>%s ' "$label" "$cyan" "${default:+[$default]}" "$reset" "$purple" "$reset"
        fi
        read -r REPLY || die 'Input ended'
        REPLY=${REPLY:-$default}
        case $kind in
            domain) REPLY=${REPLY%$'\r'}; REPLY=${REPLY%.}; REPLY=${REPLY,,}; if valid_domain "$REPLY"; then return; fi ;;
            ip|admin)
                if [[ $kind == admin && $REPLY == any ]]; then return 0; fi
                if ipv4 "$REPLY" || resolve_source "$REPLY"; then
                    if [[ $kind == admin && -n ${CURRENT_IP:-} && $REPLY != "$CURRENT_IP" ]]; then
                        alert "SSH source must match this session ($CURRENT_IP)."
                        continue
                    fi
                    return 0
                fi ;;
            port) if [[ $REPLY =~ ^[1-9][0-9]{0,4}$ ]] && ((REPLY<=65535)); then return; fi ;;
        esac
        alert "Invalid $kind. Try again."
    done
}
collect_input(){
    LOCAL_PORT=
    plugins=no
    SITE_DOMAIN=
    menu
    while :; do
        read -rp "  ${purple}>${reset} Select profile: " choice || die 'Input ended'
        case $choice in
            1|01) choice=1; source ./deployment/profiles/ru-bridge.sh; break ;;
            2|02) choice=2; source ./deployment/profiles/eu-exit.sh; break ;;
            0) hint 'Cancelled.'; exit 0 ;;
            *) alert 'Choose 1, 2 or 0.' ;;
        esac
    done
    section '02 / 03' "SERVER CONFIGURATION  /  $PROFILE_NAME"
    hint 'Enter accepts the value in brackets.'
    hint 'SSH: Enter allows any source. Use your IPv4 or domain to restrict.'
    echo
    prompt port 'Current SSH port' "${CURRENT_PORT:-22}"; SSH_PORT=$REPLY
    prompt admin 'SSH IP / domain / any' "any"; ADMIN_IP=$REPLY
    prompt ip 'Panel IP or domain'; PANEL_IP=$REPLY
    if [[ $choice == 1 ]]; then
        hint 'Self-steal: point the domain A record here. Reserve TCP 80 and local 9443.'
        prompt domain 'Bridge domain'; SITE_DOMAIN=$REPLY
        [[ $SSH_PORT != 80 && $SSH_PORT != 9443 ]] || die 'SSH conflicts with Caddy'
    fi
    while :; do
        prompt port 'Node API port' 2222; NODE_PORT=$REPLY
        prompt port 'VPN TCP port' 443; VPN_PORT=$REPLY
        if [[ -n $SITE_DOMAIN && :$NODE_PORT:$VPN_PORT: =~ :(80|9443): ]]; then
            alert 'TCP 80 and 9443 are reserved for Caddy.'
            continue
        fi
        if [[ $NODE_PORT != "$SSH_PORT" && $VPN_PORT != "$SSH_PORT" && $VPN_PORT != "$NODE_PORT" ]]; then break; fi
        alert 'Ports must differ.'
    done
    if [[ $choice == 1 ]]; then
        while :; do
            prompt port 'LOCAL TCP port' 8443
            if [[ :$SSH_PORT:$VPN_PORT:$NODE_PORT:80:9443: != *":$REPLY:"* ]]; then
                LOCAL_PORT=$REPLY
                break
            fi
            alert 'LOCAL port conflicts with another service.'
        done
    fi
    if [[ $VPN_SOURCE == bridge ]]; then prompt ip 'Bridge IP or domain'; VPN_SOURCE=$REPLY; fi
    if ask '  Allow node plugins to manage host networking (NET_ADMIN)?'; then plugins=yes; fi
}
