"""
equipment.py 
First Prototype of Kubernetes oriented solution for the EQUIPMENT agent

Version History:
- 1.0 (2024-03-06): Initial version developed by Rodrigo Castro Freibott.
- 1.1 (2024-11-28): Updates from JOM
- 1.2 (2024-12-14): Updates from JOM Cosmetics to name equipment instead of resource
"""

import re
import time
from typing import Any, cast
from datetime import datetime, timedelta, timezone
from math import isfinite

from sphinx.ext.ifconfig import ifconfig

from dynreact.shortterm.common import sendmsgtopic, KeySearch
from dynreact.shortterm.common.data.data_functions import get_equipment_status
from dynreact.shortterm.common.data.load_url import DOCKER_REPLICA
from dynreact.shortterm.common.functions import calculate_production_cost, get_new_equipment_status
from dynreact.shortterm.agents.agent import Agent
from dynreact.shortterm.common.handler import DockerManager


DEFAULT_TARGET_TONS = 150000.0


def _energy_setting(key: str, default: Any) -> Any:
    """Read an energy setting from the STP context; ``default`` when no context is loaded."""
    try:
        value = KeySearch.search_for_value(key, None)
        if value is None:
            # search_for_value flattens the context, so a dict-valued field (EQUIPMENT_TPH) is only reachable
            # through its leaves; read the top-level field directly.
            value = getattr(KeySearch._global_config, key, None)
    except RuntimeError:
        return default
    return default if value in (None, "") else value


def energy_price_average(profile: list[dict] | None, start: datetime, end: datetime) -> float | None:
    """
    Time-weighted average of a piecewise-constant price profile over ``[start, end)``.

    :param list profile: Items ``{"from": ISO-8601 time, "price": float}``; each price holds until the next item.
    :return: Average price, or ``None`` when the profile is empty or does not cover ``start``.
    """
    if not profile or end <= start:
        return None
    points = sorted((parse_start_time(p["from"]), float(p["price"])) for p in profile)
    if start < points[0][0]:
        return None
    total = 0.0
    for k, (t, price) in enumerate(points):
        t_next = points[k + 1][0] if k + 1 < len(points) else end
        lo, hi = max(start, t), min(end, t_next)
        if hi > lo:
            total += price * (hi - lo).total_seconds()
    return total / (end - start).total_seconds()


def _coerce_float(value: object, default: float = 0.0) -> float:
    """
    Convert a numeric payload value to ``float``.

    :param object value: Raw value received from a payload or CLI argument.
    :param float default: Fallback used when the value is absent or invalid.
    :return: Numeric value as a float, or the fallback value.
    :rtype: float
    """
    if value in (None, ""):
        return default
    try:
        return float(cast(Any, value))
    except (TypeError, ValueError):
        return default


def _coerce_optional_float(value: object) -> float | None:
    """
    Convert a value to ``float``.

    :param object value: Raw value to convert.
    :return: Numeric value, or ``None`` when absent or invalid.
    :rtype: float
    """
    if value in (None, ""):
        return None
    try:
        return float(cast(Any, value))
    except (TypeError, ValueError):
        return None


def material_weight_tons(material_params: dict) -> float:
    """
    Extract the tonnage represented by an assigned material/order.

    Explicit auction tonnage takes precedence. Older messages fall back to
    order-level weights and then to weights on the representative material.

    :param dict material_params: Material parameters received in a confirmation.
    :return: Material/order weight in tons.
    :rtype: float
    """
    if not isinstance(material_params, dict):
        return 0.0

    auction_weight = _coerce_optional_float(material_params.get("auction_weight_tons"))
    if auction_weight is not None:
        return auction_weight

    order = material_params.get("order")
    if isinstance(order, dict):
        for key in ("target_weight", "actual_weight", "weight"):
            weight = _coerce_optional_float(order.get(key))
            if weight is not None:
                return weight

    for key in ("target_weight", "actual_weight", "weight"):
        weight = _coerce_optional_float(material_params.get(key))
        if weight is not None:
            return weight

    return 0.0


