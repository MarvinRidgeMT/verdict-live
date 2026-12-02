# Incident inc-f2e23b3379f4 (run-8c967e7434b4)

**Decision:** ask_human (tier 1)

## Possible causes (coverage target 90%)
- networkpolicy_blocks_dependency (1.00) [ev-12e03f852621] [ev-3f9d352818cd] [ev-52798b466a3d] [ev-6fb2a616fdf9] [ev-9222ec99148f] [ev-9f12b2757e1f]

## What we know
- Alert HighErrorRate (critical) firing since 2026-12-02T07:05:08.462Z. [ev-3cc0b4d2a3d1]
- Alert HighErrorRate (critical) firing since 2026-12-02T07:04:53.462Z. [ev-164362494343]
- First log line containing 'error' in frontend-598f86f67b-wr5w6/server: {"error":"could not retrieve product: rpc error: code = Unavailable desc = connection error: desc = \"transport: Error while dialing: dial tcp 10.96.178.182:3550: i/o timeout\"","http.req.id":"36f89515-2f8e-4a6e-8bc9-96efd14fe523","http.req.method":"GET","http.req.path":"/product/0PUK6V6EV0","message":"request error","session":"7c60f95a-4865-4b04-a894-681e42ce5073","severity":"error","timestamp":"2026-12-02T07:02:31.530728135 [ev-52798b466a3d]

**Stopped early:** no_manifest: no manifest under platform/manifests defines NetworkPolicy/boutique/productcatalogservice
