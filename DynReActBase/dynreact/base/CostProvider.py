"""
The CostProvider module defines the CostProvider class, which should be thought of as an
interface that must be implemented for each specific scheduling use-case. It contains all
the custom logic for building an objective function for schedules.
"""

from datetime import datetime, timedelta
from typing import Mapping, Sequence

from dynreact.base.impl.ModelUtils import ModelUtils
from dynreact.base.model import Equipment, Order, Material, Snapshot, EquipmentStatus, Site, ProductionPlanning, \
    OrderAssignment, ProductionTargets, EquipmentProduction, ObjectiveFunction, SUM_MATERIAL, MaterialCategory, Lot, \
    PlanningData, PlannedWorkingShift


class CostProvider:
    """
    An interface that must be implemented for each specific scheduling use-case. It contains all
    the custom logic for building an objective function for schedules.
    Implementation expected in package dynreact.cost.<PROFILE>
    """

    def __init__(self,  url: str|None, site: Site):
        self._url = url
        self._site = site

    def transition_costs(self, plant: Equipment, current: Order, next: Order, current_material: Material | None = None, next_material: Material | None = None) -> float:
        """
        Calculates the transition costs for two orders at a given plant. If materials are specified,
        then the transition costs between individual materials are evaluated instead.
        This function does not take into account global constraints and objectives.

        Parameters:
            plant: equipment
            current: order 1
            next: order 2
            current_material: optional material unit belonging to order 1
            next_material: optional material unit belonging to order 2

        Returns:
            the virtual transition costs associated to the order-to-order transition
        """
        raise NotImplementedError

    def assignment_costs(self, equipment: Equipment, order: Order) -> float:
        """
        Costs for assigning an order to a specific equipment. This cost component can be used to define
        equipment preferences for specific orders at a given process stage. It must then be taken into consideration in
        evaluate_equipment_assignments() and update_transition_costs().

        Parameters:
            equipment: equipment
            order: order

        Returns:
            Costs (non-negative float)
        """
        return 0

    def logistic_costs(self, new_equipment: Equipment, order: Order, material: Material | None = None) -> float:
        """
        Calculates the transition costs for an order or individual material from an order to be transported to a new
        equipment.
        """
        return 0

    def evaluate_order_assignments(self, process: str, assignments: Mapping[str, OrderAssignment], targets: ProductionTargets,
                                   snapshot: Snapshot, total_priority: int|None = None, 
                                   orders_custom_priority: Mapping[str, int]|None=None, orders_custom_due_dates: Mapping[str, datetime]|None = None,
                                   previous_orders: Mapping[int, str]|None = None, shifts: Mapping[int, Sequence[PlannedWorkingShift]]|None=None, **kwargs) -> ProductionPlanning:
        """

        Parameters:
            process:
            assignments:

        Returns:
                a production planning instance
        """
        plant_ids = list(targets.target_weight.keys())
        plants = {p.id: p for p in self._site.equipment if p.process == process and p.id in plant_ids}
        track_structure: bool = targets.material_weights is not None and len(targets.material_weights) > 0
        main_category: MaterialCategory|None = ModelUtils.main_category_for_targets(targets.material_weights, self._site.material_categories) if track_structure else None
        order_assignments = {o: ass for o, ass in assignments.items() if ass.equipment in plant_ids}
        unassigned = {o: ass for o, ass in assignments.items() if ass.equipment < 0}
        order_assignments.update(unassigned)
        lots, order_times = ModelUtils.lots_for_assignments(plants, snapshot, order_assignments, targets.period[0], previous_orders=previous_orders, shifts=shifts, lots_active=True)  # XXX why active?
        status: dict[int, EquipmentStatus] = \
            {plant.id: self.evaluate_equipment_assignments(targets.target_weight.get(plant.id, EquipmentProduction(equipment=plant.id, total_weight=0.0)),
                                                process, assignments, snapshot, targets.period, track_structure=track_structure,
                                                main_category=main_category.id if main_category is not None else None,
                                                orders_custom_priority=orders_custom_priority, order_times=order_times,
                                                previous_order=previous_orders.get(plant.id) if previous_orders is not None else None, **kwargs) for plant in plants.values()}
        return self.evaluate_process_planning(process, order_assignments, status, lots, order_times, targets, snapshot, total_priority=total_priority,
                                                orders_custom_priority=orders_custom_priority, orders_custom_due_dates=orders_custom_due_dates, previous_orders=previous_orders,
                                                shifts=shifts, **kwargs)


    def evaluate_process_planning(self, process: str, order_assignments: Mapping[str, OrderAssignment], status: Mapping[int, EquipmentStatus],  
                                   lots: Mapping[int, Sequence[Lot]], order_times: Mapping[str, tuple[datetime, datetime]],
                                   targets: ProductionTargets,
                                   snapshot: Snapshot, total_priority: int|None = None, 
                                   orders_custom_priority: Mapping[str, int]|None=None, orders_custom_due_dates: Mapping[str, datetime]|None = None,
                                   previous_orders: Mapping[int, str]|None = None, shifts: Mapping[int, Sequence[PlannedWorkingShift]]|None=None, **kwargs) -> ProductionPlanning:
        optimization_end: datetime = max([targets.period[1]] + [e for s, e in order_times.values()])
        total_delay = None
        if shifts is not None:
            total_delay = sum([s.planning.due_date_delay for s in status.values()], start=timedelta())
            unassigned = [ass for ass in order_assignments.values() if ass.equipment < 0]
            for empty_ass in unassigned:
                o_id = empty_ass.order
                due_date = orders_custom_due_dates[o_id] if orders_custom_due_dates is not None and o_id in orders_custom_due_dates else snapshot.get_order(o_id, do_raise=True).due_date
                if due_date is not None and due_date < optimization_end:
                    if due_date < targets.period[0]:  # avoid super large impact of very old dates or maybe even erroneous data
                        due_date = targets.period[0]
                    total_delay += (optimization_end - due_date)
        # calc total prio only first time
        if total_priority is None:
            total_priority = 0
            if orders_custom_priority is not None:
                for order_id in order_assignments:
                    my_prio = orders_custom_priority.get(order_id, None)
                    if my_prio is None:
                        my_prio = snapshot.get_order(order_id).priority
                    total_priority += my_prio
            else:
                total_priority = sum(snapshot.get_order(order_id, do_raise=True).priority for order_id in order_assignments)
        track_structure: bool = targets.material_weights is not None and len(targets.material_weights) > 0
        target_structure = targets.material_weights if track_structure else None
        return ProductionPlanning(process=process, order_assignments=order_assignments, equipment_status=status,
                                    target_structure=target_structure, total_priority=total_priority, total_delay=total_delay or timedelta(), previous_orders=previous_orders, lots=lots)


    def update_transition_costs(self, plant: Equipment, current: Order, next: Order, status: EquipmentStatus, snapshot: Snapshot,
                                new_lot: bool, current_material: Material | None = None, next_material: Material | None = None,
                                orders_custom_priority: dict[str, int]|None=None, 
                                orders_custom_due_dates: Mapping[str, datetime]|None = None, 
                                processing_time: tuple[datetime, datetime]|None=None,
                                **kwargs) -> tuple[EquipmentStatus, ObjectiveFunction]:
        """
        Intended to be called by the lot creation, which first needs to check whether a new lot has to be created
        """
        raise NotImplementedError

    # TODO this is meant to be an incremental version of the evaluate_order_assignment method above
    #def transition_costs_stateful(self, plant: Plant, current: Order, next: Order, status: PlantStatus, current_coil: Coil|None = None, next_coil: Coil|None = None) -> tuple[PlantStatus, float]:
    #    """
    #    Calculates the change in the global target function. Needs the current status as input, and delivers the new status as output, alongside the
    #    value of the target function. Typically, the resulting costs will include the stateless transition costs plus
    #    additional global costs.
    #    """
    #    raise Exception("not implemented")

    def evaluate_equipment_assignments(self, equipment_targets: EquipmentProduction, process: str, assignments: Mapping[str, OrderAssignment], snapshot: Snapshot,
                                       planning_period: tuple[datetime, datetime], min_due_date: datetime|None=None,
                                       current_material: Sequence[Material] | None=None,
                                       track_structure: bool=False, main_category: str|None=None,
                                       orders_custom_priority: Mapping[str, int]|None=None,
                                       orders_custom_due_dates: Mapping[str, datetime]|None = None,
                                       order_times: Mapping[str, tuple[datetime, datetime]]|None=None,
                                       previous_order: str|None = None, **kwargs) -> EquipmentStatus:
        """
        Main function to be implemented in derived class taking into account global status.
        Note that this must set the PlantStatus.planning.target_fct value.

        Parameters
            equipment_targets:
            process:
            assignments: order assignments; keys: order ids
            snapshot:
            planning_period: the time interval
            min_due_date:
            track_structure:
            main_category: only relevant if track_structure is true; used for nested structure targets
            orders_custom_priority: user-defined custom priorities
            previous_order:

        Returns:
            information about the equipment status, including the objective function value
        """
        raise NotImplementedError

    def objective_function(self, status: EquipmentStatus) -> ObjectiveFunction:
        "Evaluate the target/objective function for a specific plant status"
        raise NotImplementedError

    def process_objective_function(self, planning: ProductionPlanning) -> ObjectiveFunction:
        """
        Evaluate the objective function for one process. By default, this is the sum of all objective functions
        evaluated on the individual plants, but it is possible to override this behaviour in a derived implementation

        Parameters:
            planning: configuration to be evaluated

        Returns:
            objective function values
        """
        process = planning.process
        all_plants: dict[int, Equipment] = {p.id: p for p in self._site.equipment}
        process_plants: list[EquipmentStatus] \
            = [status for status in planning.equipment_status.values() if status.targets.equipment in all_plants and all_plants[status.targets.equipment].process == process]
        objectives: list[ObjectiveFunction] = [self.objective_function(s) for s in process_plants]
        aggregated = CostProvider.sum_objectives(objectives)
        if planning.target_structure is not None and len(planning.target_structure) > 0:
            structure_costs = self.structure_costs(planning)
            aggregated.structure_deviation = structure_costs
            aggregated.total_value += structure_costs
        if planning.total_delay is not None:
            due_date_costs_weight = self.missed_due_date_costs_parameter()
            if due_date_costs_weight > 0:
                already_considered = aggregated.due_date_missed is not None
                due_date_costs = due_date_costs_weight * planning.total_delay.total_seconds()/24/3600
                # potentially overriding already existing entry;  => it is nevertheless important to consider it in the inidivual plant evaluation step, for short-circuiting bad configurations
                delta = due_date_costs if not already_considered else max(0, due_date_costs - already_considered)
                aggregated.due_date_missed = due_date_costs  
                aggregated.total_value += delta
        priority_costs = self.priority_costs(planning)
        aggregated.priority_costs = priority_costs
        aggregated.total_value += priority_costs
        return aggregated

    def structure_costs(self, planning: ProductionPlanning):
        """
        :param planning
        :return:
        """
        if planning.target_structure is None:
            return 0
        costs_parameter = self.structure_costs_parameter()
        if not isinstance(costs_parameter, float|int) or costs_parameter <= 0:
            return 0
        is_nested: bool = any(isinstance(struct, Mapping) for struct in planning.target_structure.values())
        return self._structure_costs_flat(planning, costs_parameter) if not is_nested else self._structure_costs_nested(planning, costs_parameter)

    def _structure_costs_flat(self, planning: ProductionPlanning, costs_parameter):
        structure: dict[str, dict[str, float]] = ModelUtils.aggregated_structure(self._site, planning)
        deviations_by_category: dict[str, list[dict[str, float]]] = {}  # outer key: category, inner keys: "diff", "target", "value"
        for cl, target in planning.target_structure.items():
            if cl == SUM_MATERIAL:
                continue
            category = next((cat for cat, cl_dict in structure.items() if cl in cl_dict), None)
            if category is None:  # should not happen
                continue
            actual_value: float = structure[category][cl]
            if category not in deviations_by_category:
                deviations_by_category[category] = []
            deviations_by_category[category].append({"diff": target - actual_value, "target": target, "value": actual_value})
        costs = 0
        for cat, results in deviations_by_category.items():
            total_diff = sum(abs(dct["diff"]) for dct in results)
            total_targets = sum(dct["target"] for dct in results)
            if total_targets <= 0:
                raise Exception(f"Targets must be positive, got {total_targets}")
            costs += total_diff / total_targets * costs_parameter
        return costs

    def _structure_costs_nested(self, planning: ProductionPlanning, costs_parameter):
        process = planning.process
        primary_category_id = self._site.lot_creation.processes[process].structure.primary_category
        structure: dict[str, dict[str, dict[str, float]]] = ModelUtils.aggregated_structure_nested(self._site, planning, primary_category_id)
        "Outermost key: class id for main category, middle key: sub category id, innermost key: class id; (special keys \"_sum\" represent the total/aggregated values)."
        deviations_by_category: dict[str, dict[str, list[dict[str, float]]]] = {}  # outer key: category, inner keys: "diff", "target", "value"
        for mastercl, target in planning.target_structure.items():
            if mastercl == SUM_MATERIAL or not isinstance(target, Mapping):
                continue
            deviations_by_category[mastercl] = {}
            for cl, target2 in target.items():
                if cl == SUM_MATERIAL:
                    continue
                # get category to class from structure
                category = next((cat for cat, cl_dict in structure[mastercl].items() if cl in cl_dict), None)
                if category is None:  # should not happen
                    continue
                actual_value: float = structure[mastercl][category][cl]
                if category not in deviations_by_category[mastercl]:
                    deviations_by_category[mastercl][category] = []
                deviations_by_category[mastercl][category].append({"diff": target2 - actual_value, "target": target2, "value": actual_value})
        costs = 0
        for mastercl, cat in deviations_by_category.items():
            for cl, results in cat.items():
                total_diff = sum(abs(dct["diff"]) for dct in results)
                total_targets = sum(dct["target"] for dct in results)
                if total_targets <= 0:
                    raise Exception(f"Targets must be positive, got {total_targets}")
                costs += total_diff / total_targets * costs_parameter
        return costs

    def structure_costs_parameter(self) -> float:
        """
        Overwrite this with a positive value to enable the default structure costs algorithm
        :return:
        """
        return 0

    def priority_costs(self, planning: ProductionPlanning):
        """
        :param planning
        :return:
        """
        costs_parameter = self.priority_costs_parameter()
        if not isinstance(costs_parameter, float|int) or costs_parameter <= 0:
            return 0
        cnt_assigned_orders_prio = sum(status.planning.assigned_priority for status in planning.equipment_status.values())
        cnt_backlog_orders_prio = planning.total_priority      #ass + unass
        unassigned = cnt_backlog_orders_prio - cnt_assigned_orders_prio
        if unassigned <= 0:
            return 0
        costs = unassigned / (1+cnt_assigned_orders_prio) * costs_parameter
        return costs

    def priority_costs_parameter(self) -> float:
        """
        Overwrite this with a positive value to enable the default priority costs algorithm
        :return:
        """
        return 0


    def optimum_possible_costs(self, process: str, num_plants: int):
        return 0

    def missed_due_date_costs_parameter(self) -> float:
        """
        Overwrite with a positive value to enable consideration of due dates in scheduling.
        This is the virtual costs of one day of delay (missed due date)
        """
        return 0

    def path_dependent_costs(self, process: str) -> bool:
        """
        Overwrite in subclass if the optimal sorting of orders depends on global/path-dependent costs.
        """
        return False

    def relevant_fields(self, equipment: Equipment) -> None|list[str]:
        """
        Optional method, for display purposes only. To be overridden in derived class.
        Convention: "order.material_properties.<$FIELD_NAME>", "material.properties.<$FIELD_NAME>"
        :param equipment:
        :return:
        """
        return None

    def planning_state_type(self, equipment: int) -> type:
        return PlanningData

    def equipment_status(self, snapshot: Snapshot, plant: Equipment, planning_period: tuple[datetime, datetime], target_weight: float,
                         material_based: bool = False,
                         current: Order|None=None, previous: Order|None=None,
                         current_material: list[Material] | None = None, track_structure: bool=False) -> EquipmentStatus:
        """
        Get the equipment status, for instance as initial value for an order-sequence evaluation.

        Parameters:
            snapshot:
            plant:
            planning_period  TODO validate that planning_period starts with current snapshot?
            target_weight
            material_based: treat coils as basic unit or orders (default)?
            current: current order; by default this will be determined from the snapshot, but it can also be provided explicitly
            previous: previous order;  by default this will be determined from the snapshot (if this information is available), but it can also be provided explicitly
            current_coils: should only be present if the last order is not assumed to be processed entirely

        Returns:
            the equipment status
        """
        process = self._site.get_process(plant.process, do_raise=True).name_short
        if current is None and current_material is not None and len(current_material) > 0:
            current = snapshot.get_order(current_material[-1].order, do_raise=True)
        if current is None or (material_based and current_material is None):
            inline_coils = snapshot.inline_material.get(plant.id)
            if inline_coils is not None and len(inline_coils) > 0:
                if current is not None and current.id != inline_coils[-1].order:
                    raise Exception("Specified current order does not match current coils' order")
                current = snapshot.get_order(inline_coils[-1].order, do_raise=True)
                current_material = [snapshot.get_material(ocd.material, do_raise=True) for ocd in inline_coils]
            else:
                current_material = []
        if material_based and current_material is None:
            raise Exception("Could not determine current coils")
        assignments: dict[str, OrderAssignment] = {}
        if previous is not None:
            prev_lot = previous.lots.get(process) if previous.lots is not None else None
            prev_lot_idx = previous.lot_positions.get(process) if prev_lot is not None else None
            assignments[previous.id] = OrderAssignment(equipment=plant.id, order=previous.id, lot=prev_lot if prev_lot is not None else plant.name_short + "_X",
                                                      lot_idx=prev_lot_idx if prev_lot_idx is not None else 1)
        if current is not None:
            curr_lot = current.lots.get(process) if current.lots is not None else None
            curr_lot_idx = current.lot_positions.get(process) if curr_lot is not None else None
            assignments[current.id] = OrderAssignment(equipment=plant.id, order=current.id, lot=curr_lot if curr_lot is not None else plant.name_short + "_X",
                                                      lot_idx=curr_lot_idx if curr_lot_idx is not None else 1)
        return self.evaluate_equipment_assignments(EquipmentProduction(equipment=plant.id, total_weight=target_weight),
                                                   plant.process, assignments, snapshot, planning_period,
                                                   current_material=current_material if material_based else None, track_structure=track_structure)

    @staticmethod
    def sum_objectives(objective_functions:list[ObjectiveFunction]) -> ObjectiveFunction:
        all_fields: set[str] = {field for obj in objective_functions for field in obj.model_fields_set}
        field_values = {field: sum(getattr(o, field) or 0 if hasattr(o, field) else 0 for o in objective_functions) for field in all_fields}
        if "total_value" not in field_values:
            field_values["total_value"] = 0
        result = ObjectiveFunction(**field_values)
        return result
