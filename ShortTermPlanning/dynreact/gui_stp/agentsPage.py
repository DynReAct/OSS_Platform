"""
Module agentsPage

Page responsible to present the UI into the global solution

"""

from typing import Any, cast
from enum import Enum
import dash, json, time, string, random, datetime
import dash_ag_grid as dash_ag
import pandas as pd
from confluent_kafka import KafkaError, Message, Producer
from confluent_kafka.admin import AdminClient
from dash import html, dcc, ctx, Input, Output, State
from pydantic import BaseModel
from dynreact.auction.auction import Auction, JobStatus

from dynreact.gui_stp.agents_state import AgentsState
from dynreact.app import state
from dynreact.base.impl.DatetimeUtils import DatetimeUtils
from dynreact.base.model import Material, Order, Snapshot
from dynreact.gui.dash_app import app
from dynreact.gui.gui_utils import GuiUtils
from dynreact.shortterm.common import KeySearch, delete_topics, create_callback_consumer
from dynreact.shortterm.short_term_planning import (
    create_auction,
    start_auction,
    genauction,
    ask_results,
    normalize_auction_results,
)
from dynreact.gui.localization import Localization
from dynreact.gui.pages.session_state import language
from dash import ALL, MATCH

DISPLAY_FLEX = {"display": "flex"}
DISPLAY_BLOCK = {"display": "block"}
NO_DISPLAY = {"display": "none"}

HEADER_STYLE = {
    "display": "inline-flex",
    "backgroundColor": "#f1f3f4",
    "borderRadius": "8px",
    "padding": "4px",
    "border": "1px solid #e0e0e0",
    "marginBottom": "1em",
    "flexWrap": "wrap"
}

BODY_STYLE = {
    "border": "1px solid #e0e0e0",
    "borderRadius": "8px",
    "minHeight": "4em",
    "padding": "1.5em",
    "backgroundColor": "white"
}

BASE_BTN_STYLE = {
    "backgroundColor": "transparent",
    "color": "#5f6368",
    "border": "none",
    "borderRadius": "6px",
    "fontSize": "1em",
    "padding": "0.5em 1.5em",
    "margin": "0",
    "transition": "all 0.2s ease-in-out",
    "cursor": "pointer"
}

ACTIVE_BTN_STYLE = {
    **BASE_BTN_STYLE,
    "backgroundColor": "#ffffff",
    "color": "#000000",
    "fontWeight": "600",
    "boxShadow": "0 1px 3px rgba(0,0,0,0.15)"
}

NUMBER_FILTER = "agNumberColumnFilter"

# Columns shown for every site; the properties of the snapshot are added after them.
BASE_COLUMNS = {
    "Orders": [
        {"field": "id", "headerName": "Order"},
        {"field": "weight", "headerName": "Weight here (t)", "filter": NUMBER_FILTER},
        {"field": "target_weight", "headerName": "Order Weight (t)", "filter": NUMBER_FILTER},
        {"field": "due_date", "headerName": "Due Date", "filter": "agDateColumnFilter"},
        {"field": "priority", "headerName": "Priority", "filter": NUMBER_FILTER},
        {"field": "allowed_equipment", "headerName": "Allowed Equipment"},
        {"field": "lot_start_time", "headerName": "Lot Start"},
        {"field": "lot_end_time", "headerName": "Lot End"},
        {"field": "uncomplete_order", "headerName": "Uncomplete Order"},
    ],
    "Materials": [
        {"field": "id", "headerName": "Material"},
        {"field": "order", "headerName": "Order", "pinned": True},
        {"field": "weight", "headerName": "Weight (t)", "filter": NUMBER_FILTER},
        {"field": "target_weight", "headerName": "Order Weight (t)", "filter": NUMBER_FILTER},
        {"field": "due_date", "headerName": "Due Date", "filter": "agDateColumnFilter"},
        {"field": "priority", "headerName": "Priority", "filter": NUMBER_FILTER},
        {"field": "allowed_equipment", "headerName": "Allowed Equipment"},
        {"field": "lot_start_time", "headerName": "Lot Start"},
        {"field": "lot_end_time", "headerName": "Lot End"},
    ],
}

translations_key = "agp"

# Settings (From stp_context.json in DynReactService/data)
# params related to kafka config and timing delays
# We force the extaction of the configuration object before finding the values.
agents_state: AgentsState = AgentsState()
stp_params = agents_state.get_stp_config_params() # O el método que recupere el ShortTermTargets
if stp_params and hasattr(stp_params, "_stpConfigParams"):
    KeySearch.set_global(stp_params._stpConfigParams)
else:
    state.set_stp_config()


def _get_page_context(selected_snapshot: str | None = None) -> tuple[object | None, list[str], object | None]:
    """Return the identifier of the selected snapshot, or the latest one, equipment names, and snapshot object."""
    current = DatetimeUtils.parse_date(selected_snapshot) or state.get_snapshot_provider().current_snapshot_id()
    res_lst = [j.name_short for j in state.get_site().get_process_all_equipment()]
    snapshot = state.get_snapshot(current) if current is not None else state.get_snapshot()
    return current, res_lst, snapshot


def _get_stp_runtime_context() -> tuple[str | None, str | None, str | None, object | None, str | None]:
    """Return the STP runtime values used by the Dash callbacks."""
    state.set_stp_config()
    return (
        KeySearch.search_for_value("PERF_URL"),
        KeySearch.search_for_value("KAFKA_IP"),
        KeySearch.search_for_value("TOPIC_GEN"),
        KeySearch.search_for_value("TOPIC_CALLBACK"),
        KeySearch.search_for_value("SMALL_WAIT"),
    )


def _filter_results_to_selected_equipment(results: dict[str, Any], selected_equipment: list[str]) -> dict[str, Any]:
    """Keep only result buckets that belong to the current auction selection, keyed by equipment name."""
    site = state.get_site()
    names = {str(name): str(name) for name in selected_equipment}
    for name in selected_equipment:
        equipment = site.get_equipment_by_name(name)
        if equipment is not None:
            names[str(equipment.id)] = str(name)
    return {names[str(equipment)]: jobs for equipment, jobs in results.items() if str(equipment) in names}


def _new_auction(selected_snapshot: str | None = None) -> Auction:
    """Return an empty auction for the selected snapshot and site equipment."""
    current, res_lst, _ = _get_page_context(selected_snapshot)
    return Auction(all_equip=res_lst, equip=[],
                   snapshot=cast(Any, current).strftime("%Y-%m-%dT%H:%M:%S%z") if current is not None else "")


KAFKA_IP = KeySearch.search_for_value("KAFKA_IP")
TOPIC_GEN = KeySearch.search_for_value("TOPIC_GEN")
TOPIC_CALLBACK = KeySearch.search_for_value("TOPIC_CALLBACK")
VB = KeySearch.search_for_value("VB")
SMALL_WAIT = KeySearch.search_for_value("SMALL_WAIT")

class ParamDef(tuple, Enum):
    """Param def.
    
    This class belongs to the short-term planning integration layer. It
    encapsulates state, configuration, or UI behavior used by the planning
    workflow without changing the runtime semantics of the original module.
    """
    I = (dash.no_update, dash.no_update, dash.no_update, dash.no_update, dash.no_update)
    L = (NO_DISPLAY, DISPLAY_FLEX, dash.no_update, dash.no_update, dash.no_update)
    G = (NO_DISPLAY, NO_DISPLAY, DISPLAY_FLEX, DISPLAY_FLEX, dash.no_update)
    R = (NO_DISPLAY, dash.no_update, DISPLAY_FLEX, DISPLAY_FLEX, dash.no_update)

def sendmsgtopic(producer: Producer, tsend: str, topic: str, source: str, dest: str,
                 action: str, payload: dict[str, Any] | None = None, vb: int = 0) -> None:
    """
    Send message to a Kafka topic.

    :param producer: The Kafka producer instance.
    :param tsend: The topic to send the message to.
    :param topic: The topic of the message.
    :param source: The source of the message.
    :param dest: The destination of the message.
    :param action: The action to be performed.
    :param payload: The payload of the message. Defaults to {"msg": "-"}
    :param vb: Verbosity level. Defaults to 0.
    """
    if payload is None:
        payload = {"msg": "-"}
    msg = dict(
        topic=topic,
        action=action,
        source=source,
        dest=dest,
        payload=payload
    )
    mtxt = json.dumps(msg)

    producer.produce(value=mtxt.encode("utf-8"), topic=tsend, on_delivery=confirm)
    producer.flush()


