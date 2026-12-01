#!/usr/bin/env bash
# Check that the cluster's CNI enforces NetworkPolicy: start a tiny HTTP server in a
# throwaway namespace, confirm a client in another namespace reaches it, apply a
# deny-all-ingress policy, confirm the client is now blocked. Cleans up after itself.
# Exit 0 = enforced, 1 = NOT enforced, 2 = test could not run.
set -euo pipefail
source "$(dirname "$0")/lib.sh"

NS_SRV=netpol-probe-srv
NS_CLI=netpol-probe-cli
IMG=busybox:1.38.0
cleanup() { "${KCTL[@]}" delete ns "$NS_SRV" "$NS_CLI" --ignore-not-found --wait=false >/dev/null 2>&1 || true; }
trap cleanup EXIT

"${KCTL[@]}" create ns "$NS_SRV" >/dev/null
"${KCTL[@]}" create ns "$NS_CLI" >/dev/null
"${KCTL[@]}" -n "$NS_SRV" run srv --image="$IMG" --labels=app=srv --port=8080 \
  --command -- sh -c 'mkdir -p /www && echo ok >/www/index.html && httpd -f -p 8080 -h /www' >/dev/null
"${KCTL[@]}" -n "$NS_SRV" expose pod srv --port=8080 >/dev/null
"${KCTL[@]}" -n "$NS_CLI" run cli --image="$IMG" --command -- sleep 600 >/dev/null
"${KCTL[@]}" -n "$NS_SRV" wait pod/srv --for=condition=Ready --timeout=120s >/dev/null
"${KCTL[@]}" -n "$NS_CLI" wait pod/cli --for=condition=Ready --timeout=120s >/dev/null

probe() { "${KCTL[@]}" -n "$NS_CLI" exec cli -- wget -q -T 3 -O - "http://srv.$NS_SRV.svc:8080/" 2>/dev/null; }

if ! probe | grep -q ok; then echo "baseline request failed; cannot judge enforcement" >&2; exit 2; fi
echo "before policy: reachable"

"${KCTL[@]}" -n "$NS_SRV" apply -f - >/dev/null <<EOF
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: deny-all-ingress}
spec:
  podSelector: {}
  policyTypes: [Ingress]
EOF

for _ in 1 2 3 4 5 6 7 8 9 10; do
  if ! probe | grep -q ok; then
    echo "after deny-all ingress: BLOCKED -> NetworkPolicy is enforced"
    exit 0
  fi
  sleep 2
done
echo "after deny-all ingress: still reachable -> NetworkPolicy is NOT enforced" >&2
exit 1
