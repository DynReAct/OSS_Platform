"""
This module contains the basic domain model for the DynReAct production planning software.
It provides the definition of Equipment to be scheduled and Material as the unit of production,
as well as Orders (think production orders), which represent batches of Materials with common
properties.

The classes defined in this module are serializable and can be made accessible via a REST interface.
"""
from __future__ import annotations
from datetime import datetime, timedelta, timezone, date
from numbers import Number
from typing import Any, TypeVar, Generic, Literal, Sequence, Mapping, Annotated, TypeAlias

from pydantic import BaseModel, Field, ConfigDict, model_validator, PrivateAttr, BeforeValidator, ValidationError


class Model(BaseModel):
    # see https://github.com/pydantic/pydantic/pull/6563#issuecomment-2223251249
    model_config = ConfigDict(use_attribute_docstrings=True)


class LabeledItem(Model):
    name: str | None = None
    name_de: str | None = None
    description: str | None = None
    description_de: str | None = None


class ProcessInformation(Model):
    """
    An abstract class containing common information for process-related subclasses
    """
    throughput_capacity: float | None = None
    "unit: t/h"
    """
    FIXME in general this will be dependent on the material class
    """
    #throughput_capacity_mat: dict[str, float]|None = None  # key: material class id, value: throughput in ...
    treatment_time: datetime | None = None
    """
    An average duration of the treatment at this equipment or process, if it can be reasonably well specified. 
    Used by the long-term planning.
    """


def _parse_range(rng: str) -> Sequence[int]:
    if "-" not in rng:
        return (int(rng), )
    split = rng.split("-")
    if len(split) != 2:
        raise ValidationError(f"Invalid range {rng}")
    return range(int(split[0]), int(split[1])+1)


def _parse_process_ids(inp: Any) -> Sequence[int]:
    if not isinstance(inp, Sequence):
        raise ValidationError(f"process_ids input is not a valid sequence: {inp}")
    str_inputs = [el for el in inp if isinstance(el, str)]
    if len(str_inputs) == 0:
        return inp
    str_as_numbers = [v for el in str_inputs for v in _parse_range(el)]
    inp = sorted([v for v in inp if isinstance(v, int)] + str_as_numbers)
    return tuple(inp)


class Process(LabeledItem, ProcessInformation):
    """
    A Process forms a group of equipment units capable of performing a certain production step in the
    flexible-flow shop scheduling setup.
    """

    name_short: str = Field(..., examples=["VA", "BZ"], min_length=1)
    "Short name uniquely identifying the process."
    process_ids: Annotated[Sequence[int], BeforeValidator(_parse_process_ids)]
    "Internal process id(s)"
    synonyms: Sequence[str]|None = Field(None, examples=["VEA"], min_length=1)
    "Alternative short names."
    next_steps: Sequence[str]|None = None
    "Possible follow-up process steps."
    process_group: str|None = None
    "Id for a group of processes."


class Equipment(LabeledItem, ProcessInformation):
    """
    An Equipment unit, such as a production plant. The basic assumption here is that every equipment unit is
    bound to a unique process step.
    """

    id: int
    "The unique identifier of the equipment. Ids must not be negative, but 0 is allowed."
    name_short: str
    "A short name for display."
    process: str
    "Reference to the process id (cf. Process.name_short)"
    storage_in: str = None
    "Default storage location of material waiting to be processed by this equipment"
    storage_out: str|None = None
    "Default storage locations of material processed by this equipment"
    storages_out: tuple[str|dict[str, tuple[str, ...]], ...]|None = None
    """
    Default storage locations of material processed by this equipment; may be more than one.
    If a dictionary is provided, the keys are storage ids and the values are material class ids. This represents
    constraints on the type of material that can take this path.
    """
    material_constraints: MaterialConstraint | None = None
    "Constraints on the type of material that can be processed by this equipment."
    material_throughput: Mapping[str, float]|None = None
    "If the throughput is material-dependent, this can be specified here."


    def get_equipment_name(self, idp: int):
        return self.name_short

    def get_equipment_id(self):
        return self.id

    @model_validator(mode="after")
    def _set_storages(self):
        if self.storages_out is None and self.storage_out is not None:
            self.storages_out = (self.storage_out, )
        elif self.storage_out is None and self.storages_out is not None and len(self.storages_out) > 0:
            storage_0 = self.storages_out[0]
            if isinstance(storage_0, Mapping):
                storage_0 = next(iter(storage_0.keys()))
            self.storage_out = storage_0
        return self


class MaterialConstraint(Model):

    excluded: Sequence[str]
    "Material class ids"


