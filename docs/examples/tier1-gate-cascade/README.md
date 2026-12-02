# Tier 1 Dec 3 gate: NetworkPolicy cascade, 3 runs (2026-12-02 01:20–02:06 EST)

Train variant: a NetworkPolicy drift on productcatalogservice with the wrong port. Each run injected it through P2 with the cluster lock held for the whole run, waited for P4's incident, ran `python -m agent --approval-policy deny-all` (nothing applied), scored the result, and cleared the fault.

**Result: 3/3 right** (gate: at least 2/3). Every conformal set was exactly `networkpolicy_blocks_dependency` on `NetworkPolicy/boutique/productcatalogservice`.

| Run | verdict-read calls | Code-checked predictions | Skeptic | Frontier tokens | List price |
|---|---|---|---|---|---|
| tier1-1 | 8 | no_traffic true, policy field true | not refuted | 95,755 | $0.204 |
| tier1-2 | 11 | policy field true, endpoints true | not refuted | 121,112 | $0.205 |
| tier1-3 | 6 | no_traffic true ×3, policy field true | not refuted | 73,662 | $0.141 |

The overall decision is `ask_human` because `deny-all` refuses approval by design. Tier 1 itself decided `proceed`, but then stopped with `no_manifest`: this variant's policy exists only in the cluster (drift), and Tier 1 could not yet propose a patch for an object that isn't in Git. That fix path is the next change.
