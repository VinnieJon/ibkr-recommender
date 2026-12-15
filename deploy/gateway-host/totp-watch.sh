#!/bin/bash
# Types the live user's one-time code into IB Gateway's second-factor dialog (ADR 0026).
#
# The live login always asks for a second factor: IB Gateway does not support IBC's
# ReadOnlyLogin. Without this script every full login — the weekly one on Sunday at 13:00 Kyiv,
# a reboot, a crash — would wait for the owner to type a code. It runs as tagent, the one user
# that can reach the display (Xvfb is started with -auth) and read the key.
#
# Guards, so that a wrong key can never lock the IBKR user out:
# - at most MAX_ATTEMPTS codes in any hour; after that the dialog is left for a human;
# - never a code with less than MIN_LEFT seconds of its 30 left;
# - the key goes to oathtool on stdin, never on a command line that `ps` would show;
# - the code is never logged.
set -u

KEY_FILE=${KEY_FILE:-/opt/trading-gateway/totp/key}
DIALOG='^Second Factor Authentication$'
MAX_ATTEMPTS=3
MIN_LEFT=5
SETTLE=5
export DISPLAY=${DISPLAY:-:99}
export XAUTHORITY=${XAUTHORITY:-/opt/trading-gateway/.Xauthority}

attempts=()
told_waiting=""

recent_attempts() {
    local now=$1 count=0 t
    for t in "${attempts[@]}"; do
        if (( now - t < 3600 )); then count=$((count + 1)); fi
    done
    echo "$count"
}

while true; do
    win=$(xdotool search --onlyvisible --name "$DIALOG" 2>/dev/null | head -n 1)
    if [[ -z "$win" ]]; then
        told_waiting=""
        sleep 2
        continue
    fi
    # A dialog of this title first asks which device, when the user has more than one; IBC
    # answers it at once (SecondFactorDevice in config.ini). Look again once it has: what is
    # open then asks for the code. Typed into the list, the digits went nowhere (2026-12-05).
    sleep "$SETTLE"
    win=$(xdotool search --onlyvisible --name "$DIALOG" 2>/dev/null | head -n 1)
    if [[ -z "$win" ]]; then
        continue
    fi
    now=$(date +%s)
    if (( $(recent_attempts "$now") >= MAX_ATTEMPTS )); then
        if [[ -z "$told_waiting" ]]; then
            echo "second-factor dialog open after ${MAX_ATTEMPTS} codes in the last hour: left for a human"
            told_waiting=1
        fi
        sleep 30
        continue
    fi
    if [[ ! -s "$KEY_FILE" ]]; then
        if [[ -z "$told_waiting" ]]; then
            echo "second-factor dialog open, but there is no key at ${KEY_FILE}"
            told_waiting=1
        fi
        sleep 30
        continue
    fi
    left=$(( 30 - now % 30 ))
    if (( left < MIN_LEFT )); then
        sleep "$left"
    fi
    if ! code=$(tr -d ' \n\r\t' < "$KEY_FILE" | oathtool --totp -b - 2>/dev/null); then
        echo "oathtool could not make a code from ${KEY_FILE}: is it the base32 key?"
        sleep 60
        continue
    fi
    # No `xdotool windowfocus`: the gateway focuses its dialog itself when it opens, and with no
    # window manager, moving X focus to the dialog's frame takes it from Java's focus proxy
    # (IBC logged "Lost focus" at once, 2026-12-05). The 5 Dec trial typed without it.
    xdotool type --delay 60 "$code"
    xdotool key Return
    unset code
    attempts+=("$(date +%s)")
    echo "a code typed into the second-factor dialog ($(recent_attempts "$(date +%s)") in the last hour)"
    # Let the gateway answer before looking again: the dialog closes on a code it takes.
    sleep 20
done
