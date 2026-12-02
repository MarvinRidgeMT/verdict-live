Test doubles for the S3 gate's two outside calls, used only by agent/tests (conftest puts
`bin/` first on PATH and this folder on PYTHONPATH):
- `bin/kubectl`: answers the server dry run with success, touches nothing.
- `guard/`: stands in for ADD-13's `guard` package (PR #26) and always says allow.
The real gate (agent/gate) has no switch for these; agent/gate/tests cover the real paths.