def parse_start_time(value: datetime | str | None) -> datetime | None:
    """
    Parse one equipment start time and normalize it as UTC.

    :param datetime value: Raw start time received from CLI or Kafka payload.
    :return: UTC datetime, or ``None`` when no start time was supplied.
    :rtype: datetime
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        normalized = str(value).replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            parsed = datetime.strptime(str(value), '%Y-%m-%dT%H:%M:%SZ')
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class Equipment(Agent):
    """
    Class Equipment supporting the equipment agents.

    Arguments:
        topic     (str): Topic driving the relevant converstaion.
        agent     (str): Name of the agent creating the object.
        status   (dict): Status of the equipment
        operation_speed (float): Operation speed of the equipment in m/s.
        start_time (datetime): Start time of the auction for the equipment.
        current_order_length (float): The total length of the current assigned order in meters.
        target_tons (float): Maximum accumulated assigned tonnage before the equipment stops bidding.
        accumulated_tons (float): Tonnage already assigned to this equipment in the auction.

    """
    def __init__(
            self, topic: str, agent: str, status: dict, operation_speed: float | None = None,
            start_time: datetime | str | None = None, current_order_length: float | None = None,
            target_tons: float = DEFAULT_TARGET_TONS, accumulated_tons: float = 0.0, manager: bool = True,
            available_from: datetime | str | None = None, site_throughput_tph: float | None = None
    ) -> None:

        super().__init__(topic=topic, agent=agent)
        """
        Constructor function for the Equipment Class

        :param str topic: Topic driving the relevant converstaion.
        :param str agent: Name of the agent creating the object.
        :param dict status: Status of the equipment.
        :param float operation_speed: Operation speed of the equipment in m/s.
        :param datetime start_time: Start time of the auction for the equipment.
        :param float current_order_length: The total length of the current assigned order in meters.
        :param float target_tons: Maximum accumulated assigned tonnage before stopping the equipment agent.
        :param float accumulated_tons: Initial accumulated assigned tonnage.
        :param str manager: Is this instance a base.
        """
        self.action_methods.update({
            'CREATE': self.handle_create_action, 'START': self.handle_start_action,
            'COUNTERBID': self.handle_counterbid_action, 'ASKCONFIRM': self.handle_askconfirm_action,
            'CONFIRM': self.handle_confirm_action, 'ASSIGNED': self.handle_assigned_action,
            'NEXTROUND': self.handle_nextround_action, 'DECLINE': self.handle_decline_action
        })
        
        if manager:
            self.handler = DockerManager(tag=f"equipment{DOCKER_REPLICA}")

        self.operation_speed = operation_speed
        self.site_throughput_tph = site_throughput_tph
        self.round_number = 0
        self.status = status
        self.equipment = 0
        self.iter_post_bid = 0
        self.bids = []
        self.last_bid_time = None
        self.bid_to_confirm = dict()
        self.declined = set()
        self.previous_price = None

        self.auction_start_time = parse_start_time(start_time)
        self.start_time = self.auction_start_time
        self.available_from = parse_start_time(available_from) or self.auction_start_time
        self.last_started_round = -1

        self.current_order_length = current_order_length
        self.target_tons = _coerce_float(target_tons, DEFAULT_TARGET_TONS)
        self.accumulated_tons = _coerce_float(accumulated_tons, 0.0)

        if self.verbose > 1:
            self.write_log(msg=f"Finished creating the agent {self.agent} with status {self.status}.",
                           identifier="5e0e90e2-12be-4048-b70f-73917bfe947b",
                           to_stdout=True)

    def logical_equipment_id(self) -> str:
        """Return the stable equipment identifier for this agent."""
        parts = str(self.agent).split(":")
        if len(parts) >= 3:
            return str(parts[-2])
        return str(self.equipment)

    def notify_equipment_finished(self, reason: str) -> None:
        """Inform the auction LOG that this equipment has finished bidding."""
        sendmsgtopic(
            producer=self.producer,
            tsend=self.topic,
            topic=self.topic,
            source=self.agent,
            dest="LOG:" + self.topic,
            action="EQUIPMENTFINISHED",
            payload={"equipment": self.logical_equipment_id(), "reason": reason},
            vb=self.verbose
        )

    def has_reached_target_tons(self) -> bool:
        """
        Return whether the equipment has reached its assigned target tonnage.

        :return: ``True`` when accumulated tonnage is greater than or equal to the target.
        :rtype: bool
        """
        return self.accumulated_tons >= self.target_tons

    def move_to_next_round(self, material_params: dict) -> str:
        """Close the current round and report when the confirmed order frees the equipment."""
        assigned_tons = material_weight_tons(material_params)
        duration = self.processing_duration(assigned_tons, self.current_order_length)
        if duration is None or duration <= timedelta(0) or self.start_time is None:
            material = self.bid_to_confirm.get("material") or material_params.get("id")
            raise ValueError(
                f"Cannot schedule confirmed material {material} on {self.agent}: "
                f"round start={self.start_time}, length={self.current_order_length} m, "
                f"speed={self.operation_speed} m/s, weight={assigned_tons} t, "
                f"throughput={self.throughput_tph()} t/h"
            )
        arrival = parse_start_time(self.bid_to_confirm.get("arrival_time"))
        processing_start = max(self.start_time, arrival) if arrival is not None else self.start_time
        self.available_from = processing_start + duration
        self.start_time = self.available_from
        self.accumulated_tons += assigned_tons
        new_status = get_new_equipment_status(material_params=material_params, equipment_status=self.status, verbose=self.verbose)
        self.status = new_status if new_status is not None else self.status

        if self.has_reached_target_tons():
            self.notify_equipment_finished("target_tons_reached")
            self.write_log(
                f"Equipment {self.agent} reached target tonnage "
                f"({self.accumulated_tons:.2f}/{self.target_tons:.2f} t). Ending equipment agent.",
                "c30f4607-46d7-40d3-8ad2-f0c2ac4763ef",
                to_stdout=True
            )
            return 'END'

        self.iter_post_bid = 0
        self.bids = []
        self.last_bid_time = None
        self.bid_to_confirm = dict()

        self.current_order_length = None
        sendmsgtopic(
            producer=self.producer,
            tsend=self.topic,
            topic=self.topic,
            source=self.agent,
            dest="LOG:" + self.topic,
            action="ROUNDEND",
            payload={"equipment": self.logical_equipment_id(), "round": self.round_number,
                     "available_from": self.available_from.isoformat()},
            vb=self.verbose
        )
        return 'CONTINUE'

    def handle_ping_action(self, dctmsg: dict, payload: dict | None = None) -> str:
        available_from = self.available_from
        return super().handle_ping_action(
            dctmsg, {"available_from": available_from.isoformat()} if available_from is not None else {}
        )

    def handle_nextround_action(self, dctmsg: dict) -> str:
        """Check eligibility again when LOG announces a new round."""
        return self.handle_start_action(dctmsg)

    def handle_create_action(self, dctmsg: dict) -> str:
        """
        Handles the CREATE action. It clones the master EQUIPMENT for one auction.
        This instruction should only be given to the general EQUIPMENT.

        :param dict dctmsg: Message dictionary
        :return: Status of the handling
        :rtype: str
        """

        print("Got a create action in equipment")

        if self.handler:

            print("Inside the handler")

            topic = dctmsg.get('topic', self.topic)
            payload = dctmsg.get('payload', dict())
            variables = payload.get('variables', dict())

            KeySearch.assign_values(new_values=variables)

            equipment = payload.get('id', 0)
            snapshot = payload['snapshot']
            operation_speed = payload.get('operation_speed', 0)
            start_time = payload.get('start_time', payload.get('user_start_time'))
            target_tons = payload.get('target_tons', DEFAULT_TARGET_TONS)

            agent = f"EQUIPMENT:{topic}:{equipment}:0"
            status = get_equipment_status(equipment_id=equipment, snapshot_time=snapshot)
            if status.get("targets") is None:
                status["targets"] = {"equipment": int(equipment)}

            self.equipment = equipment

            init_kwargs = {
                "topic": topic,
                "agent": agent,
                "status": status,
                "operation_speed": float(operation_speed),
                "target_tons": _coerce_float(target_tons, DEFAULT_TARGET_TONS),
                "variables": KeySearch.dump_model(include_env=False),
            }
            if start_time is not None:
                init_kwargs["start_time"] = start_time
            if payload.get("available_from") is not None:
                init_kwargs["available-from"] = payload["available_from"]
            if payload.get("site_throughput_tph") is not None:
                init_kwargs["site-throughput-tph"] = payload["site_throughput_tph"]

            self.enqueue_replica(name=f"{topic}_{equipment}", agent="equipment", mode="replica", params=init_kwargs, auto_remove=True)

            if self.verbose > 1:
                self.write_log(f"Creating equipment with configuration {init_kwargs}...", "f886d124-383b-497e-b2a1-841222a3e14d")

            return 'CONTINUE'
        else:
            self.write_log(f"Refuse to create equipment replica from another replica instance.", "fe2dbc33-7dcb-486a-af35-9e485674fff2")
            dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S %Z%z")
            raise Exception(f"{dt} | ERROR: Replicas can't create new instances. Only managers can")

    def handle_start_action(self, dctmsg: dict) -> str:
        """
        Handles the START action. It starts the EQUIPMENT's auction by instructing the MATERIALs to start bidding.
        This instruction should only be given to the EQUIPMENT children of the auction.

        :param dict dctmsg: Message dictionary
        :return: Status of the handling
        :rtype: str
        """
        topic = dctmsg['topic']
        payload = dctmsg['payload']
        round_number = payload.get("round", 0)
        if round_number <= self.last_started_round:
            return 'CONTINUE'
        participants = payload.get("equipments")
        if participants is not None and self.logical_equipment_id() not in participants:
            return 'CONTINUE'
        round_time = parse_start_time(payload.get("round_time")) or self.auction_start_time
        if round_time is None or self.auction_start_time is None:
            raise ValueError(f"Missing auction start time for {self.agent}")
        if self.available_from is not None and self.available_from > round_time:
            return 'CONTINUE'

        self.round_number = round_number
        self.last_started_round = round_number
        self.agent = f"{self.agent.rsplit(':', 1)[0]}:{round_number}"
        self.start_time = round_time
        previous_price = payload.get('price', self.previous_price)
        bid_payload = dict(
            id=self.agent,
            status=self.status,
            start_time=self.start_time.isoformat().replace("+00:00", "Z"),
            auction_start_time=self.auction_start_time.isoformat().replace("+00:00", "Z"),
            previous_price=previous_price,
        )

        # Materials that declined this equipment are left out of the invitation.
        dest = "MATERIAL:" + topic + ":.*"
        if self.declined:
            dest = f"(?!(?:{'|'.join(map(re.escape, sorted(self.declined)))})$){dest}"
        sendmsgtopic(
            producer=self.producer,
            tsend=topic,
            topic=topic,
            source=self.agent,
            dest=dest,
            action="BID",
            payload=bid_payload,
            vb=self.verbose
        )
        if self.verbose > 2:
            self.write_log(f"Instructed all MATERIAL:{topic} to bid", "ce79433f-c90b-42bc-a6d8-83e50f25cb5b")

        # Reset bidding status
        self.iter_post_bid = 0
        self.last_bid_time = time.perf_counter()

        return 'CONTINUE'

    def handle_counterbid_action(self, dctmsg: dict) -> str:
        """
        Handles the COUNTERBID action. It gets the material ID, its parameters, and its bidding price
        to calculate the profit (price minus producation cost) for the equipment.
        This instruction should only be given to the EQUIPMENT children of the auction.

        :param dict dctmsg: Message dictionary
        :return: Status of the handling
        :rtype: str
        """
        payload = dctmsg['payload']
        if self.last_started_round >= 0 and self.last_bid_time is None:
            return 'CONTINUE'
        material_params = payload['material_params']
        bidding_price = payload['price']
        arrival_time = parse_start_time(payload.get('arrival_time'))
        transfer_seconds = _coerce_optional_float(payload.get('transfer_seconds'))
        lateness_seconds = _coerce_float(payload.get('lateness_seconds'), 0.0)

        prod_cost = calculate_production_cost(material_params=material_params, equipment_status=self.status, verbose=self.verbose)

        if prod_cost is None:
            if self.verbose > 1:
                self.write_log(
                    f"Rejected offer from material {payload['id']}. "
                    f"The transition function to this material returns null",
                    "46d5bed6-4e29-4d99-af76-93d008961dbd"
                )
            return 'CONTINUE'

        profit = bidding_price - prod_cost - self.energy_cost(material_params, payload.get('order_length'), arrival_time)
        is_tardy = arrival_time is not None and self.start_time is not None and arrival_time > self.start_time
        bid = dict(
            material=payload['id'],
            profit=profit,
            price=bidding_price,
            arrival_time=arrival_time.isoformat() if arrival_time is not None else None,
            transfer_seconds=transfer_seconds,
            lateness_seconds=lateness_seconds,
            is_tardy=is_tardy,
        )

        # Reset bidding status
        self.iter_post_bid = 0
        self.last_bid_time = time.perf_counter()

        # Add the bid to the list
        self.bids.append(bid)
        if self.verbose > 1:
            timing_msg = ""
            if bid['arrival_time'] is not None:
                timing_msg = (
                    f" Arrival={bid['arrival_time']}, tardy={bid['is_tardy']}, "
                    f"lateness={bid['lateness_seconds']:.0f}s."
                )
            self.write_log(
                f"Added {bid} to the list of bids, {self.bids}.{timing_msg}",
                "245bb0ae-d579-4fef-a6a1-6625c97afbe1"
            )

        return 'CONTINUE'

    def throughput_tph(self) -> float | None:
        """Return a positive throughput override or nominal site capacity in tonnes per hour."""
        table = _energy_setting("EQUIPMENT_TPH", None)
        override = table.get(self.logical_equipment_id()) if isinstance(table, dict) else None
        for candidate in (override, self.site_throughput_tph):
            value = _coerce_optional_float(candidate)
            if value and isfinite(value) and value > 0:
                return value
        return None

    def processing_duration(self, tons: float, order_length: float | None) -> timedelta | None:
        length = _coerce_optional_float(order_length)
        speed = self.operation_speed
        if length and isfinite(length) and length > 0 and speed and isfinite(speed) and speed > 0:
            return timedelta(seconds=length / speed)
        throughput = self.throughput_tph()
        if throughput is not None and isfinite(tons) and tons > 0:
            return timedelta(hours=tons / throughput)
        return None

    def energy_cost(self, material_params: dict, order_length: float | None, arrival_time: datetime | None = None) -> float:
        """
        Weighted energy cost of processing the material from this equipment's current start time
        (ENERGY_PRICE_WEIGHT x kWh x average price of ENERGY_PRICE_PROFILE over the processing window).
        Returns 0 when the weight is 0 (default), so the bid ranking is unchanged.
        """
        weight = _coerce_float(_energy_setting("ENERGY_PRICE_WEIGHT", 0.0), 0.0)
        if weight <= 0 or self.start_time is None:
            return 0.0
        tons = material_weight_tons(material_params)
        duration = self.processing_duration(tons, order_length)
        if duration is None:
            duration = timedelta(hours=tons / _coerce_float(_energy_setting("ENERGY_DEFAULT_TPH", 90.0), 90.0))
        processing_start = max(self.start_time, arrival_time) if arrival_time is not None else self.start_time
        avg = energy_price_average(_energy_setting("ENERGY_PRICE_PROFILE", None), processing_start,
                                   processing_start + duration)
        if avg is None:
            return 0.0
        return weight * _coerce_float(_energy_setting("ENERGY_KWH_PER_T", 1.0), 1.0) * tons * avg

    def handle_askconfirm_action(self, dctmsg: dict) -> str:
        """
        Handles the ASKCONFIRM action. It asks the material for confirmation to settle the equipment-material assignment.

        :param dict dctmsg: Message dictionary
        :return: Status of the handling
        :rtype: str
        """

        topic = dctmsg['topic']
        material = dctmsg['payload']['id']
        sendmsgtopic(
            producer=self.producer,
            tsend=topic,
            topic=topic,
            source=self.agent,
            dest=material,
            action="ASKCONFIRM",
            payload=dict(id=self.agent, costs=self.status["planning"]),
            vb=self.verbose
        )
        return 'CONTINUE'

    def handle_confirm_action(self, dctmsg: dict) -> str:
        """
        Handles the CONFIRM action. It receives the confirmation from the material and moves to the next round.
        This instruction should only be given to the EQUIPMENT children of the auction,
        and only from the MATERIAL that the equipment previously asked for confirmation.

        :param dict dctmsg: Message dictionary
        :return: Status of the handling
        :rtype: str
        """
        payload = dctmsg['payload']
        material = payload['id']
        material_params = payload['material_params']
        if self.last_started_round >= 0 and self.last_bid_time is None:
            return 'CONTINUE'
        if material != self.bid_to_confirm['material']:
            error_msg = (
                f"The sender of the confirmation {material} does not match "
                f"the pending material {self.bid_to_confirm['material']}"
            )
            if self.verbose > 1:
                self.write_log(f"ERROR: {error_msg}", "8515a8be-49c3-4f18-8748-55126f15bb97")
            raise RuntimeError(error_msg)

        self.current_order_length = payload.get('order_length')
        self.previous_price = self.bid_to_confirm['price']
        if self.verbose > 1:
            self.write_log(
                f"The equipment will be assigned to material {material} with bid {self.bid_to_confirm}. "
                f"Moving to the next round...",
                "0f906ad0-5526-45de-8a51-bc43a2a5c19d"
            )
        return self.move_to_next_round(material_params=material_params)

    def handle_decline_action(self, dctmsg: dict) -> str:
        """
        Handles the DECLINE action. The material only bids to the equipment it is assigned to, so it is
        not invited to bid again in the next rounds.

        :param dict dctmsg: Message dictionary
        :return: Status of the handling
        :rtype: str
        """
        material = dctmsg['payload']['id']
        self.declined.add(material)
        if self.verbose > 1:
            self.write_log(f"The material {material} declined to bid, it is not invited again.", "c4e7a1d2-5b38-4f90-8e6a-1d2b3c4f5a6e")
        return 'CONTINUE'

    def handle_assigned_action(self, dctmsg: dict) -> str:
        """
        Handles the ASSIGNED action. It removes the material from the list of bids or,
        if the material matches the pending material, it no longer waits for its confirmation.
        This instruction should only be given to the EQUIPMENT children of the auction.

        :param dict dctmsg: Message dictionary
        :return: Status of the handling
        :rtype: str
        """
        payload = dctmsg['payload']
        material = payload['id']

        if self.bid_to_confirm and material == self.bid_to_confirm['material']:
            if self.verbose > 1:
                self.write_log(f"The material {material} has been assigned to another equipment.", "91efd53e-43a4-47bb-8da8-61aef92b8fe2")
            self.bid_to_confirm = dict()
            return 'CONTINUE'

        for index, bid in enumerate(self.bids):
            if bid['material'] == material:
                self.bids.pop(index)
                if self.verbose > 1:
                    self.write_log(f"Removed the assigned material, {material}, from the list of bids: {self.bids}", "a2646085-16ed-41cb-8b3e-745f5f2d7fae")
        return 'CONTINUE'

    def callback_before_message(self) -> str:
        """
        Checks the bidding and confirmation status
        :return: Status of the callback
        :rtype: str
        """
        if self.last_bid_time is None:
            return 'CONTINUE'

        # A bid has already happened; increment the number of iterations post-bid
        self.iter_post_bid += 1
        time_after_bid = time.perf_counter() - self.last_bid_time
        if (self.verbose > 1) and ((self.iter_post_bid - 1) % 15 == 0):
            self.write_log(
                f"Iteration {self.iter_post_bid - 1} after bid. Passed {time_after_bid:.2f}s after last bid",
                "1055b7fa-32a0-40b5-800a-33ba6bf1820f"
            )

        # Do not proceed if not enough time has passed since the last bid or
        # the equipment is waiting for a material to confirm
        if time_after_bid <  KeySearch.search_for_value("COUNTERBID_WAIT") or self.bid_to_confirm:
            return 'CONTINUE'

        # Kill this equipment child if there are no more materials to ask
        if len(self.bids) == 0:
            self.notify_equipment_finished("no_more_bids")
            if self.verbose > 1:
                self.write_log(
                    f"No more bids to process. The equipment will not be assigned to any material. "
                    f"Killing the agent...",
                    "b6afb95b-91ac-4160-81c1-ac539ad2e472"
                )
            return 'END'

        # Ask the (next) best material for confirmation
        self.sort_bids()
        best_bid = self.bids.pop()
        if self.verbose > 1:
            self.write_log(f"Removed the best bid, {best_bid}, from the list of bids: {self.bids}", "1ea89f70-2e6c-4840-9bdb-bb89dfc7bff5")

        dctmsg = dict(topic=self.topic, payload=dict(id=best_bid['material']))
        self.process_message(action='ASKCONFIRM', dctmsg=dctmsg)

        self.bid_to_confirm = best_bid
        if self.verbose > 1:
            self.write_log(f"Equipment: Asked material {best_bid['material']} for confirmation.", "8d7d38bc-00cb-486c-8efa-0e46257bf1a2")

        return 'CONTINUE'

    def sort_bids(self) -> None:
        """
        Sorts the bids based on their profit in ascending order.
        """

        self.bids.sort(
            key=lambda item: (
                1 if not item.get('is_tardy', False) else 0,
                -float(item.get('lateness_seconds', 0.0)),
                float(item.get('profit', 0.0)),
            )
        )
