"""
Module: short_term_planning.py

This program runs the scripts required to start the general agents,
clones them for an auction with the equipments indicated by the user,
and starts the auction, waiting for its completion.

First Prototype of Kubernetes oriented solution for the UX service

Version History:
- 1.0 (2024-03-09): Initial version developed by Rodrigo Castro Freibott.
- 1.1 (2024-10-30): Updated version (JOM).
- 1.2 (2025-01-30): Rename references from machine/plant to equipment and coil to material. Handle subprocess errors

Note:

    To run scenario 05, use: python -m dynreact.shortterm.short_term_planning -v 3 -rw 10 -cw 30 -aw 50 -bw 15 -sw 5 -ew 10 -e 14 -n 1 -g 111
    To run scenario 06, use: python -m dynreact.shortterm.short_term_planning -v 3 -rw 10 -cw 30 -aw 50 -bw 15 -sw 5 -ew 10 -e 14 -n 2 -g 111
    To run scenario 07, use: python -m dynreact.shortterm.short_term_planning -v 3 -rw 10 -cw 30 -aw 200 -bw 15 -sw 5 -ew 10 -e 14 15 -n 1 -g 111

    To run a reduced version, use: python -m dynreact.shortterm.short_term_planning -v 3 -rw 10 -cw 30 -aw 200 -bw 15 -sw 5 -ew 10 -e 14 15 -n 4 -g 111
    To run a full version, use: python -m dynreact.shortterm.short_term_planning -v 3 -rw 100 -cw 300 -aw 1200 -bw 45 -sw 5 -ew 100 -e 14 15 -g 111

"""
import time
from uuid import uuid4
import random
import string
import argparse
from typing import Any, Generator, cast
from datetime import datetime, timezone

from confluent_kafka import Producer, Consumer
from confluent_kafka.admin import AdminClient, NewTopic
import configparser

from dynreact.base.model import Site, Snapshot
from dynreact.shortterm.agents.equipment import parse_start_time
from dynreact.shortterm.common.functions import get_transport_times
from dynreact.shortterm.common import VAction, sendmsgtopic, KeySearch, initialize_keysearch_from_runtime, create_callback_consumer, shared_topics
from dynreact.shortterm.common.data.data_functions import end_auction
from dynreact.shortterm.common.data.data_setup import DataSetup
import os, re, json

from dynreact.shortterm.common.data.load_url import DOCKER_MANAGER
from dynreact.shortterm.common.handler import DockerManager
from dynreact.shortterm.shorttermtargets import ShortTermTargets
from dynreact.shortterm.timedelay import TimeDelay


def _key_str(key: str, default: str = "") -> str:
    """Return one ``KeySearch`` value as a string."""
    value = KeySearch.search_for_value(key, default)
    return default if value is None else str(value)


def _key_float(key: str, default: float = 0.0) -> float:
    """Return one ``KeySearch`` value as a float."""
    value = KeySearch.search_for_value(key, default)
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _ux_group_id() -> str:
    """Build one UX consumer group id scoped to the active runtime context."""
    raw_context = (
        os.environ.get("CONTAINER_NAME_PREFIX")
        or _key_str("TOPIC_CALLBACK")
        or _key_str("KAFKA_TOPIC_PREFIX")
        or "default"
    )
    normalized_context = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(raw_context)).strip("-")
    if normalized_context == "":
        normalized_context = "default"
    return f"UX-{normalized_context}-{uuid4().hex}"


def _format_container_diagnostics(agent_label: str, containers: list[dict[str, Any]]) -> list[str]:
    """Return one short diagnostic line for each non-running tracked container."""
    diagnostics = []
    for container in containers:
        if container.get("status") == "running":
            continue
        reason_bits = []
        if container.get("oom_killed"):
            reason_bits.append("oom-killed")
        exit_code = container.get("exit_code")
        if exit_code is not None:
            reason_bits.append(f"exit_code={exit_code}")
        error = container.get("error")
        if error:
            reason_bits.append(f"error={error}")
        finished_at = container.get("finished_at")
        if finished_at and finished_at != "0001-01-01T00:00:00Z":
            reason_bits.append(f"finished_at={finished_at}")
        reason = ", ".join(reason_bits) if reason_bits else "no Docker state details"
        diagnostics.append(f"{agent_label}:{container.get('name', container.get('id', 'unknown'))} [{container.get('status', 'unknown')}] {reason}")
    return diagnostics


def list_all_topics(admin_client: AdminClient, verbose: int) -> Any:
    """
    List all topics in the Kafka broker.

    :param object admin_client: A Kafka AdminClient instance
    :param int verbose: Verbosity level
    """
    topics_metadata = admin_client.list_topics(timeout=10)

    if verbose > 0:
        print("Finished listing all hanging topics.")

    return topics_metadata.topics or []

def topic_exist(admin_client: AdminClient, topic_name: str, verbose: int) -> Any:
    """
    Check if a topic exist in the Kafka broker.
    This is necessary when to check name duplicity.

    :param object admin_client: A Kafka AdminClient instance
    :param topic_name: Topic name
    :param int verbose: Verbosity level

    :return Boolean: True if topic exists, False otherwise
    """
    topics_metadata = list_all_topics(admin_client, verbose)
    for topic_m_name in topics_metadata:
        if topic_m_name.lower() == topic_name.lower():
           return True

    return False