class Storage(LabeledItem):
    """
    A Storage unit for materials. Storages provide buffers between the equipments of subsequent process steps.
    """

    name_short: str
    "The unique id of the storage"
    equipment: list[int]
    "Equipment served by this storage primarily."
    capacity_weight: float|None = None
    "Capacity in t."
    capacity_items: int|None = None
    "Capacity in items / material."
    target_filling_level: float|None = None  # TODO rather need a range
    "A number between 0 and 1"
    # target_filling_range: tuple[float, float]|None = Field(None, description="Numbers between 0 and 1")
    material_constraints: MaterialConstraint|None=None
    "Constraints on the type of material supported by this storage."


class EquipmentDowntime(Model):
    """
    @deprecated: currently not used
    """

    equipment: int
    "Reference to the equipment"
    start: datetime | None = None
    "Start of downtime, if known"
    end: datetime | None = None
    "End of downtime, if known. This is the scheduled end if in the future. TODO: do we need to model more uncertain situations?"
    reason: str|None = None


class EquipmentAvailability(Model):
    """
    @deprecated
    """
    equipment: int
    "Reference to the equipment"
    period: tuple[date, date]
    "The period this refers to, typically a month"
    daily_baseline: timedelta|None = None
    "The baseline availability, such as 24h or 1d. Default is 1d."
    deltas: dict[date, timedelta]|None = None
    "Deviations from the baseline per day. Defaults to 0 if a day is missing or the field is unset. Positive values mean extra time, negative values are outages etc."


PROPERTIES = TypeVar("PROPERTIES", bound=Model)  # Material-specific properties, not matching the MATERIAL parameter in the Order class


class Material(Model, Generic[PROPERTIES]):
    """
    A Material unit forms the basic product unit. Orders may consist of one or multiple materials.
    Material units form the basic units to be scheduled by the short-term planning.
    """

    model_config = ConfigDict(extra="allow")

    id: str
    "The material id"
    order: str
    "Reference to the order (cf. Order.id)"
    weight: float
    "Material weight in t"
    order_position: int|None = None
    "@deprecated: 1-based index of material in order; note that this always refers to a lot"
    order_positions: dict[str, int]|None = None
    "1-based index of material in order for specific lots (keys: lot id)"
    current_equipment_name: str | None = None
    current_equipment: int | None = None
    "Reference to the currently associated equipment (upcoming or active processing)"
    current_storage: str | None = None
    "Note: this field is only relevant for short-term planning. The mid-term planning is based on current_equipment only."
    current_process: int
    "Process id, cf. field Process#process_ids"
    current_process_name: str|None = None
    "Process stage"
    quality_lock: bool = False
    "Indicates that the material cannot be further processed for the time being."
    properties: PROPERTIES|None = None
    "Material-specific properties."

    def get_current_equipment_name(self) -> str|None:
        return self.current_equipment_name
    
    def get_id(self) -> str:
        return self.id
    
    def get_order(self) -> str:
        return self.order


MATERIAL_PROPERTIES = TypeVar("MATERIAL_PROPERTIES", bound=BaseModel)  # Material properties, such as dimensions at specific production facilities


class Order(Model, Generic[MATERIAL_PROPERTIES], arbitrary_types_allowed=True):
    """
    Orders are the basic units to be scheduled by the mid-term planning.
    Orders are to be understood as production orders here, not necessarily customer orders.
    """

    id: str
    "Unique order id"
    due_date: datetime|None = None
    "Due date"
    target_weight: float
    "Target weight in t"
    actual_weight: float
    "Sum of individual material weights in t"
    material_count: int = 0
    "Number of units in this order"
    quality_locks: int = 0
    "Number of units with quality locks in this order"
    material_classes: Mapping[str, str] = {}
    "Keys: material category id, values: material class ids"
    allowed_equipment: Sequence[int]   # TODO dict[process, list[int]]?
    "Reference to the equipments (all process stages) capable of processing this order."
    current_equipment: Sequence[int] | None = None
    "Currently active or upcoming equipments."
    # @deprecated
    current_processes: Sequence[int]
    active_processes: Mapping[int, Literal["PENDING", "STARTED", "FINISHED"]]
    "Status of processing of the equipment at different process stages. Keys: process ids (cf. Process.process_ids)."
    equipment_performance: Mapping[int, float]|None = None
    "in t/h"
    # @deprecated
    lot: str|None = Field(None, deprecated=True)
    lots: Mapping[str, str]|None = None
    "Lot ids by process steps"
    # @deprecated
    lot_position: int|None = Field(None, deprecated=True)
    lot_positions: Mapping[str, int]|None = None
    "1-based index of order in lots, by process step"
    lot_start_end_times: Mapping[str, tuple[datetime, datetime]]|None=None
    "Scheduled start and end times by process step; typically, these will only be present if there is a corresponding entry in the lots field."
    # FIXME this dict type with arbitrary_types_allowed is just a temporary workaround, need to find a better solution...
    material_properties: Mapping[str, Any] | MATERIAL_PROPERTIES
    "Use-case specific material characteristics. A custom Pydantic class should be defined for this purpose."
    priority: int = 0
    "Order priority for consideration by the mid-term and short-term planning."


