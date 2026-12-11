"""Nova oracle: minimal tree-walk interpreter for the Nova subset.

ints (i64, checked) / bool / string, fn / if / while / return,
left-to-right evaluation, FakeWorld print, traps exit 101 -- plus the
Model B concurrency subset (scope/spawn/join/select/shield/chan) driven
by the deterministic scheduler in src/runtime/scheduler.py.
See README.md in this directory for the exact subset and non-goals.
"""
from .interpreter import (ChanValue, FakeWorld, HandleValue, ParseError,
                          RunResult, Trap, run_source)

__all__ = ["ChanValue", "FakeWorld", "HandleValue", "ParseError",
           "RunResult", "Trap", "run_source"]