def delete_all_topics(admin_client: AdminClient, verbose: int, *, offline: bool = False) -> None:
    """
    Bulk-delete DynReAct auction topics only during explicitly offline maintenance.

    Shared channels are always preserved. Normal execution must use scoped cleanup.

    :param object admin_client: A Kafka AdminClient instance
    :param int verbose: Verbosity level
    """
    if not offline:
        raise ValueError("Bulk Kafka cleanup requires offline=True and a quiescent context")
    topics_metadata = list_all_topics(admin_client, verbose)
    for topic_name in topics_metadata:
        if topic_name.lower().startswith("dyn") and topic_name not in shared_topics():
            if verbose > 0:
                print(f"Deleting topic {topic_name}...")
            futures = admin_client.delete_topics([topic_name])
            if verbose > 0:
                for topic, future in futures.items():
                    print(f"Deleted topic {topic}.")
    if verbose > 0:
        print("Finished deleting all hanging topics.")


def genauction(act: str | None = None) -> str:
    """Generate the name of a topic with 12 random capital letters and digits
    :param str act: Prefered topic name for the auction.

    :return: Generated string as bae for the topic
    :rtype: str
    """
    # return(str(uuid.uuid4()))
    if act is None:
        act = ''.join(random.choices(string.ascii_uppercase + string.digits, k=12))

    topic_prefix = _key_str("KAFKA_TOPIC_PREFIX", "Dynreact_OSS")
    print(
        "[TRACE] genauction resolved KAFKA_TOPIC_PREFIX="
        f"{topic_prefix!r} for act={act!r}"
    )

    return f"{topic_prefix}-" + act

def run_general_agents(producer: Producer, gagents: str, verbose: int) -> Any:
    """
    Creates the general agents by running the corresponding scripts.

    :param object producer: A Kafka Producer instance
    :param str gagents: Hot encoded label to decide with agents to run
    :param int verbose: Verbosity level
    """

    small_wait = _key_float("SMALL_WAIT")

    log_handler = None
    equipment_handler = None
    material_handler = None

    # The general LOG must be created first in case the general topic was deleted
    if str(gagents)[0] == '1':
        log_handler = DockerManager(tag=f"log{DOCKER_MANAGER}", max_allowed=1)
        log_handler.clean_containers()
        log_handler.launch_container(name="Base", agent="log", mode="base", params={
            "verbose": verbose,
            "kafka-ip": _key_str("KAFKA_IP")
        }, auto_remove=False)
        sleep(small_wait, producer=producer, verbose=verbose)
    if str(gagents)[1] == '1':
        equipment_handler = DockerManager(tag=f"equipment{DOCKER_MANAGER}", max_allowed=1)
        equipment_handler.clean_containers()
        equipment_handler.launch_container(name="Base", agent="equipment", mode="base", params={
            "verbose": verbose,
            "kafka-ip": _key_str("KAFKA_IP")
        }, auto_remove=False)
        sleep(small_wait, producer=producer, verbose=verbose)
    if str(gagents)[2] == '1':
        material_handler = DockerManager(tag=f"material{DOCKER_MANAGER}", max_allowed=1)
        material_handler.clean_containers()
        material_handler.launch_container(name="Base", agent="material", mode="base", params={
            "verbose": verbose,
            "kafka-ip": _key_str("KAFKA_IP")
        }, auto_remove=False)
        sleep(small_wait, producer=producer, verbose=verbose)

    return log_handler, equipment_handler, material_handler


def _select_materials_for_equipment(
        data_setup: DataSetup,
        equipment: str | int,
        nmaterials: int | None,
        participating_equipments: list[str] | None = None,
) -> list[str]:
    """
    Select the materials to clone for one equipment.

    When results are later normalized by order, cloning multiple materials from
    the same order adds noise and can make multi-equipment scenarios unstable.
    Prefer one material per distinct order, prioritizing orders that are exclusive
    to the equipment within the current auction. In multi-equipment auctions,
    orders that can be processed by multiple participating equipments are unstable:
    the auction may legitimately assign them elsewhere, so we avoid counting them
    towards the expected scope for one specific equipment.
    """
    equipment_key = str(equipment)
    equipment_id = int(equipment_key)
    material_ids = data_setup.get_equipment_materials(equipment_id)
    participating_set = (
        {str(participating_equipment) for participating_equipment in participating_equipments}
        if participating_equipments is not None
        else {equipment_key}
    )
    has_competing_equipments = len(participating_set) > 1

    if not nmaterials:
        return material_ids

    stable_unique: list[str] = []
    shared_unique: list[str] = []
    seen_orders: set[str] = set()

    for material_id in material_ids:
        material_params = data_setup.get_material_params(material_id)
        order = material_params["order"]
        order_id = str(order["id"])
        allowed_equipment = {str(equipment_id) for equipment_id in order.get("allowed_equipment", [])}
        participating_candidates = allowed_equipment & participating_set

        if order_id in seen_orders:
            continue

        seen_orders.add(order_id)
        if participating_candidates == {equipment_key}:
            stable_unique.append(material_id)
        else:
            shared_unique.append(material_id)

    selected_materials = stable_unique[:nmaterials]
    if not has_competing_equipments and len(selected_materials) < nmaterials:
        remaining = nmaterials - len(selected_materials)
        selected_materials.extend(shared_unique[:remaining])
    return selected_materials


def _select_materials_by_equipment(
        data_setup: DataSetup,
        equipments: list[str],
        nmaterials: int | None,
) -> dict[str, list[str]]:
    """
    Build a stable material selection for the whole auction.

    Using a shared participating-equipment scope keeps the auction input and the
    expected post-auction normalization aligned.
    """
    return {
        str(equipment): _select_materials_for_equipment(
            data_setup=data_setup,
            equipment=equipment,
            nmaterials=nmaterials,
            participating_equipments=equipments,
        )
        for equipment in equipments
    }