class Lot(Model):
    """
    A lot contains the production schedule for specific equipment, consisting of a list of production
    orders to be produced in a sequence. Usually, within a lot no excessive setup operations should be
    necessary between orders, otherwise the lot should be split into two.
    """

    id: str
    "Unique lot id"
    equipment: int
    "Equipment this lot applies to."
    active: bool
    "Whether the lot is active, i.e., ready to be produced. Incomplete lots should be marked inactive."
    status: int
    "1: created; 2: blocked; 3: released; 4: in progress; 5: deleted"
    orders: Sequence[str]
    "List of order references (cf. Order.id)"
    processing_status: Literal["PENDING", "STARTED", "FINISHED"]|None = None
    "Processing status of the lot."
    comment: str|None = None
    "Optional comment"
    weight: float|None = None
    "Convenience field for storing the total lot weight. Must be equal to the sum of the order weights. In tons."
    material_weights: dict[str, float]|None = None
    "Convenience field for storing the weight per material class. In tons."
    start_time: datetime|None = None
    "Planned start time for lot processing."
    end_time: datetime|None = None
    "Planned end time for lot processing."


class LotTimes(Model):
    """
    Provides information about the estimated processing time for an order or material at a specific processing stage.
    """

    id: str
    "Either an order id or a material id"
    process: str
    "Process id"
    start: datetime
    "Estimated processing start time for order or material"
    end: datetime
    "Estimated processing end time for order or material"
    processing_time: timedelta|None=None
    "Processing duration"


class MaterialOrderData(Model):
    order: str
    material: str | None = None

            
class PlanningData(Model):
    """
    This class holds the internal state of the lot creation/mid-term planning optimization algorithm at a specific equipment.
    It can be extended by a custom subclass to store additional state relevant for the global cost function.
    """
    model_config = ConfigDict(extra="allow", use_attribute_docstrings=True)

    target_fct: float = 0.0
    "Current value of the target function"
    transition_costs: float = 0.0
    "Sum of transition costs between orders."
    logistic_costs: float = 0.0
    "Sum of logistic costs for transport for orders from one equipment to another."
    assignment_costs: float = 0.0
    "Sum of assignment costs for orders to specific equipment, in case there are preferred equipments for certain orders and the generated schedule deviates from these preferences."
    lots_count: int = 0
    "Total number of lots"
    lot_weights: list[float] = []
    "Lot weights in tons."
    orders_count: int = 0
    "Total number of orders"
    delta_weight: float = 0.0
    "Deviation from target weight in t. Positive for missing tonnage."
    material_structure: dict[str, dict[str, float]]|None = None
    """Keep track of material classes. Outer key: category id, inner key: class id; 
    special keys \"_sum\" represent the total/aggregated values"""
    main_category: str|None = None
    "For nested structure planning, the main category."
    nested_material_structure: dict[str, dict[str, dict[str, float]]]|None = None
    """
    Keep track of nested material classes. Only used in case of nested structure targets. 
    Outermost key: class id for main category, middle key: sub category id, innermost key: class id; 
    special keys \"_sum\" represent the total/aggregated values.
    """
    min_due_date: datetime|None = None
    assigned_priority: int = 0
    "sum priority of assigned orders"
    energy_usage: Mapping[EnergyType, float] | None = None
    "Overall energy usage by energy type"
    energy_costs: Mapping[EnergyType, float] | None = None
    "Overall energy costs by energy type. Real costs not virtual."
    energy_co2_emissions: Mapping[EnergyType, float] | None = None
    "Overall CO2 emissions caused by energy usage"


P = TypeVar("P", bound=PlanningData)


class EquipmentStatus(Model, Generic[P]):
    """
     This class holds the internal state of the lot creation/mid-term planning optimization algorithm at a specific equipment.
     """

    targets: EquipmentProduction
    "Production targets"
    snapshot_id: datetime
    "Snapshot timestamp this refers to"
    planning_period: tuple[datetime, datetime]
    "The planning period"
    current_order: str|None = None
    "Current order id"
    previous_order: str | None = None
    "Previous order id"
    current_material: list[str] | None = None
    "Material ids belonging to the currently processed order, if not the complete order"
    current_start_time: datetime | None = None
    "Estimated processing start time for current order or material"
    current_end_time: datetime|None = None
    "Estimated processing end time after current order or material"
    energy_usage: Mapping[EnergyType, float]|None = None
    "Energy usage by type"
    energy_kpis: Mapping[EnergyKpi, Mapping[EnergyType, float]] | None = None
    "Energy costs, CO2 emissions, etc., by energy type"
    # @deprecated
    current: str|None = Field(None, deprecated=True)
    # @deprecated
    previous: str|None = Field(None, deprecated=True)
    #next: str|None = Field(None, description="Either a coil id or order id")
    planning: P|None = Field(None)  # FIXME should never be None?
    "Internal state of the optimization"


