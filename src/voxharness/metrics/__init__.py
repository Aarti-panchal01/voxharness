"""The three things voxharness measures, one module each.

Each metric is a pure function over already-collected turn data. Keeping them
free of any IO makes them fast to unit-test and impossible to make flaky.
"""
