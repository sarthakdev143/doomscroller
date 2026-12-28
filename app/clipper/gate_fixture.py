"""Tiny pure-function module used as the oss-scout verifier gate-selftest fixture.

kept dependency-free on purpose: the verifier reverts this file to base and
re-runs the claim command; a code revert must flip the result deterministically.
"""


def gate_sum(values):
    """Sum a list of numbers; empty input sums to 0."""
    total = 0
    for v in values:
        total += v
    return total
