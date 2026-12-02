# Incident inc-3ed24cc3fbe6 (run-15950a4bfd51)

**Decision:** fixed (tier 0)

## Possible causes (coverage target 90%)
- memory_limit_too_low (1.00) [ev-58811dad8110] [ev-b18df0bcf12f] [ev-6ea14a1feb86] [ev-17deeb9542ce] [ev-3dd43ab42a04] [ev-c82f47b3afa8] [ev-5cde26e5da8f] [ev-4d480c63576f] [ev-34bf5d3bcf6a]

## What we know
- cartservice-55f67b59c7-s4d68/server terminated with reason OOMKilled (exit 137); 4 restarts; memory limit 24Mi. [ev-58811dad8110]
- Alert ContainerOOMKilled (warning) firing since 2026-12-02T01:16:29.417Z. [ev-beab73acd30c]
- apply-and-check: outcome verified, verify pass True (oom). [ev-47ddf4691e19]