class EquipmentProduction(Model):
    """
    Production targets (future production) or statistics (past production) for a single equipment unit.
    """

    equipment: int
    "Reference to the equipment id"
    total_weight: float
    "Total production in tons."
    lot_weight_range: tuple[float, float] | None = None
    "Weight restriction for lots in t"
    material_weights: dict[str, float]|None = None
    "Optional target weights per material class in t"


EnergyType: TypeAlias = str  # Literal["electric", "heat", ...]
"""
An energy type, such as \"electric\" or \"heat\"
"""
EnergyKpi: TypeAlias = str   # Literal["energy_price", "specific_co2_emissions", "renewables_share"]
"""
An energy-related property used for KPI calculations, such as \"energy_price\", \"specific_co2_emissions\", or
\"renewables_share\".  
"""


class ObjectiveFunction(Model, extra="allow"):
    """
    Information about the objective value or virtual costs of a sequencing result, including sub-contributions.
    Note that this class may have use-case dependent extra fields
    """

    total_value: float
    "The overall objective function value"
    energy_usage: Mapping[EnergyType, float]|None = None
    "Penalty for energy usage by energy type"
    energy_kpi_costs: Mapping[EnergyKpi, Mapping[EnergyType, float]] | None = None
    "Penalty for energy costs, CO2 emissions, etc., by energy type."
    additive_costs: float|None=None
    """
    The sum of individual components that are monotonously increasing with respect to adding orders; excluding for instance the 
    weight_deviation, lot_size_deviation and structure_deviation components, but potentially also certain custom parts.
    If unset, the mentioned values are subtracted from total_value.
    """
    lots_count: float|None=None
    "Penalty for number of lots"
    transition_costs: float|None=None
    "Penalty for order to order transitions"
    logistic_costs: float|None=None
    "Penalty for necessary logistics"
    weight_deviation: float|None=None
    "Penalty for deviating from the targeted production size"
    lot_size_deviation: float|None = None
    "Penalty for deviating from the targeted lot sizes"
    structure_deviation: float|None = None
    "Penalty for deviating from the targeted material structure"
    priority_costs: float|None = None
    "Penalty for order priority"
    assignment_costs: float|None = None
    "Costs for unfavourable order to equipment assignments (see CostProvider.assignment_costs())"


    @model_validator(mode="after")
    def set_additive_costs(self):
        if self.additive_costs is None:
            self.additive_costs = self.total_value - (self.lot_size_deviation or 0) - (self.weight_deviation or 0) - \
                                  (self.structure_deviation or 0) - (self.priority_costs or 0)
        return self


SUM_MATERIAL: str = "_sum"
"A special entry in material class specifications that represents the aggregated/total value."


class ProductionTargets(Model):
    """Overall production targets for a process step."""

    process: str
    "Reference to the process id"
    target_weight: dict[int, EquipmentProduction]
    "Target production by equipment id"
    period: tuple[datetime, datetime]
    "Targeted period."
    material_weights: dict[str, float|dict[str, float]] | None = None
    """Produced quantity by material class id, in t. This may be a nested model, 
    in case a hierarchical structure is needed. The special value \"_sum\" represents the total weight."""


class StorageLevel(Model):
    """Storage level information"""

    storage: str
    "Reference to the storage id"
    filling_level: float
    "Total filling level. Must be a value between 0 and 1."
    timestamp: datetime|None = None
    "The timestamp when the level was recorded or for which it is predicted."
    material_levels: dict[str, float]|None = None
    """Material-specific filling levels in the range 0 - 1, referring to the total 
    storage capacity. Keys: material class ids."""


class OrderAssignment(Model):
    """
    Information about the assignment of an order to a specific equipment.
    "Unassigned" is realized in terms of equipment=-1, lot="", lot_idx=-1
    """
    equipment: int
    "Equipment id"
    order: str
    "Order id"
    lot: str
    "Lot id, or an empty string \"\" for unassigned orders."
    lot_idx: int
    "position of the order in the lot, or -1 for unassigned orders"


