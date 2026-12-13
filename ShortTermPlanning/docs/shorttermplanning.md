# short_term_planning module

This program runs the scripts required to start the general agents,
clones them for an auction with the resources indicated by the user,
and starts the auction, waiting for its completion.

## Auction clock and equipment availability

The launcher fixes one UTC reference time, **t0**, when it creates the auction.
Use `auction_start_time` in the Python API, `--start_time` in the CLI, or
**Auction clock start** in the UI. A blank value uses the launch time.
The snapshot still supplies the production state. It does not set the auction clock.
`--results-json` exports t0 as `start_time` for downstream comparisons.

An equipment's initial availability is independent of t0. In
`create_auction()`, set it with `equip_configs[equipment_id]["start_time"]`.
Equipment with a blank availability or an availability at or before t0 can
participate from t0. A future date keeps the equipment idle until the auction
clock reaches it. The launcher sends `start_time` as t0 and sends the optional
equipment availability as `available_from` in its `CREATE` message.

The auction clock progresses as a discrete-event simulation. When the current
participants have closed the round, LOG advances to the earliest availability
among the remaining equipment and invites every equipment available by that
time. If every equipment is initially busy, LOG jumps to the first
availability to open round 0. No wall-clock wait is needed for either jump.
A machine may participate in consecutive rounds, skip several rounds, or
first join after round 0. Multiple machines with the same availability bid
in the same round.

For example, with t0 at 08:00, equipment A available immediately and equipment B
available from 08:20, only A participates at 08:00. If A takes a 30-minute
order arriving at 08:10, A is next available at 08:40. At 08:20 B can
participate while A is still occupied. If B also becomes available at 08:40,
both participate at 08:40.

See [LOG round coordination](log.md#round-coordination) and
[equipment processing duration](equipment.md#processing-duration-and-late-arrivals)
for message fields and failure behavior.

---

## delete_all_topics function
::: dynreact.shortterm.short_term_planning.delete_all_topics
    options:
        docstring_style: sphinx
        show_signature: true
        show_source: false


## run_general_agents function
::: dynreact.shortterm.short_term_planning.run_general_agents
    options:
        docstring_style: sphinx
        show_signature: true
        show_source: false


## create_auction function
::: dynreact.shortterm.short_term_planning.create_auction
    options:
        docstring_style: sphinx
        show_signature: true
        show_source: false


## start_auction function
::: dynreact.shortterm.short_term_planning.start_auction
    options:
        docstring_style: sphinx
        show_signature: true
        show_source: false


## ask_results function
::: dynreact.shortterm.short_term_planning.ask_results
    options:
        docstring_style: sphinx
        show_signature: true
        show_source: false


## end_auction function
::: dynreact.shortterm.common.data.data_functions.end_auction
    options:
        docstring_style: sphinx
        show_signature: true
        show_source: false


## sleep function
::: dynreact.shortterm.short_term_planning.sleep
    options:
        docstring_style: sphinx
        show_signature: true
        show_source: false
