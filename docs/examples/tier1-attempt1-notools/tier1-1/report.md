# Incident inc-252b92d675c6 (run-47611b421221)

**Decision:** ask_human (tier 1)

## Possible causes (coverage target 90%)
- memory_limit_too_low (0.50) [ev-d01becca3328]
- service_selector_mismatch (0.50) [ev-d01becca3328]

## What we know
- Alert HighErrorRate (critical) firing since 2026-12-02T05:47:08.462Z. [ev-bfefd5ab7d29]
- First log line containing 'error' in frontend-598f86f67b-wr5w6/server: {"error":"could not retrieve cart: rpc error: code = Unavailable desc = connection error: desc = \"transport: Error while dialing: dial tcp 10.96.219.236:7070: i/o timeout\"","http.req.id":"480db17a-158a-4ebb-bbf4-9ff950d38f20","http.req.method":"GET","http.req.path":"/product/66VCHSJNUP","message":"request error","session":"76ddfeb2-05c2-474d-8288-b2772a8e5c6b","severity":"error","timestamp":"2026-12-02T05:42:12.128347876Z"} [ev-d01becca3328]

**Stopped early:** 2 causes in the conformal set: a human decides
