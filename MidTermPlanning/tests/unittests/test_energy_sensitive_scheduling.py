import unittest
from datetime import datetime, timedelta, time
from typing import Mapping, Sequence, Literal, Iterator, Callable

from dynreact.base.EnergyService import EnergyService, EnergyServiceMetadata, EnergyPrediction, ServiceResultsFailed, \
    EnergyKpiService
from dynreact.base.LotsOptimizer import LotsOptimizationAlgo, LotsOptimizer, OptimizationListener, LotsOptimizationState
from dynreact.base.SnapshotProvider import SnapshotProvider
from dynreact.base.impl.ModelUtils import ModelUtils
from dynreact.base.impl.SimpleCostProvider import SimpleCostProvider
from dynreact.base.impl.SimpleEnergyService import EnergyCostConfig, SimpleEnergyCostService
from dynreact.base.model import Equipment, Site, Process, Snapshot, ProductionTargets, OrderAssignment, \
    EquipmentProduction, EquipmentStatus, ProductionPlanning, Order, Model, EnergyType, PlannedWorkingShift, \
    ObjectiveFunction, EnergyKpi
from dynreact.lotcreation.LotsOptimizerImpl import TabuAlgorithm
from dynreact.lotcreation.TabuParams import TabuParams


class EnergySchedulingTest(unittest.TestCase):

    def test_energy_sensitive_scheduling_works0(self):
        """
        2 orders with different energy characteristics to be scheduled at one plant (o1: 2 MWh, o2: 1 MWh)
        except for energy considerations, o1 -> o2 is the best order, energy price characteristics
        change this to o2 -> o1
        """
        process = "energyTestProcess"
        process_id = 0
        plant = 0
        plants = [Equipment(id=plant, name_short=f"Plant{plant}", process=process, throughput_capacity=20/8)]
        test_site = Site(
            processes=[Process(name_short=process, process_ids=[process_id])],
            equipment=plants,
            storages=[], material_categories=[]
        )
        snap_date = datetime(2024, 5, 1).astimezone()
        orders = [EnergySchedulingTest._create_order("a", (plant, ), 10), EnergySchedulingTest._create_order("b", (plant,), 10)]
        snapshot = Snapshot(timestamp=snap_date, orders=orders, material=tuple(), inline_material={}, lots={})
        transition_costs = {"a": {"b": 1}, "b": {"a": 2}}  # in this example it is cheaper to produce a first then b, than vice versa
        costs = SimpleCostProvider("simple:costs", test_site, transition_costs, minimum_possible_costs=1)
        planning_period = (snapshot.timestamp, snapshot.timestamp + timedelta(days=1))
        target_weight = 20
        targets: ProductionTargets = ProductionTargets(process=process, target_weight={p.id: EquipmentProduction(equipment=p.id, total_weight=target_weight) for p in plants}, period=planning_period)
        start_assignments: dict[str, OrderAssignment] = {o.id: OrderAssignment(equipment=-1, order=o.id, lot="", lot_idx=-1) for o in orders}  # nothing assigned yet
        initial_status: dict[int, EquipmentStatus] = {p.id: costs.evaluate_equipment_assignments(targets.target_weight.get(p.id), process, start_assignments, snapshot, planning_period) for p in plants}
        initial_solution: ProductionPlanning = ProductionPlanning(process=process, order_assignments=start_assignments, equipment_status=initial_status)
        algo: LotsOptimizationAlgo = _init_algo(test_site, n_parallel=1, energy_factor=1, default_energy_price={"electric": 1.5})
        shift_duration = timedelta(hours=8)
        shifts = {plants[0].id: (PlannedWorkingShift(equipment=plant, period=(snap_date, snap_date+shift_duration), worktime=shift_duration),)}
        sp = TestSnapshotProvider(test_site, snapshot)
        #
        energy_prediction: Mapping[EnergyType, EnergyService] = {"electric": TestEnergyProvider(test_site, sp,
                                energies={plants[0].id: {orders[0].id: 2, orders[1].id: 1}})}
        # the energy price for the first four hours of the day is three times as high as for the rest
        cc = EnergyCostConfig(energy_type="electric", cost_steps=((time(), 3), (time(hour=4), 1)))
        energy_prices: Mapping[EnergyKpi, Mapping[EnergyType, EnergyKpiService]] = \
            {"energy_price": {"electric": SimpleEnergyCostService("energyprices+simple:", config=cc)}}
        # expected energy prices if o1 -> o2: 6 for order 1, 1 for order 2 => sum 7
        # expected energy prices if o2 -> o1: 3 for order 2, 2 for order 1 => sum 5
        optimization: LotsOptimizer = algo.create_instance(process, snapshot, costs, targets=targets, initial_solution=initial_solution,
                                                           shifts=shifts, energy_kpi_services=energy_prices, energy_services=energy_prediction)

        def check_expected_lots(solution: ProductionPlanning, objective: ObjectiveFunction):
            all_lots = solution.get_lots()
            assert len(all_lots) == 1, f"Unexpected number of plants scheduled: {len(all_lots)}, wanted: 1"
            scheduled_orders = [o for lot in all_lots[plant] for o in lot.orders]
            assert len(scheduled_orders) == len(orders), f"Not all orders scheduled: {len(scheduled_orders)}, wanted {len(orders)}"
            assert orders[1].id == scheduled_orders[0], f"Order schedule does not respect energy price objective."

        listener = InterruptionTestListener(check_expected_lots)
        optimization.add_listener(listener)
        optimization_state: LotsOptimizationState = optimization.run(max_iterations=5)
        listener.check()

    def test_energy_sensitive_scheduling_respects_equipment_characteristics(self):
        """
        4 orders with different energy characteristics to be scheduled at two plants.
        The initial configuration has orders 1 and 2 at plant 1 and the other two at plant 2,
        but from an energy costs perspective it is more appropriate to swap them.
        """
        process = "energyTestProcess"
        process_id = 0
        plants = (0, 1)
        equipment = [Equipment(id=plant, name_short=f"Plant{plant}", process=process, throughput_capacity=20/8) for plant in plants]
        test_site = Site(
            processes=[Process(name_short=process, process_ids=[process_id])],
            equipment=equipment, storages=[], material_categories=[]
        )
        snap_date = datetime(2024, 5, 1).astimezone()
        order_ids0 = (1, 2, 3, 4)
        order_ids = [f"o{o}" for o in order_ids0]
        orders = [EnergySchedulingTest._create_order(order, plants, 10) for order in order_ids]
        snapshot = Snapshot(timestamp=snap_date, orders=orders, material=tuple(), inline_material={}, lots={})
        transition_costs = {f"o{o1}": {f"o{o2}": 0 if o1 == o2 else 1 for o2 in order_ids0} for o1 in order_ids0}
        # cheaper to keep the initial configuration, assignment cost for a total swap: 4*2 = 8
        assignment_costs = {f"o{o}": {plants[0 if o > 2 else 1]: 2} for o in order_ids0}
        costs = SimpleCostProvider("simple:costs", test_site, transition_costs,
                                   assignment_costs=assignment_costs, missing_weight_costs=10.)
        planning_period = (snapshot.timestamp, snapshot.timestamp + timedelta(days=1))
        target_weight = sum(o.actual_weight for o in orders)/2   # half of the production per equipment
        targets: ProductionTargets = ProductionTargets(process=process, target_weight={p: EquipmentProduction(equipment=p, total_weight=target_weight) for p in plants}, period=planning_period)
        start_assignments: dict[str, OrderAssignment] = {
            order_ids[0]: OrderAssignment(equipment=plants[0], order=order_ids[0], lot=f"Lot_{plants[0]}_1", lot_idx=1),
            order_ids[1]: OrderAssignment(equipment=plants[0], order=order_ids[1], lot=f"Lot_{plants[0]}_1", lot_idx=2),
            order_ids[2]: OrderAssignment(equipment=plants[1], order=order_ids[2], lot=f"Lot_{plants[1]}_1", lot_idx=1),
            order_ids[3]: OrderAssignment(equipment=plants[1], order=order_ids[3], lot=f"Lot_{plants[1]}_1", lot_idx=2),
        }
        initial_status: dict[int, EquipmentStatus] = {p: costs.evaluate_equipment_assignments(targets.target_weight.get(p), process, start_assignments, snapshot, planning_period) for p in plants}
        shift_duration = timedelta(hours=8)
        shifts = {plant: (PlannedWorkingShift(equipment=plant, period=(snap_date, snap_date + shift_duration), worktime=shift_duration),) for plant in plants}
        lots = ModelUtils.lots_for_assignments({p.id: p for p in equipment}, snapshot, start_assignments, planning_period[0], shifts=shifts)[0]
        initial_solution: ProductionPlanning = ProductionPlanning(process=process, order_assignments=start_assignments, equipment_status=initial_status, lits=lots)
        algo: LotsOptimizationAlgo = _init_algo(test_site, n_parallel=1, energy_factor=1, default_energy_price={"electric": 1.5})

        sp = TestSnapshotProvider(test_site, snapshot)
        #
        energy_prediction: Mapping[EnergyType, EnergyService] = {"electric": TestEnergyProvider(test_site, sp,
                            energies={plants[0]: {orders[0].id: 5, orders[1].id: 5, orders[2].id: 4, orders[3].id: 4, },
                                      plants[1]: {orders[0].id: 4, orders[1].id: 4, orders[2].id: 5, orders[3].id: 5 }})}
        # the energy price is constant 3
        cc = EnergyCostConfig(energy_type="electric", cost_steps=((time(), 3.), ))
        energy_prices: Mapping[EnergyKpi, Mapping[EnergyType, EnergyKpiService]] = \
            {"energy_price": {"electric": SimpleEnergyCostService("energyprices+simple:", config=cc)}}
        # expected energy costs for the initial configuration: 4 * 15 = 60
        # expected energy costs for the optimal configuration: 4 * 12 = 48
        # => hence the swapped config is preferred, despite the additional assignment costs of 8
        optimization: LotsOptimizer = algo.create_instance(process, snapshot, costs, targets=targets, initial_solution=initial_solution,
                                                           shifts=shifts, energy_kpi_services=energy_prices, energy_services=energy_prediction)

        def check_expected_lots(solution: ProductionPlanning, objective: ObjectiveFunction):
            all_lots = solution.get_lots()
            # print("   orders", {eq: [o for lot in eq_lots for o in lot.orders] for eq, eq_lots in all_lots.items()}, " objective", objective)
            assert len(all_lots) == len(plants), f"Unexpected number of plants scheduled: {len(all_lots)}, wanted: {len(plants)}"
            scheduled_orders = [o for lots in all_lots.values() for lot in lots for o in lot.orders]
            assert len(scheduled_orders) == len(orders), f"Not all orders scheduled: {len(scheduled_orders)}, wanted {len(orders)}"
            first_plant_lots = all_lots[plants[0]]
            first_plant_orders = [o for lot in first_plant_lots for o in lot.orders]
            first_plant_order_ids = [int(o[1:]) for o in first_plant_orders]
            assert all(o > 2 for o in first_plant_order_ids), f"Unexpected configuration at plant 0; scheduled orders {first_plant_order_ids}, wanted: (3, 4)"

        listener = InterruptionTestListener(check_expected_lots)
        optimization.add_listener(listener)
        optimization_state: LotsOptimizationState = optimization.run(max_iterations=50)
        listener.check()


    @staticmethod
    def _create_order(id: str, plants: Sequence[int], weight: float, due_date: datetime|None=None, priority: int=0, material_classes: Mapping[str, str]|None=None):
        return Order(id=id, allowed_equipment=plants, target_weight=weight, actual_weight=weight, due_date=due_date, material_properties=TestMaterial(material_id="test"),
                     current_processes=[], active_processes={}, priority=priority, material_classes=material_classes or {})


