"""
log.py

First Prototype of Kubernetes oriented solution for the LOG service

Version History:
- 1.0 (2023-12-15): Initial version developed by Carlos-GCastellanos.
- 1.1 (2024-01-24): Updated by JOM.
- 1.2 (2024-03-04): Updated by Rodrigo Castro Freibott.
- 1.3 (2024-09-09): Updated by JOM.

"""

from typing import Any
import time
import json

import multiprocessing
import logging
import re

from confluent_kafka.admin import AdminClient
from confluent_kafka.cimpl import NewTopic
from datetime import datetime
from pathlib import Path

from dynreact.shortterm.common import sendmsgtopic, KeySearch
from dynreact.shortterm.agents.agent import Agent
from dynreact.shortterm.agents.equipment import parse_start_time
from dynreact.shortterm.common.data.data_functions import end_auction
from dynreact.shortterm.common.data.load_url import DOCKER_REPLICA
from dynreact.shortterm.common.handler import DockerManager

import os
from logging.handlers import TimedRotatingFileHandler

LOG_ROTATE_WHEN = "W0"
"Default rotation of the log files: weekly, on Monday (see ``TimedRotatingFileHandler`` for the values)"
LOG_BACKUP_COUNT = 8
"Default number of rotated files kept for each log file"
LOG_RETENTION_DAYS = 30.0
"Default age in days after which a log file of the log folder is removed"
LOG_PURGE_INTERVAL = 3600.0
"Seconds between two purges of the log folder by the parent LOG"
ROUND_TIMEOUT = 600.0
"Default seconds the LOG waits for the equipments that have not closed the round before leaving them out"


def _env_number(name: str, default: float) -> float:
    """Reads a number from the environment, falling back to the default when unset or invalid."""
    try:
        return float(os.environ.get(name, ""))
    except (TypeError, ValueError):
        return default


def purge_old_logs(directory: str, max_age_days: float, keep: tuple[str, ...] = ()) -> list[str]:
    """Removes the log files of a folder that have not been written for ``max_age_days`` days.

    Every auction creates its own ``<topic>.log`` file and nothing else removes it, so the folder
    grows with each auction. Only regular ``*.log`` files placed directly in the folder are considered.
    The method never raises: a file that cannot be removed is skipped.

    Args:
        directory: Folder holding the log files.
        max_age_days: Age, from the last modification, after which a file is removed. Zero or negative disables the purge.
        keep: Paths that must never be removed, such as the files currently open for writing.

    Returns:
        Paths of the removed files.
    """
    removed: list[str] = []
    if max_age_days <= 0:
        return removed
    limit = time.time() - max_age_days * 86400
    protected = {os.path.abspath(path) for path in keep}
    try:
        entries = list(os.scandir(directory))
    except OSError as e:
        print(f"Could not scan the log folder {directory}: {e}")
        return removed
    for entry in entries:
        try:
            if not entry.is_file(follow_symlinks=False) or not entry.name.endswith(".log"):
                continue
            if os.path.abspath(entry.path) in protected or entry.stat().st_mtime >= limit:
                continue
            os.remove(entry.path)
            removed.append(entry.path)
        except OSError as e:
            print(f"Could not remove the old log {entry.path}: {e}")
    return removed