def oss_auction_material_weights(
    snapshot: Snapshot, site: Site, equipment_names: list[str], material_mode: str,
    selected: list[str], assigned: list[str],
) -> dict[str, float]:
    """Resolve OSS selections to representative material IDs and their auction tonnage."""
    if material_mode in ("Materials", "Coils"):
        return {
            material_id: snapshot.get_material(material_id, do_raise=True).weight
            for material_id in dict.fromkeys(selected + assigned)
        }

    selected_orders, assigned_orders = set(selected), set(assigned)
    if not (selected_orders or assigned_orders):
        return {}

    assigned_material_ids = set()
    if assigned_orders:
        for name in equipment_names:
            equipment = site.get_equipment_by_name(name, do_raise=True)
            assigned_material_ids.update(
                snapshot.get_material_equipment(site, name, equipment.storage_in, equipment.id)
            )

    local_weights = {}
    representatives = {}
    for coil in snapshot.material:
        if coil.order not in selected_orders and coil.order not in assigned_orders:
            continue
        origin = coil.current_equipment
        if origin is None:
            continue
        group = (coil.order, origin)
        local_weights[group] = local_weights.get(group, 0.0) + coil.weight
        if ((coil.order in selected_orders and coil.current_equipment_name in equipment_names)
                or (coil.order in assigned_orders and coil.id in assigned_material_ids)):
            representatives.setdefault(group, coil.id)

    missing = (selected_orders | assigned_orders) - {order_id for order_id, _ in representatives}
    if missing:
        raise ValueError(f"Orders unavailable at the selected origins: {', '.join(sorted(missing))}")
    return {coil_id: local_weights[group] for group, coil_id in representatives.items()}


