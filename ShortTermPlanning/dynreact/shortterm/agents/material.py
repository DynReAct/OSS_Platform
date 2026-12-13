"""
material.py

First Prototype of Kubernetes oriented solution for the MATERIAL agent

Version History:
- 1.0 (2024-03-09): Initial version developed by Rodrigo Castro Freibott.
"""

from datetime import datetime, timedelta, timezone
from dynreact.shortterm.common import sendmsgtopic, KeySearch
from dynreact.shortterm.common.data.load_url import DOCKER_REPLICA
from dynreact.shortterm.agents.agent import Agent
from dynreact.shortterm.common.handler import DockerManager
import random
import re


def _parse_utc_datetime(value: str | None) -> datetime | None:
    """
    Parse an ISO datetime and normalize it to UTC.

    :param str value: Datetime value from an equipment BID payload.
    :return: UTC datetime, or ``None`` when no usable value is provided.
    :rtype: datetime
    """
    if not value:
        return None
    normalized = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _transfer_seconds(transport_times: dict[str, dict[str, int]], origin: str, destination: str) -> int | None:
    """
    Return the transfer duration between two equipment ids in seconds.

    The normalized matrix may include a ``__default__`` entry derived from the
    DynReAct ``TransportTimes.default`` value. A transfer from an equipment to
    itself is treated as instantaneous.

    :param dict transport_times: Nested transport-time matrix in seconds.
    :param str origin: Source equipment id.
    :param str destination: Target equipment id.
    :return: Transfer duration in seconds, or ``None`` when no route is known.
    :rtype: int
    """
    if origin == destination:
        return 0
    origin_times = transport_times.get(str(origin), {})
    if str(destination) in origin_times:
        return int(origin_times[str(destination)])
    default_times = transport_times.get("__default__", {})
    default_value = default_times.get("__default__")
    return int(default_value) if default_value is not None else None


def _resolve_material_origin(material_params: dict[str, object], destination: str) -> str:
    """
    Resolve the material origin equipment id as robustly as possible.

    Some RAS payloads omit ``current_equipment`` at the top level. In that
    case we try order-level data first and, as a last resort, assume the
    material is already colocated with the destination equipment so the
    auction can continue instead of failing hard.
    """
    current_equipment = material_params.get("current_equipment")
    if current_equipment not in (None, ""):
        return str(current_equipment)

    order = material_params.get("order", {})
    if isinstance(order, dict):
        order_current_equipment = order.get("current_equipment")
        if isinstance(order_current_equipment, list) and len(order_current_equipment) > 0:
            return str(order_current_equipment[0])
        if order_current_equipment not in (None, ""):
            return str(order_current_equipment)

    return str(destination)


