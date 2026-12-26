valid_domain(){
    local label
    local -a labels
    [[ ${#1} -le 253 && $1 =~ ^[a-z0-9.-]+\.[a-z]{2,63}$ ]] || return 1
    IFS=. read -ra labels <<< "$1"
    for label in "${labels[@]}"; do
        [[ $label =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] || return 1
    done
}
check_site(){
    local port listeners
    for port in 80 9443; do
        listeners=$(ss -H -ltn "sport = :$port")
        [[ -z $listeners ]] || die "TCP $port is already used"
    done
    check_site_dns
}
check_site_dns(){
    local records local_ips answer
    while :; do
        local_ips=$(ip -4 -o addr show scope global | awk '{split($4,a,"/"); print a[1]}')
        [[ -n $local_ips ]] || die 'No global IPv4 found on this VPS'
        records=$(getent ahostsv4 "$SITE_DOMAIN" | awk '{print $1}' | sort -u) || records=
        if [[ -n $records && $records != *$'\n'* ]] && grep -Fxq "$records" <<< "$local_ips"; then
            ok "DNS verified for $SITE_DOMAIN ($records)"
            return 0
        fi
        alert "Point $SITE_DOMAIN to one IPv4 address on this VPS."
        hint "DNS  ${records:-no IPv4 found}"
        hint "VPS  $local_ips"
        hint '[Enter] Check again   [1] Change domain   [0] Cancel'
        read -rp '  Select action > ' answer || die 'Input ended during DNS check'
        case $answer in
            "") continue ;;
            1|01) prompt domain 'Bridge domain'; SITE_DOMAIN=$REPLY ;;
            0|00) hint 'Cancelled.'; exit 0 ;;
            *) alert 'Press Enter, 1 or 0.' ;;
        esac
    done
}
site_preview(){
    hint "Self-steal / $SITE_DOMAIN / HTTP-01 on TCP 80"
    hint "Panel REALITY: target 127.0.0.1:9443, xver 0, serverNames [\"$SITE_DOMAIN\"]"
}
render_site(){
    valid_domain "$SITE_DOMAIN" || die 'Invalid site domain'
    mkdir site
    cat > site/index.html <<HTML
<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>$SITE_DOMAIN</title>
<style>body{margin:0;display:grid;place-items:center;min-height:100vh;background:#091324;color:#e3efff;font:clamp(16px,3vw,32px) system-ui}main{text-align:center}small{color:#8fe6d3}</style>
<main><small>● Online</small><h1>$SITE_DOMAIN</h1></main></html>
HTML
    cat > Caddyfile <<CADDY
{
    admin off
    auto_https disable_redirects
    servers {
        protocols h1 h2
    }
}

http://$SITE_DOMAIN {
    redir https://$SITE_DOMAIN${VPN_PORT:+:$VPN_PORT}{uri} permanent
}

https://$SITE_DOMAIN:9443 {
    bind 127.0.0.1
    tls {
        issuer acme {
            disable_tlsalpn_challenge
        }
    }
    root * /srv
    file_server
}
CADDY
}
write_site(){
    render_site
    cat >> compose.yaml <<'YAML'
  caddy:
    image: caddy:2.11.4
    restart: always
    network_mode: host
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - ./site:/srv:ro
      - caddy_data:/data
    logging:
      driver: local
      options:
        max-size: "10m"
        max-file: "3"
volumes:
  caddy_data:
YAML
}
verify_site(){
    local attempt
    for attempt in {1..15}; do
        if curl --noproxy '*' -fs --max-time 2 --resolve "$SITE_DOMAIN:9443:127.0.0.1" "https://$SITE_DOMAIN:9443/" | grep -Fq "<h1>$SITE_DOMAIN</h1>"; then
            ok 'Local HTTPS verified'
            site_preview
            return
        fi
        sleep 2
    done
    local retry
    retry=$(docker compose logs --no-color --tail 80 caddy 2>/dev/null | grep -F "$SITE_DOMAIN" |
        sed -nE 's/.*retry after ([0-9-]+ [0-9:]+ UTC).*/\1/p' | tail -1) || retry=
    if [[ -n $retry ]]; then
        alert "Last certificate rate limit. Retry after $retry."
    fi
    hint 'Pending RU setup: use [3] to retry or [8] to change the domain.'
    alert 'Local HTTPS not verified yet. Check DNS, TCP 80 and docker compose logs caddy in /opt/remnanode.'
    site_preview
    return 1
}