class ProductionPlanning(Model, Generic[P]):
    """
    Information about generated order sequences for equipments of a fixed process stage.
    The mid-term planning optimization needs to generate an object of this type.
    """

    process: str
    "Reference to the targeted process step."
    order_assignments: dict[str, OrderAssignment]
    "keys: order ids"
    equipment_status: dict[int, EquipmentStatus[P]]
    "keys: equipment ids"
    target_structure: dict[str, float|dict[str, float]] | None = None
    """Produced quantity by material class id, in t. This may be a nested model, in case a 
    hierarchical structure is needed. Special key \"_sum\" represents the total/aggregated value."""
    total_priority: int = 0
    "Sum priority orders"
    previous_orders: dict[int, str] | None = None
    "Initial conditions for the optimization"
    lots: Mapping[int, Sequence[Lot]]|None = None
    "Lots cache (keys: lot id); if not set, the get_lots() method reconstructs the lots"
    energy_usage: Mapping[EnergyType, float]|None = None
    "Estimated total energy usage by energy type"
    energy_kpis: Mapping[EnergyKpi, Mapping[EnergyType, float]] | None = None
    "Estimated total energy costs by energy type"
    energy_usage_unassigned: Mapping[EnergyType, float] | None = None
    "Share of total energy usage from unassigned orders"
    energy_kpis_unassigned: Mapping[EnergyKpi, Mapping[EnergyType, float]] | None = None
    "Share of total energy costs (or CO2 emissions, or other KPI value) from unassigned orders"

    def get_lots(self, orders: dict[str, Order]|None=None, cache: bool=False) -> dict[int, list[Lot]]:
        """
        :return: dictionary with keys = equipment ids, values = lots; by default, the lots field is evaluated,
                a fallback is applied if it is missing
        If the orders field is provided, then the lot weights will be filled, as well (missing orders are ignored, however)
        """
        if self.lots:
            return {eq: list(lots) for eq, lots in self.lots.items()}
        result: dict[int, dict[str, dict[int, str]]] = {}  # keys: equipment, lot_id, lot_idx, order
        for order, assignment in self.order_assignments.items():
            plant = assignment.equipment
            if plant < 0:
                continue
            if plant not in result:
                result[plant] = {}
            lot_id: str = assignment.lot
            lot_idx: int = assignment.lot_idx
            if lot_id not in result[plant]:
                result[plant][lot_id] = {}
            lot_orders: dict[int, str] = result[plant][lot_id]
            lot_orders[lot_idx] = order
        result_sorted: dict[int, list[Lot]] = {}
        for plant_id, lots in result.items():
            lots_sorted: list[str] = sorted(lots)
            plant_lots: list[Lot] = []
            for lot_id in lots_sorted:
                order_data: dict[int, str] = lots[lot_id]
                lot_indices: list[int] = sorted(order_data)
                lot_weight = None
                if orders is not None:
                    lot_weight = sum(orders[order].actual_weight if order in orders else 0 for order in order_data.values())
                lot = Lot(id=lot_id, equipment=plant_id, active=True, status=0, orders=[order_data[idx] for idx in lot_indices], weight=lot_weight)
                plant_lots.append(lot)
            result_sorted[plant_id] = plant_lots
        if cache:
            self.lots = result_sorted
        return result_sorted

    def get_num_lots(self) -> int:
        return sum(status.planning.lots_count for status in self.equipment_status.values() if status.planning is not None)

    def get_targets(self) -> ProductionTargets:
        if len(self.equipment_status) == 0:
            return None  # ?
        period: tuple[datetime, datetime] = next(iter(self.equipment_status.values())).planning_period
        targets: dict[int, EquipmentProduction] = {plant: status.targets for plant, status in self.equipment_status.items()}
        return ProductionTargets(process=self.process, target_weight=targets, period=period, material_weights=self.target_structure)


# LTP WIP

class MaterialClass(Model):
    """A MaterialClass represent a product type."""

    id: str
    "A unique material class id"
    name: str | None = None
    name_de: str | None = None
    category: str
    "A reference to the material category this class belongs to."
    description: str|None = None
    allowed_equipment: dict[str, list[int]] | None = None
    "Keys: process ids, values: equipment ids. "
    is_default: bool = False
    "A class can be assigned the default role within a material category."
    default_share: float|None = None
    "Default share is a value between 0 and 1. The default shares of all classes within one material category must add up to 1."
    mapping: str|None = None
    "Optional expression defining the condition for an order to belong to this material class."

class MaterialCategory(Model):
    """
    A MaterialCategory consists of an exhaustive set of MaterialClasses, i.e. each order must belong to exactly one class
    of the category.
    """

    id: str
    "A unique material category id"
    name: str|None = None
    name_de: str | None = None
    description: str|None = None
    classes: Sequence[MaterialClass]
    """
    Mutually exclusive material classes. It is assumed
    that every material and order can be assigned to exactly one class within the category.
    """
    process_steps: Sequence[str]|None = None
    "Optional list of process steps for which the category is potentially relevant in the mid-term planning."


