"""Evidence pipeline (Abhinav's part): incident.json -> evidence.json.

Rules first, small SIE models where they beat rules, every SIE call cached, priced and logged.
Entry points: `python -m evidence` (CLI), evidence.pipeline.build, evidence.conformal (cause
sets), evidence.grouping (alert storms), evidence.search (runbooks). See docs/evidence/README.md.
"""
