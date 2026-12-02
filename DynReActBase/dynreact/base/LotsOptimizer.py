"""
The LotsOptimizer module contains the interface specification for the mid-term planning
algorithm. It is possible to provide a custom implementation, but the DynReAct software
already contains an implementation (in the MidTermPlanning folder).
"""
import time
from datetime import timedelta, datetime
from typing import Any, TypeVar, Generic, Sequence, Mapping

import numpy as np
from pydantic import BaseModel

from dynreact.base.CostProvider import CostProvider
from dynreact.base.EnergyService import EnergyService, EnergyKpiService
from dynreact.base.PlantPerformanceModel import PlantPerformanceModel
from dynreact.base.SnapshotProvider import SnapshotProvider
from dynreact.base.TemporaryRestrictionsProvider import TemporaryRestrictionsProvider, RestrictionUtils, EquipmentRestriction, RuleSettings
from dynreact.base.impl.ModelUtils import ModelUtils
from dynreact.base.model import ProductionPlanning, PlanningData, ProductionTargets, Snapshot, OrderAssignment, Site, \
    PlannedWorkingShift, ObjectiveFunction, Lot, Material, Equipment, Order, EquipmentStatus, MaterialClass, \
    EquipmentProduction, EnergyType, EnergyKpi
from dynreact.base.monitoring import ServiceMetrics, Histogram


class OptimizationListener:

    def __init__(self):
        self._done: bool = False

    def update_solution(self, planning: ProductionPlanning, objective_value: ObjectiveFunction):
        pass

    def update_iteration(self, iteration_cnt: int, lots_cnt: int, objective_value: ObjectiveFunction) -> bool:
        """
        :return: false to interrupt the iteration
        """
        return True

    def _completed(self):
        self._done = True

    def is_done(self) -> bool:
        return self._done

    def reset(self):
        self._done = False


P = TypeVar("P", bound=PlanningData)


# Note: contrary to most other classes, this one is not meant to be immutable, rather the optimization should
# update the values in every iteration
class LotsOptimizationState(Generic[P]):

    def __init__(self, current_solution: ProductionPlanning[P], current_objective_value: ObjectiveFunction,
                 best_solution: ProductionPlanning[P], best_objective_value: ObjectiveFunction,
                 num_iterations: int=0,  # deprecated
                 history: list[ObjectiveFunction]|None = None,
                 parameters: dict[str, Any]|None = None):
        self.current_solution: ProductionPlanning[P] = current_solution
        self.current_object_value: ObjectiveFunction = current_objective_value
        self.best_solution: ProductionPlanning[P] = best_solution
        self.best_objective_value: ObjectiveFunction = best_objective_value
        self.num_iterations: int = num_iterations
        "deprecated"
        self.history: list[ObjectiveFunction] = list(history) if history is not None else [current_objective_value]
        self.parameters: dict[str, Any]|None = parameters


class OptimizationStatistics(BaseModel, use_attribute_docstrings=True):
    """
    Statistics about the mid term planning optimization.
    """
    process: str
    runs: int = 0
    target_production: list[float] = []
    "Target production in tons per run"
    backlog_count: list[int] = []
    "Backlog count (number of orders) per run"
    backlog_size: list[float] = []
    "Backlog weight in tons per run"
    iterations: list[int] = []
    "Number of iterations per run"
    durations_seconds: list[int] = []
    """
    Total duration in seconds. Should be divided by number of iterations to get meaningful information about the 
    performance of the system, but also the target production and backlog size provide important context for this. 
    """


class _StatisticsListener(OptimizationListener):

    def __init__(self, stats: OptimizationStatistics, idx: int):
        super().__init__()
        self._stats = stats
        self._idx = idx
        self._iterations = 0
        self._start_time = time.time()

    def update_solution(self, planning: ProductionPlanning, objective_value: ObjectiveFunction):
        idx = self._idx
        self._iterations += 1
        self._stats.iterations[idx] += 1
        self._stats.durations_seconds[idx] = int(time.time() - self._start_time)


