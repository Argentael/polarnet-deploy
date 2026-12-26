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
        read -r REPLY || { [[ $kind == toggle ]] || die 'Input ended'; REPLY=N; }
        if [[ ${navigating:-no} == yes ]]; then
            case ${REPLY,,} in b|back) REPLY=back; return 0 ;; q) exit 0 ;; esac
        fi
        REPLY=${REPLY:-$default}
        case $kind in
            toggle) case ${REPLY,,} in y|yes) REPLY=yes; return ;; n|no) REPLY=no; return ;; esac ;;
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
    local navigating=yes step=${1:-0}
    while ((step < 9)); do
        case $step in
            0)
                LOCAL_PORT= SITE_DOMAIN= plugins=no
                menu
                read -rp "  ${purple}>${reset} Select profile: " choice || die 'Input ended'
                case $choice in
                    1|01) choice=1; source ./deployment/profiles/ru-bridge.sh ;;
                    2|02) choice=2; source ./deployment/profiles/eu-exit.sh ;;
                    0|b|q) hint 'Cancelled.'; exit 0 ;;
                    *) alert 'Choose 1, 2 or 0.'; continue ;;
                esac
                section '02 / 03' "SERVER CONFIGURATION  /  $PROFILE_NAME"
                hint 'Enter accepts defaults. b = back, q = cancel.'
                hint 'SSH: Enter allows any source. Use your IPv4 or domain to restrict.'
                step=1
                continue ;;
            1) prompt port 'Current SSH port' "${CURRENT_PORT:-22}" ;;
            2) prompt admin 'SSH IP / domain / any' any ;;
            3) prompt ip 'Panel IP or domain' ;;
            4) hint 'Self-steal: point the domain A record here. Reserve TCP 80 and local 9443.'
               prompt domain 'Bridge domain' ;;
            5) prompt port 'Node API port' 2222 ;;
            6) prompt port 'VPN TCP port' 443 ;;
            7) if [[ $choice == 1 ]]; then prompt port 'LOCAL TCP port' 8443
               else prompt ip 'Bridge IP or domain'; fi ;;
            8) prompt toggle 'Allow node plugins to manage host networking (NET_ADMIN)?' N ;;
        esac
        if [[ $REPLY == back ]]; then
            step=$((step-1))
            if [[ $step == 4 && $choice == 2 ]]; then step=3; fi
            continue
        fi
        case $step in
            1) if [[ $choice == 1 && ( $REPLY == 80 || $REPLY == 9443 ) ]]; then
                   alert 'SSH conflicts with Caddy'; continue
               fi
               SSH_PORT=$REPLY ;;
            2) ADMIN_IP=$REPLY ;;
            3) PANEL_IP=$REPLY ;;
            4) SITE_DOMAIN=$REPLY ;;
            5) NODE_PORT=$REPLY ;;
            6) VPN_PORT=$REPLY
               if [[ -n $SITE_DOMAIN && :$NODE_PORT:$VPN_PORT: =~ :(80|9443): ]]; then
                   alert 'TCP 80 and 9443 are reserved for Caddy.'
                   step=5; continue
               fi
               if [[ $NODE_PORT == "$SSH_PORT" || $VPN_PORT == "$SSH_PORT" || $VPN_PORT == "$NODE_PORT" ]]; then
                   alert 'Ports must differ.'; step=5; continue
               fi ;;
            7) if [[ $choice == 2 ]]; then VPN_SOURCE=$REPLY
               elif [[ :$SSH_PORT:$VPN_PORT:$NODE_PORT:80:9443: == *":$REPLY:"* ]]; then
                   alert 'LOCAL port conflicts with another service.'; continue
               else LOCAL_PORT=$REPLY; fi ;;
            8) plugins=$REPLY ;;
        esac
        step=$((step+1))
        if [[ $step == 4 && $choice == 2 ]]; then step=5; fi
    done
}