def confirm(err: KafkaError | None, msg: Message) -> None:
    """
    Confirms the message delivery and prints an error message if any.

    :param err: Error message, if any.
    :param msg: The message being confirmed.
    """
    if err:
        print(f"Error sending message: {msg} [{err}]")
    return None


def sleep(seconds: float, producer: Producer, verbose: int) -> None:
    """
    Sleep for the specified number of seconds and notify the general LOG about it.

    :param seconds: Number of seconds to be waited.
    :param producer: Kafka object producer.
    :param verbose: Level of verbosity.
    """
    _, _, topic_gen, _, _ = _get_stp_runtime_context()
    if topic_gen is None:
        raise RuntimeError("TOPIC_GEN is not configured.")
    if verbose > 0:
        sendmsgtopic(
            producer=producer, tsend=topic_gen, topic=topic_gen, source="UX",
            dest="LOG:" + topic_gen, action="WRITE",
            payload=dict(msg=f"Waiting for {seconds}s..."), vb=verbose
        )
    time.sleep(seconds)

def random_letters(length: int) -> Any:
    """
    Generates a random letter identifier.

    :param length: Word size.

    :return: Random pattern.
    :rtype: str
    """
    return ''.join(random.choices(string.ascii_lowercase, k=length))

def _text(tr: dict[str, str] | None, key: str, default: str, **values: Any) -> str:
    """Translated text of the page, with the given values filled in."""
    return Localization.get_value(tr, key, default).format(**values)


def _result_grid(jobs: list[dict], tr: dict[str, str] | None = None) -> tuple[list[dict], list[dict]]:
    """
    Build the rows and columns of the results table of one equipment.

    Rows follow the order of assignment. After the base columns come one column per numeric cost of the
    assignment and one per property of the order.

    :param list jobs: Results of the equipment, as recorded by the LOG.
    :param dict tr: Translations of the page, None for English.
    :return: Rows and column definitions for the AG Grid.
    :rtype: tuple
    """
    rows = []
    for position, job in enumerate(sorted(jobs, key=lambda j: int(j.get("round") or 0)), start=1):
        costs = {key: value for key, value in (job.get("costs") or {}).items()
                 if isinstance(value, (int, float)) and not isinstance(value, bool)}
        props = _properties(job, "material_properties")
        row = {
            "position": position, "id": job.get("id"), "auction_material_id": ", ".join(job.get("auction_order_materials") or [str(job.get("auction_material_id") or "")]),
            "round": job.get("round"), "auction_weight_tons": job.get("auction_weight_tons"),
            "target_weight": job.get("target_weight"), "due_date": job.get("due_date"),
            "priority": job.get("priority"), "_costs": list(costs), "_props": list(props),
        }
        row.update({"cost_" + key: value for key, value in costs.items()})
        row.update({_property_field(key): value for key, value in props.items()})
        rows.append(row)
    columns = [
        {"field": "position", "headerName": "#", "pinned": True, "filter": NUMBER_FILTER},
        {"field": "id", "headerName": "Order", "pinned": True},
        {"field": "auction_material_id", "headerName": "Material", "wrapText": True, "autoHeight": True},
        {"field": "round", "headerName": "Round"},
        {"field": "auction_weight_tons", "headerName": "Weight auctioned (t)", "filter": NUMBER_FILTER},
        {"field": "target_weight", "headerName": "Order Weight (t)", "filter": NUMBER_FILTER},
        {"field": "due_date", "headerName": "Due Date", "filter": "agDateColumnFilter"},
        {"field": "priority", "headerName": "Priority", "filter": NUMBER_FILTER},
    ]
    for column in columns:
        column["headerName"] = _text(tr, "res_" + column["field"], column["headerName"])
    for key in dict.fromkeys(key for row in rows for key in row["_costs"]):
        columns.append({"field": "cost_" + key, "headerName": key, "filter": NUMBER_FILTER})
    columns += _column_defs("Orders", rows)[len(BASE_COLUMNS["Orders"]):]
    return rows, columns


def make_ag_grid_for_equipment(equipment_id: Any, jobs: Any, tr: dict[str, str] | None = None) -> Any:
    """
    Render the results table of one equipment with its download button.

    :param equipment_id: Current equipment.
    :param jobs: Array of results(dict) with job information.
    :param tr: Translations of the page, None for English.

    :return: HTML layout operated by the UI.
    :rtype: dash.html.Div
    """
    rows, columns = _result_grid(jobs, tr)
    return html.Div([
        html.Div([
            html.Button(_text(tr, "btn_download", "Download Equipment CSV"), id="download-btn", className="dynreact-button"),
        ], style={
            "display": "flex",
            "justifyContent": "flex-end",  # aligns button to the right
            "margin": "10px"
        }),
        dcc.Download(id="download-csv"),
        dash_ag.AgGrid(
            className="ag-theme-alpine",
            rowData=rows,
            columnDefs=columns,
            defaultColDef={"resizable": True, "sortable": True, "filter": True},
            dashGridOptions={"domLayout": "autoHeight"},
            style={"height": None, "width": "100%"},
            columnSizeOptions={"defaultMinWidth": 125},
            columnSize="responsiveSizeToFit",
        )
    ])


def _get_targeted_from_checkboxes(checkbox_values: Any, checkbox_ids: Any) -> list[str]:
    """
    Filter the checked equipments out of the schedule-checkbox state.

    :param list checkbox_values: Values reported by each schedule checkbox.
    :param list checkbox_ids: Pattern-matched ids of the same checkboxes.
    :return: Equipment names whose Schedule equipment checkbox is checked.
    :rtype: list
    """
    return [cid["equipment"] for val, cid in zip(checkbox_values, checkbox_ids) if val and "scheduled" in val]


def _normalize_start_time_value(value: str | None) -> datetime.datetime | None:
    """
    Convert one browser datetime-local value into a UTC datetime.

    :param str value: Value received from a datetime-local input, in the browser time zone.
    :return: The datetime in UTC, or None if the value is empty or cannot be parsed.
    :rtype: datetime.datetime
    """
    if value in (None, ""):
        return None
    try:
        parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(datetime.timezone.utc)


def _properties(obj: Any, attribute: str) -> dict[str, Any]:
    """
    Read the site-specific properties of an order or material as a flat dictionary.

    :param obj: Order or material, or a result record.
    :param str attribute: Name of the properties field (material_properties for orders, properties for materials).
    :return: Properties with nested values converted to text.
    :rtype: dict
    """
    props = obj.get(attribute) if isinstance(obj, dict) else getattr(obj, attribute, None)
    if isinstance(props, BaseModel):
        props = props.model_dump(exclude_none=True)
    if not isinstance(props, dict):
        return {}
    return {str(key): value if value is None or isinstance(value, (str, int, float, bool)) else str(value)
            for key, value in props.items()}


def _property_field(key: str) -> str:
    """Grid field of one property, kept apart from the base columns."""
    return "prop_" + key.replace(".", "_")


def _column_defs(matype: str, rows: list[dict], tr: dict[str, str] | None = None) -> list[dict]:
    """
    Build the grid columns: the base columns of the mode followed by one column per property found in the rows.

    :param str matype: Either Orders or Materials.
    :param list rows: Rows of the grid, with their properties under the _props key.
    :param dict tr: Translations of the page, None for English.
    :return: Column definitions for the AG Grid.
    :rtype: list
    """
    columns = [{**column, "headerName": _text(tr, f"col_{matype.lower()}_{column['field']}", column["headerName"])}
               for column in BASE_COLUMNS[matype]]
    columns[0].update({"pinned": True, "checkboxSelection": True, "headerCheckboxSelection": True})
    keys = list(dict.fromkeys(key for row in rows for key in row.get("_props", [])))
    for key in keys:
        values = [row.get(_property_field(key)) for row in rows if row.get(_property_field(key)) is not None]
        column = {"field": _property_field(key), "headerName": key}
        if values and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
            column["filter"] = NUMBER_FILTER
        columns.append(column)
    return columns


