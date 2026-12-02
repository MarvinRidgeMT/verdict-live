# Incident inc-fc238753453c (run-8776496145b0)

**Decision:** ask_human (tier 1)

## Possible causes (coverage target 90%)
- networkpolicy_blocks_dependency (1.00) [ev-22099893adf9] [ev-5d8be4788941] [ev-5f258344046e] [ev-71d6fbc33f07] [ev-900c56195020] [ev-beef8ed4bc98] [ev-c5e637af3c41]

## What we know
- Alert HighErrorRate (critical) firing since 2026-12-02T06:22:23.462Z. [ev-5da05d5e59cf]
- Alert HighErrorRate (critical) firing since 2026-12-02T06:22:08.462Z. [ev-a61bfde08a8b]
- First log line containing 'error' in frontend-598f86f67b-wr5w6/server: {"error":"failed to get ads: rpc error: code = Unavailable desc = connection error: desc = \"transport: Error while dialing: dial tcp 10.96.126.159:9555: connect: connection refused\"","http.req.id":"523a3f72-d449-4917-a4f8-90905f9be67b","http.req.method":"GET","http.req.path":"/product/OLJCESPC7Z","message":"failed to retrieve ads","session":"2a894196-ce6b-413e-aee2-85534e8a49a3","severity":"warning","timestamp":"2026-12-02T [ev-05d21cbbd5c4]

**Stopped early:** no_manifest: no manifest under platform/manifests defines NetworkPolicy/boutique/productcatalogservice
