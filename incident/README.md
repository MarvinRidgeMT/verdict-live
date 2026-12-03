# incident/ (owner: Anish)

Python package `incident`: the Alertmanager webhook receiver. On an alert it snapshots the evidence (alerts, pods, events, log and trace pointers, recent manifest commits, spanmetrics peaks per service) into an `incident.json` that matches `contracts/incident.schema.json` and hands it to the agent. It stores pointers to logs and traces, never log text. It must strip anything that could reveal ground truth (fault labels, annotations, injector names) before writing the file.
