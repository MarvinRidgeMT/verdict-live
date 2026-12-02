"""Verdict Live reproduction tooling: `make doctor`, `make demo`, `make results`, scrub checks.

Owner: Anish (P8). Stdlib only and Python 3.9+ on purpose: `make doctor` has to run on a
fresh machine before uv or the project's virtualenv exist, so it can explain what is missing.
"""
