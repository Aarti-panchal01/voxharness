"""voxharness — CI harness that tests voice AI agents over real phone calls.

Public surface is intentionally small. Most callers use the CLI
(``voxharness dial``). Library callers can build a run directly:

    from voxharness.scenario import load_scenario
    from voxharness.drivers.mock import MockAgentConnection, MockNaturalnessJudge
    from voxharness.runner import run_scenario

    scenario = load_scenario("examples/english-smoke.yaml")
    result = run_scenario(scenario, MockAgentConnection(), MockNaturalnessJudge())
"""

__version__ = "0.1.0"