class TestMaterial(Model):

    material_id: str


def _init_algo(site: Site, n_parallel: int|None = None, t_allowed: float|None=None, energy_factor: float|None=None,
               default_energy_price: Mapping[EnergyType, float]|None=None) -> LotsOptimizationAlgo:
    """
    Parameters
        site:
        n_parallel:
        t_allowed:
        energy_factor: factor for conversion of actual energy costs to virtual energy costs
        default_energy_price:
    """
    algo: TabuAlgorithm = TabuAlgorithm("default:tabu-search", site)
    if default_energy_price is not None and all(isinstance(v, float|int) for v in default_energy_price.values()):
        default_energy_price = {"energy_price": default_energy_price} if default_energy_price is not None else None
    if energy_factor is not None and not isinstance(energy_factor, Mapping):
        energy_factor = {"energy_price": energy_factor}
    algo.set_params(TabuParams(tsp_solver_final_tsp=False, max_tsps_per_worker=-1, rand_seed=42,
                               strict=True, NParallel=n_parallel, TAllowed=t_allowed,
                               energy_costs_penalty=energy_factor, energy_costs_default=default_energy_price))
    return algo


class TestSnapshotProvider(SnapshotProvider):

    def __init__(self, site: Site, snapshot: Snapshot):
        super().__init__("test:", site)
        self._snapshot = snapshot
        self._timestamp = snapshot.timestamp

    def snapshots(self, start_time: datetime, end_time: datetime, order: Literal["asc", "desc"] = "asc") -> Iterator[datetime]:
        t = self._timestamp
        if t < start_time or t > end_time:
            return iter(tuple())
        return iter((t, ))

    def load(self, *args, time: datetime|None=None, **kwargs) -> Snapshot|None:
        return self._snapshot