class LogWithExtensionHandler(TimedRotatingFileHandler):
    """
    Class holding the methods relevant for the operation of the Log agent,
    which is in charge of storing all the messages exchanged between the
    different agents through a Kafka brokering system.

    This class extends Python's TimedRotatingFileHandler to rotate the log
    (weekly by default) with the `.log` extension at the end of rotated
    files (e.g., <<PREFIX>>.2025-07-03.log), and to keep only the newest
    ``backupCount`` of them.

    .. _Google Python Style Guide:
       https://google.github.io/styleguide/pyguide.html
    """

    def __init__(self, filename: Any, when: str = LOG_ROTATE_WHEN, backupCount: int = LOG_BACKUP_COUNT,
                 **kwargs: Any) -> None:
        """
        Constructor function for the LogWithExtensionHandler Class

        Args:
            filename: Base log file.
            when: Rotation, as in ``TimedRotatingFileHandler``: ``midnight``, ``W0``-``W6`` (weekly)...
            backupCount: Number of rotated files kept. Zero keeps all of them.
            **kwargs: Other arguments of ``TimedRotatingFileHandler``, such as ``encoding`` or ``utc``.
        """
        # Remove .log for internal handling to avoid double extensions
        base, ext = os.path.splitext(filename)
        self._real_base_filename = base
        self._log_extension = ext or ".log"
        super().__init__(filename, when=when, backupCount=backupCount, **kwargs)
        self.suffix = "%Y-%m-%d" + self._log_extension  # e.g., .2025-07-03.log

    def getFilesToDelete(self) -> list[str]:
        """
        Lists the rotated files that exceed ``backupCount``, the oldest first.

        The standard implementation looks for ``<file>.log.<date>``, which never matches the
        ``<file>.<date>.log`` names used here, so the old files would never be removed.

        Returns:
            Paths of the rotated files to delete.
        """
        if self.backupCount <= 0:
            return []
        directory, prefix = os.path.split(self._real_base_filename)
        pattern = re.compile(rf"^{re.escape(prefix)}\.\d{{4}}-\d{{2}}-\d{{2}}{re.escape(self._log_extension)}$")
        try:
            names = [name for name in os.listdir(directory or ".") if pattern.match(name)]
        except OSError:
            return []
        names.sort()  # ISO dates sort chronologically
        if len(names) <= self.backupCount:
            return []
        return [os.path.join(directory, name) for name in names[:len(names) - self.backupCount]]

    def rotation_filename(self, default_name: str) -> Any:
        """
        Function to rotate the filename

        :param str default_name: Default file name.

        :returns: New log file
        :rtype:  str
        """
        # Custom filename format with extension at the end
        base_filename = self._real_base_filename
        time_tuple = self.rolloverAt - self.interval
        dfn = base_filename + "." + self.rotation_time_format(time_tuple) + self._log_extension
        return dfn

    def rotation_time_format(self, timestamp: float) -> Any:
        """
        Compute file time format

        :param float timestamp: Current timestamp

        :returns: New timestamp
        :rtype:  str
        """
        return time.strftime(self.suffix[:-len(self._log_extension)], time.gmtime(timestamp))

