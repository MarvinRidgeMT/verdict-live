"""S3 safety gate: write tools, the gate, approval and the apply path.

Flow for one fix (each step writes run-log lines; nothing reaches the cluster before approval):

    propose (mcp_write / proposal.new_patch)  ->  gate.run_gate  ->  approval.decide
        ->  apply.apply_approved  (verify.apply_and_check, P3)

The gate is the first layer; RBAC and the admission policy inside the cluster are backstops.
"""