def create_auction(
        equipments: list[str], producer: Producer, verbose: int,
        snapshot: str | None = None, act: str | None = None, nmaterials: int | None = None,
        materials: list[str] | None = None, admin_client: AdminClient | None = None,
        equip_configs: dict[str, dict[str, Any]] | None = None,
        target_tons: dict[str, int | float | str] | None = None,
        material_weights: dict[str, float] | None = None,
        preserve_assigned: bool = False,
        auction_start_time: datetime | str | None = None) -> tuple[str, int]:
    """
    Creates an auction by instructing the master LOG, EQUIPMENTS and MATERIAL to clone themselves to follow a new topic

    :param list equipments: List of equipments IDs that will participate in the auction
    :param object producer: A Kafka Producer instance
    :param object admin_client: A Kafka Admin Client instance
    :param int verbose: Verbosity level
    :param str snapshot: Snapshot time in ISO8601 format, otherwise use the latest available
    :param str act: Preferred auction name, otherwise a random name will be assigned
    :param int nmaterials: Maximum number of cloned used for each equipment (default is to clone all). Can't be used along materials param
    :param list materials: Selected materials to generate the auction, can't be used along nmaterials
    :param auction_start_time: Initial auction clock, independent of equipment availability.
    :param dict equip_configs: Per-equipment settings, including an optional availability start time.
    :param dict material_weights: Optional local tonnage by representative material ID.
    :param dict target_tons: Optional target tonnage by equipment id. Missing values default in the equipment agent.
    :param bool preserve_assigned: If True, materials assigned to one of the equipments only bid to that equipment.

    :return: Topic name of the auction and number of agents
    :rtype: tuple(str,int)
    """

    topic_gen = _key_str("TOPIC_GEN")
    transport_times_url = _key_str("TRANSPORT_TIMES_URL") or _key_str("REST_URL")

    if nmaterials is not None and materials is not None:
        dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S %Z%z")
        raise Exception(f"{dt} | ERROR: Cannot specify both nmaterials and materials")

    configs = equip_configs or {}
    t0 = parse_start_time(auction_start_time or None) or datetime.now(timezone.utc)
    start_time = t0.isoformat().replace("+00:00", "Z")
    equipment_start_times = {}
    for equipment in equipments:
        config = configs.get(equipment, configs.get(str(equipment))) or {}
        availability = parse_start_time(config.get("start_time") or None)
        if availability is not None:
            equipment_start_times[equipment] = availability.isoformat().replace("+00:00", "Z")

    # LOG-only lifecycle checks have no snapshot or transport dependency.
    data_setup = DataSetup(verbose=verbose, snapshot_time=snapshot) if equipments or materials else None

    site_throughputs = dict(data_setup.get_equipment_throughputs()) if data_setup is not None and equipments else {}

    scoped_material_params = {}
    if material_weights:
        if materials is None or not material_weights.keys() <= set(materials):
            raise ValueError("Material weights require matching explicit material IDs")
        assert data_setup is not None
        scoped_material_params = {
            material: {**data_setup.get_material_params(material), "auction_weight_tons": weight}
            for material, weight in material_weights.items()
        }

    # Keep track of the number of agents created
    num_agents = 0

    # Instruct the general LOG to clone itself to create a new auction
    act = genauction(act)
    dumped_model = KeySearch.dump_model()
    print(
        "[TRACE] create_auction resolved topic_gen="
        f"{topic_gen!r}, auction_topic={act!r}, "
        f"model.KAFKA_TOPIC_PREFIX={getattr(dumped_model, 'KAFKA_TOPIC_PREFIX', None)!r}, "
        f"model.TOPIC_GEN={getattr(dumped_model, 'TOPIC_GEN', None)!r}, "
        f"model.TOPIC_CALLBACK={getattr(dumped_model, 'TOPIC_CALLBACK', None)!r}"
    )

    if admin_client and topic_exist(admin_client=admin_client, topic_name=act, verbose=verbose):
        raise Exception(f"Topic {act} already exists. Try with another name")

    # Reserve atomically: concurrent users cannot own the same auction topic.
    # Create it before publishing CREATE so parents can reject abandoned requests.
    admin_client = admin_client or AdminClient({"bootstrap.servers": _key_str("KAFKA_IP")})
    if act in shared_topics():
        raise ValueError(f"Auction topic must not be a shared channel: {act}")
    admin_client.create_topics([NewTopic(act, num_partitions=1, replication_factor=1)])[act].result()

    sendmsgtopic(
        producer=producer,
        tsend=topic_gen,
        topic=act,
        source="UX",
        dest="LOG:" + topic_gen,
        action="CREATE",
        payload=dict(msg=f"Created Topic {act}", variables=dumped_model, start_time=start_time),
        vb=verbose
    )
    num_agents += 1

    # Instruct the LOG of the auction to write a test message
    msg = "Initial Test"
    sendmsgtopic(
        producer=producer,
        tsend=act,
        topic=act,
        source="UX",
        dest="LOG:" + act,
        action="WRITE",
        payload=dict(msg=msg),
        vb=verbose
    )

    # Instruct the general EQUIPMENT to clone itself for the auction,
    # for as many times as specified by the user
    target_tons = target_tons or {}
    for equipment in equipments:
        assert data_setup is not None

        payload_data: dict[str, Any] = dict(
            id=equipment,
            snapshot=data_setup.last_snapshot,
            start_time=start_time,
            variables=KeySearch.dump_model()
        )

        if equipment in equipment_start_times:
            payload_data["available_from"] = equipment_start_times[equipment]

        # Allow a caller with coil lengths to supply the processing speed in metres per second.
        equipment_config = configs.get(equipment, configs.get(str(equipment))) or {}
        if equipment_config.get("operation_speed") is not None:
            payload_data['operation_speed'] = float(equipment_config["operation_speed"])
        if (site_throughput := site_throughputs.get(str(equipment))) is not None:
            payload_data["site_throughput_tph"] = site_throughput

        equipment_target_tons = target_tons.get(equipment, target_tons.get(str(equipment)))
        if equipment_target_tons is not None:
            payload_data['target_tons'] = equipment_target_tons

        sendmsgtopic(
            producer=producer,
            tsend=topic_gen,
            topic=act,
            source="UX",
            dest="EQUIPMENT:" + topic_gen,
            action="CREATE",
            payload=payload_data,
            vb=verbose
        )
        num_agents += 1

    # Instruct the general MATERIAL to clone itself for the auction,
    # for as many materials associated to each equipment
    all_materials: list[Any] = []

    if materials is None:
        selected_materials_by_equipment = _select_materials_by_equipment(
            data_setup=data_setup,
            equipments=equipments,
            nmaterials=nmaterials,
        ) if data_setup is not None else {}

        for equipment in equipments:
            equipment_ids = re.findall(r'\d+', str(equipment))

            if len(equipment_ids) == 1:
                equipment_materials = selected_materials_by_equipment.get(str(equipment), [])
                if verbose > 1:
                    msg = f"Obtained list of materials from equipment {equipment}: {equipment_materials}"
                    print(msg)
                    sendmsgtopic(
                        producer=producer, tsend=topic_gen, topic=act, source="UX", dest="LOG:" + topic_gen, action="WRITE",
                        payload=dict(msg=msg), vb=verbose
                    )
            else:
                dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S %Z%z")
                raise Exception(f"{dt} | ERROR: No equipment ID found in equipment {equipment}")

            all_materials.extend(equipment_materials)
            print("Current material list size is {}".format(len(all_materials)))
    else:
        all_materials = materials

    # # If the user provided the materials make sure all are part of at least one equipment
    # if materials is not None:
    #     if all(item in all_materials for item in materials):
    #         all_materials = materials
    #     else:
    #         unwanted = [item for item in materials if item not in all_materials]
    #         dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S %Z%z")
    #         raise Exception(f"{dt} | ERROR: Provided materials {unwanted} are not part of the selected equipment")

    all_materials = list(set(all_materials))
    print("Final material list size is {}".format(len(all_materials)))

    transport_times = get_transport_times(transport_times_url) if all_materials else {}
    print(f"Transport times: {transport_times}")

    # Clone the master MATERIAL for each material ID
    for material in all_materials:
        assert data_setup is not None
        payload_data: dict[str, Any] = dict(
            id=str(material),
            params=scoped_material_params[material] if material in scoped_material_params
            else data_setup.get_material_params(material),
            transport_times=transport_times,
            variables=KeySearch.dump_model()
        )
        if preserve_assigned:
            payload_data['preserve_assigned'] = [str(e) for e in equipments]
        sendmsgtopic(
            producer=producer,
            tsend=topic_gen,
            topic=act,
            source="UX",
            dest="MATERIAL:" + topic_gen,
            action="CREATE",
            payload=payload_data,
            vb=verbose
        )
        num_agents += 1

    return act, num_agents