class LotCreationStructureSettings(Model):
    """
    Defines a hierarchy for structure categories in the mid term planning;
    """
    primary_category: str
    "Reference to a MaterialCategory"
    primary_classes: list[str]
    "References to the MaterialClasses in primary_category.classes. For the time being only a single entry is supported."


class LotCreationOrderBacklogSettings(Model):
    default_select_predecessors_lot: list[str]|None=None
    "A list of process steps at which scheduled orders are usually included in the order backlog for lot creation"
    default_select_predecessors_all: list[str]|None=None
    "A list of process steps at which all orders (scheduled or not) are usually included in the order backlog for lot creation"


class TargetLotSize(Model):
    """Defines the target weight range in tons for lots created by the mid-term planning."""
    min: float
    "Minimum weight in tons."
    max: float
    "Maximum weight in tons."


class ProcessLotCreationSettings(Model):
    plannable: bool|None = None
    "Default: true"
    structure: LotCreationStructureSettings|None=None
    "Structure settings"
    order_backlog: LotCreationOrderBacklogSettings|None=None
    "Order backlog settings"
    lot_sizes: dict[int, TargetLotSize]|TargetLotSize|None = None
    "The target lot size can be specified either per equipment, or globally for all resources of the process"
    total_size: float|dict[int, float]|None = None
    "The preselected target size in tons for the lot creation. It can be adapted by the user. Either a global setting for the process step, or individual settings per equipment."
    default_iterations: int|None=None
    "Default number of iterations for the process step"

    def get_equipment_targets(self, equipment_id: int, default_value: float|None=None) -> float|None:
        if isinstance(self.total_size, Number):
            return self.total_size
        if isinstance(self.total_size, Mapping) and equipment_id in self.total_size:
            return self.total_size[equipment_id]
        return default_value

    def get_equipment_lot_sizes(self, equipment_id: int, default_value: TargetLotSize|None=None) -> TargetLotSize|None:
        if isinstance(self.lot_sizes, TargetLotSize):
            return self.lot_sizes
        if isinstance(self.lot_sizes, Mapping) and equipment_id in self.lot_sizes:
            return self.lot_sizes[equipment_id]
        return default_value


class LotCreationSettings(Model):
    processes: dict[str, ProcessLotCreationSettings]
    "Settings per process step"
    default_iterations: int | None = None
    "Default number of iterations if no process-specific number is specified"
    duration: timedelta = timedelta(days=1)
    "The reference duration these settings apply to. E.g., one shift of eight hours, or one day."


class ProcessLtpSettings(Model):
    ignore_capacity: bool = False
    "If set to true, the process step is ignored in the capacity consideration"


class LongTermPlanningSettings(Model):
    processes: dict[str, ProcessLtpSettings]
    "Settings per process step"


class TransportTimes(Model):
    equipment_matrix: dict[int, dict[int, float]]|None = None
    "Matrix of transport times between two equipments. The time unit is specified by the unit field."
    default: float|None=None
    "Default value, applicable if no explicit configuration is provided in equipment_matrix"
    unit: timedelta = timedelta(hours=1)
    "Time unit applicable to equipment_matrix and default, such as one hour."

    def transport_times(self, equipment1: int, equipment2: int) -> timedelta|None:
        if self.equipment_matrix is not None and equipment1 in self.equipment_matrix:
            dur = self.equipment_matrix[equipment1].get(equipment2, self.default)
        else:
            dur = self.default
        return dur * self.unit if dur is not None else None


