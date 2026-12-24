# Bash completion for aiov2_ctl

_aiov2_ctl()
{
    local cur prev opts features

    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD-1]}"

    opts="
        --help
        --status
        --power
        --watch
        --crash
        --report
        --home
        --battery
        --app
        --mode
        --power-report
        --power-profile
        --power-auto
        --light-sleep
        --benchmark
        --gui
        --measure
        --install
        --installer
        --extras
        --apply
        --features
        --system-updates
        --repair
        --uninstall
        --update
        --channel
        --check-update
        --autostart
        --no-autostart
        --mesh-on-boot
        --mesh-off-boot
        --boot-rail
        --boot-rails-status
        --sync-firmware-gpio
        --firmware-gpio
        --boot-device
        --add-apps
        --remove-apps
        --setup-sudoers
        --companions
        --doctor
        --fixes
        --marauder
        --wifi
        --modem
        --assess
        --fix-sdr
        --sdr-biastee
        --sdr-owner
        --wifi-monitor
        --sync-rtc
    "

    features="GPS LORA SDR USB"

    if [[ ${COMP_CWORD} -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "${opts} ${features}" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" =~ ^(GPS|LORA|SDR|USB)$ ]] && [[ "${COMP_WORDS[1]}" != "--boot-rail" ]]; then
        COMPREPLY=( $(compgen -W "on off" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--boot-rail" ]]; then
        COMPREPLY=( $(compgen -W "${features}" -- "${cur}") )
        return 0
    fi

    if [[ ${COMP_CWORD} -eq 3 ]] && [[ "${COMP_WORDS[1]}" == "--boot-rail" ]]; then
        COMPREPLY=( $(compgen -W "on off status" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--mesh-on-boot" || "${prev}" == "--light-sleep" || "${prev}" == "--sdr-biastee" || "${prev}" == "--wifi-monitor" ]]; then
        COMPREPLY=( $(compgen -W "on off status" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--sdr-owner" ]]; then
        COMPREPLY=( $(compgen -W "status app adsb ais sdrpp --yes" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--uninstall" ]]; then
        COMPREPLY=( $(compgen -W "--only --packages --dry-run --yes" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--features" ]]; then
        if [[ "${COMP_CWORD}" == 2 ]]; then
            COMPREPLY=( $(compgen -W "packages update refresh --json" -- "${cur}") )
        else
            COMPREPLY=( $(compgen -W "--json --yes" -- "${cur}") )
        fi
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--system-updates" ]]; then
        COMPREPLY=( $(compgen -W "apply --full --on-battery --yes --json" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--fixes" ]]; then
        if [[ "${COMP_CWORD}" == 2 ]]; then
            COMPREPLY=( $(compgen -W "apply --json" -- "${cur}") )
        else
            COMPREPLY=( $(compgen -W "--only --yes --on-battery" -- "${cur}") )
        fi
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--repair" ]]; then
        COMPREPLY=( $(compgen -W "--dry-run --yes" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--install" ]]; then
        COMPREPLY=( $(compgen -W "--pick --all --only --without --dry-run --yes" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--wifi" ]]; then
        COMPREPLY=( $(compgen -W "radios scan" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--modem" ]]; then
        COMPREPLY=( $(compgen -W "status setup up down forget" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--modem" ]]; then
        COMPREPLY=( $(compgen -W "--auto --yes --json" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--assess" ]]; then
        COMPREPLY=( $(compgen -W "posture devices link explain" -- "${cur}") )
        return 0
    fi

    if [[ ${COMP_CWORD} -ge 3 ]] && [[ "${COMP_WORDS[1]}" == "--assess" ]]; then
        COMPREPLY=( $(compgen -W "--mine --iface --bssid --channel --seconds --yes --json" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--iface" ]]; then
        COMPREPLY=( $(compgen -W "wlan0 wlan1" -- "${cur}") )
        return 0
    fi

    if [[ ${COMP_CWORD} -ge 3 ]] && [[ "${COMP_WORDS[1]}" == "--wifi" ]]; then
        COMPREPLY=( $(compgen -W "--iface --json --save" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--crash" ]]; then
        COMPREPLY=( $(compgen -W "list show latest clear --json" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--mode" ]]; then
        COMPREPLY=( $(compgen -W "list aircraft mesh-only walk-survey low-power off" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--app" ]]; then
        COMPREPLY=( $(compgen -W "status restart log" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--report" ]]; then
        COMPREPLY=( $(compgen -W "--save --issue-url" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--home" || "${COMP_WORDS[1]}" == "--battery" ]]; then
        COMPREPLY=( $(compgen -W "--json" -- "${cur}") )
        return 0
    fi

    if [[ "${COMP_WORDS[1]}" == "--crash" ]]; then
        COMPREPLY=( $(compgen -W "--json --yes" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--boot-device" ]]; then
        COMPREPLY=( $(compgen -W "status sd nvme toggle" -- "${cur}") )
        return 0
    fi

    if [[ "${prev}" == "--measure" ]]; then
        COMPREPLY=( $(compgen -W "${features}" -- "${cur}") )
        return 0
    fi

    if [[ ${COMP_CWORD} -ge 3 ]] && [[ "${COMP_WORDS[1]}" == "--measure" ]]; then
        COMPREPLY=( $(compgen -W "--seconds --interval --settle" -- "${cur}") )
        return 0
    fi
}

complete -F _aiov2_ctl aiov2_ctl
