import logging
import warnings
from datetime import datetime, timedelta
from typing import Iterator, Sequence

import argparse
import pandas as pd

from dynreact.app_config import DynReActSrvConfig
from dynreact.base.LotsOptimizer import LotsOptimizationState, OptimizationListener
from dynreact.base.impl.DatetimeUtils import DatetimeUtils
from dynreact.base.model import Equipment, Snapshot, ProductionTargets, EquipmentProduction, OrderAssignment, \
    ProductionPlanning, ObjectiveFunction
from dynreact.plugins import Plugins
from dynreact.state import DynReActSrvState


class TestListener(OptimizationListener):

    def update_solution(self, planning: ProductionPlanning, objective_value: ObjectiveFunction):
        # FIXME
        print(" NEW solution", objective_value)


def run(process: str, start_time: datetime|None=None, end_time: datetime|None=None, timesteps: int=100, max_iterations: int=100):
    logging.basicConfig(level=logging.INFO)
    warnings.filterwarnings("ignore", category=pd.errors.DtypeWarning)
    config = DynReActSrvConfig()
    plugins = Plugins(config)
    state = DynReActSrvState(config, plugins)
    site = state.get_site()
    equipment: Sequence[Equipment] = site.get_process_equipment(process, do_raise=True)
    plant_ids: Sequence[int] = [e.id for e in equipment]
    if start_time is None or end_time is None:
        first_snapshot = state.get_snapshot_provider().next(datetime(year=1971, month=1, day=1).astimezone())
        if start_time is None:
            start_time = first_snapshot
        if end_time is None:
            end_time = start_time.replace(month=start_time.month+1)
    start_time = start_time.astimezone()
    end_time = end_time.astimezone()
    logging.getLogger(__name__).info(f"Starting simulation for process {process}, time range: {start_time} - {end_time}")
    time = start_time
    algo = state.get_lots_optimization()
    costs = state.get_cost_provider()
    last_snapshot = None
    cnt = 0
    while time < end_time and cnt < timesteps:
        cnt += 1
        next_snapshot: Snapshot = state.get_snapshot(time)
        if last_snapshot is not None and next_snapshot is not None and next_snapshot.timestamp <= last_snapshot:
            time = state.get_snapshot_provider().next(next_snapshot.timestamp + timedelta(minutes=5))
            next_snapshot = state.get_snapshot(time) if time is not None else None
        if next_snapshot is None:
            break
        time = next_snapshot.timestamp
        last_snapshot = time
        existing_lots = {p: p_lots for p, p_lots in next_snapshot.lots.items() if p in plant_ids}
        active_lots = {p: [lot for lot in p_lots if lot.active and lot.end_time is not None] for p, p_lots in existing_lots.items()}
        active_lots = {p: p_lots for p, p_lots in active_lots.items() if len(p_lots) > 0}
        active_eq = list(active_lots.keys())
        horizons: dict[int, datetime] = {p: max(lot.end_time for lot in p_lots) for p, p_lots in active_lots.items()}
        min_horizon0 = min(horizons.values())
        # TODO configurable time step
        min_horizon = min(time + timedelta(days=1, minutes=5), min_horizon0)
        logging.getLogger(__name__).info(f" Next timestep; snapshot {time}, planning horizon: {min_horizon0}")
        horizon_snapshot = state.get_snapshot_provider().previous(min_horizon)
        if horizon_snapshot <= time:
            raise Exception(f"  Planning horizon insufficient --- ??? Snapshot: {time}, horizon: {min_horizon}, matching snapshot: {horizon_snapshot}")
        # TODO targets ! TODO material weights to be derived from existing planning
        # TODO max horizon vs min_horizon in the planning
        weight_by_equipment = {e: sum(lot.weight for lot in e_lots) for e, e_lots in active_lots.items()}
        targets = ProductionTargets(process=process, period=(time, min_horizon), target_weight={e: EquipmentProduction(equipment=e, total_weight=weight_by_equipment[e]) for e in active_eq})
        # TODO use initial solution as starting point? Probably yes!

        # TODO filter for orders that are available in time! => maybe need multiple iterations, or simply smaller timesteps to account for non-availability of material
        # TODO Or add option to MTP to consider the earliest availability per order per equipment
        lot_idx: dict[str, int] = {}

        def lot_cnt(lot_id: str) -> int:
            nonlocal lot_idx
            if lot_id not in lot_idx:
                lot_idx[lot_id] = 0
            val = lot_idx[lot_id]
            lot_idx[lot_id] = val + 1
            return val

        initial_assignments = {o: OrderAssignment(order=o, equipment=e, lot=lot.id, lot_idx=lot_cnt(lot.id)) for e, e_lots in active_lots.items() for lot in e_lots for o in lot.orders}
        # TODO add unassigned orders
        # TODO respect previous orders

        initial_solution = costs.evaluate_order_assignments(process, initial_assignments, targets, next_snapshot)  # , previous_orders=..., )
        # TODO consider energy KPIs!
        instance = algo.create_instance(process, next_snapshot, costs, targets=targets, initial_solution=initial_solution)
        instance.add_listener(TestListener())
        #
        result: LotsOptimizationState = instance.run(max_iterations=max_iterations)
        sol = result.best_solution
        obj = result.best_objective_value
        # FIXME
        print("   Optimization done, OBJECTIVE value ", obj)

        time = horizon_snapshot




if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run mid-term planning based on a set of snapshots")
    parser.add_argument("process", help="Process step to be considered")
    #parser.add_argument("-k", "--kpi", help="KPI, such as \"energy_price\", \"co2\", or \"renewables_share\".",
    #                    default="energy_price")
    #parser.add_argument("-t", "--type", help="Energy type: electric vs heat. Default: 'electric'", type=EnergyType,
    #                    default="electric")
    # parser.add_argument("-d", "--desc", help="Descending", action="store_true")
    parser.add_argument("-i", "--iterations", help="Number of optimization iterations to execute, per timestep", type=int, default=100)
    parser.add_argument("-ts", "--timesteps", help="Limit on the number of timesteps", type=int, default=100)
    parser.add_argument("-st", "--start-time", help="MTP start time. Default: first snapshot timestamp", type=str)
    parser.add_argument("-et", "--end-time", help="MTP end time. Default: last snapshot or at most a month after start time", type=str)
    args = parser.parse_args()
    start_time = DatetimeUtils.parse_date(args.start_time)
    end_time = DatetimeUtils.parse_date(args.end_time)
    run(args.process, start_time=start_time, end_time=end_time, timesteps=args.timesteps, max_iterations=args.iterations)