class Log(Agent):
    """
        Class holding the methods relevant for the operation of the Log agent,
        which is in charge for storing all the messages exchanged between the
        different agents through Kafka brokering system.

    Attributes:
        topic     (str): Topic driving the relevant converstaion.
        agent     (str): Name of the agent creating the object.
        log_file  (str): Name of the log file.

    .. _Google Python Style Guide:
       https://google.github.io/styleguide/pyguide.html
    """

    def __init__(self, topic: str, agent: str, log_file: str, manager: Any=True, start_time: str | None = None) -> None:
        super().__init__(topic=topic, agent=agent)
        """
        Constructor function for the Log Class

        :param str topic: Topic driving the relevant converstaion.
        :param str agent: Name of the agent creating the object.
        :param str log_file: Name of the log file.
        :param str manager: Is this instance a base.
        """

        self.action_methods.update({
            'CREATE': self.handle_create_action, 'CHECK': self.handle_check_action, 'WRITE': self.handle_write_action,
            'PINGANSWER': self.handle_pinganswer_action, "ASKRESULTS": self.handle_askresults_action,
            "ISAUCTIONACTIVE": self.handle_is_auction_started_action, "RECIEVEERROR": self.handle_receive_error_action,
            "EQUIPMENTFINISHED": self.handle_equipmentfinished_action, "ROUNDEND": self.handle_roundend_action
        })

        # To handle the start of the auction
        self.present_agents = set()
        self.auction_start = False
        self.start_time = start_time
        self.total_num_agents = None
        self.expected_equipments = set()
        self.finished_equipments = set()
        self.auction_end_requested = False
        self.auction_completed = False

        # To keep every equipment in the same round
        self.current_round = 0
        self.round_time = parse_start_time(start_time)
        self.round_equipments: set[str] = set()
        self.equipment_availability: dict[str, datetime | None] = {}
        self.ready_equipments = set()
        self.round_started_at = None

        if manager:
            self.handler = DockerManager(tag=f"log{DOCKER_REPLICA}")

        # To store the results of the auction so far
        self.results = dict()
        self._next_purge = 0.0   # the parent purges the log folder at startup, and then periodically

        # Log file
        self.log_file = log_file
        self.formatter = logging.Formatter('%(asctime)s;%(levelname)s;%(name)s;%(message)s')
        self.logger = self.setup_logger()
        if self.verbose > 1:
            self.write_log(f"Set up a logger in file {self.log_file}.", "a37fbe3a-0f5e-4979-aa18-47bfcd6cf8cd")

        # Some log messages must be given a higher verbosity level than other agents
        # to avoid cluttering the log files
        self.min_verbose = 3

        self.admin_client = AdminClient({"bootstrap.servers": str(self.kafka_ip)})
        self.topic_list = []
        self.write_log(f"Number of cpu : {multiprocessing.cpu_count()}", "f66036b8-cda8-4742-80c0-0880870d6216", action='SETUP')

        os_path = Path(self.log_file)
        if not os_path.is_file():
            self.write_log(f"ERROR: {self.log_file} does not exist", "b82f31ef-1750-4f33-8b2c-7bba4ed408de", action='CREATE')
        self.write_log(f"New log file created for topic {self.topic}.", "1a40e14a-845a-489a-8bea-5768c8940f1f", action='CREATE')

    @staticmethod
    def _extract_equipment_id(agent_name: str) -> str | None:
        """Extract the stable equipment id from one equipment agent name."""
        parts = str(agent_name).split(":")
        if len(parts) >= 4 and parts[0] == "EQUIPMENT":
            return str(parts[-2])
        return None

    def write_log(self, msg: str, identifier: str, to_stdout: bool = False, action: str = 'WRITE', verbose: float = float("inf")) -> None:
        """
        Function writing a message to the log itself

        :param str msg: Message to be stored.
        :param str identifier: Identifier of the agent.
        :param str action: Action Name (WRITE, EXIT, etc.)
        """
        full_msg = dict(
            source=self.agent, dest=self.agent, action=action, payload=dict(msg=msg, identifier=identifier)
        )
        if to_stdout:
            print(msg)
        self.handle_write_action(full_msg, verbose)

    def callback_on_topic_not_available(self, topic: str | None = None) -> None:
        """
        Function executed when 'Subscribed topic not available'

        :param str topic: Name of the topic you want to create
        """

        topic = topic if topic else self.topic
        if self.verbose > 1:
            self.write_log(f"The subscribed topic {topic} is not available. Creating the topic...", "d2b894d4-b227-4495-9dc0-7877aaa67725")
        self.topic_list.append(NewTopic(
            topic,
            num_partitions=1,
            replication_factor=1,
            # Use broker retention. A 30-second TTL can erase queued commands
            # while a parent is busy launching a large auction.
        ))
        self.admin_client.create_topics(self.topic_list)
        if self.verbose > 1:
            self.write_log(f"Created topic {self.topic}.", "762baef6-e85d-4a35-83d3-6298b6970b8c")
        time.sleep(2)

    def callback_on_not_match(self, dctmsg: dict) -> None:
        """
        When the LOG is not the destination, write the message in the log file and record the results.
        This allows the LOG to record all the messages exchanged within the topic.

        :param dict dctmsg: Dictionary supporting the message exchange
        """
        # Write the message in the log file
        full_msg = dict(
            source=dctmsg['source'], dest=dctmsg['dest'], action=dctmsg['action'],
            payload=dict(msg='[Topic] ' + str(self.topic) + '|' + str(dctmsg) + '.')
        )
        self.handle_write_action(full_msg)

        # Record the results
        if dctmsg['action'] == "CONFIRM":
            material_name = dctmsg['source'].split(':')[-1]  # MATERIAL:DynReact-UE9L5LJASTQ1:1003937408 -> 1003937408
            equipment_name = dctmsg['dest'].split(':')[-2]  # EQUIPMENT:DynReact-UE9L5LJASTQ1:14:0 -> 14
            round_number = dctmsg['dest'].split(':')[-1]  # EQUIPMENT:DynReact-UE9L5LJASTQ1:14:0 -> 0
            material_params = dctmsg['payload']['material_params']
            stdat = material_params['order'].copy()
            if "auction_weight_tons" in material_params:
                stdat["auction_material_id"] = material_name
                stdat["auction_weight_tons"] = material_params["auction_weight_tons"]
            costs = dctmsg['payload']['costs']
            stdat.pop('material', None)
            stdat['round'] = round_number
            stdat['equipment'] = equipment_name
            stdat['costs'] = costs

            if self.verbose > 1:
                self.write_log(
                    f"Recorded the assignment of material {material_name} to equipment {equipment_name}. "
                    f"Results so far: {self.results}",
                    "290b91bf-8d1d-420a-b265-1d903df32512"
                )

            if equipment_name not in self.results:
                # self.results[equipment_name] = [material_name]
                self.results[equipment_name] = [stdat]
            else:
                # self.results[equipment_name].append(material_name)
                self.results[equipment_name].append(stdat)

    def setup_logger(self) -> logging.Logger:
        """
        Set up a Logger object

        :returns: Logger object
        :rtype:  Logger object
        """

        handler = LogWithExtensionHandler(
            filename=self.log_file,  # Required: base log file
            when=os.environ.get("DYNREACT_LOG_ROTATE_WHEN") or LOG_ROTATE_WHEN,  # Weekly by default
            backupCount=int(_env_number("DYNREACT_LOG_BACKUP_COUNT", LOG_BACKUP_COUNT)),
            encoding="utf-8",  # Optional: file encoding
            utc=True  # Optional: rotate based on UTC time (set to False for local time)
        )

        handler.setFormatter(self.formatter)

        logger = logging.getLogger(self.topic)
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)

        return logger

    def handle_write_action(self, full_msg: dict, verbose: float = float("inf")) -> str:
        """Writes one message to the log file.

        Messages written by the agents carry ``payload.identifier`` and ``payload.msg``. Other messages,
        such as ``EXIT`` or the traffic of the topic forwarded by ``callback_on_not_match``, may lack the
        identifier, the message text, or even be plain strings. They are written too, with ``-`` as the
        identifier and, when there is no text, the payload itself, so no message is silently dropped.

        Args:
            full_msg: Message dictionary with ``source``, ``dest``, ``action`` and ``payload``.
            verbose: Verbosity above which the message is also printed to the console.

        Returns:
            The status ``CONTINUE``.
        """
        if 'payload' not in full_msg.keys():
            self.logger.info("HANDLE_WRITE_ERROR: payload is not a key for message")
        else:
            if isinstance(full_msg['payload'], str):
                try:
                    full_msg['payload'] = json.loads(full_msg['payload'])
                except ValueError:
                    full_msg['payload'] = dict(msg=full_msg['payload'])

            payload = full_msg['payload'] if isinstance(full_msg['payload'], dict) else dict(msg=str(full_msg['payload']))
            identifier = str(payload.get('identifier') or '-')[0:8]
            text = payload['msg'] if 'msg' in payload else json.dumps(payload, default=str)
            self.logger.info(
                f"|MSG|{full_msg.get('source', '-')}|{full_msg.get('dest', '-')}|{full_msg.get('action', '-')}|{identifier}|{text}"
            )

            if min(verbose, self.verbose) > float(1):
                ctme = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
                print(ctme + " => " + json.dumps(full_msg))

        return 'CONTINUE'

    def handle_exit_action(self, dctmsg: dict | None = None) -> str:
        """
        Handles the EXIT action.

        :param dict dctmsg: Message dictionary

        :returns: Status of the handling
        :rtype:  str
        """
        payload = dctmsg or {"source": self.agent, "dest": self.agent}
        full_msg = dict(
            source=payload['source'], dest=payload['dest'], action='EXIT',
            payload=dict(msg=f"Requested Exit")
        )
        self.handle_write_action(full_msg)
        return 'END'

    def handle_receive_error_action(self, dctmsg: dict) -> str:
        """
        Handles the ERROR action for any agent.

        :param dict dctmsg: Message dictionary

        :returns: Status of the handling
        :rtype:  str
        """

        detail = (dctmsg.get("payload") or {}).get("msg", "")
        self.write_log(f"Killing auction early, fatal error in {dctmsg['source']}: {detail}", "f8987e40-e3d3-4045-9e7d-f3b9c39b9e00")

        self.results = {}

        # Force auction to crash due to error
        end_auction(topic=self.topic, producer=self.producer, verbose=self.verbose, wait_time=KeySearch.search_for_value("SMALL_WAIT"))

        return 'CONTINUE'

    def handle_create_action(self, dctmsg: dict) -> str:
        """
        Handles the CREATE action.

        :param dict dctmsg: Message dictionary

        :returns: Status of the handling
        :rtype:  str
        """

        if self.handler:
            topic = dctmsg['topic']
            payload = dctmsg['payload']
            variables = payload['variables']

            KeySearch.assign_values(new_values=variables)

            agent = f"LOG:{topic}"
            log_file = os.path.join(KeySearch.search_for_value("LOG_FILE_PATH"), f"{topic}.log")

            init_kwargs = {
                "topic": topic, 
                "agent-name": agent,
                "log-file": log_file,
                "variables": KeySearch.dump_model(include_env=False)
            }

            if payload.get("start_time") is not None:
                init_kwargs["start_time"] = payload["start_time"]

            self.enqueue_replica(
                name=topic,
                agent="log",
                mode="replica",
                params=init_kwargs,
                auto_remove=True
            )

            if self.verbose > 1:
                self.write_log(f"Creating log with configuration {init_kwargs}...", "be68d495-4b5b-4a06-b5bf-eff1151d7c6b")

            return 'CONTINUE'
        else:
            self.write_log(f"Refuse to create log replica from another replica instance.", "99848564-684c-4eef-b3fa-efce3a667d25")
            dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S %Z%z")
            raise Exception(f"{dt} | ERROR: Replicas can't create new instances. Only managers can")

    def handle_check_action(self, dctmsg: dict) -> str:
        """
        Sets the total number of agents and probes all agents to ping to the LOG agent
        to check their existence before the auction starts.
        It has been observed that the agents receive the instruction to ping
        even when they have been created after this message was produced,
        so it is not necessary to call this method more than once.

        :param dict dctmsg: Dictionary object holding the message

        :returns: Status of the handling
        :rtype:  str
        """
        topic = dctmsg['topic']
        payload = dctmsg['payload']
        self.total_num_agents = payload['num_agents']

        sendmsgtopic(
            producer=self.producer,
            tsend=topic,
            topic=topic,
            source=self.agent,
            dest=rf"(MATERIAL|EQUIPMENT|LOG):{topic}(:.*)?",
            action="PING",
            vb=self.verbose
        )

        if self.verbose > 1:
            self.write_log("Instructed all agents to PING", "f188b141-ca68-468e-914b-e3b42cb76e21")
        return 'CONTINUE'

    def handle_pinganswer_action(self, dctmsg: dict) -> str:
        """
        Adds the agent to the set of present agents.

        :param dict dctmsg: Dictionary for the message

        :returns: Status of the handling
        :rtype:  str
        """
        agent = dctmsg['source']
        if agent not in self.present_agents:
            self.present_agents.add(agent)
            equipment_id = self._extract_equipment_id(agent)
            if equipment_id is not None:
                self.expected_equipments.add(equipment_id)
                self.equipment_availability[equipment_id] = parse_start_time(
                    (dctmsg.get("payload") or {}).get("available_from")
                )
            if self.verbose > 1:
                self.write_log(
                    f"Added agent {agent} to the list of present agents. "
                    f"Progress: {len(self.present_agents)} / {self.total_num_agents}",
                    "87a353b2-de86-4c4b-bc6b-1f25768094a2"
                )
        return 'CONTINUE'

    def handle_equipmentfinished_action(self, dctmsg: dict) -> str:
        """Record one finished equipment and close the auction when all are done."""
        payload = dctmsg.get("payload", {})
        equipment_id = payload.get("equipment")
        if equipment_id is None:
            equipment_id = self._extract_equipment_id(dctmsg.get("source", ""))
        if equipment_id is None:
            self.write_log(
                f"Ignoring EQUIPMENTFINISHED without a valid equipment id: {dctmsg}",
                "0a0cf4ab-8df7-40b4-9bc0-7869fc19dadd"
            )
            return 'CONTINUE'

        equipment_key = str(equipment_id)
        self.finished_equipments.add(equipment_key)
        if self.verbose > 1:
            self.write_log(
                f"Equipment {equipment_key} finished. Progress: "
                f"{len(self.finished_equipments)} / {len(self.expected_equipments)}.",
                "3ca0c034-fb34-4c06-a576-d9e0f146d3d0"
            )

        should_mark_complete = (
            self.auction_start
            and not self.auction_completed
            and len(self.expected_equipments) > 0
            and self.finished_equipments >= self.expected_equipments
        )
        if should_mark_complete:
            self.auction_completed = True
            self.write_log(
                "All participating equipments finished. Waiting for results retrieval before shutdown.",
                "85a1f6ff-57db-4dcb-a246-44734201e175"
            )
        self.start_next_round_if_ready()
        return 'CONTINUE'

    def handle_roundend_action(self, dctmsg: dict) -> str:
        """Record that one equipment has closed the current round and is waiting for the next one."""
        payload = dctmsg.get("payload", {})
        equipment_key = str(payload.get("equipment"))
        if (payload.get("round") != self.current_round
                or equipment_key not in self.round_equipments
                or equipment_key in self.ready_equipments
                or equipment_key in self.finished_equipments):
            self.write_log(
                f"Ignoring ROUNDEND of equipment {equipment_key} for round {payload.get('round')}. "
                f"Current round: {self.current_round}.",
                "d2f80238-01de-4bcb-8b70-5f7565633cbb"
            )
            return 'CONTINUE'

        available_from = parse_start_time(payload.get("available_from"))
        if available_from is None or self.round_time is None or available_from <= self.round_time:
            raise ValueError(f"Invalid next availability for equipment {equipment_key} in round {self.current_round}")
        self.equipment_availability[equipment_key] = available_from
        self.ready_equipments.add(equipment_key)
        if self.verbose > 1:
            self.write_log(
                f"Equipment {equipment_key} closed round {self.current_round}. Progress: "
                f"{len(self.ready_equipments)} / {len(self.round_equipments - self.finished_equipments)}.",
                "0f3c4cc3-bb57-4e66-8c1e-5ce448a71f0d"
            )
        self.start_next_round_if_ready()
        return 'CONTINUE'

    def start_next_round_if_ready(self) -> None:
        """Open the next round after the current participants close it."""
        remaining = self.expected_equipments - self.finished_equipments
        outstanding = self.round_equipments - self.ready_equipments - self.finished_equipments
        if not self.auction_start or not remaining or outstanding:
            return

        self.current_round += 1
        self.open_round("NEXTROUND")

    def open_round(self, action: str) -> None:
        """Advance the auction clock to the next availability and publish the round."""
        remaining = self.expected_equipments - self.finished_equipments
        if not remaining:
            return
        if self.round_time is None:
            raise ValueError(f"Missing auction start time for {self.agent}")

        availability = {
            equipment: self.equipment_availability.get(equipment) or self.round_time
            for equipment in remaining
        }
        self.round_time = max(self.round_time, min(availability.values()))
        self.round_equipments = {
            equipment for equipment, available_from in availability.items()
            if available_from <= self.round_time
        }
        self.ready_equipments.clear()
        self.round_started_at = time.monotonic()
        sendmsgtopic(
            producer=self.producer,
            tsend=self.topic,
            topic=self.topic,
            source=self.agent,
            dest="EQUIPMENT:" + self.topic + ":.*",
            action=action,
            payload={
                "round": self.current_round,
                "round_time": self.round_time.isoformat(),
                "equipments": sorted(self.round_equipments),
            },
            vb=self.verbose
        )

    def count_agents(self, agent_type: str) -> Any:
        """
        Count the number of a specific present agent

        :param dict agent_type: Agent to count

        :returns: Number of present agents
        :rtype:  int
        """
        pattern = re.compile(rf'^{re.escape(agent_type)}\b')
        return len({item for item in self.present_agents if pattern.match(item)})

    def handle_is_auction_started_action(self, dctmsg: dict) -> str:
        """
        Check if the auction has started

        :param dict dctmsg: Dictionary for the message

        :returns: Status of the handling
        :rtype:  str
        """

        topic = dctmsg['topic']
        sender = dctmsg['source']

        self.write_log(f"Checking if auction has already started...", "ce438bc1-37ee-4e87-a5d4-7b17b10acbf7")

        start_conditions = [self.total_num_agents is not None, self.auction_start]
        has_started = all(start_conditions) and len(self.present_agents) == self.total_num_agents

        sendmsgtopic(
            producer=self.producer,
            tsend=self.topic_callback,
            topic=self.topic_callback,
            source=self.agent,
            dest=sender,
            action="AUCTIONSTARTED",
            request_id=dctmsg.get("request_id"),
            payload={
                "total_num_agents": self.total_num_agents or 0,
                "present_agents": {
                    "log": self.count_agents("LOG"),
                    "material": self.count_agents("MATERIAL"),
                    "equipment": self.count_agents("EQUIPMENT"),
                    "total": len(self.present_agents)
                },
                "is_auction_started": has_started
            },
            vb=self.verbose
        )

        if self.verbose > 1:
            self.write_log(f"Answered {sender} with the current status of the auction.", "d7f95814-1932-4d89-ace6-618f50a725bd")


        return 'CONTINUE'

    def handle_start_action(self, dctmsg: dict) -> str:
        """
        Starts an auction by instructing all EQUIPMENT children to start communicating with the MATERIALs

        :param dict dctmsg: Dictionary for the message

        :returns: Status of the handling
        :rtype:  str
        """
        if self.auction_start:
            return 'CONTINUE'
        self.open_round("START")
        self.auction_start = True
        if self.verbose > 1:
            self.write_log(f"The auction has started!", "f9ea052e-b0e9-43b0-9368-acf295f28e56")
        return 'CONTINUE'

    def handle_askresults_action(self, dctmsg: dict) -> str:
        """
        Answers the sender of the message with the results of the auction

        :param dict dctmsg: Dictionary for the message

        :returns: Status of the handling
        :rtype:  str
        """
        topic = dctmsg['topic']
        sender = dctmsg['source']
        payload = self.results
        if (dctmsg.get("payload") or {}).get("include_start_time"):
            payload = {"start_time": self.start_time, "results": self.results}
        sendmsgtopic(
            producer=self.producer,
            tsend=self.topic_callback,
            topic=self.topic_callback,
            source=self.agent,
            dest=sender,
            action="RESULTS",
            request_id=dctmsg.get("request_id"),
            payload=payload,
            vb=self.verbose
        )
        if self.verbose > 1:
            self.write_log(f"Answered {sender} with the current results of the auction: {self.results}", "b49a876b-8bf2-4677-8142-b32f8b2e5df5")

        if self.auction_completed and not self.auction_end_requested:
            self.auction_end_requested = True
            self.write_log(
                "Results served after all equipments finished. Requesting auction shutdown.",
                "5efceaf8-b7f2-44f3-a19a-c8700efbc677"
            )
            end_auction(
                topic=self.topic,
                producer=self.producer,
                verbose=self.verbose,
                wait_time=KeySearch.search_for_value("SMALL_WAIT")
            )
        return 'CONTINUE'

    def purge_logs_if_due(self) -> None:
        """Removes the old log files of the log folder, at most once per ``LOG_PURGE_INTERVAL``.

        Only the parent LOG does it, since it is the only one that lives long enough. The file of this
        agent is never removed. Failures are reported and never stop the agent.
        """
        if self.handler is None or time.monotonic() < self._next_purge:
            return
        self._next_purge = time.monotonic() + LOG_PURGE_INTERVAL
        try:
            removed = purge_old_logs(
                os.path.dirname(os.path.abspath(self.log_file)),
                _env_number("DYNREACT_LOG_RETENTION_DAYS", LOG_RETENTION_DAYS),
                keep=(self.log_file,)
            )
            if removed:
                self.write_log(f"Removed {len(removed)} old log files: {', '.join(map(os.path.basename, removed))}",
                               "7c1f0d52-9a3b-4e6d-8b14-2f5a6c9e0d37")
        except Exception as e:
            print(f"Log purge failed: {e}")

    def callback_before_message(self) -> str:
        """
        Starts the auction when the number of present agents reaches the desired total number of agents

        :returns: Status of the handling
        :rtype:  str
        """
        self.purge_logs_if_due()

        # Leave out the equipments that do not close the round in time, so the others do not wait forever
        round_timeout = _env_number("DYNREACT_ROUND_TIMEOUT", ROUND_TIMEOUT)
        if self.round_started_at is not None and time.monotonic() - self.round_started_at > round_timeout:
            outstanding = self.round_equipments - self.finished_equipments - self.ready_equipments
            for equipment_key in sorted(outstanding):
                self.write_log(
                    f"Equipment {equipment_key} did not close round {self.current_round} "
                    f"within {round_timeout:.0f}s. Leaving it out of the auction.",
                    "0abcf7b2-4557-4886-80a2-86611d7f5d3c"
                )
                sendmsgtopic(
                    producer=self.producer,
                    tsend=self.topic,
                    topic=self.topic,
                    source=self.agent,
                    dest=f"EQUIPMENT:{re.escape(self.topic)}:{re.escape(equipment_key)}:.*",
                    action="EXIT",
                    vb=self.verbose,
                )
                self.handle_equipmentfinished_action(
                    dict(payload={"equipment": equipment_key, "reason": "round_timeout"})
                )

        start_conditions = [self.total_num_agents is not None, not self.auction_start]
        if all(start_conditions) and len(self.present_agents) == self.total_num_agents:
            if self.verbose > 1:
                self.write_log(
                    f"The desired number of agents, {self.total_num_agents}, have confirmed their presence. "
                    f"Starting the auction...",
                    "6a7072f6-2f3c-49e7-a24c-ae4de8a5239a"
                )
            full_msg = dict(
                source=self.agent, dest=self.agent, topic=self.topic, action='START', payload=dict()
            )
            self.handle_start_action(full_msg)
        # Updated by JOM 20240805 (else to inform unconformities).
        else:
            foundag = len(self.present_agents)
            verbosity = 1 if foundag == 0 else self.verbose
            # self.write_log(msg=f"Declared number of agents:{self.total_num_agents}. Responding number:{foundag}",
            #                verbose=verbosity)
        return 'CONTINUE'