def start_auction(topic: str, producer: Producer, consumer: Consumer, num_agents: int, verbose: int) -> None:
    """
    Starts an auction by instructing the LOG to check the presence of all agents.

    The UX polls progress every 5 seconds and treats the startup as stalled
    only when the reported agent counts stop evolving for several checks in a row.
    A silent-callback guard remains to avoid waiting forever if the LOG stops
    answering entirely.

    :param str topic: Topic name of the auction we want to start
    :param object producer: A Kafka Producer instance
    :param object consumer: A Kafka Consumer instance
    :param int num_agents:
    :param int verbose: Verbosity level
    """

    topic_gen = _key_str("TOPIC_GEN")
    topic_callback = _key_str("TOPIC_CALLBACK")
    poll_seconds = max(1, int(_key_float("STARTUP_POLL_WAIT", 5)))
    stable_checks_limit = max(1, int(_key_float("STARTUP_STABLE_CHECKS", 3)))
    silent_checks_limit = max(1, int(_key_float("STARTUP_SILENT_CHECKS", 3)))

    sendmsgtopic(
        producer=producer, tsend=topic_gen, topic=topic, source="UX", dest="LOG:" + topic_gen,
        action="WRITE", payload=dict(msg="Starting auction"), vb=verbose
    )

    sendmsgtopic(
        producer=producer,
        tsend=topic,
        topic=topic,
        source="UX",
        dest="LOG:" + topic,
        action="CHECK",
        payload=dict(num_agents=num_agents),
        vb=verbose
    )

    time.sleep(_key_float("SMALL_WAIT"))

    sendmsgtopic(
        producer=producer, tsend=topic_gen, topic=topic, source="UX", dest="LOG:" + topic_gen,
        action="WRITE", payload=dict(msg="Waiting for auction confirmation"), vb=verbose
    )

    previous_progress: tuple[int, int, int, int, int] | None = None
    stable_checks = 0
    silent_checks = 0

    while True:
        request_id = uuid4().hex
        sendmsgtopic(
            producer=producer,
            tsend=topic,
            topic=topic,
            source="UX",
            dest="LOG:" + topic,
            action="ISAUCTIONACTIVE",
            request_id=request_id,
            vb=verbose
        )

        latest_payload = None
        expected_source = f"LOG:{topic}"
        for message in wait_for_callback(
                topic_callback, "AUCTIONSTARTED", consumer, verbose,
                sleep_timeout=1, max_iters=poll_seconds, expected_source=expected_source,
                expected_request_id=request_id
        ):
            print(json.dumps(message["payload"]))
            payload = json.loads(message['payload']) if isinstance(message["payload"], str) else message['payload']
            latest_payload = payload

        if latest_payload is None:
            silent_checks += 1
            if silent_checks >= silent_checks_limit:
                dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S %Z%z")
                raise Exception(
                    f"{dt} | ERROR: Failed to start/run auction, no status callbacks received after "
                    f"{silent_checks_limit} checks of {poll_seconds}s"
                )
            continue

        silent_checks = 0

        if latest_payload["is_auction_started"]:
            return

        if latest_payload["total_num_agents"] < latest_payload["present_agents"]["total"]:
            dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S %Z%z")
            raise Exception(
                f"{dt} | ERROR: More agents responded than expected. "
                f"Expected {latest_payload['total_num_agents']} got {latest_payload['present_agents']}"
            )

        current_progress = (
            int(latest_payload["present_agents"].get("log", 0)),
            int(latest_payload["present_agents"].get("material", 0)),
            int(latest_payload["present_agents"].get("equipment", 0)),
            int(latest_payload["present_agents"].get("total", 0)),
            int(latest_payload.get("total_num_agents", 0)),
        )

        if current_progress == previous_progress:
            stable_checks += 1
        else:
            stable_checks = 0
            previous_progress = current_progress

        if stable_checks >= stable_checks_limit:
            dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S %Z%z")
            raise Exception(
                f"{dt} | ERROR: Failed to start/run auction, agent counts stopped evolving after "
                f"{stable_checks_limit} checks of {poll_seconds}s. Last status: {latest_payload}"
            )


def wait_for_callback(
        topic: str, expected_action: str, consumer: Consumer, verbose: int,
        sleep_timeout: int = 1, max_iters: int = 10, expected_source: str | None = None,
        expected_request_id: str | None = None
) -> Generator[dict[str, Any], None, None]:
    """Read matching UX replies within a fixed wall-clock budget.

    Other auctions, malformed records and Kafka errors cannot extend the wait.
    Application callers supply both the exact LOG source and a fresh request ID.
    ``sleep_timeout`` remains in the signature for compatibility; poll provides
    the wait. The budget is ``max_iters * max(1, sleep_timeout)`` seconds.
    No offsets are committed: callback readers use explicit assignment and their
    own positions, and never acknowledge work on behalf of parent agents.
    """
    deadline = time.monotonic() + max(0, max_iters) * max(1, sleep_timeout)
    while (remaining := deadline - time.monotonic()) > 0:
        message = consumer.poll(timeout=min(1.0, remaining))
        if message is None or message.error() is not None or message.topic() != topic:
            continue
        try:
            payload = json.loads(message.value())
        except (TypeError, ValueError, UnicodeError):
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("dest") != "UX" or str(payload.get("action", "")).upper() != expected_action.upper():
            continue
        if expected_source is not None and payload.get("source") != expected_source:
            continue
        if expected_request_id is not None and payload.get("request_id") != expected_request_id:
            continue
        yield payload