class Site(LabeledItem):
    """
    The overall site configuration.
    """

    processes: list[Process]
    "The process steps."
    equipment: list[Equipment]
    "Equipment units."
    storages: list[Storage]
    "Storages."
    material_categories: list[MaterialCategory]
    "Defined material categories."
    logistic_costs: dict[int, dict[int, float]]|None = None
    "Logistic costs for transfer of a complete order from one plant to another."
    transport_times: TransportTimes|None = None
    "Information about transport times between equipment, relevant for the mid-term and short-term planning."
    lot_creation: LotCreationSettings|None=None
    "Settings for lot creation"
    long_term_planning: LongTermPlanningSettings|None=None
    "Settings for long term planning"


    def get_process(self, process: str, do_raise: bool=False) -> Process|None:
        if process is None:
            return None
        process = process.upper()
        proc = next((p for p in self.processes if p.name_short.upper() == process or p.synonyms is not None and any(s.upper() == process for s in p.synonyms)), None)
        if proc is None and do_raise:
            raise Exception("Process not found: " + str(process))
        return proc

    def get_process_by_id(self, process_id: int, do_raise: bool=False) -> Process|None:
        if process_id is None:
            return None
        proc = next((p for p in self.processes if process_id in p.process_ids), None)
        if proc is None and do_raise:
            raise Exception("Process not found: " + str(process_id))
        return proc

    def get_equipment(self, plant_id: int, do_raise: bool=False) -> Equipment|None:
        if plant_id is None:
            return None
        plant = next((p for p in self.equipment if p.id == plant_id), None)
        if plant is None and do_raise:
            raise Exception("Plant not found: " + str(plant_id))
        return plant

    def get_equipment_by_name(self, plant_name: str, do_raise: bool=False) -> Equipment|None:
        if plant_name is None:
            return None
        plant_name = plant_name.upper()
        plant = next((p for p in self.equipment if p.name_short is not None and p.name_short.upper() == plant_name), None)
        if plant is None and do_raise:
            raise Exception("Plant not found by name: " + str(plant_name))
        return plant

    def get_process_equipment(self, process: str, do_raise: bool=False) -> list[Equipment]:
        proc = self.get_process(process, do_raise=do_raise)
        process = (process.upper() if process is not None else None) if proc is None else proc.name_short.upper()
        return [p for p in self.equipment if p.process.upper() == process]

    def get_storage(self, storage: str, do_raise: bool=False) -> Storage|None:
        if storage is None:
            return None
        stg = next((s for s in self.storages if s.name_short == storage), None)
        if stg is None and do_raise:
            raise Exception("Storage not found " + str(storage))
        return stg

# Some changes in methods made by JOM / UPM)
    def get_process_all_equipment(self) -> list[Equipment]:
        return [p for p in self.equipment]


class Snapshot(Model, Generic[MATERIAL_PROPERTIES]):
    """
    A snapshot describes the set of orders and material units being processed or waiting to be processed at a fixed
    instant of time.
    """
    timestamp: datetime
    "The timestamp serves as the unique snapshot id"
    orders: Sequence[Order[MATERIAL_PROPERTIES]]
    "The list or orders"
    material: Sequence[Material]
    "The list of material units."
    inline_material: dict[int, list[MaterialOrderData]]
    "Material ids currently being processed. Keys: plant ids, values: list of materials references."
    lots: dict[int, list[Lot]] = Field(..., examples=[{1: [{"id": "PLANT1.01", "equipment": 1, "active": True, "status": 1, "orders": ["1", "2", "3"]}]}])
    "Lots by plant ids. Keys: plant id, values: Lots"
    _orders_by_id: dict[str, Order]|None = PrivateAttr(None)
    _mat_by_id: dict[str, Material] | None = PrivateAttr(None)

    def get_order(self, order_id: str, do_raise: bool=False) -> Order[MATERIAL_PROPERTIES]|None:
        if self._orders_by_id is None:
            self._orders_by_id = {o.id: o for o in self.orders}
        if order_id not in self._orders_by_id and do_raise:
            raise Exception(f"Order {order_id} not found")
        return self._orders_by_id.get(order_id)

    def get_material(self, material_id: str, do_raise: bool=False) -> Material | None:
        if self._mat_by_id is None:
            self._mat_by_id = {m.id: m for m in self.material}
        if material_id not in self._mat_by_id and do_raise:
            raise Exception(f"Material {material_id} not found")
        return self._mat_by_id.get(material_id)

    def get_order_lot(self, site: Site, order_id: str, process: str) -> Lot|None:
        if self.lots is None:
            return None
        plant_ids: list[int] = [p.id for p in site.get_process_equipment(process)]
        for plant in plant_ids:
            if plant not in self.lots:
                continue
            lots: list[Lot] = self.lots[plant]
            lot: Lot|None = next((l for l in lots if order_id in l.orders), None)
            if lot is not None:
                return lot
        return None

    def get_material_equipment(self, site: Site, equipment_name: str, storage:str, assigned: int=-1) -> list[str]:
        if assigned < 0:
            return([coil.id for coil in self.material if \
                        equipment_name in [site.get_equipment(ieq).name_short \
                                for ieq in self.get_order(coil.order).allowed_equipment] \
                        and coil.current_storage == storage and \
                        coil.current_equipment is None])
        else:
            return([coil.id for coil in self.material if \
                        equipment_name in [site.get_equipment(ieq).name_short \
                                for ieq in self.get_order(coil.order).allowed_equipment] \
                            and coil.current_storage == storage and \
                                coil.current_equipment is not None and \
                                coil.current_equipment_name != equipment_name])

    def get_material_current_equipment(self, equipment_name: str) -> list[str]:
        """
        Get materials currently assigned to the specified equipment.
        """
        return [
            coil.id for coil in self.material
            if coil.current_equipment_name == equipment_name
        ]

    def get_orders_equipment(self, site: Site, equipment_name: str, \
                             storage:str, assigned:int=-1) -> list[str]:
        """
        Get a list of orders for the given equipment.

        :param site: The site containing plant details.
        :param equipment_name: targeted the name of the equipment.
        :param storage: Storage of the equipment, used when assigned is set.
        :param assigned: If negative, orders whose materials are all on the equipment. Otherwise, orders
            the equipment can process with materials in its storage that are assigned to other equipment.
        :return: A list of order IDs representing the selected orders.
        """
        if assigned >= 0:
            return list(dict.fromkeys(self.get_material(coil_id).order for coil_id in
                                      self.get_material_equipment(site, equipment_name, storage, assigned)))
        unique_orders = {coil.order for coil in self.material 
                        if coil.current_equipment_name == site.get_equipment_by_name(\
                            equipment_name).name_short}
        result_list = []
        for order in unique_orders:
            belongs_to_equipment = all(
                coil.current_equipment_name == equipment_name 
                for coil in self.material if coil.order == order
            )
            if belongs_to_equipment:
                result_list.append(order)

        return result_list

    def get_orders_current_equipment(self, equipment_name: str) -> list[str]:
        """
        Get orders that currently have at least one material assigned to the
        specified equipment.
        """
        unique_orders: list[str] = []
        seen: set[str] = set()
        for coil in self.material:
            if coil.current_equipment_name != equipment_name:
                continue
            if coil.order in seen:
                continue
            seen.add(coil.order)
            unique_orders.append(coil.order)
        return unique_orders
    #
    def get_material_selected_orders(self, orders: list[str], plant_names: list[str], \
                                    site: Site) -> list[str]:
        """
        Get a list of selected materials (coils) based on the specified orders and plant names.
        Since the requirement from RAS a single coil represents the whole order.
        Therefore, only one coil/material is extracted from each order.
        ** Storage constraints were removed from BFI 2025-02-22, then site param is useless
        ** coil.current_equipment_name in plant_names  was removed from the selection if,
        enabling orders from other equipments. Then plant_names is useless as well

        :param orders: A list of order IDs to filter.
        :param plant_names: A list of plant names to filter.
        :param site: The site containing plant details.
        :return: A list of coil IDs representing the selected orders (one coil.id per order).
        """
        #
        # Diccionario para almacenar solo un coil.id por coil.order
        selected_coils = {}
        for coil in self.material:
            if coil.order in orders:
                if coil.order not in selected_coils:
                    selected_coils[coil.order] = coil.id
        return list(selected_coils.values())


