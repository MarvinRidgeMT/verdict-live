"""Offline external test on the public ITBench-AA SRE snapshots (ADD-10).

Ground truth is read only by ``gt`` and ``scorer``. Nothing that an agent can reach
(``snapshot``, ``offline_*``, ``adapter``, the served tools) imports them.
"""