def ask_results(
        topic: str, producer: Producer, consumer: Consumer, verbose: int, wait_answer: float = 5., max_iters: int = 10,
        *, include_start_time: bool = False
) -> dict:
    """
    Asks the LOG of the auction to get the results of the auction.

    :param str topic: Topic name of the auction we want to start
    :param object producer: A Kafka Producer instance
    :param object consumer: A Kafka Consumer instance
    :param int verbose: Verbosity level
    :param float wait_answer: Number of seconds to wait for an answer
    :param int max_iters:
        Maximum iterations with no message (if this parameter is 1, the loop will stop once there are no more messages)
    """

    topic_gen = _key_str("TOPIC_GEN")
    topic_callback = _key_str("TOPIC_CALLBACK")

    request_id = uuid4().hex
    sendmsgtopic(
        producer=producer,
        tsend=topic,
        topic=topic,
        source="UX",
        dest="LOG:" + topic,
        action="ASKRESULTS",
        payload={"include_start_time": True} if include_start_time else None,
        request_id=request_id,
        vb=verbose
    )
    if verbose > 0:
        msg = f"Requested results from LOG"
        sendmsgtopic(
            producer=producer, tsend=topic_gen, topic=topic, source="UX", dest="LOG:" + topic_gen, action="WRITE",
            payload=dict(msg=msg), vb=verbose
        )

    sleep(wait_answer, producer=producer, verbose=verbose)

    message_objs = wait_for_callback(
        topic_callback,
        "RESULTS",
        consumer,
        verbose,
        max_iters=max_iters,
        expected_source=f"LOG:{topic}",
        expected_request_id=request_id
    )

    for message in message_objs:

        if message is None:
            print("Exiting ask results loop")
            break

        payload = json.loads(message['payload']) if (type(message["payload"]) is str) else message['payload']
        if verbose > 0:
            msg = f"Obtained results: {payload}"
            sendmsgtopic(
                producer=producer, tsend=topic_callback, topic=topic, source="UX", dest="LOG:" + topic_gen,
                action="WRITE", payload=dict(msg=msg), vb=verbose
            )
        return payload


    if verbose > 0:
        msg = f"Did not obtain results after waiting for {wait_answer}s and having {max_iters} iters with no message"
        sendmsgtopic(
            producer=producer, tsend=topic_callback, topic=topic, source="UX", dest="LOG:" + topic_gen, action="WRITE",
            payload=dict(msg=msg), vb=verbose
        )
    return dict()


def _equipment_order_scope(equipments: list[str], snapshot: str, nmaterials: int | None, materials: list[str] | None = None) -> dict[str, set[str]]:
    """
    Return the order ids that belong to the material selection requested for each equipment.
    """
    scope = {str(equipment): set() for equipment in equipments}
    if not scope:
        return scope
    data_setup = DataSetup(verbose=0, snapshot_time=snapshot)

    if materials is not None:
        for material_id in materials:
            order = data_setup.get_material_params(material_id)["order"]
            order_id = order["id"]
            allowed_equipment = {str(equipment_id) for equipment_id in order.get("allowed_equipment", [])}
            for equipment in scope:
                if equipment in allowed_equipment:
                    scope[equipment].add(order_id)
        return scope

    selected_materials_by_equipment = _select_materials_by_equipment(
        data_setup=data_setup,
        equipments=equipments,
        nmaterials=nmaterials,
    )

    for equipment in equipments:
        equipment_key = str(equipment)
        selected_materials = selected_materials_by_equipment.get(equipment_key, [])
        scope[equipment_key] = {
            data_setup.get_material_params(material_id)["order"]["id"]
            for material_id in selected_materials
        }
    return scope


def normalize_auction_results(results: dict, order_scope: dict[str, set[str]] | None = None) -> dict:
    """Keep the latest assignment per representative material, or per order for older results."""
    normalized_results = {}

    for equipment, assignments in results.items():
        equipment_key = str(equipment)
        if not isinstance(assignments, list):
            normalized_results[equipment] = assignments
            continue

        latest_assignment = {}
        assignment_keys = []

        for assignment in assignments:
            if not isinstance(assignment, dict):
                continue

            order_id = assignment.get("id")
            if order_id is None:
                continue
            order_id = str(order_id)

            allowed_equipment = {str(equipment_id) for equipment_id in assignment.get("allowed_equipment", [])}
            if allowed_equipment and equipment_key not in allowed_equipment:
                continue

            if order_scope is not None and order_id not in order_scope.get(equipment_key, set()):
                continue

            material_id = assignment.get("auction_material_id")
            key = ("material", str(material_id)) if material_id is not None else ("order", order_id)
            if key not in latest_assignment:
                assignment_keys.append(key)
                latest_assignment[key] = assignment
                continue

            previous_assignment = latest_assignment[key]
            previous_round = int(previous_assignment.get("round", -1))
            current_round = int(assignment.get("round", -1))

            if current_round >= previous_round:
                latest_assignment[key] = assignment

        normalized_results[equipment] = [
            latest_assignment[key]
            for key in assignment_keys
        ]

    return normalized_results


def sleep(seconds: float | int | None, producer: Producer, verbose: int) -> None:
    """
    Sleep for the specified number of seconds and notify the general LOG about it.

    :param float seconds: Number of seconds to be waited. 
    :param object producer: Kafka object producer.
    :param int verbose: Level of verbosity.
    """

    seconds_value = 0.0 if seconds is None else float(seconds)
    topic_gen = _key_str("TOPIC_GEN")

    if verbose > 0:
        sendmsgtopic(
            producer=producer, tsend=topic_gen, topic=topic_gen, source="UX", dest="LOG:" + topic_gen, action="WRITE",
            payload=dict(msg=f"Waiting for {seconds_value}s..."), vb=verbose
        )
    time.sleep(seconds_value)