def _coils_by_equipment_order(snapshot: Snapshot, equipment_ids: set[int]) -> dict[tuple[int, str], list[Material]]:
    """Group the materials placed at the given equipment by equipment and order."""
    groups: dict[tuple[int, str], list[Material]] = {}
    for coil in snapshot.material:
        if coil.current_equipment is not None and coil.current_equipment in equipment_ids:
            groups.setdefault((coil.current_equipment, str(coil.order)), []).append(coil)
    return groups


def _rows_for_equipment(snapshot: Snapshot, snapshot_id: Any, equipment_name: str, matype: str,
                        tr: dict[str, str] | None = None) -> list[dict]:
    """
    Compute the grid rows of one equipment tab.

    In Orders mode there is one row per order with materials at the equipment, weighing the materials it has
    there; an order with a quality-locked material at the equipment is left out. In Materials mode there is one
    row per material at the equipment that is not quality-locked. Rows are sorted by lot start time, with the
    ones without lot at the end.

    :param Snapshot snapshot: Snapshot to read the materials and orders from.
    :param datetime snapshot_id: Identifier of the snapshot in the snapshot provider.
    :param str equipment_name: Short name of the equipment.
    :param str matype: Either Orders or Materials.
    :return: Rows for the AG Grid.
    :rtype: list
    """
    site = state.get_site()
    equipment = site.get_equipment_by_name(equipment_name)
    if equipment is None:
        return []
    coils = [coil for coil in snapshot.material if coil.current_equipment == equipment.id]
    try:
        material_times = state.get_snapshot_provider().get_material_lot_times(
            snapshot=snapshot_id, material=[coil.id for coil in coils]) or {}
    except NotImplementedError:  # Snapshot providers without lot times
        material_times = {}
    times = {coil.id: material_times.get(coil.id, {}).get(equipment.process) for coil in coils}

    def lot_times(group: list[Material]) -> dict[str, str | None]:
        found = [times[coil.id] for coil in group if times.get(coil.id) is not None]
        return {
            "lot_start_time": min(t.start for t in found).isoformat() if found else None,
            "lot_end_time": max(t.end for t in found).isoformat() if found else None,
        }

    def order_fields(order: Order | None) -> dict:
        if order is None:
            return {}
        return {
            "target_weight": order.target_weight,
            "due_date": order.due_date.isoformat() if order.due_date else None,
            "priority": order.priority,
            "allowed_equipment": ", ".join(
                e.name_short for e in (site.get_equipment(eid) for eid in order.allowed_equipment) if e is not None),
        }

    rows = []
    if matype == "Materials":
        for coil in coils:
            if coil.quality_lock:
                continue
            props = _properties(coil, "properties")
            rows.append({"id": coil.id, "order": coil.order, "weight": coil.weight,
                         **order_fields(snapshot.get_order(coil.order)),
                         **lot_times([coil]), **{_property_field(k): v for k, v in props.items()},
                         "_props": list(props), "source_equipment": equipment_name, "_mode": matype})
    else:
        coils_per_order: dict[str, int] = {}
        for coil in snapshot.material:
            coils_per_order[str(coil.order)] = coils_per_order.get(str(coil.order), 0) + 1
        for (_, order_id), group in _coils_by_equipment_order(snapshot, {equipment.id}).items():
            order = snapshot.get_order(order_id)
            if order is None or any(coil.quality_lock for coil in group):
                continue
            props = _properties(order, "material_properties")
            rows.append({
                "id": order.id,
                "weight": sum(coil.weight or 0.0 for coil in group),
                **order_fields(order),
                **lot_times(group),
                "uncomplete_order": _text(tr, "yes", "Yes") if coils_per_order[order_id] > len(group) else "",
                **{_property_field(k): v for k, v in props.items()},
                "_props": list(props), "source_equipment": equipment_name, "_mode": matype,
            })
    return sorted(rows, key=lambda row: (not row.get("lot_start_time"), row.get("lot_start_time") or ""))


def _auction_material_weights(snapshot: Snapshot, matype: str, selected: set[tuple[str, str]]) -> dict[str, float]:
    """
    Resolve the selected rows into the auctioned materials and the tonnage of each one.

    In Orders mode each (equipment, order) pair is auctioned with one of its materials at that equipment, carrying
    the weight of all of them. In Materials mode each material carries its own weight.

    :param Snapshot snapshot: Snapshot to read the materials from.
    :param str matype: Either Orders or Materials.
    :param set selected: Pairs of source equipment name and selected order or material id.
    :return: Tonnage keyed by auctioned material id.
    :rtype: dict
    """
    if matype == "Materials":
        return {material_id: snapshot.get_material(material_id, do_raise=True).weight
                for _, material_id in sorted(selected)}
    site = state.get_site()
    equipment_ids = {}
    for name in {name for name, _ in selected}:
        equipment = site.get_equipment_by_name(name)
        if equipment is None:
            raise ValueError(f"Unknown source equipment {name}. Refresh the selection.")
        equipment_ids[name] = equipment.id
    groups = _coils_by_equipment_order(snapshot, set(equipment_ids.values()))
    weights = {}
    for name, order_id in sorted(selected):
        coils = groups.get((equipment_ids[name], order_id), [])
        if not coils or any(coil.quality_lock for coil in coils):
            raise ValueError(f"Order {order_id} is unavailable at {name}. Refresh the selection.")
        weights[coils[0].id] = sum(coil.weight or 0.0 for coil in coils)
    return weights


def generate_page_header() -> Any:
    """
    Generates the page header section, with the snapshot selector.

    :return: Page header HTML component.
    :rtype: dash.html.Div
    """
    return html.Div([
        dcc.Location(id="agents-url", refresh=False),
        html.H1("Short term planning", id="agp-title"),
        html.H2(["Snapshot: ", GuiUtils.create_snapshots_selector_prev_next(translations_key)], id="ag-page",
                style={"display": "flex", "columnGap": "0.5em"}),
        html.Br()
    ])


def generate_material_type_section(default_value: Any='Orders') -> Any:
    """
    Generates the material type selection section (Orders vs Materials).

    :param default_value: Default material type selection.
    :return: HTML Div with material type selector.
    :rtype: dash.html.Div
    """
    return html.Div([
        html.Div("Schedule based on: ", id="ag-cont_item-matypes"),
        dcc.RadioItems(
            options=[
                {'label': 'Materials', 'value': 'Materials'},
                {'label': 'Orders', 'value': 'Orders'}
            ],
            value=default_value,
            inline=True,
            id="ag-matypes",
        )],
        className="agents-selector-matypes",
        id="ag-sect1"
    )


def generate_create_section() -> Any:
    """
    Generates the reference name, the auction clock, the Create button and the Preserve assigned orders checkbox.

    :return: HTML Div with the auction creation controls.
    :rtype: dash.html.Div
    """
    return html.Div([
        html.Div([
            html.P('Reference Name:', id="ag-ref-label", style={"fontWeight": "bold", "margin": "0 10px 0 0"}),
            dcc.Input(id='ag-ref', type='text', debounce=True, value="",
                      style={"padding": "5px", "marginRight": "15px"}),
            html.Label("Auction clock start (optional)", htmlFor="ag-clock-start", id="ag-clock-label"),
            dcc.Input(id="ag-clock-start", type="datetime-local"),
            html.Button("Create Auction", id="ag-submit", n_clicks=0,
                        className="dynreact-button dynreact-button-right"),
            dcc.Checklist(
                id="preserve-assigned",
                options=[{"label": " Preserve assigned orders", "value": "preserve"}],
                value=[],
                style={"display": "inline-flex", "alignItems": "center"}
            ),
        ], style={"display": "flex", "alignItems": "center", "flexWrap": "wrap", "gap": "8px"}),
    ], style={"marginTop": "20px", "marginBottom": "10px"})


def generate_buttons() -> Any:
    """
    Generates the buttons shown once the auction is created.

    :return: HTML Div with action buttons.
    :rtype: dash.html.Div
    """
    return html.Div([
        html.Button(
            children='Start Auction',
            id='ag-start',
            n_clicks=0,
            style=NO_DISPLAY
        ),
        html.Button(
            children=[
                html.Span(className="material-symbols-outlined", children="refresh"),
                " Refresh Results"
            ],
            id='ag-refresh',
            n_clicks=0,
            style=NO_DISPLAY
        ),
        html.Button(
            children='End Auction',
            id='ag-end',
            n_clicks=0,
            style=NO_DISPLAY
        ),
        html.Button(
            children='Restart',
            id='ag-restart',
            n_clicks=0,
            style=NO_DISPLAY
        )],
        style={'display': 'flex', 'justify-content': 'space-between', 'width': '100%'}
    )