class TestEnergyProvider(EnergyService):

    def __init__(self, site: Site, snapshot_provider: SnapshotProvider,
                 energies: Mapping[int, Mapping[str, float]], energy_type: EnergyType = "electric",
                 default_energy: float=1):
        super().__init__("test+energy:", site, snapshot_provider)
        self._energy_type = energy_type
        self._energies = energies
        self._default_energy = default_energy
        self._empty = {}

    def service(self) -> EnergyServiceMetadata:
        return EnergyServiceMetadata(id="test", label="test", energy_type=self._energy_type)

    def status(self) -> int:
        return 0

    def energy_consumption(self,
                           order: Order,
                           equipment: int,
                           snapshot: datetime,
                           *args,
                           missing_value_ensemble: Sequence[Order] | None = None,
                           **kwargs) -> EnergyPrediction | ServiceResultsFailed:
        en = self._energies.get(equipment, self._empty).get(order.id, self._default_energy)
        return EnergyPrediction(predicted_energy=en)


class InterruptionTestListener(OptimizationListener):

    def __init__(self, test_function: Callable[[ProductionPlanning, ObjectiveFunction], None]):
        super().__init__()
        self._test_function = test_function
        self._success: bool = False
        self._assertion_error = AssertionError("Test listener not executed")
        self._best_objective = float("inf")

    def update_solution(self, planning: ProductionPlanning, objective: ObjectiveFunction):
        if objective.total_value >= self._best_objective:
            return
        self._best_objective = objective.total_value
        try:
            self._test_function(planning, objective)
            self._success = True
        except AssertionError as e:
            self._assertion_error = e

    def update_iteration(self, iteration_cnt: int, lots_cnt: int, objective_value: float) -> bool:
        return not self._success

    def check(self):
        if not self._success:
            raise self._assertion_error