def main() -> Any:
    """
    Main module to capture arguments from command line
    params are provided as external arguments in command line.

    :param int verbose: Verbosity level.
    :param str runningWait: Number of seconds to wait for the general agents to start running.
    :param str cloningWait: Number of seconds to wait for the agents to clone themselves.
    :param str auctionWait: Number of seconds to wait for the auction to start and finish.
    :param str counterbidWait: Number of seconds that each equipment waits for all materials to counterbid.
    :param str exitWait: Number of seconds to wait for the agents to exit.
    :param str equipments: One or more equipment IDs (e.g., '08')
    :param int nmaterials: Maximum number of materials cloned for each equipment (default is to clone all materials)
    :param bool preserve_assigned: Materials assigned to one of the equipments only bid to that equipment
    """
    # Extract the command line arguments
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "-v", "--verbose", nargs='?', action=VAction,
        dest='verbose', help="Option for detailed information"
    )
    ap.add_argument(
        "-rw", "--runningWait", type=str, required=True,
        help="Number of seconds to wait for the general agents to start running"
    )
    ap.add_argument(
        "-cw", "--cloningWait", type=str, required=True,
        help="Number of seconds to wait for the agents to clone themselves"
    )
    ap.add_argument(
        "-aw", "--auctionWait", type=str, required=True,
        help="Number of seconds to wait for the auction to start and finish"
    )
    ap.add_argument(
        "-bw", "--counterbidWait", type=str, required=True,
        help="Number of seconds that each equipment waits for all materials to counterbid"
    )
    ap.add_argument(
        "-sw", "--smallWait", type=str, required=True, default="5",
        help="Number of seconds to sleep for small waiting times"
    )
    ap.add_argument(
        "-ew", "--exitWait", type=str, required=True,
        help="Number of seconds to wait for the agents to exit"
    )
    ap.add_argument(
        "-e", "--equipments", metavar='EQUIPMENT_ID', default="", type=str, nargs='+',
        help="One or more equipments IDs (e.g., '08')"
    )
    ap.add_argument(
        "-n", "--nmaterials", default=0, type=int,
        help="Maximum number of materials cloned for each equipment (default is to clone all materials)"
    )
    ap.add_argument(
        "-g", "--rungagents", default='000', type=str,
        help="0 => General agents are not launched; 100 => Material ; 010 => Equipment; 001 => Log; "
    )

    ap.add_argument(
        "-sn", "--snapshot", type=str,
        help="Optional snapshot time in ISO8601 format, otherwise use the latest available"
    )
    ap.add_argument(
        "-st", "--start_time", dest="start_time", type=str,
        help="Initial auction clock in ISO 8601 (default: launch time)"
    )
    ap.add_argument(
        "-pa", "--preserve_assigned", dest="preserve_assigned", action="store_true",
        help="Materials assigned to one of the equipments only bid to that equipment"
    )
    ap.add_argument("--results-json", help="Write auction results and their start time to this JSON file")
    args = vars(ap.parse_args())

    return execute_short_term_planning(args)


