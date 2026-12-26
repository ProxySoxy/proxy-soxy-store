#!/usr/bin/env bash
# Direct REST example with Bash, curl and jq. No payments, no purchase calls.
set +x
set -euo pipefail

fail() { printf '%s\n' "$1" >&2; exit 1; }
base=${SOXY_PUBLIC_URL:-}
base=${base%/}
[[ "$base" =~ ^https://[a-zA-Z0-9.-]+(:[0-9]{1,5})?$ ||
   "$base" =~ ^http://127\.0\.0\.1(:[0-9]{1,5})?$ ]] || fail 'Set SOXY_PUBLIC_URL to an HTTPS origin.'
[[ ${SOXY_STORE_TOKEN:-} =~ ^[a-zA-Z0-9._~-]{32,256}$ ]] || fail 'Set SOXY_STORE_TOKEN.'
export -n SOXY_STORE_TOKEN
unset SOXY_API_KEY

request() {
    # Give curl the private header through a file descriptor, never through argv.
    # Ignore per-user curl configuration and reject redirects.
    curl -q --silent --show-error --fail --location --max-redirs 0 \
        --connect-timeout 8 --max-time 60 --header 'Accept: application/json' \
        --header @<(printf 'Authorization: Bearer %s\n' "$SOXY_STORE_TOKEN") "$@"
}

case ${1:-catalog} in
    catalog)
        (( $# <= 1 )) || fail 'Usage: bash examples/http.sh [catalog]'
        request "$base/v1/catalog" | jq -e '{items, currency}'
        ;;
    quote)
        (( $# == 4 || $# == 5 )) || fail 'Usage: bash examples/http.sh quote COUNTRY DAYS COUNT [--udp]'
        [[ "$2" =~ ^[A-Z]{2}$ && "$3" =~ ^[1-9][0-9]{0,3}$ && "$4" =~ ^[1-9][0-9]{0,2}$ ]] ||
            fail 'Use an available country, term and quantity.'
        [[ ${SOXY_EXAMPLE_BUYER:-} =~ ^[a-zA-Z0-9][a-zA-Z0-9_.:@-]{0,127}$ ]] ||
            fail 'Set SOXY_EXAMPLE_BUYER to your authenticated customer ID.'
        [[ ${SOXY_EXAMPLE_KEY:-} =~ ^[a-f0-9]{8}-([a-f0-9]{4}-){3}[a-f0-9]{12}$ ]] ||
            fail 'Set SOXY_EXAMPLE_KEY to the original canonical UUID.'
        udp=false
        if (( $# == 5 )); then
            [[ "$5" == --udp ]] || fail 'Expected --udp.'
            udp=true
        fi
        jq -cn --arg country "$2" --argjson days "$3" --argjson count "$4" --argjson udp "$udp" \
            '{buyer_id:env.SOXY_EXAMPLE_BUYER,kind:"purchase",$country,$days,$count,$udp}' |
            request "$base/v1/orders" --header 'Content-Type: application/json' \
                --header "Idempotency-Key: $SOXY_EXAMPLE_KEY" --data-binary @- |
            jq -e '{id, state, amount_minor, currency, expires_at}'
        ;;
    *) fail 'Choose catalog or quote. See docs/API.md.' ;;
esac
