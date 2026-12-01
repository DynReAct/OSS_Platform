"""Compatibility for the RAS DGL provider at the stateful HTTP boundary."""

from dynreact.base.CostProvider import CostProvider
from dynreact.base.model import Equipment, EquipmentStatus, Material, ObjectiveFunction, Order, OrderAssignment, Snapshot


def uses_ras_dgl(provider: CostProvider, plant: Equipment) -> bool:
    # The RAS provider is optional in OSS deployments.
    return plant.process in ("DGL", "DO", "CA") and any(
        cls.__module__ == "dynreact.cost.ras.CostCalculatorImpl" and cls.__name__ == "CTCostCalculatorRAS"
        for cls in type(provider).__mro__
    )


def restore_planning(status: EquipmentStatus) -> EquipmentStatus:
    from dynreact.ras.model import PlanningDataRasDGL

    if isinstance(status.planning, PlanningDataRasDGL):
        return status
    fields = status.planning.model_dump() if status.planning is not None else {
        "delta_weight": status.targets.total_weight,
    }
    return status.model_copy(update={"planning": PlanningDataRasDGL.model_validate(fields)})


def start_line(provider: CostProvider, plant: Equipment, status: EquipmentStatus, snapshot: Snapshot,
               next_order: Order, next_coil: Material | None) -> tuple[EquipmentStatus, ObjectiveFunction]:
    assignment = OrderAssignment(equipment=plant.id, order=next_order.id, lot=f"{plant.name_short}_X", lot_idx=1)
    new_status = provider.evaluate_equipment_assignments(
        status.targets, plant.process, {next_order.id: assignment}, snapshot, status.planning_period,
        current_material=[next_coil] if next_coil is not None else None,
        track_structure=status.planning.material_structure is not None,
        main_category=status.planning.main_category,
    )
    weight = next_coil.weight if next_coil is not None else next_order.actual_weight
    # Batch evaluation uses full-order lot weights and an absolute weight deviation.
    new_status.planning.lot_weights = [weight]
    new_status.planning.delta_weight = status.planning.delta_weight - weight
    objective = provider.objective_function(new_status)
    new_status.planning.target_fct = objective.total_value
    return new_status, objective


def continue_order(provider: CostProvider, status: EquipmentStatus, current_coil: Material | None,
                   next_coil: Material | None) -> tuple[EquipmentStatus, ObjectiveFunction]:
    material_ids = list(status.current_material or [])
    if next_coil is None or next_coil.id in material_ids or (current_coil and current_coil.id == next_coil.id):
        return status, provider.objective_function(status)

    if not material_ids and current_coil is not None:
        material_ids.append(current_coil.id)
    material_ids.append(next_coil.id)
    new_status = status.model_copy(update={"current_material": material_ids}, deep=True)
    new_status.planning.delta_weight -= next_coil.weight
    new_status.planning.lot_weights[-1] += next_coil.weight
    objective = provider.objective_function(new_status)
    new_status.planning.target_fct = objective.total_value
    return new_status, objective