class LotsOptimizer(Generic[P]):
    """
    Stateful optimization, remembers current best solution
    """

    def __init__(self, site: Site, process: str, costs: CostProvider, snapshot: Snapshot, targets: ProductionTargets,
                 # Note: we should accept None for the initial solution, for instances only used to assign lots
                 initial_solution: ProductionPlanning[P], min_due_date: datetime|None = None,
                 # the next two are for initialization from a previous optimization run
                 best_solution: ProductionPlanning[P]|None = None,
                 history: list[ObjectiveFunction] | None = None,
                 parameters: dict[str, Any]|None = None,
                 performance_models: list[PlantPerformanceModel]|None = None,
                 orders_custom_priority: dict[str, int]|None = None,
                 forced_orders: list[str] | None = None,
                 # TODO if this is set, then a corresponding initial solution should be provided(?)
                 base_lots: dict[int, Lot] | None = None,  # Keys: equipment id; used to extend existing lots
                 temporary_restrictions: TemporaryRestrictionsProvider|None = None,
                 energy_services: Mapping[EnergyType, EnergyService] | None = None,
                 energy_kpi_services: Mapping[EnergyKpi, Mapping[EnergyType, EnergyKpiService]] | None = None,
                 shifts: Mapping[int, Sequence[PlannedWorkingShift]] | None = None,
                 **kwargs
                 ):
        self._listeners: list[OptimizationListener] = []
        self._site: Site = site
        self._process: str = process
        self._snapshot = snapshot
        self._costs: CostProvider = costs
        self._targets = targets
        self._temporary_restrictions: TemporaryRestrictionsProvider|None = temporary_restrictions
        self._min_due_date: datetime|None = min_due_date
        main_cat = ModelUtils.main_category_for_targets(targets.material_weights, site.material_categories)
        self._main_category = main_cat.id if main_cat is not None else None
        self._performance_models = [pm for pm in performance_models if pm.applicable_processes_and_plants()[0] is None or
                                    process in pm.applicable_processes_and_plants()[0]] if performance_models is not None else None
        target_plants: list[int] = list(targets.target_weight.keys())
        assigned_plants: set[int] = set(ass.equipment for ass in initial_solution.order_assignments.values()) \
            if initial_solution is not None else set()
        status_plants = list(initial_solution.equipment_status.keys()) if initial_solution is not None else []
        zombie_plant_assigned: int|None = next((p for p in assigned_plants if p not in target_plants and p >= 0), None)
        if zombie_plant_assigned is not None:
            raise Exception("Plant " + str(zombie_plant_assigned) + " has been assigned an order but has no defined target value")
        zombie_plant_status = next((p for p in status_plants if p not in target_plants), None)
        if zombie_plant_status is not None:
            raise Exception("Plant " + str(zombie_plant_status) + " has a status but no defined target value")
        self._plants: dict[int, Equipment] = {p: site.get_equipment(p, do_raise=True) for p in target_plants}
        self._plant_ids: list[int] = target_plants
        invalid_plant = next((plant for plant in self._plants.values() if plant.process != process), None)
        if invalid_plant is not None:
            raise Exception("Configured plant " + str(invalid_plant.name_short if invalid_plant.name_short is not None else invalid_plant.id)  \
                            + " belongs to process " + str(invalid_plant.process) + ", not " + process)
        self._orders: dict[str, Order]|None = None
        self._total_priority = None
        if initial_solution is not None:
            self._orders = {o: snapshot.get_order(o) for o in initial_solution.order_assignments.keys()}
            self._total_priority = sum(orders_custom_priority.get(order.id, order.priority) for order in self._orders.values()) \
                    if orders_custom_priority is not None else sum(order.priority for order in self._orders.values())
        if base_lots is not None:
            self._orders = self._orders if self._orders is not None else {}
            all_orders = (o for lot in base_lots.values() for o in lot.orders if o not in self._orders)
            for order in all_orders:
                self._orders[order] = snapshot.get_order(order)
        initial_costs = costs.process_objective_function(initial_solution) if initial_solution is not None else None
        best_costs = initial_costs if best_solution is None else costs.process_objective_function(best_solution)
        best_solution = initial_solution if best_solution is None else best_solution
        initial_costs_value = initial_costs.total_value if initial_costs is not None else None
        best_costs_value = best_costs
        history = [initial_costs] if history is None and initial_costs is not None else history if history is not None else []
        if base_lots is not None:
            self._previous_orders = {p: lot.orders[-1] for p, lot in base_lots.items() if len(lot.orders) > 0}
            initial_is_best = initial_solution is best_solution
            if best_solution is not None:
                best_solution = best_solution.model_copy(deep=True)
                best_solution.previous_orders = self._previous_orders
                best_costs = costs.process_objective_function(best_solution)
                best_costs_value = best_costs
            if initial_is_best:
                initial_solution = best_solution
                initial_costs = best_costs
            elif initial_solution is not None:
                initial_solution = initial_solution.model_copy(deep=True)
                initial_solution.previous_orders = self._previous_orders
                initial_costs = costs.process_objective_function(initial_solution)
        # state
        self._state: LotsOptimizationState[P] = LotsOptimizationState(current_solution=initial_solution, best_solution=best_solution,
                                        current_objective_value=initial_costs, best_objective_value=best_costs_value, history=history, parameters=parameters)
        self._previous_orders: dict[int, str]|None = best_solution.previous_orders if best_solution is not None else None
        if self._previous_orders is not None and self._orders is not None and base_lots is None:
            for order_id in self._previous_orders.values():
                if order_id not in self._orders:
                    self._orders[order_id] = snapshot.get_order(order_id)
        if min_due_date is not None and self._orders is not None:
            forced_orders = forced_orders if forced_orders is not None else []
            forced_orders = forced_orders + [o.id for o in self._orders.values() if o.due_date is not None and o.due_date <= min_due_date]
        if base_lots is not None and self._orders is not None:
            forced_orders = forced_orders if forced_orders is not None else []
            forced_orders = forced_orders + [o for lot in base_lots.values() for o in lot.orders if o not in forced_orders]
        if forced_orders is not None and len(forced_orders) == 0:
            forced_orders = None
        self._forced_orders: list[str]|None = forced_orders
        self._base_lots: dict[int, Lot]|None = {p: lot.model_copy(deep=True) for p, lot in base_lots.items()} if base_lots is not None else None
        self._base_lot_weights: dict[int, float]|None = {p: sum(self._orders[o].actual_weight for o in lot.orders) for p, lot in base_lots.items()} if base_lots is not None else None
        self._base_assignments: dict[str, OrderAssignment]|None = {o: OrderAssignment(order=o, equipment=lot.equipment, lot=lot.id, lot_idx=idx+1)
                                                            for lot in base_lots.values() for idx, o in enumerate(lot.orders)} if base_lots is not None else None
        self._orders = LotsOptimizationAlgo.orders_apply_temporary_constraints(self._orders, temporary_restrictions, equipment=self._plant_ids) if self._orders is not None else None
        self._energy_kpi_services: Mapping[EnergyKpi, Mapping[EnergyType, EnergyKpiService]] | None = energy_kpi_services
        self._energy_services: Mapping[EnergyType, EnergyService] | None = energy_services
        _td = timedelta()
        self._shifts: Mapping[int, Sequence[PlannedWorkingShift]]|None = {eq: [s for s in eq_shifts if s.worktime > _td] for eq, eq_shifts in shifts.items()} if shifts is not None else None
        start_time = targets.period[0]
        equipment_starts: dict[int, datetime] = {p: start_time for p in target_plants}
        if initial_solution is not None and initial_solution.previous_orders is not None:
            start_orders = initial_solution.previous_orders
            for p, order in start_orders.items():
                o_obj = snapshot.get_order(order)
                if o_obj is not None and o_obj.lot_start_end_times and process in o_obj.lot_start_end_times:
                    end_time = o_obj.lot_start_end_times[process][1]
                    if end_time > targets.period[0]:
                        equipment_starts[p] = end_time
        _empty = tuple()
        if shifts:
            for p in target_plants:
                eq_shifts = shifts.get(p, _empty)
                if len(eq_shifts) == 0:  # how to deal with this case? Probably nothing should be allocated then? Same case if eq is not included in shifts
                    continue
                if eq_shifts[0].period[0] > equipment_starts[p]:
                    equipment_starts[p] = eq_shifts[0].period[0]
        if initial_solution and not initial_solution.lots:
            initial_solution.lots = ModelUtils.lots_for_assignments(self._plants, snapshot, initial_solution.order_assignments, targets.period[0],
                                                                    previous_orders=self._previous_orders, shifts=shifts)[0]
        self._equipment_start_times: Mapping[int, datetime] = equipment_starts

    def process(self) -> str:
        return self._process

    def snapshot(self) -> datetime:
        return self._snapshot.timestamp

    def parameters(self) -> dict[str, Any]|None:
        return self._state.parameters

    # side effects on state
    def run(self, max_iterations: int|None = None, debug: bool=False, continued: bool=False) -> LotsOptimizationState[P]:
        raise Exception("Not implemented")

    def state(self) -> LotsOptimizationState[P]:
        return self._state

    def assign_lots(self, order_plant_assignments: dict[str, int]) -> dict[int, list[Lot]]:
        raise Exception("Not implemented")

    def update_transition_costs(self, plant: Equipment, current: Order, next: Order, status: EquipmentStatus, snapshot: Snapshot,
                                current_material: Material | None = None, next_material: Material | None = None,
                                orders_custom_priority: dict[str, int]|None=None) -> tuple[EquipmentStatus, ObjectiveFunction]:
        """
        Note: this is intended to forward to the cost service, the lot optimizer only needs to determine whether this
        leads to a new lot or not
        """
        raise Exception("not implemented")

    def add_listener(self, listener: OptimizationListener):
        if listener not in self._listeners:
            self._listeners.append(listener)

    def remove_listener(self, listener: OptimizationListener):
        self._listeners.remove(listener)