def generate_status_section() -> Any:
    """
    Generates the status display section.

    :return: HTML Div with status display.
    :rtype: dash.html.Div
    """
    return html.Div([
        html.Hr(),
        html.H2("Status", id="ag-h2section-status"),
        html.Div([
            html.Div(
                children="Status of the auction: Not started.",
                id="ag-status"
            )],
            className="agents-status-auction"
        ),
    ])


def make_equipment_tab(equipment_name: str) -> Any:
    """
    Build the content of one equipment tab: the schedule checkbox, the controls of a scheduled equipment and the
    grid with its orders or materials. The rows and columns are loaded when the tab is opened.

    :param str equipment_name: Short name of the equipment.
    :return: HTML Div with the tab content.
    :rtype: dash.html.Div
    """
    schedule_checkbox = html.Div([
        dcc.Checklist(
            id={"type": "schedule-checkbox", "equipment": equipment_name},
            options=[{"label": " Schedule equipment", "value": "scheduled"}],
            value=[],
            style={"display": "inline-flex", "alignItems": "center"}
        )
    ], style={"marginBottom": "10px"})

    top_controls = html.Div([
        html.Div([
            html.Span("Last order: ", id={"type": "last-order-label", "equipment": equipment_name}, style={"marginRight": "10px", "fontWeight": "bold"}),
            dcc.Dropdown(
                id={"type": "last-order-dd", "equipment": equipment_name},
                options=[],
                style={"width": "200px", "display": "inline-block"}
            )
        ], style={"display": "inline-block", "marginRight": "30px"}),
        html.Div([
            html.Span("Available from: ", id={"type": "start-time-label", "equipment": equipment_name}, style={"marginRight": "10px", "fontWeight": "bold"}),
            dcc.Input(
                id={"type": "start-time-input", "equipment": equipment_name},
                type="datetime-local",
                step=1,
                style={"width": "200px", "padding": "5px", "fontFamily": "inherit"}
            )
        ], style={"display": "inline-block", "marginRight": "30px"}),
        html.Div([
            html.Span("Target Tons: ", id={"type": "target-tons-label", "equipment": equipment_name}, style={"marginRight": "10px", "fontWeight": "bold"}),
            dcc.Input(
                id={"type": "target-tons-input", "equipment": equipment_name},
                type="number",
                placeholder="150000",
                style={"width": "120px", "padding": "5px", "fontFamily": "inherit"}
            )
        ], style={"display": "inline-block", "marginRight": "30px"}),
    ],
    id={"type": "top-controls-container", "equipment": equipment_name},
    style={"display": "none", "marginBottom": "15px", "marginTop": "10px", "alignItems": "center"})

    table = dash_ag.AgGrid(
        id={"type": "equipment-ag-grid", "equipment": equipment_name},
        columnDefs=_column_defs("Orders", []),
        defaultColDef={"filter": "agTextColumnFilter", "filterParams": {"buttons": ["reset"]}},
        dashGridOptions={
            "tooltipShowDelay": 250,
            "rowSelection": "multiple",
            "suppressRowClickSelection": True,
            "domLayout": "autoHeight",
            "isRowSelectable": {"function": "params.data ? params.data._is_disabled !== true : false"}
        },
        rowData=[],
        getRowId="params.data.id",
        className="ag-theme-alpine",
        style={"height": None},
        columnSizeOptions={"defaultMinWidth": 125},
        columnSize="responsiveSizeToFit",
        getRowStyle={
            "styleConditions": [
                {
                    "condition": "params.data && params.data._is_disabled === true",
                    "style": {"backgroundColor": "#e0e0e0", "color": "#999999"}
                }
            ]
        }
    )

    store = dcc.Store(id={"type": "equipment-raw-data", "equipment": equipment_name}, data=[])
    return html.Div([schedule_checkbox, top_controls, table, store])


def layout(*args: Any, **kwargs: Any) -> Any:
    """
    Function defining the Flask layout for the STP Agents.

    :param args: Variable-length arguments.
    :param kwargs: Variable-length keyword arguments.
    :return: HTML layout operated by the UI.
    :rtype: dash.html.Div
    """
    current, res_lst, _ = _get_page_context()
    equipment_names = res_lst if current is not None else []
    procs = state.get_site().processes
    first_process = procs[0].name_short if procs else None

    tabs_buttons = [
        html.Button(eq_name, id={"type": "eq-tab-button", "equipment": eq_name}, style=BASE_BTN_STYLE, n_clicks=0)
        for eq_name in equipment_names
    ]
    tabs_contents = [
        html.Div(make_equipment_tab(eq_name), id={"type": "eq-tab-content", "equipment": eq_name},
                 hidden=True, style=BODY_STYLE)
        for eq_name in equipment_names
    ]

    htmscr = html.Div([
        html.Link(
            href="https://fonts.googleapis.com/css2?family=Material+Symbols+Outlined:opsz,wght,FILL,GRAD@24,400,0,0&icon_names=refresh",
            rel="stylesheet"
        ),
        language,
        dcc.Store(id='has_initialized_session', data=False),
        dcc.Store(id='auction-store', storage_type="memory"),
        dcc.Store(id='active-equipment-tab', data=None),
        generate_page_header(),
        generate_material_type_section(),
        html.Br(),
        html.Div([
            html.P('Process:', id="ag-process-label", style={"fontWeight": "bold", "margin": "0 10px 0 0"}),
            dcc.Dropdown(
                id='process-selector',
                options=[{"value": p.name_short, "label": p.name_short} for p in procs],
                value=first_process,
                clearable=False,
                style={"width": "200px", "display": "inline-block"}
            ),
        ], style={"display": "flex", "alignItems": "center", "marginBottom": "1em"}),
        html.Div(tabs_buttons, style=HEADER_STYLE),
        dcc.Loading([
            html.Div(tabs_contents),
            generate_create_section(),
            generate_buttons(),
            generate_status_section(),
            dcc.Tabs(
                id="tabs",
                children=[],
                style={
                    "overflowX": "auto",
                    "whiteSpace": "nowrap",
                    "maxWidth": "100%"
                }
            ),
            html.Div(id="tab-content", style={"marginTop": 20})
        ],
        delay_show=50,
        overlay_style={
            "visibility": "visible",
            "filter": "blur(4px)",
            "opacity": .5,
            "backgroundColor": "white"
        },
        custom_spinner=html.Span("Loading", className="loader")
        )
    ])

    return htmscr


@app.callback(
    Output("active-equipment-tab", "data"),
    Input({"type": "eq-tab-button", "equipment": ALL}, "n_clicks"),
    Input({"type": "schedule-checkbox", "equipment": ALL}, "value"),
    Input('process-selector', 'value'),
    State({"type": "schedule-checkbox", "equipment": ALL}, "id"),
    State("active-equipment-tab", "data"),
    prevent_initial_call=True
)
def handle_tab_click(n_clicks: Any, checkbox_values: Any, selected_process: Any, checkbox_ids: Any,
                     active_tab: Any) -> Any:
    """
    Determine the active equipment tab from tab-button clicks and schedule checkbox state.

    :param list n_clicks: Click counts of each tab button.
    :param list checkbox_values: Values of every schedule checkbox.
    :param str selected_process: Currently selected planning process.
    :param list checkbox_ids: Pattern-matched ids of the schedule checkboxes.
    :param str active_tab: Previously active equipment.
    :return: Equipment short name of the new active tab, None to clear it, or no update.
    """
    if not ctx.triggered_id:
        return dash.no_update
    if ctx.triggered_id == 'process-selector':
        return None
    if isinstance(ctx.triggered_id, dict) and ctx.triggered_id.get("type") == "schedule-checkbox":
        target_equipments = _get_targeted_from_checkboxes(checkbox_values, checkbox_ids)
        if not target_equipments or active_tab in target_equipments:
            return active_tab
        return target_equipments[0]
    return ctx.triggered_id["equipment"]


