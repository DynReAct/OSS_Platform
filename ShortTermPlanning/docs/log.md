# Log module

First Prototype of Kubernetes oriented solution for the LOG service

---

## Round coordination

The LOG agent waits for the configured number of replicas to respond to `PING`.
Equipment registers its initial `available_from` on `PINGANSWER`, including
equipment that will sit out the first round. This startup check is distinct
from the per-round barrier, which includes only the selected participants.

- `START` and `NEXTROUND` carry the global `round` number, the ISO 8601
  `round_time`, and the selected equipment IDs in `equipments`.
- After confirming a material and calculating its next availability, a
  continuing equipment sends `ROUNDEND` with the round it just closed and its
  new `available_from`. LOG accepts one closure per participant per round.
  Nonparticipants and repeated or stale closures do not count.
- An equipment sends `EQUIPMENTFINISHED` when it reaches its target or has no
  bids left. LOG removes it from future rounds. The auction is complete when
  every registered equipment has finished.
- `DYNREACT_ROUND_TIMEOUT` defaults to 600 wall-clock seconds. LOG logs and
  sends `EXIT` to overdue participants and excludes them from future rounds.
  Equipment still waiting for its planned availability is outside this timeout.
- An assignment with an unknown processing duration follows the fatal
  `RECIEVEERROR` path. LOG records the equipment, material and input values,
  clears the incomplete results and ends the auction.

## Log files, rotation and retention

Every auction has its own LOG agent, which stores all the messages of the topic in `<LOG_FILE_PATH>/<topic>.log`.
Every message is stored: those without `payload.identifier` get `-` as identifier, and those without
`payload.msg` are stored as their JSON payload.

Two mechanisms keep the folder from growing without limit:

* **Rotation.** Each log file rotates weekly (Monday, UTC) into `<topic>.<YYYY-MM-DD>.log`, and only the
  newest rotated files are kept.
* **Retention.** The parent LOG removes, at startup and then every hour, the `*.log` files of the folder
  that have not been written for a number of days, which cleans the files of finished auctions. Its own
  file is never removed. Every removal is recorded in its log.

| Variable | Default | Description |
| --- | --- | --- |
| `DYNREACT_LOG_ROTATE_WHEN` | `W0` | Rotation of the files: `W0`-`W6` (weekly, `W0` is Monday), `midnight` (daily)... |
| `DYNREACT_LOG_BACKUP_COUNT` | `8` | Rotated files kept for each log file. Zero keeps all of them. |
| `DYNREACT_LOG_RETENTION_DAYS` | `30` | Days without writing after which a log file is removed. Zero or negative disables the purge. |

---

## Log class

::: dynreact.shortterm.agents.log.Log
    options:
        docstring_style: google
        show_signature: true
        show_source: false

## LogWithExtensionHandler class

::: dynreact.shortterm.agents.log.LogWithExtensionHandler
    options:
        docstring_style: google
        show_signature: true
        show_source: false

## purge_old_logs function

::: dynreact.shortterm.agents.log.purge_old_logs
    options:
        docstring_style: google
        show_signature: true
        show_source: false
