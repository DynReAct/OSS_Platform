# Cost provider

The CostProvider module defines the CostProvider class, which should be thought of as an
interface that must be implemented for each specific scheduling use-case. It contains all
the custom logic for building an objective function for schedules.

---

## **CostProvider** class

::: dynreact.base.CostProvider.CostProvider
    options:
        docstring_style: sphinx
        members_order: source
        show_signature: true
        members:
         - __init__
         - evaluate_order_assignments
         - evaluate_plant_assignments
         - objective_function
         - process_objective_function
         - equipment_status
         - update_transition_costs

For incremental auction transitions, providers can receive
`auction_weight_tons` alongside `next_material`. Use the supplied tonnage for
the remaining target and weight-based planning updates. Keep the representative
material for transition rules and state tracking. Without this optional value,
use the next material's weight or the next order's actual weight.