@app.callback(
    Output({"type": "eq-tab-button", "equipment": ALL}, "style"),
    Output({"type": "eq-tab-content", "equipment": ALL}, "hidden"),
    Output({"type": "top-controls-container", "equipment": ALL}, "style"),
    Input("active-equipment-tab", "data"),
    Input({"type": "schedule-checkbox", "equipment": ALL}, "value"),
    Input('process-selector', 'value'),
    State({"type": "eq-tab-button", "equipment": ALL}, "id"),
    State({"type": "schedule-checkbox", "equipment": ALL}, "id"),
)
def update_tabs_ui(active_tab: Any, checkbox_values: Any, selected_process: Any, button_ids: Any,
                   checkbox_ids: Any) -> Any:
    """
    Update tab button styles, content visibility and the controls of the scheduled equipment.

    :param str active_tab: Equipment short name of the active tab.
    :param list checkbox_values: Values of every schedule checkbox.
    :param str selected_process: Currently selected planning process.
    :param list button_ids: Pattern-matched ids of the tab buttons.
    :param list checkbox_ids: Pattern-matched ids of the schedule checkboxes.
    :return: Tuple of button styles, content-hidden flags and top-controls styles.
    :rtype: tuple
    """
    target_equipments = _get_targeted_from_checkboxes(checkbox_values, checkbox_ids)
    site = state.get_site()
    styles, hiddens, ctrl_styles = [], [], []
    for bid in button_ids:
        eq_name = bid["equipment"]
        equipment = site.get_equipment_by_name(eq_name)
        in_selected_process = selected_process is None or (equipment is not None and equipment.process == selected_process)
        is_target = eq_name in target_equipments
        is_active = eq_name == active_tab and in_selected_process
        if not in_selected_process:
            current_style = {**BASE_BTN_STYLE, "display": "none"}
        else:
            current_style = ACTIVE_BTN_STYLE.copy() if is_active else BASE_BTN_STYLE.copy()
            if is_target:
                current_style["color"] = "#d93025"
        styles.append(current_style)
        hiddens.append(not is_active)
        ctrl_styles.append({"display": "flex" if is_target else "none", "marginBottom": "15px", "marginTop": "10px",
                            "alignItems": "center"})
    return styles, hiddens, ctrl_styles


@app.callback(
    Output({"type": "schedule-checkbox", "equipment": ALL}, "value"),
    Output({"type": "equipment-ag-grid", "equipment": ALL}, "selectedRows", allow_duplicate=True),
    Output({"type": "last-order-dd", "equipment": ALL}, "value"),
    Input('process-selector', 'value'),
    Input('ag-matypes', 'value'),
    Input('selected-snapshot', 'data'),
    State({"type": "schedule-checkbox", "equipment": ALL}, "id"),
    prevent_initial_call=True
)
def clear_selections(selected_process: Any, matype: Any, selected_snapshot: str | None, checkbox_ids: Any) -> Any:
    """
    Clear the schedule checkboxes, the grid selections and the last orders when the process, the mode or the
    snapshot changes.

    :param str selected_process: Newly selected planning process.
    :param str matype: Either Orders or Materials.
    :param str selected_snapshot: Newly selected snapshot.
    :param list checkbox_ids: Pattern-matched ids of the schedule checkboxes.
    :return: Tuple of checkbox values, selections and last orders, one per equipment.
    :rtype: tuple
    """
    empty = [[] for _ in checkbox_ids]
    return empty, [[] for _ in checkbox_ids], [None for _ in checkbox_ids]


@app.callback(
    Output({"type": "equipment-raw-data", "equipment": ALL}, "data"),
    Output({"type": "equipment-ag-grid", "equipment": ALL}, "columnDefs"),
    Output({"type": "last-order-dd", "equipment": ALL}, "options"),
    Input("active-equipment-tab", "data"),
    Input('ag-matypes', 'value'),
    Input('selected-snapshot', 'data'),
    Input("lang", "data"),
    State({"type": "equipment-raw-data", "equipment": ALL}, "id"),
    State({"type": "equipment-raw-data", "equipment": ALL}, "data"),
    prevent_initial_call="initial_duplicate",
)
def load_active_equipment_rows(active_tab: Any, matype: Any, selected_snapshot: str | None, lang: str | None,
                               raw_data_ids: Any, existing_rows: Any) -> Any:
    """
    Load the rows and columns of the active equipment tab, unless they are already loaded for the current mode,
    snapshot and language.

    :param str active_tab: Equipment short name of the active tab.
    :param str matype: Either Orders or Materials.
    :param str selected_snapshot: Snapshot selected in the GUI.
    :param str lang: Selected language code.
    :param list raw_data_ids: Pattern-matched ids of the raw-data stores.
    :param list existing_rows: Current rows held by each raw-data store.
    :return: Tuple of raw-data, grid columns and last-order options, one entry per equipment.
    :rtype: tuple
    """
    no_updates = [dash.no_update for _ in raw_data_ids]
    if not active_tab:
        return no_updates, no_updates, no_updates
    current, _, snapshot = _get_page_context(selected_snapshot)
    snapshot_key = str(current)
    if any(rid["equipment"] == active_tab and rows and rows[0].get("_mode") == matype
           and rows[0].get("_snapshot") == snapshot_key and rows[0].get("_lang") == lang for rid, rows in zip(raw_data_ids, existing_rows)):
        return no_updates, no_updates, no_updates

    tr = Localization.get_translation(lang, translations_key)
    row_data = _rows_for_equipment(snapshot, current, active_tab, matype, tr) if snapshot is not None else []
    row_data = [{**row, "_snapshot": snapshot_key, "_lang": lang} for row in row_data]
    columns = _column_defs(matype, row_data, tr)
    options = [{"label": str(row["id"]), "value": str(row["id"])} for row in row_data]

    def for_active(value: Any) -> list:
        return [value if rid["equipment"] == active_tab else dash.no_update for rid in raw_data_ids]

    return for_active(row_data), for_active(columns), for_active(options)


@app.callback(
    Output({"type": "equipment-ag-grid", "equipment": MATCH}, "rowData"),
    Output({"type": "equipment-ag-grid", "equipment": MATCH}, "selectedRows"),
    Output({"type": "start-time-input", "equipment": MATCH}, "value"),
    Input({"type": "last-order-dd", "equipment": MATCH}, "value"),
    Input({"type": "schedule-checkbox", "equipment": MATCH}, "value"),
    Input({"type": "equipment-raw-data", "equipment": MATCH}, "data"),
    State({"type": "equipment-ag-grid", "equipment": MATCH}, "selectedRows"),
    prevent_initial_call=True,
)
def update_grid_logic(last_order_id: Any, schedule_checkbox_val: Any, raw_data: Any,
                      current_selected_rows: Any) -> Any:
    """
    Recompute the grid rows, the disabled rows, the selection and the available-from time after the rows are
    loaded or the user changes the last order or the schedule checkbox. In a scheduled equipment the rows up to the last order are disabled, and the
    equipment is available from the end of the lot of the last order.

    :param str last_order_id: Id of the selected last order or material.
    :param list schedule_checkbox_val: Value of the schedule checkbox.
    :param list raw_data: Rows of the equipment store.
    :param list current_selected_rows: Rows previously selected in the grid.
    :return: Tuple of updated rows, new selected rows and available-from value.
    :rtype: tuple
    """
    if not raw_data:
        return [], [], dash.no_update

    trigger_type = ctx.triggered_id.get("type") if ctx.triggered_id else None
    is_target = bool(schedule_checkbox_val and "scheduled" in schedule_checkbox_val)
    last_order_index = -1
    new_start_time = dash.no_update
    if last_order_id:
        new_start_time = ""
        for i, row in enumerate(raw_data):
            if str(row.get("id")) == str(last_order_id):
                last_order_index = i
                end_time = row.get("lot_end_time")
                if end_time and isinstance(end_time, str):
                    new_start_time = (datetime.datetime.fromisoformat(end_time).astimezone()
                                      .replace(tzinfo=None).isoformat(timespec="seconds"))
                break
    if trigger_type == "equipment-raw-data":  # Reloading the rows keeps the available-from time
        new_start_time = dash.no_update

    just_targeted = is_target and trigger_type == "schedule-checkbox"
    just_untargeted = not is_target and trigger_type == "schedule-checkbox"
    selected_ids = {str(r.get("id")) for r in (current_selected_rows or [])}

    updated_rows, new_selection = [], []
    for i, row in enumerate(raw_data):
        row = {**row, "_is_disabled": is_target and i <= last_order_index}
        updated_rows.append(row)
        if row["_is_disabled"] or just_untargeted:
            continue
        if just_targeted or str(row.get("id")) in selected_ids:
            new_selection.append(row)
    return updated_rows, new_selection, new_start_time