class PlannedWorkingShift(Model):
    """
    Information about a working shift at an equipment unit.
    """

    equipment: int
    "Reference to the equipment id."
    period: tuple[datetime, datetime]
    "Applicable time period."
    worktime: timedelta
    "Total work time. Must be less than or equal to the difference between period end and period start."
    reason: str|None=None
    "Reason for downtime, etc."


class LongTermTargets(Model):
    """
    Long term production targets for different product categories, as input for the long-term
    planning component.
    The source of this could be user input, an order backlog, etc.
    """
    source: str|None = None
    "Identifier specifying the source of the long-term targets."
    comment: str|None = None
    "Optional description"
    period: tuple[datetime, datetime]
    "The time period"
    production_targets: dict[str, float]
    """
    Production targets for the planning period by material class. Note that the material classes are not disjoint, 
    only those belonging to a single material category are. Keys: material class ids, values: tons
    """
    total_production: float
    "Total production target in tons."


class MidTermTargets(LongTermTargets):
    """
    Production targets assigned to shorter periods such as days or shifts.
    Note: this class extends LongTermTargets in order to retain information about its source.
    """
    scheduler: str|None = None
    "Identifier specifying the source of the mid-term targets."
    sub_periods: list[tuple[datetime, datetime]]
    """
    A chronological list of non-overlapping time intervals within the larger planning period,
    typically corresponding to production shifts.
    """
    production_sub_targets: dict[str, list[ProductionTargets]]
    """Production targets for the planning sub periods. Keys: process ids, values: 
    list of production targets, covering all planning sub periods chronologically."""


class AggregatedMaterial(Model):
    total_weight: float
    material_weights: dict[str, float] | None = None


class AggregatedProduction(AggregatedMaterial):
    """
    total_weight refers to the total production in the time interval (finished material), and
    material_weights to finished material by material class id in the time interval
    """
    aggregation_interval: tuple[datetime, datetime]
    "The aggregation interval"
    closed: bool = True
    "Indicated whether the aggregation result is final or still subject to change in the future (interval in the past or still ongoing)"


class AggregatedStorageContent(Model):

    content_by_storage: dict[str, AggregatedMaterial]
    content_by_process: dict[str, AggregatedMaterial]
    content_by_equipment: dict[int, AggregatedMaterial]
