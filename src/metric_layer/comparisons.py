"""Comparisons: the previous period as a dashed line, and changes in tables
(contract Part 11, D12).

A stub from F0-seams-11 that keeps today's behaviour: it registers nothing, so
dashboards have no compare option yet. PD1 owns this module from that commit on;
it runs the comparison range from ranges.compare() through the planner and plugs
into the dashboard registries (extensions.py imports it at start).
"""

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"
