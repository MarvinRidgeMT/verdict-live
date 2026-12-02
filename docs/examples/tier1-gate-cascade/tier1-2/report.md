# Incident inc-7c67fa687d12 (run-175bea595db2)

**Decision:** ask_human (tier 1)

## Possible causes (coverage target 90%)
- networkpolicy_blocks_dependency (1.00) [ev-41d856319c95] [ev-6dbefee50132] [ev-93fdfea2e5ec] [ev-9bdaf075c001] [ev-a43ff9f251a3] [ev-aa7320c09199] [ev-acd30c5b42b1] [ev-ad0f35ce8532]

## What we know
- Alert HighErrorRate (critical) firing since 2026-12-02T06:42:23.462Z. [ev-ad0f35ce8532]
- First log line containing 'error' in frontend-598f86f67b-wr5w6/server: {"error":"failed to get ads: rpc error: code = Unavailable desc = connection error: desc = \"transport: Error while dialing: dial tcp 10.96.126.159:9555: connect: connection refused\"","http.req.id":"80a838d8-71ae-4377-83d2-50699bd19932","http.req.method":"GET","http.req.path":"/product/1YMWWN1N4O","message":"failed to retrieve ads","session":"3eefc6fc-fba4-49e0-a4ff-e8ac88be3a34","severity":"warning","timestamp":"2026-12-02T [ev-a2c78bb66913]

**Stopped early:** no_manifest: no manifest under platform/manifests defines NetworkPolicy/boutique/productcatalogservice
