import os
from typing import Literal, Sequence

from dotenv import load_dotenv


class DynReActSrvConfig:

    time_zone: str|None = "local"
    "By default, the local timezone of the server is used. Example: \"local\", \"Europe/Berlin\", \"America/Los_Angeles\"."
    config_provider: str = "default+file:./data/site.json"
    "Config provider id. Alternatively, it is also admissible to set this field to the config provider itself (for testing)"
    snapshot_provider: str = "default+file:./data/snapshots"
    "Snapshot provider id. Alternatively, it is also admissible to set this field to the snapshot provider itself (for testing)"
    downtime_provider: str = "default+file:./data/downtimes.json"
    cost_provider: str|None = None
    "If None and the `profile` configuration is set, an attempt will be made to load the cost provider from the module dynreact.cost.<profile>."
    long_term_provider: str = "default:"
    lot_creation: str = "default:tabu-search"
    short_term_planning: str = "default+file:./data/stp_context.json"
    results_persistence: str = "default+file:./results"
    "Results persistence id. Alternatively, it is also admissible to set this field to the persistence provider itself (for testing)"
    availability_persistence: str = "default+file:./config"
    aggregation: bool = False
    aggregation_persistence: str = "default+file:./aggregation"
    aggregation_exec_interval_minutes: int = 5
    aggregation_exec_offset_minutes: int = 1
    lot_sinks: list[str] = ["default+file:./results"]
    max_snapshot_caches: int = 3
    max_snapshot_solutions_caches: int = 10
    lots_batch_config: str = ""   # TODO option to specify initialization method
    """
    Configuration for periodic batch lot creation processes.
    Format: <time of day>(,append,<max_horizon>);<planning horizon>;<process id1>:<max_iterations>:<max duration>,<process id2>:<max duration>,...[;test] .
    If the `test` flag is set, then the batch job will run once on startup, based on the latest snapshot available. 
    Multiple configs to be separated by a single space. 
        Examples:
            06:00;P1D;PROC1:1000:PT15M,PROC2:250:PT10M
            06:00;P1D;PROC1:1000:PT15M,PROC2:250:PT10M;test
            06:00,mode:append,lh:P5D,sa:PT1H;P1D;PROC1:1000:PT15M,PROC2:250:PT10M;
            
        Where lh = lots horizon, sa = snapshot age
    """
    shifts_provider: str|None = None
    "If not specified and the `profile` configuration is set, an attempt will be made to load the shifts provider from the module dynreact.shifts.<profile>. Else fallback to 'dummy:default'."
    history_reader: str|None = None
    "If not specified and the `profile` configuration is set, an attempt will be made to load the production history reader from the module dynreact.history.<profile>. Else fallback to 'dummy:default'."
    out_directory: str = "./out"
    cors: bool = False
    auth_method: Literal["dummy", "ldap", "ldap_simple"]|None = None
    auth_max_user_length: int = 20
    auth_view_permission: str|tuple[str]|None=None
    "Permission required for accessing the frontend"
    ldap_address: str|list[str] = "ldap://localhost:1389"
    # for ldap_simple mode
    ldap_user_extension: str | None = None
    # for ldap mode
    ldap_query_user: str|None = None
    ldap_query_pw: str|None = None
    ldap_search_base: str|None = None
    ldap_query: str = "(sAMAccountName={user})"
    ldap_use_ssl: bool = False
    ldap_permissions: dict[str, str]|None=None
    "Mapping permission name => group distinguished name"
    # expected format: ["dynreact.custom.SomePlantPerformanceModel:uri"],
    # where the first component identifies a class name (sub class of PlantPerformanceModel) and uri may contain
    # model-specific initialization data
    plant_performance_models: list[str]|None = None
    energy_provider: str|None = "default+file:./data/energy_context.json"
    "Optional energy analysis provider. Preferred values: `default+file:./data/energy_context.json` or `ras+file:./data/context/energy_context.json`."
    energy_service: dict[str, str]|None = None
    "Keys: energy types ('electric', 'heat'), values: provider id, such as energy+http://localhost:8051 or energy+simple:"
    energy_cost_service: dict[str, str] | None = None
    "Deprecated... Keys: energy types ('electric', 'heat'), values: provider id"
    "Optional energy analysis provider. Preferred values: `default+file:./data/energy_context.json` or `ras+file:./data/config/energy_context.json`."
    energy_kpi_service: Sequence[str]|None = None
    "Note that the order of service urls is important; the index serves as an id for the service"
    stp_frontend: str = "default"  # default is the frontend provided in this module
    material_order_allocation_frontend: str|None = None
    "Optionally register a frontend for a custom material-order allocation service"
    temporary_restrictions: str|None = None
    "Optional url of the equipment restrictions service, for constraints that can be activated and deactivated by the user."
    metrics_persistence: str|None = None
    "Store metrics in a folder; example: file+json:./metrics"
    metrics_persistence_interval: str|None=None
    "Store metrics periodically in a predefined time interval"
    profile: str|None = None
    "Optional profile name for loading of custom components. If unset, DynReAct uses the base OSS/default loading path. Can be overwritten for individual components."


    def __init__(self,
                 config_provider: str | None = None,
                 snapshot_provider: str|None = None,
                 downtime_provider: str|None = None,
                 results_persistence: str|None = None,
                 availability_persistence: str|None = None,
                 aggregation: bool|None = None,
                 aggregation_persistence: str|None = None,
                 aggregation_exec_interval_minutes: int|None=None,
                 aggregation_exec_offset_minutes: int|None = None,
                 lot_creation: str|None=None,
                 lot_sinks: list[str]|str|None = None,
                 cost_provider: str|None = None,
                 long_term_provider: str|None = None,
                 short_term_planning: str|None = None,
                 out_directory: str|None = None,
                 max_snapshot_caches: int|None = None,
                 max_snapshot_solutions_caches: int|None = None,
                 lots_batch_config: str|None = None,
                 shifts_provider: str|None = None,
                 history_reader: str | None = None,
                 cors: bool|None = None,
                 auth_method: Literal["dummy", "ldap", "ldap_simple"]|None = None,
                 auth_max_user_length: int|None = None,
                 auth_view_permission: str|tuple[str]|None = None,
                 ldap_user_extension: str | None = None,
                 ldap_address: str|list[str] | None = None,
                 ldap_query_user: str | None = None,
                 ldap_query_pw: str | None = None,
                 ldap_search_base: str | None = None,
                 ldap_query: str | None = None,
                 ldap_use_ssl: bool|None = None,
                 ldap_permissions: dict[str, str]|None=None,
                 plant_performance_models: list[str]|None = None,
                 energy_provider: str|None = None,
                 energy_service: dict[str, str]|None = None,
                 energy_cost_service: dict[str, str] | None = None,
                 energy_kpi_service: Sequence[str] | None = None,
                 stp_frontend: str|None = None,
                 material_order_allocation_frontend: str|None = None,
                 temporary_restrictions: str | None = None,
                 time_zone: str | None = None,
                 metrics_persistence: str|None = None,
                 metrics_persistence_interval: str|None=None,
                 profile: str|None = None
                 ):
        # Resolve .env from the current working directory / standard dotenv search
        # so packaged executions do not depend on the source-tree layout.
        load_dotenv(override=True)
        if time_zone is None:
            time_zone = os.getenv("TIME_ZONE", DynReActSrvConfig.time_zone)
        self.time_zone = time_zone
        if profile is None:
            profile = os.getenv("DYNREACT_PROFILE", DynReActSrvConfig.profile)
        self.profile = profile
        if config_provider is None:
            config_provider = os.getenv("CONFIG_PROVIDER", DynReActSrvConfig.config_provider)
        if snapshot_provider is None:
            snapshot_provider = os.getenv("SNAPSHOT_PROVIDER", DynReActSrvConfig.snapshot_provider)
        if downtime_provider is None:
            downtime_provider = os.getenv("DOWNTIME_PROVIDER", DynReActSrvConfig.downtime_provider)
        if cost_provider is None:
            cost_provider = os.getenv("COST_PROVIDER", DynReActSrvConfig.cost_provider)
        if long_term_provider is None:
            long_term_provider = os.getenv("LONG_TERM_PLANNING", DynReActSrvConfig.long_term_provider)
        if lot_creation is None:
            lot_creation = os.getenv("LOT_CREATION", DynReActSrvConfig.lot_creation)
        if short_term_planning is None:
            short_term_planning = os.getenv("SHORT_TERM_PLANNING_PARAMS", DynReActSrvConfig.short_term_planning)
        if results_persistence is None:
            results_persistence = os.getenv("RESULTS_PERSISTENCE", DynReActSrvConfig.results_persistence)
        if availability_persistence is None:
            availability_persistence = os.getenv("AVAILABILITY_PERSISTENCE", DynReActSrvConfig.availability_persistence)
        if aggregation is None:
            aggregation0 = os.getenv("AGGREGATION")
            aggregation = aggregation0 is not None and aggregation0.lower() != "false"
        self.aggregation = aggregation
        if aggregation_persistence is None:
            aggregation_persistence = os.getenv("AGGREGATION_PERSISTENCE", DynReActSrvConfig.aggregation_persistence)
        if aggregation_exec_interval_minutes is None:
            aggregation_exec_interval_minutes = int(os.getenv("AGGREGATION_INTERVAL_MINUTES", DynReActSrvConfig.aggregation_exec_interval_minutes))
        self.aggregation_exec_interval_minutes = aggregation_exec_interval_minutes
        if aggregation_exec_offset_minutes is None:
            aggregation_exec_offset_minutes = int(os.getenv("AGGREGATION_OFFSET_MINUTES", DynReActSrvConfig.aggregation_exec_offset_minutes))
        self.aggregation_exec_offset_minutes = aggregation_exec_offset_minutes
        if lot_sinks is None:
            lot_sinks = [sink.strip() for sink in os.getenv("LOT_SINKS", DynReActSrvConfig.lot_sinks[0]).split(";")]
        elif isinstance(lot_sinks, str):
            lot_sinks = [lot_sinks]
        if lots_batch_config is None:
            lots_batch_config = os.getenv("LOTS_BATCH_CONFIG", DynReActSrvConfig.lots_batch_config)
        self.lots_batch_config = lots_batch_config
        self.config_provider: str = config_provider
        self.snapshot_provider: str = snapshot_provider
        self.downtime_provider = downtime_provider
        self.cost_provider: str = cost_provider
        self.long_term_provider: str = long_term_provider
        self.lot_creation = lot_creation
        self.short_term_planning: str = short_term_planning
        self.results_persistence = results_persistence
        self.availability_persistence = availability_persistence
        self.aggregation_persistence = aggregation_persistence
        self.lot_sinks = lot_sinks
        if shifts_provider is None:
            shifts_provider = os.getenv("SHIFTS_PROVIDER", DynReActSrvConfig.shifts_provider)
        self.shifts_provider = shifts_provider
        if history_reader is None:
            history_reader = os.getenv("HISTORY_READER", DynReActSrvConfig.history_reader)
        self.history_reader = history_reader
        if out_directory is None:
            out_directory = os.getenv("OUT_DIRECTORY", DynReActSrvConfig.out_directory)
        self.out_directory: str = out_directory
        if max_snapshot_caches is None:
            max_snapshot_caches = int(os.getenv("MAX_SNAPSHOT_CACHES", DynReActSrvConfig.max_snapshot_caches))
        self.max_snapshot_caches = max_snapshot_caches
        if max_snapshot_solutions_caches is None:
            max_snapshot_solutions_caches = int(os.getenv("MAX_SNAPSHOT_SOLUTIONS_CACHES", DynReActSrvConfig.max_snapshot_solutions_caches))
        self.max_snapshot_solutions_caches = max_snapshot_solutions_caches
        if cors is None:
            cors = os.getenv("CORS", "false").lower() == "true"
        self.cors = cors
        if auth_method is None:
            auth_method = os.getenv("AUTH_METHOD", DynReActSrvConfig.auth_method)
        if auth_max_user_length is None:
            auth_max_user_length = int(os.getenv("AUTH_MAX_USER_LENGTH", DynReActSrvConfig.auth_max_user_length))
        if auth_method is not None and auth_view_permission is None:
            auth_view_permission = os.getenv("AUTH_VIEW_PERMISSION")
            if auth_view_permission is not None and "," in auth_view_permission:
                auth_view_permission = tuple([perm for perm in (perm.strip() for perm in auth_view_permission.split(",")) if perm != ""])
        if auth_method is not None:
            auth_method = auth_method.lower()
            if auth_method.startswith("ldap"):
                if ldap_address is None:
                    ldap_address = os.getenv("LDAP_ADDRESS", DynReActSrvConfig.ldap_address)
                if auth_method == "ldap_simple":
                    if ldap_user_extension is None:
                        ldap_user_extension = os.getenv("LDAP_USER_EXTENSION")
                else:
                    if ldap_query_user is None:
                        ldap_query_user = os.getenv("LDAP_QUERY_USER")
                    if ldap_search_base is None:
                        ldap_search_base = os.getenv("LDAP_SEARCH_BASE")
                    if ldap_query is None:
                        ldap_query = os.getenv("LDAP_QUERY", DynReActSrvConfig.ldap_query)
                if ldap_use_ssl is None:
                    ldap_use_ssl = os.getenv("LDAP_SSL") is not None and os.getenv("LDAP_SSL").lower() != "false"
                if ldap_permissions is None:
                    ldap_permissions0 = os.getenv("LDAP_PERMISSIONS")
                    if ldap_permissions0 is not None and ldap_permissions0.strip() != "":
                        permissions: list[tuple[str, str]] = [perms for perms in ((perm[0:perm.index("=")], perm[perm.index("=")+1:])for perm in ldap_permissions0.split(";") if len(perm) > 0)]
                        if any(len(perms) != 2 for perms in permissions):
                            raise Exception("Invalid LDAP permissions configuration, need pairs of the form \"PERM_1=DIST_NAME1,PERM_2=DIST_NAME2\", etc")
                        ldap_permissions = {arr[0]: arr[1] for arr in permissions}
        elif auth_method == "none":
            auth_method = None
        self.auth_method = auth_method
        self.auth_view_permission = auth_view_permission
        self.auth_max_user_length = auth_max_user_length
        self.ldap_user_extension = ldap_user_extension
        if ldap_address is not None and "," in ldap_address:
            ldap_address = [add for add in (add.strip() for add in ldap_address.split(",")) if len(add) > 0]
        self.ldap_address = ldap_address
        self.ldap_query_user = ldap_query_user
        self.ldap_query_pw = ldap_query_pw
        self.ldap_query = ldap_query
        self.ldap_search_base = ldap_search_base
        self.ldap_use_ssl = ldap_use_ssl
        self.ldap_permissions = ldap_permissions

        idx = 0
        if plant_performance_models is None:
            plant_performance_models = []
            while True:
                ppm_uri = os.getenv("PLANT_PERFORMANCE_MODEL_" + str(idx))
                if ppm_uri is None:
                    break
                plant_performance_models.append(ppm_uri)
                idx += 1
        if len(plant_performance_models) > 0:
            self.plant_performance_models = plant_performance_models
        if energy_provider is None:
            energy_provider = os.getenv("DYNREACT_ENERGY", DynReActSrvConfig.energy_provider)
        self.energy_provider = energy_provider
        if energy_service is None:
            energy_service0 = os.getenv("DYNREACT_ENERGY_SERVICE", "")
            energy_service = {key: value for key, value in ((key.strip(), value.strip()) for key, value in
                            (entry.split("=") for entry in energy_service0.split(",") if "=" in entry)) if len(key) > 0 and len(value) > 0}
        if len(energy_service) > 0:
            self.energy_service = energy_service
        if energy_cost_service is None:
            energy_cost_service0 = os.getenv("DYNREACT_ENERGY_COST_SERVICE", "")
            energy_cost_service = {key: value for key, value in ((key.strip(), value.strip()) for key, value in
                            (entry.split("=") for entry in energy_cost_service0.split(",") if "=" in entry)) if len(key) > 0 and len(value) > 0}
        if len(energy_cost_service) > 0:
            self.energy_cost_service = energy_cost_service
        if energy_kpi_service is None:
            energy_kpi_service = [item for item in (item.strip() for item in os.getenv("DYNREACT_ENERGY_KPI_SERVICE", "").split(",")) if item]
            if len(energy_kpi_service) == 0:
                energy_kpi_service = None
        self.energy_kpi_service = energy_kpi_service
        if stp_frontend is None:
            stp_frontend = os.getenv("STP_FRONTEND", DynReActSrvConfig.stp_frontend)
        self.stp_frontend = stp_frontend
        if material_order_allocation_frontend is None:
            material_order_allocation_frontend = os.getenv("MATERIAL_ORDER_ALLOCATION_FRONTEND", DynReActSrvConfig.material_order_allocation_frontend)
            if material_order_allocation_frontend == "":
                material_order_allocation_frontend = None
        self.material_order_allocation_frontend = material_order_allocation_frontend
        if temporary_restrictions is None:
            temporary_restrictions = os.getenv("TEMPORARY_RESTRICTIONS")
        self.temporary_restrictions = temporary_restrictions
        if metrics_persistence is None:
            metrics_persistence = os.getenv("METRICS_PERSISTENCE")
        self.metrics_persistence = metrics_persistence
        if metrics_persistence_interval is None:
            metrics_persistence_interval = os.getenv("METRICS_PERSISTENCE_INTERVAL")
        self.metrics_persistence_interval = metrics_persistence_interval


class ConfigProvider:
    """
    This class is required for testing... by first importing this class and modifying the config field,
    it is possible to adapt settings before starting the app
    """

    config = DynReActSrvConfig()
