# Equipment module

EQUIPMENT agent: base agent that launches the replicas and replica that bids for materials

---

## Processing duration and late arrivals

Before sending `BID`, an equipment checks that LOG selected it and that its
availability is at or before `round_time`. Its agent ID uses the global
round number, so it can skip rounds. Duplicate or older round announcements
do not reopen bidding. The `BID` payload carries t0 as `auction_start_time`
and the round clock as `start_time`. The material estimates arrival as
`t0 + transport time` and reports any delay relative to the round clock.

Equipment ranks on-time offers ahead of late offers, then by smaller delay
and higher profit. For a confirmed offer with a known arrival, processing
starts at the later of the round clock and the material arrival. When no
arrival estimate is supplied, processing starts at the round clock. In both
cases the next availability is the processing start plus the duration.
Energy pricing uses the same planned processing start when enabled.

Processing duration is calculated from total order length in metres divided
by operation speed in metres per second when both are positive. Otherwise
it uses the assigned tonnage divided by a positive throughput in tonnes per
hour. `EQUIPMENT_TPH` in the STP context overrides the equipment's
`throughput_capacity` from the site model. Site capacity is a nominal estimate.
The energy-only `ENERGY_DEFAULT_TPH` is never used to advance the schedule.
A confirmed order with no usable duration raises an error to LOG even if
the assignment would reach the target tonnage.

## Equipment class
::: dynreact.shortterm.agents.equipment.Equipment
    options:
        docstring_style: sphinx
        show_signature: true