@app.callback(
    Output('ag-status', 'children'),
    Output('ag-submit', 'style'),
    Output('ag-start', 'style'),
    Output('ag-refresh', 'style'),
    Output('ag-end', 'style'),
    Output('ag-restart', 'style'),
    Output('tabs', 'children'),
    Output('auction-store', 'data'),
    Output('has_initialized_session', 'data'),
    Input('ag-submit', 'n_clicks'),
    Input('ag-start', 'n_clicks'),
    Input('ag-refresh', 'n_clicks'),
    Input('ag-end', 'n_clicks'),
    Input('ag-restart', 'n_clicks'),
    State('ag-ref', 'value'),
    State('ag-matypes', 'value'),
    State({"type": "schedule-checkbox", "equipment": ALL}, "value"),
    State({"type": "schedule-checkbox", "equipment": ALL}, "id"),
    State({"type": "equipment-ag-grid", "equipment": ALL}, "selectedRows"),
    State({"type": "start-time-input", "equipment": ALL}, "value"),
    State({"type": "start-time-input", "equipment": ALL}, "id"),
    State({"type": "target-tons-input", "equipment": ALL}, "value"),
    State({"type": "target-tons-input", "equipment": ALL}, "id"),
    State('auction-store', 'data'),
    State('preserve-assigned', 'value'),
    State('ag-clock-start', 'value'),
    State('lang', 'data'),
    State('selected-snapshot', 'data'),
    prevent_initial_call=True
)
def handle_auction_actions(ag_create: Any, ag_start: Any, ag_refresh: Any, ag_end: Any, ag_restart: Any,
                           reftxt: Any, matype: Any, checkbox_values: Any, checkbox_ids: Any, all_selected_rows: Any,
                           start_time_values: Any, start_time_ids: Any, target_tons_values: Any,
                           target_tons_ids: Any, auction_data: Any, preserve_assigned: Any,
                           auction_start: str | None = None, lang: str | None = None,
                           selected_snapshot: str | None = None) -> Any:
    """
    Handles all auction-related actions based on button clicks.

    :param ag_create: Number of clicks on Create button.
    :param ag_start: Number of clicks on Start button.
    :param ag_refresh: Number of clicks on Refresh button.
    :param ag_end: Number of clicks on End button.
    :param ag_restart: Number of clicks on Restart button.
    :param reftxt: Reference text for the auction.
    :param matype: Material type (Materials or Orders).
    :param checkbox_values: Schedule-checkbox values per equipment.
    :param checkbox_ids: Pattern-matched ids of the schedule checkboxes.
    :param all_selected_rows: Selected rows of each equipment grid.
    :param start_time_values: Available-from values per equipment.
    :param start_time_ids: Pattern-matched ids of the available-from inputs.
    :param target_tons_values: Target tonnage values per equipment.
    :param target_tons_ids: Pattern-matched ids of the target tonnage inputs.
    :param auction_data: Stored auction data.
    :param preserve_assigned: Value of the Preserve assigned orders checkbox.
    :param auction_start: Auction clock start.
    :param lang: Selected language code.
    :param selected_snapshot: Snapshot selected in the GUI.
    :return: Tuple with updated UI states and data.
    :rtype: tuple
    """
    auction = Auction.model_validate_json(auction_data) if auction_data else _new_auction(selected_snapshot)
    triggered_id = ctx.triggered_id
    tr = Localization.get_translation(lang, translations_key)

    if triggered_id == 'ag-submit' and len(reftxt or "") < 6:
        text = _text(tr, "msg_short_reference",
                     "Auction cannot be created: Reference must be larger than 5 characters: {ref}", ref=reftxt or "")
        return (text,) + (dash.no_update,) * 8
    if triggered_id == 'ag-submit':
        plnts = _get_targeted_from_checkboxes(checkbox_values, checkbox_ids)
        # Source tabs and bidding destinations are independent.
        selected = {(row["source_equipment"], str(row["id"])) for rows in all_selected_rows for row in (rows or [])}
        start_times = {sid["equipment"]: _normalize_start_time_value(value)
                       for sid, value in zip(start_time_ids, start_time_values)}
        target_tons = {tid["equipment"]: value for tid, value in zip(target_tons_ids, target_tons_values)
                       if value not in (None, "")}
        return handle_create_click(
            ag_create, reftxt, matype, selected, plnts, auction,
            {eq: tons for eq, tons in target_tons.items() if eq in plnts},
            {eq: start for eq, start in start_times.items() if eq in plnts and start is not None},
            bool(preserve_assigned), _normalize_start_time_value(auction_start), tr, selected_snapshot,
        )
    # The auction keeps the reference it was created with, even if the field is edited afterwards.
    reftxt = auction.code or reftxt
    if triggered_id == 'ag-start':
        return handle_start_click(ag_start, reftxt, auction, tr)
    elif triggered_id == 'ag-refresh':
        return handle_refresh_click(ag_refresh, reftxt, auction, tr)
    elif triggered_id == 'ag-end':
        return handle_end_click(ag_end, reftxt, auction, tr)
    elif triggered_id == 'ag-restart':
        return handle_restart_click(ag_restart, reftxt, auction, tr)

    return dash.no_update


def handle_create_click(ag_create: Any, reftxt: Any, matype: str, selected: set[tuple[str, str]], plnts: list[str],
                        auction: Auction, target_tons: dict[str, Any], start_times: dict[str, datetime.datetime],
                        preserve_assigned: bool = False, auction_start: datetime.datetime | None = None,
                        tr: dict[str, str] | None = None, selected_snapshot: str | None = None) -> Any:
    """
    Handles the logic when the 'Create Auction' button is clicked.

    :param ag_create: Number of clicks on the Create button.
    :param reftxt: Topic under which the auction will take place.
    :param matype: Material type (Materials or Orders).
    :param selected: Pairs of source equipment name and selected order or material id.
    :param plnts: Scheduled equipment names.
    :param auction: Current auction object.
    :param target_tons: Target tonnage keyed by scheduled equipment name.
    :param start_times: Available-from time keyed by scheduled equipment name.
    :param preserve_assigned: If True, materials assigned to a scheduled equipment only bid to that equipment.
    :param auction_start: Auction clock start.
    :param tr: Translations of the page, None for English.
    :param selected_snapshot: Snapshot selected in the GUI.
    :return: Tuple containing the auction status message, styling options,
             tabs, and serialized auction.
    :rtype: tuple
    """
    current, _, snapshot = _get_page_context(selected_snapshot)
    if snapshot is None or current is None:
        text = _text(tr, "msg_no_snapshot", "No active snapshot is available to resolve the selection.")
        return text, dash.no_update, dash.no_update, dash.no_update, dash.no_update, dash.no_update, dash.no_update, dash.no_update, dash.no_update
    if not plnts:
        text = _text(tr, "msg_no_equipment", "Select at least one equipment to schedule.")
        return text, dash.no_update, dash.no_update, dash.no_update, dash.no_update, dash.no_update, dash.no_update, dash.no_update, dash.no_update

    snpshot = cast(Any, current).strftime("%Y-%m-%dT%H:%M:%S%z")
    try:
        material_weights = _auction_material_weights(cast(Snapshot, snapshot), matype, selected)
        os_mats = list(material_weights)
        initialize_auction(
            topic=reftxt,
            snap_name=snpshot,
            resources=plnts,
            materials=os_mats,
            verbose=0,
            equip_configs={plant: {"start_time": start} for plant, start in start_times.items()},
            auction_start_time=auction_start,
            material_weights=material_weights,
            target_tons=target_tons,
            preserve_assigned=preserve_assigned,
        )
        auction.equip = list(plnts)
        auction.resul = {}
        auction.snapshot = snpshot
        selected_ids = list(dict.fromkeys(item_id for _, item_id in sorted(selected)))
        auction.set_lists(reftxt, selected_ids if matype == "Orders" else os_mats, matype, os_mats)
        auction.auction_status = JobStatus.L

        # Delay to allow auction agents to launch
        time.sleep(len(plnts) + 5)

        text = _text(tr, "msg_created", "The auction {ref} involving {resources} resource(s) and {count} {matype} "
                     "is being created now. Button clicked {clicks} times.",
                     ref=reftxt, resources=len(plnts), count=len(os_mats),
                     matype=_text(tr, "label_" + matype.lower(), matype), clicks=ag_create)
        auction.helper_text = text

        return (text, NO_DISPLAY, DISPLAY_FLEX, dash.no_update, DISPLAY_FLEX,
                DISPLAY_FLEX, dash.no_update, auction.model_dump_json(), dash.no_update)
    except Exception as e:
        text = _text(tr, "msg_error", "An error occurred: {error}", error=e)
        return (text, dash.no_update, dash.no_update, dash.no_update,
                dash.no_update, dash.no_update, dash.no_update,
                dash.no_update, dash.no_update)


