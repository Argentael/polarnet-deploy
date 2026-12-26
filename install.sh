#!/usr/bin/env bash
if [ -z "${BASH_VERSION:-}" ]; then
    echo 'Use bash install.sh --dry-run or bash install.sh --apply' >&2
    exit 2
fi
set +x
set -Eeuo pipefail
export LC_ALL=C
readonly POLARNET_VERSION=0.7.10
die(){ printf 'ERROR: %s\n' "$*" >&2; exit 1; }
ask(){
    local answer
    while read -rp "$1 [y/N] " answer; do
        case ${answer,,} in
            y|yes) return 0 ;;
            n|no|"") return 1 ;;
            *) alert "Enter y or n" ;;
        esac
    done
    return 1
}
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd "$ROOT"
for module in ui caddy input system network docker ssh firewall fail2ban remnanode diagnostics panel; do
    source "./deployment/modules/$module.sh"
done
readonly checkpoint=/var/lib/polarnet-installer
resume=no
[[ $# -le 1 ]] || die 'Use --upgrade, --dry-run, --apply, --check, --register, --pair, --attach or --resume'
apply=no
session_dir=
run_action(){
    case ${1:---dry-run} in
        -h|--help)
            banner 'HELP'
            show_actions help
            hint 'bash install.sh --dry-run   Preview only, no system changes'
            exit 0 ;;
        --upgrade)
            banner 'UBUNTU PACKAGES'
            upgrade_system
            exit 0 ;;
        --pair|--attach)
            banner 'PANEL SETUP'
            panel_login
            panel_call "${1#--}"
            if [[ $1 == --pair ]]; then mark_done 6; else mark_done 7; fi
            unset panel_token
            exit 0 ;;
        --register) apply=yes; banner "NODE REGISTRATION"; register_existing; mark_done 5; exit 0 ;;
        --check) check_existing; exit 0 ;;
        --resume) apply=yes; resume=yes ;;
        --apply) apply=yes ;;
        --dry-run) apply=no ;;
        *) die 'Use --upgrade, --dry-run, --apply, --check, --register, --pair, --attach or --resume' ;;
    esac
    if [[ $resume == yes ]]; then
        banner 'RESUME'
    else
        banner
        installation_plan
    fi
    if [[ $apply == yes ]]; then
        if [[ $resume == yes ]]; then
            preflight
            restore_plan
        else
            [[ ! -e /run/reboot-required ]] || die 'Reboot Ubuntu before installing node services.'
            preflight
            hint 'Use a dedicated VPS without existing containers or firewall rules.'
            ask '  Install node services on this VPS?' || exit 0
            section 'PREP' 'NODE DEPENDENCIES'
            prepare_system
            ok 'Packages ready'
        fi
    fi

    if [[ $resume == no ]]; then collect_input; fi
    while :; do
        if [[ $apply == yes && -n $SITE_DOMAIN ]]; then
            if [[ $resume != yes || ! -f $checkpoint/deploy.sha256 || ! -d /opt/remnanode ]]; then
                check_site
            fi
        fi
        section '03 / 03' "REVIEW  /  $PROFILE_NAME"
        preview_firewall
        hint "Node plugins (NET_ADMIN): $plugins"
        if [[ -n $SITE_DOMAIN ]]; then site_preview; fi
        if [[ $apply == no ]]; then
            ok 'Preview complete. No system changes made.'
            exit 0
        fi
        if [[ $resume == yes && -f $checkpoint/deploy.sha256 && -d /opt/remnanode ]]; then check_ssh deployed; else check_ssh; fi
        if [[ $resume == yes ]]; then
            ask '  Deploy this profile with the firewall rules above?' || exit 0
            break
        fi
        read -rp '  Deploy with these firewall rules? [y/N/b] ' answer || exit 0
        case ${answer,,} in
            y|yes) break ;;
            b|back) collect_input 8 ;;
            n|no|q|"") exit 0 ;;
            *) alert 'Enter y, n or b.' ;;
        esac
    done
    if [[ $resume == yes && -f $checkpoint/deploy.sha256 && -d /opt/remnanode ]]; then
        verify_plan
        check_deployment
        cd /opt/remnanode
        start_node
        diagnostics
        clear_plan
        mark_done 2
        hint 'Deployment recovered. Use menu 5, 6 or 7 for panel setup.'
        exit 0
    fi
    if [[ $resume == no ]]; then
        run_step 01 'Swap configuration' configure_swap
        run_step 02 'Network tuning' configure_network
        run_step 03 'Docker Engine & Compose' install_docker
        check_ssh
    fi
    run_step 04 'Firewall & SSH access check' configure_firewall
    run_step 05 'Fail2ban' configure_fail2ban
    auto_panel=no
    if ask "  Get node key via Panel API?"; then
        auto_panel=yes
        panel_login
        unset node_secret
        while ! node_secret=$(panel_call key); do
            ask "  Key request failed. Enter Panel URL and token again?" || die "Retry with --resume"
            panel_login
        done
    else
        read_secret
    fi
    run_step 06 'Remnawave Node' deploy_node
    run_step 07 'Local diagnostics' diagnostics
    clear_plan
    mark_done 2
    if [[ $auto_panel == yes ]]; then
        section 'PANEL' 'NEXT STEP'
        hint '[5] Register now using a profile already configured for this node'
        hint '[6] Create a new RU + EU pair (both servers must be ready)'
        if [[ -n $SITE_DOMAIN ]]; then
            hint '[7] Connect this bridge to an existing EU Exit using a template'
        fi
        hint '[0] Finish now and register later'
        while :; do
            read -rp '  Select action [0] > ' choice || choice=0
            case $choice in
                ""|0|00) hint 'Installed. Register later using menu 5, 6 or 7.'; break ;;
                5|05) register_node; mark_done 5; break ;;
                6|06) panel_call pair; mark_done 6; break ;;
                7|07) if [[ -n $SITE_DOMAIN ]]; then panel_call attach; mark_done 7; break; fi ;;
            esac
            alert 'Choose one of the listed actions.'
        done
        unset panel_token
    fi
}

if [[ $# == 0 && -t 0 ]]; then
    session_dir=$(mktemp -d)
    trap 'rm -rf -- "$session_dir"' EXIT
    while :; do
        main_menu
        # Keep errexit active inside each action, including its nested functions.
        # An if/OR list around the subshell would silently suppress it.
        set +e
        ( set -e; run_action "$choice" )
        result=$?
        set -e
        if (( result != 0 )); then
            alert "Action stopped (exit $result). Review the output above."
        fi
    done
else
    run_action "$@"
fi