class LotsOptimizationAlgo:
    """
    Implementation expected in module dynreact.lotscreation.LotsOptimizerImpl
    """

    def __init__(self, provider_url: str, site: Site, temporary_restrictions: TemporaryRestrictionsProvider|None=None):
        self._url = provider_url
        self._site = site
        self._stats: dict[str, OptimizationStatistics] = {}
        self._temporary_restrictions: TemporaryRestrictionsProvider|None = temporary_restrictions

    # TODO clarify: should we consider the planning horizon here? => would need some information about planned lot execution time
    def snapshot_solution(self, process: str, snapshot: Snapshot, planning_horizon: timedelta, costs: CostProvider,
                                snapshot_provider: SnapshotProvider|None=None,
                                targets: ProductionTargets|None = None,
                                orders: list[str] | None = None,
                                include_inactive_lots: bool=False,
                                previous_orders: dict[int, str]|None=None) -> tuple[ProductionPlanning, ProductionTargets]:
        assignments: dict[str, OrderAssignment] = {}
        target_weights_by_plant: dict[int, float] = {}
        order_objs = snapshot.orders
        for plant_id, lots in snapshot.lots.items():
            plant = next((p for p in self._site.equipment if p.id == plant_id), None)
            if plant is None or plant.process != process or (targets is not None and plant.id not in targets.target_weight):
                continue
            weight_sum: float = 0.
            for lot in lots:
                if not include_inactive_lots and (not lot.active or (snapshot_provider is not None and not snapshot_provider.is_lot_complete(lot))):
                    continue
                for lot_idx, order_id in enumerate(lot.orders):
                    if orders is not None and order_id not in orders:
                        continue
                    assignments[order_id] = OrderAssignment(equipment=plant_id, order=order_id, lot=lot.id, lot_idx=lot_idx + 1)
                    order = next((o for o in order_objs if o.id == order_id), None)
                    if order is not None:
                        weight_sum += order.actual_weight
            target_weights_by_plant[plant_id] = weight_sum
        if orders is not None:
            unassigned: Sequence[str] = (order for order in orders if order not in assignments)
            assignments.update({order: OrderAssignment(order=order, equipment=-1, lot="", lot_idx=-1) for order in unassigned})
        targets: ProductionTargets = targets if targets is not None else \
            ProductionTargets(process=process, target_weight={p: EquipmentProduction(equipment=p, total_weight=weight) for p, weight in target_weights_by_plant.items()},
                              period=(snapshot.timestamp, snapshot.timestamp + planning_horizon))
        planning = costs.evaluate_order_assignments(process, assignments, targets=targets, snapshot=snapshot, previous_orders=previous_orders) if costs is not None else None
        return planning, targets

    def _random_start_orders(self, plants: dict[int, Equipment], targets: ProductionTargets, orders: dict[str, Order], snapshot: Snapshot,
                             snapshot_provider: SnapshotProvider, costs: CostProvider, start_orders: dict[int, str]|None, previous_orders: dict[int, str]|None) -> dict[int, str]:
        start_orders = start_orders or {}
        all_prev_orders = previous_orders.values() if previous_orders is not None else tuple()
        if targets.material_weights is not None:
            # TODO consider assignment costs in this path, too
            # try to assign start orders corresponding to different targeted material classes
            cats = self._site.material_categories
            total_targets_by_cat = {cat.id: sum(targets.material_weights[cl.id] for cl in cat.classes if cl.id in targets.material_weights
                                                and isinstance(targets.material_weights[cl.id], (int, float))) for cat in cats}
            class_by_order: dict[str, dict[str, MaterialClass]] = {oid: {cat.id: snapshot_provider.material_class_for_order(o, cat) for cat in cats} for oid, o in orders.items()}
            start_orders_by_class: dict[str, Order] = {}  # key: class id, target order id
            for cat in cats:
                if total_targets_by_cat[cat.id] == 0:
                    continue
                relevant_classes = [cl for cl in cat.classes if cl.id in targets.material_weights and isinstance(targets.material_weights[cl.id], (int, float)) and
                                                targets.material_weights[cl.id] >= total_targets_by_cat[cat.id]/4]
                if len(relevant_classes) == 0:
                    continue
                for clazz in relevant_classes:
                    if clazz.id in start_orders_by_class:
                        continue
                    some_order = next((o for o, cat_dict in class_by_order.items() if cat_dict.get(cat.id) == clazz and orders.get(o) not in start_orders_by_class.values()), None)
                    if some_order is not None:
                        start_orders_by_class[clazz.id] = orders.get(some_order)
                        for cat2 in cats:
                            if cat == cat2:
                                continue
                            other_class = class_by_order[some_order].get(cat2.id)
                            if other_class is not None and other_class.id not in start_orders_by_class:
                                start_orders_by_class[other_class.id] = orders.get(some_order)
            # sort start orders by available equipment
            start_orders_by_class = dict(sorted(start_orders_by_class.items(), key=lambda t: len([p for p in t[1].allowed_equipment if p in plants and p not in start_orders])))
            for o in start_orders_by_class.values():
                plants1 = sorted([p for p in o.allowed_equipment if p in plants and p not in start_orders], key=lambda p: targets.target_weight.get(p).total_weight, reverse=True)
                if len(plants1) > 0:
                    if o.id not in start_orders.values():
                        start_orders[plants1[0]] = o.id
        plants2 = [p for p in plants.keys() if p not in start_orders]
        for p in plants2:
            prev = previous_orders.get(p) if previous_orders is not None else None
            plant_obj = plants[p]
            if prev is not None:
                prev_obj = snapshot.get_order(prev)
                transition_costs: dict[str, float] = {oid: costs.transition_costs(plant_obj, prev_obj, order) + costs.assignment_costs(plant_obj, order) for oid, order in orders.items() if p in order.allowed_equipment and oid not in start_orders.values()}
                if len(transition_costs) > 0:
                    lowest_transition_order: str = min(transition_costs, key=transition_costs.get)
                    start_orders[p] = lowest_transition_order
                    continue
            ass_costs: dict[str, float] = {oid: costs.assignment_costs(plant_obj, order) for oid, order in orders.items() if oid not in start_orders.values() and p in order.allowed_equipment}
            if len(ass_costs) > 0:
                lowest_assignment_order: str = min(ass_costs, key=ass_costs.get)
                start_orders[p] = lowest_assignment_order
        return start_orders

    def heuristic_solution(self, process: str, snapshot: Snapshot, planning_horizon: timedelta, costs: CostProvider, snapshot_provider: SnapshotProvider,
                           targets: ProductionTargets, orders: list[str], start_orders: dict[int, str]|None=None, orders_custom_priority: dict[str, int]|None=None,
                           previous_orders: dict[int, str]|None=None) -> tuple[ProductionPlanning, ProductionTargets]:
        """
        If orders is not specified, this method will only consider as many orders for scheduling as are required to
        fulfill the targets per plant. Otherwise unassigned orders may occur.
        :param process:
        :param snapshot:
        :param planning_horizon:
        :param costs:
        :param targets:
        :param orders:
        :param start_orders: keys: plant id, values: order
        :param orders_custom_priority
        :return:
        """
        # We remove plants from this list as soon as there are no more orders available for them (by checking available_tons_per_plant[plant] > 0)
        plants: dict[int, Equipment] = {p.id: p for p in self._site.get_process_equipment(process) if p.id in targets.target_weight}
        all_prev_orders = previous_orders.values() if previous_orders is not None else tuple()
        order_objects0: list[Order] = [order for order in snapshot.orders if order.id in orders and order.id not in all_prev_orders]
        order_objects0 = LotsOptimizationAlgo.orders_apply_temporary_constraints(order_objects0, self._temporary_restrictions, equipment=tuple(plants.keys()))
        # We remove orders from this dict as they are assigned to plants
        order_objects: dict[str, Order] = {order.id: order for order in order_objects0}
        # for faster access, remember assigned orders
        orders_done: dict[str, Order] = {}
        #assignments: dict[str, int] = {}
        assignments_by_plant: dict[int, list[str]] = {p: [] for p in plants.keys()}
        plant_weights: dict[int, float] = {}
        if start_orders is None:
            start_orders = {}
        # Here we keep track of available tons (from as yet unassigned orders) per plant
        available_tons_by_plant: dict[int, float] = {p: 0 for p in plants.keys()}
        # here we keep track of how many tons are still missing per plant
        missing_tons_by_plant: dict[int, float] = {p: targets.target_weight[p].total_weight for p in plants.keys()}
        for order in order_objects.values():
            orders_plants = [p for p in plants.keys() if p in order.allowed_equipment]
            for p in orders_plants:
                available_tons_by_plant[p] += order.actual_weight
                # TODO better initialization algo?

        def assign_to_plant(o: Order, plant: int):
            assignments_by_plant[plant].append(o.id)
            order_objects.pop(o.id)
            orders_done[o.id] = o
            missing_tons_by_plant[plant] = missing_tons_by_plant[plant] - o.actual_weight
            for other_plant in o.allowed_equipment:
                if other_plant in available_tons_by_plant:
                    available_tons_by_plant[other_plant] = available_tons_by_plant[other_plant] - o.actual_weight

        start_orders = self._random_start_orders(plants, targets, order_objects, snapshot, snapshot_provider, costs, start_orders, previous_orders)
        for plant in [plant for plant in plants.keys() if plant not in start_orders]:
            plants.pop(plant)
        for plant, order_id in start_orders.items():
            assign_to_plant(order_objects[order_id], plant)

        # The main loop
        while len(plants) > 0 and len(order_objects) > 0:
            diff_by_plant: dict[int, float] = {p: available_tons_by_plant[p] - missing_tons_by_plant[p] for p in plants.keys()}
            plant: int = min(diff_by_plant, key=diff_by_plant.get) # the plant most in need of more orders
            if available_tons_by_plant[plant] < 0.00001:
                plants.pop(plant)
                continue
            plant_obj: Equipment = plants[plant]
            current_order: str = assignments_by_plant[plant][-1] if len(assignments_by_plant[plant]) > 0 else start_orders[plant]
            current_order_obj: Order = orders_done[current_order] if current_order in orders_done else snapshot.get_order(current_order, do_raise=True)
            # applicable_orders = {oid: order for oid, order in order_objects.items() if plant in order.allowed_plants}
            transition_costs: dict[str, float] = \
                {oid: costs.transition_costs(plant_obj, current_order_obj, order) for oid, order in order_objects.items() if plant in order.allowed_equipment}
            applicable_orders_cnt: int = len(transition_costs)
            transition_costs: dict[str, float] = {oid: cost for oid, cost in transition_costs.items() if np.isfinite(cost)}
            if len(transition_costs) == 0:  # ideally this should not happen
                if applicable_orders_cnt > 0:
                    print("No valid transition to a new order found for plant", plant.id, "out of", applicable_orders_cnt, "applicable orders")
                plants.pop(plant)
                continue
            assignment_costs = {o: costs.assignment_costs(plant_obj, order_objects[o]) for o in transition_costs.keys()}
            if max(assignment_costs.values()) > 0:  # may be always 0
                transition_costs = {oid: cost + assignment_costs[oid] for oid, cost in transition_costs.items()}
            lowest_transition_order: str = min(transition_costs, key=transition_costs.get)
            assign_to_plant(order_objects[lowest_transition_order], plant)
            if missing_tons_by_plant[plant] < 0.01:  # TODO configurable threshold
                plants.pop(plant)
        # keys: orders, values: plants
        assignments: dict[str, int] = {order: plant for plant, orders in assignments_by_plant.items() for order in orders}

        instance = self._create_instance_internal(process, snapshot, targets, costs, None)
        plant_lots: dict[int, list[Lot]] = instance.assign_lots(assignments)
        order_assignments: dict[str, OrderAssignment] = {}
        for plant, lots in plant_lots.items():
            for lot in lots:
                for idx, order in enumerate(lot.orders):
                    order_assignments[order] = OrderAssignment(order=order, equipment=plant, lot=lot.id, lot_idx=idx + 1)
        if orders is not None:
            unassigned: Sequence[str] = (o for o in orders if o not in order_assignments)
            order_assignments.update(
                {order: OrderAssignment(order=order, equipment=-1, lot="", lot_idx=-1) for order in unassigned})
        planning = costs.evaluate_order_assignments(process, order_assignments, targets=targets, snapshot=snapshot,
                                                    orders_custom_priority=orders_custom_priority, previous_orders=previous_orders)
        return planning, targets


    def due_dates_solution(self, process: str, snapshot: Snapshot, planning_horizon: timedelta, costs: CostProvider,
                           targets: ProductionTargets|None = None, orders: list[str] | None = None,
                           include_inactive_lots: bool=False, previous_orders: dict[int, str]|None=None) -> tuple[ProductionPlanning, ProductionTargets]:
        """
        If orders is not specified, this method will only consider as many orders for scheduling as are required to
        fulfill the targets per plant. Otherwise unassigned orders may occur.
        :param process:
        :param snapshot:
        :param planning_horizon:
        :param costs:
        :param targets:
        :param orders:
        :return:
        """
        if targets is None:  # TODO long term planning targets?
            _, targets = self.snapshot_solution(process, snapshot, planning_horizon, None, include_inactive_lots=include_inactive_lots)
        orders_sorted: list[Order] = sorted([o for o in snapshot.orders if o.due_date is not None and (orders is None or o.id in orders)], key=lambda order: order.due_date)
        #assignments: dict[str, OrderAssignment] = {}
        assignments: dict[str, int] = {}
        plant_weights: dict[int, float] = {}
        plants: list[int] = [p.id for p in self._site.get_process_equipment(process) if p.id in targets.target_weight]
        orders_sorted = LotsOptimizationAlgo.orders_apply_temporary_constraints(orders_sorted, self._temporary_restrictions, equipment=plants)
        for order in orders_sorted:
            # TODO filter orders eligible for the current process stage => non-trivial!
            next_eligible_plant: int|None = next((p for p in order.allowed_equipment if p in plants and
                                                  (p not in plant_weights or (p in targets.target_weight and plant_weights[p] < targets.target_weight[p].total_weight))), None)
            if next_eligible_plant is None:
                # TODO check if all plant target weights are already exhausted, then break
                continue
            if next_eligible_plant not in plant_weights:
                plant_weights[next_eligible_plant] = 0
            plant_weights[next_eligible_plant] = plant_weights[next_eligible_plant] + order.actual_weight
            assignments[order.id] = next_eligible_plant # OrderAssignment(order=order.id, plant=next_eligible_plant, lot=..., lot_idx=...)
        instance = self._create_instance_internal(process, snapshot, targets, costs, None)
        plant_lots: dict[int, list[Lot]] = instance.assign_lots(assignments)
        order_assignments: dict[str, OrderAssignment] = {}
        for order, plant in assignments.items():
            if plant not in plant_lots:
                continue
            lots = plant_lots[plant]
            lot: Lot|None = next((lot for lot in lots if order in lot.orders), None)
            if lot is None:
                continue
            order_assignments[order] = OrderAssignment(order=order, equipment=plant, lot=lot.id, lot_idx=lot.orders.index(order)+1)
        if orders is not None:
            unassigned: Sequence[str] = (order for order in orders if order not in assignments)
            order_assignments.update({order: OrderAssignment(order=order, equipment=-1, lot="", lot_idx=-1) for order in unassigned})
        planning = costs.evaluate_order_assignments(process, order_assignments, targets=targets, snapshot=snapshot, previous_orders=previous_orders)
        return planning, targets

    def create_instance(self, process: str, snapshot: Snapshot, cost_provider: CostProvider,
                        targets: ProductionTargets | None = None, initial_solution: ProductionPlanning | None = None,
                        min_due_date: datetime|None = None,
                        # optionally, specify the orders to be planned explicitly
                        # TODO option to specify the urgency(?)
                        orders: list[str]|None = None,
                        shifts: Mapping[int, Sequence[PlannedWorkingShift]] | None = None,
                        # the next two are for initialization from a previous optimization run
                        best_solution: ProductionPlanning[P] | None = None,
                        history: list[ObjectiveFunction] | None = None,
                        performance_models: list[PlantPerformanceModel] | None = None,
                        parameters: dict[str, Any] | None = None,
                        include_inactive_lots: bool = False,
                        orders_custom_priority: dict[str, int] | None = None,
                        forced_orders: list[str] | None = None,
                        base_lots: dict[int, Lot] | None = None,  # if this is set, then orders will be appended to those lots instead of creating new ones
                        energy_kpi_services: Mapping[EnergyKpi, Mapping[EnergyType, EnergyKpiService]] | None = None,
                        energy_services: Mapping[EnergyType, EnergyService] | None = None,
                        **kwargs
                        ) -> LotsOptimizer:
        if initial_solution is None or targets is None:
            planning_horizon = targets.period[1] - targets.period[0] if targets is not None else timedelta(hours=8)  # XXX?
            initial_solution0, targets0 = self.snapshot_solution(process, snapshot, planning_horizon, cost_provider, targets=targets,
                                                                 orders=orders, include_inactive_lots=include_inactive_lots)
            if initial_solution is None:
                initial_solution = initial_solution0
            if targets is None:
                targets = targets0
        instance = self._create_instance_internal(process, snapshot, targets, cost_provider, initial_solution, min_due_date=min_due_date,
                                                  best_solution=best_solution, history=history, parameters=parameters, performance_models=performance_models,
                                                  orders_custom_priority=orders_custom_priority, forced_orders=forced_orders, base_lots=base_lots,
                                                  temporary_restrictions=self._temporary_restrictions, shifts=shifts,
                                                  energy_kpi_services=energy_kpi_services, energy_services=energy_services, **kwargs)
        if process not in self._stats:
            self._stats[process] = OptimizationStatistics(process=process)
        stats = self._stats[process]
        stats.runs += 1
        stats.target_production.append(sum(w.total_weight for w in targets.target_weight.values()))
        stats.backlog_count.append(len(initial_solution.order_assignments))
        stats.backlog_size.append(0.)  # TODO somewhat expensive calculation
        stats.iterations.append(0)
        stats.durations_seconds.append(0)
        stats_index = len(stats.target_production)-1
        listener: _StatisticsListener = _StatisticsListener(self._stats[process], stats_index)
        instance.add_listener(listener)
        return instance

    def _create_instance_internal(self, process: str, snapshot: Snapshot, targets: ProductionTargets,
                                  cost_provider: CostProvider, initial_solution: ProductionPlanning, min_due_date: datetime|None = None,
                                  # the next two are for initialization from a previous optimization run
                                  best_solution: ProductionPlanning[P] | None = None, history: list[ObjectiveFunction] | None = None,
                                  performance_models: list[PlantPerformanceModel] | None = None,
                                  parameters: dict[str, Any] | None = None,
                                  orders_custom_priority: dict[str, int] | None = None,
                                  forced_orders: list[str] | None = None,
                                  base_lots: dict[int, Lot] | None = None,
                                  temporary_restrictions: TemporaryRestrictionsProvider|None = None,
                                  shifts: Mapping[int, Sequence[PlannedWorkingShift]]|None=None,
                                  energy_kpi_services: Mapping[EnergyKpi, Mapping[EnergyType, EnergyKpiService]] | None = None,
                                  energy_services: Mapping[EnergyType, EnergyService] | None = None,
                                  **kwargs
                                  ) -> LotsOptimizer:
        raise Exception("not implemented")

    def stats(self) -> dict[str, OptimizationStatistics]:
        return {p: stats.model_copy(deep=True) for p, stats in self._stats.items()}

    def metrics(self) -> ServiceMetrics:
        """
         result += _to_histogram(f"{service_prefix}midtermplanning_iterations_total", stats.iterations, [10, 100, 1000], labels={"process": proc})
            result += _to_histogram(f"{service_prefix}midtermplanning_backlog_count", stats.backlog_count, [10, 75, 200], labels={"process": proc})
            result += _to_histogram(f"{service_prefix}midtermplanning_backlog_weight", stats.backlog_size, [500, 5000], labels={"process": proc})
            result += _to_histogram(f"{service_prefix}midtermplanning_iteration_duration_seconds", [int(d / i) for d, i in zip(stats.durations_seconds, stats.iterations)],
                                    [4, 15, 60], labels={"process": proc})"""
        metrics = []
        for proc, stats in self._stats.items():
            if len(stats.iterations) > 0:
                metrics.append(Histogram(id="iterations_total", labels={"process": proc}, data=stats.iterations, buckets=[10, 100, 1000])),
                metrics.append(Histogram(id="backlog_count", labels={"process": proc}, data=stats.backlog_count, buckets=[10, 75, 200])),
                metrics.append(Histogram(id="backlog_weight", labels={"process": proc}, data=stats.backlog_size, buckets=[500, 5000])),
                metrics.append(Histogram(id="iteration_duration_seconds", labels={"process": proc},
                                         data=[int(d / i) if i > 0 else 0 for d, i in zip(stats.durations_seconds, stats.iterations)], buckets=[4, 15, 60])),
        return ServiceMetrics(service_id="midtermplanning", metrics=metrics)

    @staticmethod
    def orders_apply_temporary_constraints(orders: list[Order]|dict[str, Order], temporary_constraints: TemporaryRestrictionsProvider|None, equipment: Sequence[int]|None=None) -> list[Order]|dict[str, Order]:
        if temporary_constraints is None:
            return orders
        rules0: Sequence[tuple[EquipmentRestriction, Sequence[RuleSettings]]] = temporary_constraints.equipment_restrictions(equipment=equipment, active_only=True)
        rules1 = ((rule, setting) for rule, settings in rules0 for setting in settings)
        rules = [r for r in (RestrictionUtils.apply_settings(rule, setting) for rule, setting in rules1) if r is not None]
        if len(rules) == 0:
            return orders
        is_list = isinstance(orders, list)
        rules_by_equipment: dict[int, list[EquipmentRestriction]] = {}  # unparametrized rules
        for rule in rules:
            eq = rule.equipment
            eq = [eq] if not isinstance(eq, Sequence) else eq
            for e in eq:
                if e not in rules_by_equipment:
                    rules_by_equipment[e] = []
                rules_by_equipment[e].append(rule)
        equipment_updates: dict[int|str, list[int]] = {}  # key: order idx or order id, values: allowed equipments
        iterator = enumerate(orders) if is_list else orders.items()
        for idx, order in iterator:
            applicable_equipments = [e for e in order.allowed_equipment if (equipment is None or e in equipment) and e in rules_by_equipment]
            forbidden_equipments = [e for e in applicable_equipments if not all(RestrictionUtils.equipment_allowed(rule, None, e, order) for rule in rules_by_equipment[e])]
            if len(forbidden_equipments) > 0:
                equipment_updates[idx] = [e for e in order.allowed_equipment if e not in forbidden_equipments]
        if len(equipment_updates) == 0:
            return orders
        updated_orders = list(orders) if is_list else dict(orders)  # do not modify the incoming list/dict
        for idx, update in equipment_updates.items():
            original_order = orders[idx]
            updated_order = original_order.model_copy(update={"allowed_equipment": update})
            updated_orders[idx] = updated_order
        return updated_orders
