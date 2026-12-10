# code-server's disable-telemetry stops VS Code's own telemetry, not its extensions'.
# This user setting stops both; a value the user set is kept.
(
    settings="${HOME}/.local/share/code-server/User/settings.json"
    mkdir -p "$(dirname "${settings}")"
    [ -s "${settings}" ] || echo '{}' >"${settings}"
    if jq 'if has("telemetry.telemetryLevel") then . else . + {"telemetry.telemetryLevel": "off"} end' \
        "${settings}" >"${settings}.tmp" 2>/dev/null; then
        mv "${settings}.tmp" "${settings}"
    else
        rm -f "${settings}.tmp"
    fi
)