def handle_start_click(ag_start: Any, reftxt: Any, auction: Any, tr: dict[str, str] | None = None) -> Any:
    """
    Handles the logic when the 'Start' button is clicked.

    :param ag_start: Number of clicks on the Start button.
    :param reftxt: Topic under which the auction will take place.
    :param auction: Current auction object.
    :param tr: Translations of the page, None for English.
    :return: Tuple containing the auction status message, styling options,
             and current results.
    :rtype: tuple
    """
    producer_config = {
        "bootstrap.servers": KAFKA_IP,
        "linger.ms": 100,
        "acks": "all",
        "message.timeout.ms": 10000
    }
    producer = Producer(producer_config)
    consumer = create_callback_consumer(KAFKA_IP, TOPIC_CALLBACK)

    # smats contains the exact material IDs used to create replicas in both modes.
    numag = len(auction.equip) + len(auction.smats) + 1
    print(f"Calculated {numag} agents for {auction.matype}")

    try:
        start_auction(
            topic=genauction(reftxt),
            verbose=VB,
            producer=producer,
            consumer=consumer,
            num_agents=numag
        )

        consumer.close()
        auction.auction_status = JobStatus.G

    except Exception as e:
        consumer.close()
        print(e)
        auction.auction_status = JobStatus.E
        try:
            delete_topics(topics=[genauction(reftxt)])
        except Exception as cleanup_error:
            print(f"Could not clean failed auction {reftxt}: {cleanup_error}")
        text = _text(tr, "msg_start_failed",
                     "The auction {ref} failed to start, please create a new auction with a different name",
                     ref=reftxt)
        auction.helper_text = text
        return (text, DISPLAY_FLEX, NO_DISPLAY, NO_DISPLAY, NO_DISPLAY,
                dash.no_update, dash.no_update, auction.model_dump_json(), dash.no_update)

    text = _text(tr, "msg_started", "Auction effectively started.")
    auction.helper_text = text
    return (text, dash.no_update, NO_DISPLAY, DISPLAY_FLEX, DISPLAY_FLEX,
            NO_DISPLAY, dash.no_update, auction.model_dump_json(), dash.no_update)

def handle_refresh_click(ag_refresh: Any, reftxt: Any, auction: Any, tr: dict[str, str] | None = None) -> Any:
    """
    Handles the logic when the 'Refresh' button is clicked.

    :param ag_refresh: Number of clicks on the Refresh button.
    :param reftxt: Topic under which the auction will take place.
    :param auction: Current auction object.
    :param tr: Translations of the page, None for English.
    :return: Tuple containing the auction status message, styling options,
             and current results.
    :rtype: tuple
    """
    producer_config = {
        "bootstrap.servers": KAFKA_IP,
        "linger.ms": 100,
        "acks": "all",
        "message.timeout.ms": 10000
    }
    producer = Producer(producer_config)
    consumer = create_callback_consumer(KAFKA_IP, TOPIC_CALLBACK)

    try:
        res = ask_results(
            topic=genauction(reftxt),
            producer=producer,
            consumer=consumer,
            verbose=VB
        )
    finally:
        consumer.close()

    res = normalize_auction_results(res)
    res = _filter_results_to_selected_equipment(res, auction.equip)
    if auction.matype == "Orders":
        _, _, snapshot = _get_page_context(auction.snapshot)
        for job in (job for jobs in res.values() for job in jobs):
            coil = snapshot.get_material(job.get("auction_material_id")) if snapshot is not None else None
            if coil is not None:
                job["auction_order_materials"] = [m.id for m in snapshot.material if m.order == coil.order
                                                  and m.current_equipment == coil.current_equipment]
    auction.auction_status = JobStatus.R
    if res or not auction.resul:
        auction.set_resul(res)

    print(auction.resul)

    # Generate tabs for each equipment
    tabs = []
    if auction.resul:
        for equipment_id in auction.resul.keys():
            tabs.append(dcc.Tab(label=equipment_id, value=equipment_id))

    text = _text(tr, "msg_refreshed", "Updated results {clicks} times, last results update {time}.",
                 clicks=ag_refresh, time=datetime.datetime.now())
    auction.helper_text = text

    return (text, dash.no_update, dash.no_update, dash.no_update,
            dash.no_update, dash.no_update, tabs,
            auction.model_dump_json(), dash.no_update)


def handle_end_click(ag_end: Any, reftxt: Any, auction: Any, tr: dict[str, str] | None = None) -> Any:
    """
    Handles the logic when the 'End' button is clicked.

    :param ag_end: Number of clicks on the End button.
    :param reftxt: Topic under which the auction will take place.
    :param auction: Current auction object.
    :param tr: Translations of the page, None for English.
    :return: Tuple containing the auction status message, styling options,
             and current results.
    :rtype: tuple
    """
    producer_config = {
        "bootstrap.servers": KAFKA_IP,
        "linger.ms": 100,
        "acks": "all",
        "message.timeout.ms": 10000
    }
    producer = Producer(producer_config)

    # End auction using Kafka messages
    topic = genauction(reftxt)

    # Instruct all EQUIPMENT children to exit
    sendmsgtopic(
        producer=producer,
        tsend=topic,
        topic=topic,
        source="UX",
        dest="EQUIPMENT:" + topic + ":.*",
        action="EXIT",
        vb=VB
    )

    # Instruct all MATERIAL children to exit
    sendmsgtopic(
        producer=producer,
        tsend=topic,
        topic=topic,
        source="UX",
        dest="MATERIAL:" + topic + ":.*",
        action="EXIT",
        vb=VB
    )

    # Instruct the LOG of the auction to exit
    sendmsgtopic(
        producer=producer,
        tsend=topic,
        topic=topic,
        source="UX",
        dest="LOG:" + topic,
        action="EXIT",
        vb=VB
    )

    # Small wait for cleanup
    sleep(SMALL_WAIT, producer=producer, verbose=VB)

    # The results stay on screen until Restart.
    text = _text(tr, "msg_ended", "Auction ended on {time}, you may now refresh the page.",
                 time=datetime.datetime.now())
    auction.auction_status = JobStatus.E

    return (text, dash.no_update, dash.no_update, NO_DISPLAY, NO_DISPLAY,
            DISPLAY_FLEX, dash.no_update, auction.model_dump_json(), dash.no_update)


def handle_restart_click(ag_restart: Any, reftxt: Any, auction: Any, tr: dict[str, str] | None = None) -> Any:
    """
    Handles the logic when the 'Restart' button is clicked.

    :param ag_restart: Number of clicks on the Restart button.
    :param reftxt: Topic under which the auction will take place.
    :param auction: Current auction object.
    :param tr: Translations of the page, None for English.
    :return: Tuple containing the auction status message, styling options,
             and current results.
    :rtype: tuple
    """
    if auction.auction_status != JobStatus.E:
        handle_end_click(ag_restart, reftxt, auction, tr)

    auction = _new_auction()

    return (_text(tr, "status_not_started", "Status of the auction: Not started."), DISPLAY_FLEX, NO_DISPLAY,
            NO_DISPLAY, NO_DISPLAY, NO_DISPLAY, [],
            auction.model_dump_json(), False)


