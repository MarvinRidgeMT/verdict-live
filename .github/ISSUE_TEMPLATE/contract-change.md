---
name: Contract change request
about: Propose a change to a schema in contracts/ (incident, runlog, verdict, verify, ...)
title: "contract: <schema> - <change>"
labels: contract
---

## Schema

<!-- e.g. contracts/verdict.schema.json -->

## Change

<!-- Fields added / renamed / removed / retyped. Paste the JSON Schema diff if you have it. -->

## Breaking?

- [ ] No (only a new optional field)
- [ ] Yes: renamed or removed field, new required field, narrower type or enum. `schema_version` must be bumped

## Why

## Who produces / consumes it

<!-- Producer -> consumers (see contracts/README.md). Everyone listed must agree before merge. -->

## Example

<!-- Updated example for contracts/examples/<name>.example.json -->