def execute_short_term_planning(args: dict) -> Any:
    """
    Method to running tests for validation

    param dict args: Arguments to run the test. Definition is mentioned the in the main method
    """

    verbose = args["verbose"]
    if verbose is None:
        verbose = 0
    running_wait = int(args["runningWait"])
    cloning_wait = int(args["cloningWait"])
    auction_wait = int(args["auctionWait"])
    exit_wait = int(args["exitWait"])
    counterbid_wait = int(args["counterbidWait"])
    small_wait = int(args["smallWait"])

    rungagnts = str(args['rungagents'])
    equipments = args["equipments"]
    snapshot = args["snapshot"]
    nmaterials = args["nmaterials"]
    start_time = args["start_time"]
    preserve_assigned = args.get("preserve_assigned", False)

    time_delay = TimeDelay(AUCTION_WAIT=auction_wait, COUNTERBID_WAIT=counterbid_wait,
                           EXIT_WAIT=exit_wait, CLONING_WAIT=cloning_wait, RUNNING_WAIT=running_wait, SMALL_WAIT=small_wait)

    # Other arguments will be retrieved from env variables
    initialize_keysearch_from_runtime(overrides={"VB": verbose, "TimeDelays": time_delay})

    if os.environ.get('SPHINX_BUILD'):
        # Mock REST_URL for Sphinx Documentation
        ip = '127.0.0.1:9092'
    else:
        ip = _key_str("KAFKA_IP")

    if verbose > 0:
        print(
            f"Running program with {verbose=}, RW={_key_float('RUNNING_WAIT')}, CW={_key_float('CLONING_WAIT')}, AW={_key_float('AUCTION_WAIT')}, "
            f"BW={_key_float('COUNTERBID_WAIT')} EW={_key_float('EXIT_WAIT')} SW={_key_float('SLEEP_WAIT')}, {equipments=}, {nmaterials=}, {snapshot=}, {rungagnts=}."
        )

    producer_config = {
        "bootstrap.servers": ip,
        'linger.ms': 100,  # Reduce latency
        'acks': 'all'  # Ensure message durability
    }
    producer = Producer(producer_config)
    act = ""

    if int(rungagnts) > 0:

        min_base_agents = sum(int(bit) for bit in str(rungagnts))
        running_base_agents = 0

        log_handler, equipment_handler, material_handler = run_general_agents(
            producer=producer,
            gagents=rungagnts,
            verbose=verbose
        )
        sleep(_key_float("RUNNING_WAIT"), producer=producer, verbose=verbose)

        if str(rungagnts)[0] == '1' and log_handler is not None:
            log_tracked  = len(list(filter(lambda x: x["status"] == "running", log_handler.list_tracked_containers())))
            running_base_agents = running_base_agents + log_tracked

            if verbose >= 3:
                print(f"Tracked {log_tracked} LOG containers")
        if str(rungagnts)[1] == '1' and equipment_handler is not None:
            equipment_tracked = len(list(filter(lambda x: x["status"] == "running", equipment_handler.list_tracked_containers())))
            running_base_agents = running_base_agents + equipment_tracked

            if verbose >= 3:
                print(f"Tracked {equipment_tracked} EQUIPMENT containers")
        if str(rungagnts)[2] == '1' and material_handler is not None:
            material_tracked = len(list(filter(lambda x: x["status"] == "running", material_handler.list_tracked_containers())))
            running_base_agents = running_base_agents + material_tracked

            if verbose >= 3:
                print(f"Tracked {material_tracked} MATERIAL containers")

        if running_base_agents < min_base_agents:
            base_diagnostics = []
            if log_handler is not None:
                base_diagnostics.extend(_format_container_diagnostics("LOG", log_handler.tracked_containers))
            if equipment_handler is not None:
                base_diagnostics.extend(_format_container_diagnostics("EQUIPMENT", equipment_handler.tracked_containers))
            if material_handler is not None:
                base_diagnostics.extend(_format_container_diagnostics("MATERIAL", material_handler.tracked_containers))
            diagnostics_msg = "; ".join(base_diagnostics) if base_diagnostics else "no non-running tracked containers were reported by Docker"
            raise Exception(
                f"Missing base agents, expected {min_base_agents} currently running {running_base_agents}. "
                f"Container diagnostics: {diagnostics_msg}. Aborting!"
            )

    results = {}
    results_json = args.get("results_json")

    consumer = None
    try:
        consumer = create_callback_consumer(ip, _key_str("TOPIC_CALLBACK"))
        act, n_agents = create_auction(
            equipments=equipments, producer=producer, verbose=verbose,
            nmaterials=nmaterials, snapshot=snapshot, auction_start_time=start_time,
            preserve_assigned=preserve_assigned
        )

        print(f"Creating auction for topic {act}")

        sleep(_key_float("CLONING_WAIT"), producer=producer, verbose=verbose)

        if n_agents > 1:
            # Only real auctions need order filtering. Keep REST failures within
            # the lifecycle try/finally so accepted agents are always ended.
            order_scope = _equipment_order_scope(
                equipments=equipments, snapshot=snapshot, nmaterials=nmaterials, materials=None
            )
            start_auction(topic=act, consumer=consumer, producer=producer, verbose=verbose, num_agents=n_agents)
            sleep(_key_float("AUCTION_WAIT"), producer=producer, verbose=verbose)
            if results_json:
                response = ask_results(
                    topic=act, producer=producer, consumer=consumer, verbose=verbose, include_start_time=True
                )
                if not response.get("start_time") or "results" not in response:
                    raise RuntimeError(f"No results with start time received for auction {act}")
                results = normalize_auction_results(response["results"], order_scope=order_scope)
                with open(results_json, "w", encoding="utf-8") as output:
                    json.dump({"start_time": response["start_time"], "results": results}, output, indent=2)
            else:
                results = ask_results(topic=act, producer=producer, consumer=consumer, verbose=verbose)
                results = normalize_auction_results(results, order_scope=order_scope)
            if verbose > 0:
                print("---- RESULTS ----")
                print(results)
                print("----  ----")
            sleep(_key_float("SMALL_WAIT"), producer=producer, verbose=verbose)
    finally:
        if consumer is not None:
            consumer.close()
        end_auction(topic=act, producer=producer, verbose=verbose, wait_time=int(_key_float("SMALL_WAIT")))
        sleep(_key_float("EXIT_WAIT"), producer=producer, verbose=verbose)

        # Remove all main agents
        clean_agents(producer, verbose, rungagnts)

        sleep(_key_float("SMALL_WAIT"), producer=producer, verbose=verbose)

    return results

def clean_agents(producer: Producer, verbose: int, rungagnts: str) -> None:

    """Clean agents.
    
    This function is part of the short-term planning workflow and keeps
    the existing runtime behavior while documenting the public contract.
    
    Args:
        producer: Input value for the `producer` parameter.
        verbose: Input value for the `verbose` parameter.
        rungagnts: Input value for the `rungagnts` parameter.
    
    Returns:
        The value produced by the underlying planning, UI, or test helper logic.
    """
    topic_gen = _key_str("TOPIC_GEN")

    if int(rungagnts) > 0:
        # Exit EQUIPMENT BASE
        if str(rungagnts)[1] == '1':
            sendmsgtopic(
                producer=producer,
                tsend=topic_gen,
                topic=topic_gen,
                source="UX",
                dest=f"EQUIPMENT:{topic_gen}",
                action="EXIT",
                vb=verbose
            )

        # Exit MATERIAL BASE
        if str(rungagnts)[2] == '1':
            sendmsgtopic(
                producer=producer,
                tsend=topic_gen,
                topic=topic_gen,
                source="UX",
                dest=f"MATERIAL:{topic_gen}",
                action="EXIT",
                vb=verbose
            )

        # Exit LOG BASE
        if str(rungagnts)[0] == '1':
            sleep(_key_float("SMALL_WAIT"), producer=producer, verbose=verbose)
            sendmsgtopic(
                producer=producer,
                tsend=topic_gen,
                topic=topic_gen,
                source="UX",
                dest=f"LOG:{topic_gen}",
                action="EXIT",
                vb=verbose
            )


if __name__ == '__main__':
    main()