# Stage only public site files and checkpoint metadata. Keep .env and volumes in place.
stage_repair(){
    local stage old_domain=$1
    stage=$(mktemp -d "$checkpoint/.repair.XXXXXXXX")
    (cd "$stage" && render_site)
    cp Caddyfile "$stage/old-caddy"
    cp site/index.html "$stage/old-page"
    cp "$checkpoint/plan" "$stage/old-plan"
    cp "$checkpoint/deploy.sha256" "$stage/old-hash"
    sha256sum compose.yaml .env > "$stage/base"
    [[ $(sed -n '5p' "$stage/old-plan") == "$old_domain" ]] || die 'Saved domain changed'
    sed "5c$SITE_DOMAIN" "$stage/old-plan" > "$stage/plan"
    cat "$stage/base" > "$stage/hash"
    (cd "$stage" && sha256sum Caddyfile site/index.html) >> "$stage/hash"
    docker compose -f compose.yaml run --rm --no-deps -v "$stage/Caddyfile:/tmp/polarnet.Caddyfile:ro" \
        caddy caddy validate --adapter caddyfile --config /tmp/polarnet.Caddyfile
    mv -T "$stage" "$checkpoint/repair"
}
replace_repair_file(){
    local src=$1 dest=$2 previous=$3 tmp
    [[ -f $dest && ! -L $dest ]] || die "Unexpected path: $dest"
    if cmp -s "$src" "$dest"; then return 0; fi
    cmp -s "$previous" "$dest" || die "File changed during repair: $dest"
    tmp=$(mktemp "$dest.XXXXXXXX")
    cp -p "$src" "$tmp"
    mv -T "$tmp" "$dest"
}
apply_repair(){
    local job=$checkpoint/repair
    sha256sum --status -c "$job/base" || die 'Compose or node key changed. Inspect deployment.'
    replace_repair_file "$job/Caddyfile" Caddyfile "$job/old-caddy"
    replace_repair_file "$job/site/index.html" site/index.html "$job/old-page"
    replace_repair_file "$job/plan" "$checkpoint/plan" "$job/old-plan"
    replace_repair_file "$job/hash" "$checkpoint/deploy.sha256" "$job/old-hash"
    check_deployment
    docker compose -f compose.yaml up -d --force-recreate --no-deps caddy
    mv -T "$job" "$checkpoint/previous-site-$(date +%s%N)"
}
repair_site(){
    local old_domain target
    [[ $EUID == 0 && -t 0 ]] || die 'Use root in an interactive SSH terminal'
    [[ -s $checkpoint/plan && -s $checkpoint/deploy.sha256 && -f $checkpoint/confirmed &&
       $(head -1 "$checkpoint/plan") == 1 ]] || die 'Requires pending RU deployment with confirmed UFW. For earlier stages use [3].'
    [[ -d /opt/remnanode && ! -L /opt/remnanode ]] || die 'Missing original installation'
    if [[ -d $checkpoint/repair ]]; then
        restore_plan
        cd /opt/remnanode
        target=$(sed -n '5p' "$checkpoint/repair/plan")
        valid_domain "$target" || die 'Invalid recovery domain'
        ask "  Complete interrupted domain switch to $target?" || return 0
        apply_repair
        SITE_DOMAIN=$target
    else
        preflight
        restore_plan
        check_ssh deployed
        cd /opt/remnanode
        old_domain=$SITE_DOMAIN
        grep -Fqx "https://$old_domain:9443 {" Caddyfile || die 'Domain and deployment differ'
        hint "Current bridge: $old_domain"
        prompt domain 'New bridge domain'
        SITE_DOMAIN=$REPLY
        check_site_dns
        [[ $SITE_DOMAIN != "$old_domain" ]] || die 'Same domain. Choose [3] to retry HTTPS.'
        site_preview
        hint 'Only Caddy and the local installation plan change. Update DNS and Panel separately.'
        ask "  Switch $old_domain to $SITE_DOMAIN and restart Caddy?" || return 0
        verify_plan
        check_deployment
        stage_repair "$old_domain"
        apply_repair
    fi
    diagnostics
    clear_plan
    mark_done 2; mark_done 4; mark_done 8
    ok 'Local setup complete. Continue with menu 5, 6 or 7.'
}