def initialize_auction(topic: str, snap_name: str, resources: list,
                       materials: list, verbose: int, equip_configs: dict,
                       material_weights: dict[str, float] | None = None,
                       auction_start_time: datetime.datetime | None = None,
                       target_tons: dict[str, Any] | None = None,
                       preserve_assigned: bool = False) -> tuple[str, int]:
    """
    Starting the auction creation.

    :param topic: Topic for the auction.
    :param snap_name: Name of the relevant snapshot.
    :param resources: List of interesting resources for the auction.
    :param materials: List of interesting materials for the auction.
    :param verbose: Verbosity level.
    :param equip_configs: Per-equipment settings keyed by equipment name, such as the available-from time.
    :param material_weights: Tonnage keyed by auctioned material id.
    :param auction_start_time: Auction clock start.
    :param target_tons: Target tonnage keyed by equipment name.
    :param preserve_assigned: If True, materials assigned to one of the resources only bid to that resource.
    :return: Topic name of the auction and number of agents.
    :rtype: tuple
    """
    admin_client = AdminClient({"bootstrap.servers": KAFKA_IP})
    producer_config = {
        "bootstrap.servers": KAFKA_IP,
        'linger.ms': 100,
        'acks': 'all'
    }
    producer = Producer(producer_config)

    # Get equipment IDs from site structure
    lres = []
    configs_by_id = {}
    tons_by_id = {}

    for name in resources:
        equip_obj = state.get_site().get_equipment_by_name(name)
        if equip_obj is None:
            continue
        equip_id = equip_obj.get_equipment_id()
        lres.append(equip_id)

        if name in equip_configs:
            configs_by_id[equip_id] = equip_configs[name]
        if target_tons and name in target_tons:
            tons_by_id[str(equip_id)] = target_tons[name]

    return create_auction(
        equipments=lres,
        producer=producer,
        admin_client=admin_client,
        snapshot=snap_name,
        act=topic,
        verbose=verbose,
        materials=materials,
        equip_configs=configs_by_id,
        auction_start_time=auction_start_time,
        material_weights=material_weights,
        target_tons=tons_by_id,
        preserve_assigned=preserve_assigned,
    )


@app.callback(
    Output('tab-content', 'children'),
    Input('tabs', 'value'),
    Input('auction-store', 'data'),
    Input('lang', 'data')
)
def render_tab_content(selected_tab: Any, auction_data: Any, lang: str | None = None) -> Any:
    """
    Renders content for the selected results tab.

    :param selected_tab: The selected tab value.
    :param auction_data: Stored auction data.
    :param lang: Selected language code.
    :return: HTML content for the tab.
    :rtype: dash.html.Div
    """
    tr = Localization.get_translation(lang, translations_key)
    no_results = html.Div(_text(tr, "no_results", "No results available yet."))
    if not auction_data:
        return no_results

    auction = Auction.model_validate_json(auction_data)
    if selected_tab not in auction.resul and auction.resul:
        selected_tab = next(iter(auction.resul))
    if not selected_tab:
        return no_results

    if selected_tab in auction.resul:
        jobs = auction.resul[selected_tab]
        return make_ag_grid_for_equipment(selected_tab, jobs, tr)

    return html.Div(_text(tr, "no_results_equipment", "No results for this equipment."))

@app.callback(
    Output("download-csv", "data"),
    Input("download-btn", "n_clicks"),
    State('tabs', 'value'),
    State('auction-store', 'data'),
    State('lang', 'data'),
    prevent_initial_call=True
)
def download_equipment_csv(n_clicks: Any, selected_tab: Any, auction_data: Any, lang: str | None = None) -> Any:
    """
    Handles CSV download for the selected equipment.

    :param n_clicks: Number of button clicks.
    :param selected_tab: The selected tab value.
    :param auction_data: Stored auction data.
    :param lang: Selected language code.
    :return: CSV download data.
    """
    if not auction_data:
        return dash.no_update

    auction = Auction.model_validate_json(auction_data)
    # Until a tab is clicked the first equipment is the one on screen.
    if selected_tab not in auction.resul and auction.resul:
        selected_tab = next(iter(auction.resul))

    if selected_tab in auction.resul:
        rows, columns = _result_grid(auction.resul[selected_tab], Localization.get_translation(lang, translations_key))
        df = pd.DataFrame(rows, columns=[column["field"] for column in columns])
        df.columns = [column["headerName"] for column in columns]
        return dcc.send_data_frame(df.to_csv, f"eq_{selected_tab}_{auction.code}.csv", index=False)

    return dash.no_update


@app.callback(
    Output("agp-title", "children"),
    Output("ag-cont_item-matypes", "children"),
    Output("ag-submit", "children"),
    Output("ag-start", "children"),
    Output("ag-refresh", "children"),
    Output("ag-end", "children"),
    Output("ag-restart", "children"),
    Output("ag-ref-label", "children"),
    Output("ag-clock-label", "children"),
    Output("ag-process-label", "children"),
    Output("ag-h2section-status", "children"),
    Output("preserve-assigned", "options"),
    Output("ag-status", "children", allow_duplicate=True),
    Input("lang", "data"),
    State("auction-store", "data"),
    prevent_initial_call="initial_duplicate",
)
def update_page_localization(lang: str, auction_data: Any = None) -> Any:
    """
    Updates the static text elements on the page based on the selected language.

    :param lang: Selected language code.
    :param auction_data: Stored auction data; the status is only translated before an auction is created.
    :return: List of updated text elements.
    :rtype: list
    """
    translation = Localization.get_translation(lang, translations_key)
    return (
        Localization.get_value(translation, "title", "Short term planning"),
        Localization.get_value(translation, "schedule_based_on", "Schedule based on: "),
        Localization.get_value(translation, "btn_create", "Create Auction"),
        Localization.get_value(translation, "btn_start", "Start Auction"),
        [html.Span(className="material-symbols-outlined", children="refresh"),
         " " + Localization.get_value(translation, "btn_refresh", "Refresh Results")],
        Localization.get_value(translation, "btn_end", "End Auction"),
        Localization.get_value(translation, "btn_restart", "Restart"),
        Localization.get_value(translation, "reference", "Reference Name:"),
        Localization.get_value(translation, "clock_start", "Auction clock start (optional)"),
        Localization.get_value(translation, "process", "Process:"),
        Localization.get_value(translation, "status", "Status"),
        [{"label": " " + Localization.get_value(translation, "preserve_assigned", "Preserve assigned orders"),
          "value": "preserve"}],
        dash.no_update if auction_data else
        Localization.get_value(translation, "status_not_started", "Status of the auction: Not started."),
    )


@app.callback(
    Output({"type": "schedule-checkbox", "equipment": ALL}, "options"),
    Output({"type": "last-order-label", "equipment": ALL}, "children"),
    Output({"type": "start-time-label", "equipment": ALL}, "children"),
    Output({"type": "target-tons-label", "equipment": ALL}, "children"),
    Input("lang", "data"),
    State({"type": "schedule-checkbox", "equipment": ALL}, "id"),
)
def update_equipment_localization(lang: str, checkbox_ids: Any) -> Any:
    """
    Updates the labels of the equipment tabs based on the selected language.

    :param lang: Selected language code.
    :param checkbox_ids: Pattern-matched ids of the schedule checkboxes, one per equipment.
    :return: Tuple of checkbox options and label texts, one entry per equipment.
    :rtype: tuple
    """
    translation = Localization.get_translation(lang, translations_key)
    options = [{"label": " " + Localization.get_value(translation, "schedule_equipment", "Schedule equipment"),
                "value": "scheduled"}]
    texts = [Localization.get_value(translation, key, default) for key, default in
             (("last_order", "Last order: "), ("available_from", "Available from: "), ("target_tons", "Target Tons: "))]
    return [options for _ in checkbox_ids], *([text for _ in checkbox_ids] for text in texts)

@app.callback(
    Output("ag-matypes", "options"),
    Input("lang", "data")
)
def update_radio_options_localization(lang: str) -> Any:
    """
    Updates the radio options for the material type selection based on the selected language.

    :param lang: Selected language code.
    :return: List of updated radio options.
    :rtype: list
    """
    translation = Localization.get_translation(lang, translations_key)
    return [
        {'label': Localization.get_value(translation, "label_materials", "Materials"), 'value': 'Materials'},
        {'label': Localization.get_value(translation, "label_orders", "Orders"), 'value': 'Orders'}
    ]


GuiUtils.create_snapshot_callbacks(translations_key)