class Material(Agent):
    """
    Class Material supporting the material agents.

    Arguments:
        topic     (str): Topic driving the relevant converstaion.
        agent     (str): Name of the agent creating the object.
        params   (dict): parameters relevant to the configuration of the agent.
        transport_times (dict): Nested dictionary with the transport times for each equipment expressed in seconds (origin, (destination, time)).
        coil_lengths (list): List with the coil lengths for each equipment expressed in meters.
        preserve_assigned (list): Target equipment ids whose assigned materials only bid to their own equipment.
    """
    def __init__(
            self, topic: str, agent: str, params: dict,
            transport_times: dict[str, dict[str, int]] | None = None,
            coil_lengths: list[float] | float | None = None,
            preserve_assigned: list[str] | None = None,
            manager: bool = True
    ) -> None:

        super().__init__(topic=topic, agent=agent)
        """
           Constructor function for the Log Class

        :param str topic: Topic driving the relevant converstaion.
        :param str agent: Name of the agent creating the object.
        :param dict params: Parameters relevant to the configuration of the agent.
        :param dict transport_times: Nested dictionary with the transport times for each equipment expressed in seconds (origin, (destination, time)).
        :param list coil_lengths: List with the coil lengths for each equipment expressed in meters.
        :param list preserve_assigned: Target equipment ids whose assigned materials only bid to their own equipment.
        :param str manager: Is this instance a base.
        """

        self.action_methods.update({
            'CREATE': self.handle_create_action,
            'BID': self.handle_bid_action,
            'ASKCONFIRM': self.handle_askconfirm_action
        })

        if manager:
            self.handler = DockerManager(tag=f"material{DOCKER_REPLICA}")

        self.assigned_equipment = ""
        self.params = params
        self.transport_times = transport_times if transport_times is not None else {}
        self.preserve_assigned = [str(e) for e in preserve_assigned or []]
        if coil_lengths is None:
            self.coil_lengths = [0.0]
        elif isinstance(coil_lengths, (int, float)):
            self.coil_lengths = [float(coil_lengths)]
        else:
            self.coil_lengths = coil_lengths
        if self.verbose > 1:
            self.write_log(msg=f"Finished creating the agent {self.agent} with parameters {self.params}.",
                           identifier="ddea8374-6149-41e1-b86f-4cc147580d13",
                           to_stdout=True)

    def _notify_already_assigned(self, equipment: str) -> None:
        """
        Inform one equipment that this material is no longer available.
        """
        sendmsgtopic(
            producer=self.producer,
            tsend=self.topic,
            topic=self.topic,
            source=self.agent,
            dest=equipment,
            action="ASSIGNED",
            payload=dict(id=self.agent),
            vb=self.verbose
        )

    def handle_create_action(self, dctmsg: dict) -> str:
        """
        Handles the CREATE action. It clones the master MATERIAL for one auction.
        This instruction should only be given to the general MATERIAL.

        :param dict dctmsg: Message dictionary
        """

        if self.handler:
        
            topic = dctmsg.get('topic', "")
            payload = dctmsg.get('payload', {})
            material = payload.get('id', "0")
            agent = f"MATERIAL:{topic}:{material}"
            params = payload.get('params', {})
            transport_times = payload.get('transport_times', {})
            coil_lengths = payload.get('coil_lengths', [0.0])
            variables = payload.get('variables', {})

            KeySearch.assign_values(new_values=variables)
    
            init_kwargs = {
                "topic": topic, 
                "agent": agent,
                "params": params,
                "transport_times": transport_times,
                "coil_lengths": coil_lengths,
                "variables": KeySearch.dump_model(include_env=False)
            }
            if "preserve_assigned" in payload:
                init_kwargs["preserve_assigned"] = payload["preserve_assigned"]

            self.enqueue_replica(
                name=f"{topic}_{material}",
                agent="material",
                mode="replica",
                params=init_kwargs,
                auto_remove=True
            )

            if self.verbose > 1:
                self.write_log(f"Creating material with configuration {init_kwargs}...", "ffac4444-ec23-4f00-af6a-f4300e3af7a7")

            return 'CONTINUE'

        else:
            self.write_log(f"Refuse to create material replica from another replica instance.", "c891fe14-041f-48b7-8de9-aa0d201e7083")
            dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S %Z%z")
            raise Exception(f"{dt} | ERROR: Replicas can't create new instances. Only managers can")

    def handle_bid_action(self, dctmsg: dict) -> str:
        """
        Handles the BID action. If the MATERIAL finds the EQUIPMENT's offer interesting,
        it gives the EQUIPMENT a message with its bidding price.

        :param dict dctmsg: Message dictionary
        :return: Status of the processing
        :rtype: str
        """
        topic = dctmsg['topic']
        payload = dctmsg['payload']
        equipment_id = payload['id']
        equipment_status = payload['status']
        previous_price = payload.get('previous_price')
        auction_start_time = _parse_utc_datetime(payload.get('auction_start_time'))
        round_start_time = _parse_utc_datetime(payload.get('start_time'))
        destination = str(equipment_id.split(":")[2])
        origin = _resolve_material_origin(self.params, destination)
        print(f"Origin: {origin} Destination: {destination}")

        if self.assigned_equipment:
            if self.verbose > 1:
                self.write_log(
                    f"Rejected offer from {equipment_id}. "
                    f"Material already committed to {self.assigned_equipment}.",
                    "e9fcb243-2a64-440a-946f-dfd1cb753d59"
                )
            self._notify_already_assigned(equipment_id)
            return 'CONTINUE'

        if origin != destination and origin in self.preserve_assigned:
            sendmsgtopic(
                producer=self.producer,
                tsend=topic,
                topic=topic,
                source=self.agent,
                dest=equipment_id,
                action="DECLINE",
                payload=dict(id=self.agent, reason="preserve_assigned", owner=origin),
                vb=self.verbose
            )
            if self.verbose > 1:
                self.write_log(
                    f"Declined offer from {equipment_id}. "
                    f"Material is assigned to {origin} and preserve assigned is active.",
                    "5d0c8e2a-7b41-4f6e-9a3c-2e8b1f7d4c60"
                )
            return 'CONTINUE'

        transfer_seconds = None
        material_start_time = None
        lateness_seconds = 0.0
        if self.transport_times:
            transfer_seconds = _transfer_seconds(self.transport_times, origin, destination)
            if transfer_seconds is None:
                if self.verbose > 1:
                    self.write_log(
                        f"Rejected offer from {equipment_id}. "
                        f"No transfer time is known from equipment {origin} to {destination}.",
                        "991ca971-7227-4f88-8236-cd7a633faeca"
                    )
                return 'CONTINUE'
            available_time = auction_start_time or datetime.now(timezone.utc)
            material_start_time = available_time + timedelta(seconds=transfer_seconds)
            if round_start_time is not None and material_start_time > round_start_time and self.verbose > 1:
                self.write_log(
                    f"Offer from {equipment_id} arrives after equipment start "
                    f"({material_start_time.isoformat()} > {round_start_time.isoformat()}). "
                    "Sending the bid anyway so the equipment can rank time and cost trade-offs.",
                    "4a2e5658-3f55-4f2d-9b47-7737cc4f9517"
                )
        if round_start_time is not None and material_start_time is not None:
            lateness_seconds = max((material_start_time - round_start_time).total_seconds(), 0.0)

        bidding_price = self.calculate_bidding_price(material_params=self.params, equipment_status=equipment_status, previous_price=previous_price,
                                                     reference_time=round_start_time or auction_start_time)
        if bidding_price is not None: #TODO: reindent when de-comment
            counterbid_payload = dict(
                id=self.agent,
                material_params=self.params,
                price=bidding_price,
                transfer_seconds=transfer_seconds,
                lateness_seconds=lateness_seconds,
                order_length=self.calculate_order_length(),
            )
            if material_start_time is not None:
                counterbid_payload['arrival_time'] = material_start_time.isoformat().replace("+00:00", "Z")
            sendmsgtopic(
                producer=self.producer,
                tsend=topic,
                topic=topic,
                source=self.agent,
                dest=equipment_id,
                action="COUNTERBID",
                payload=counterbid_payload,
                vb=self.verbose
            )
            if self.verbose > 2:
                self.write_log(f"Instructed {equipment_id} to counterbid", "1df48bc3-a57f-40fa-a2db-effca1d2d40b")
        else:
            if self.verbose > 1:
                self.write_log(
                    f"Rejected offer from {equipment_id}. "
                    f"This equipment is not among the allowed equipments for the material",
                    "8c068331-38bf-4b1f-acd4-f9659c8c7be7"
                )

        return 'CONTINUE'

    def handle_askconfirm_action(self, dctmsg: dict) -> str:
        """
        Handles the ASKCONFIRM action.
        It answers, the equipment to indicate that the material can be assigned to the equipment
        and has not already been assigned to another equipment.

        :param dict dctmsg: Message dictionary
        :return: Status of the handling
        :rtype: str
        """
        topic = dctmsg['topic']
        equipment = dctmsg['payload']['id']
        costs = dctmsg['payload']['costs']
        
        if self.assigned_equipment and self.assigned_equipment != equipment:
            if self.verbose > 1:
                self.write_log(
                    f"Rejected confirmation request from {equipment}. "
                    f"Material already committed to {self.assigned_equipment}.",
                    "2400d190-842f-4842-9875-40f6b29625e2"
                )
            self._notify_already_assigned(equipment)
            return 'CONTINUE'

        self.assigned_equipment = equipment
        sendmsgtopic(
            producer=self.producer,
            tsend=topic,
            topic=topic,
            source=self.agent,
            dest=equipment,
            action="CONFIRM",
            payload=dict(id=self.agent, material_params=self.params, order_length=self.calculate_order_length(), costs=costs),
            vb=self.verbose
        )

        if self.verbose > 1:
            self.write_log(
                f"Assigned material to equipment {self.assigned_equipment}. Sending ASSIGNED message...",
                "8f4703ed-8a8c-4070-8ffe-3577a268d11f"
            )
        full_msg = dict(
            source=self.agent, dest=self.agent, topic=self.topic, action='SENDASSIGNED', payload=dict()
        )
        self.handle_sendassigned_action(full_msg)

        if self.verbose > 1:
            self.write_log(
                f"Assigned material to equipment {self.assigned_equipment} and sent ASSIGNED message. "
                f"Killing the agent...",
                "e1fa8827-d3cc-40cf-a98a-ba899439c925"
            )
        return 'END'

    def handle_sendassigned_action(self, dctmsg: dict) -> str:
        """
        Handles the SENDASSIGNED action.
        It informs all equipments (except the assigned equipment)
        that this material has already been ASSIGNED to another equipment.

        :param dict dctmsg: Message dictionary
        :return: Status of the handling
        :rtype: str
        """
        topic = dctmsg['topic']
        sendmsgtopic(
            producer=self.producer,
            tsend=topic,
            topic=topic,
            source=self.agent,
            dest=f"^(?!{re.escape(self.assigned_equipment)}$)(EQUIPMENT:{topic}:.*)$",
            action="ASSIGNED",
            payload=dict(id=self.agent),
            vb=self.verbose
        )
        if self.verbose > 1:
            self.write_log(f"Informed all equipments (except {self.assigned_equipment}) that {self.agent} is ASSIGNED.", "bc8c9681-f990-47e5-90ff-5b0b782ff1ac")
        return 'CONTINUE'

    def calculate_order_length(self) -> float:
        """
        Calculates the total length of the order by summing up all the individual coil lengths.
        """
        return sum(self.coil_lengths)

    #def calculate_bidding_price(self, material_params: dict, equipment_status: dict,
    #                            previous_price: float | None, auction_start_time: datetime) -> float | None:

    @staticmethod
    def calculate_bidding_price(material_params: dict, equipment_status: dict, previous_price: float | None,
                                reference_time: datetime | None = None) -> float | None:

        """
        Calculates the bidding price that the MATERIAL would pay to be processed in the EQUIPMENT with the given status.
        Returns None if the EQUIPMENT's status is not compatible with the MATERIAL's parameters.
        Otherwise, returns the bidding price as a float, which depends on the MATERIAL's parameters and the previous
        bidding price (but not on the EQUIPMENT's status).

        :param dict equipment_status: Status of the EQUIPMENT
        :param dict material_params: Parameters of the MATERIAL
        :param float previous_price: Bidding price in the EQUIPMENT's previous round

        :return: Bidding price, or None if the MATERIAL cannot be processed by that equipment
        :rtype: float
        """
        # Reject offer is equipment is not among the allowed equipments of the material
        # JOM 2025
        if equipment_status['targets'] is not None and equipment_status['targets']['equipment'] not in material_params['order']['allowed_equipment']:
            return None

        # For now, the bidding price is greater when the delivery date is sooner. If due_date is not present simulate a value
        delivery_date = None
        if material_params['order'].get("due_date"):
            delivery_date = _parse_utc_datetime(material_params['order']['due_date'])
        if delivery_date is None:
            # Calculate today's date in UTC to keep all bidding timestamps comparable.
            today = datetime.now(timezone.utc)
            # Calculate the date 10 days ago
            ten_days_ago = today - timedelta(days=10)
            # Generate a random date between today and 10 days ago
            delivery_date = ten_days_ago + timedelta(days=random.randint(0, 10))

        base_date = datetime(2020, 1, 1, tzinfo=timezone.utc)

        #a = 150 / (delivery_date - base_date).days
        #b = 90000 / (auction_start_time - base_date).seconds

        #bidding_price = a / b
        bidding_price = 150 / (delivery_date - base_date).days

        # Optional urgency premium (URGENCY_PRICE_WEIGHT in the STP context, 0 = previous behaviour): it grows as the
        # slack to the due date from the auction start shrinks, scaled by the order weight, so that orders close to
        # (or past) their due date can outbid cheaper transitions.
        try:
            urgency_weight = float(KeySearch.search_for_value("URGENCY_PRICE_WEIGHT", 0.0) or 0.0)
        except RuntimeError:  # no STP context loaded (e.g. unit tests calling this static method)
            urgency_weight = 0.0
        if reference_time is not None and urgency_weight > 0:
            slack_days = (delivery_date - reference_time).total_seconds() / 86400.0
            weight = float(material_params.get("auction_weight_tons") or material_params['order'].get("actual_weight") or 1.0)
            bidding_price += urgency_weight * weight / (1.0 + max(slack_days, 0.0))

        # For now, the bidding price is simply increased by the previous bidding price
        if previous_price is not None:
            bidding_price += previous_price

        return bidding_price
