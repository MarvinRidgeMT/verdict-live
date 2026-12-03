"""SIE policy guard for write tool calls (ADD-13 Part A).

`guard.gate.check_call` scores a proposed write with an SIE GLiClass model
(guard.policy.DEFAULT_MODEL) against five policy labels and returns allow / block / ask_human.
It fails closed: if SIE can't answer, a human decides.
Runtime code here never reads fault ground truth; calibration lives in eval/verdict_eval/.
"""
