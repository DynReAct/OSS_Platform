import traceback
import types
from datetime import datetime, timedelta, date, timezone
from math import floor
from typing import Literal, Any, Sequence, Mapping, get_args
import json

import dash
import pandas as pd
from dash import html, callback, Input, Output, dcc, State, ctx, no_update, clientside_callback, ClientsideFunction, ALL
import plotly.express as px
import dash_ag_grid as dash_ag
from dash.development.base_component import Component
from pydantic import BaseModel, TypeAdapter

from dynreact.base.EnergyService import EnergyService, EnergyKpiService
from dynreact.base.LotsOptimizer import LotsOptimizer, LotsOptimizationAlgo, LotsOptimizationState
from dynreact.base.PlantPerformanceModel import PlantPerformanceModel
from dynreact.base.ResultsPersistence import ResultsPersistence
from dynreact.base.SnapshotProvider import OrderInitMethod, SnapshotProvider
from dynreact.base.impl.DatetimeUtils import DatetimeUtils
from dynreact.base.impl.MaterialAggregation import MaterialAggregation
from dynreact.base.impl.ModelUtils import ModelUtils
from dynreact.base.model import Equipment, Order, Lot, ProductionPlanning, ProductionTargets, EquipmentProduction, \
    MidTermTargets, ObjectiveFunction, Process, TargetLotSize, ProcessLotCreationSettings, OrderAssignment, \
    PlannedWorkingShift, Snapshot, Site, MaterialClass, EnergyType, EnergyKpi
from pydantic.fields import FieldInfo

from dynreact.app import state, config
from dynreact.auth.authentication import dash_authenticated
from dynreact.gui.gui_utils import GuiUtils
from dynreact.gui.pages.components import prepare_lots_for_lot_view, lots_view, ltp_init_dialog, lots_view_options
#from dynreact.gui.pages.optimization_listener import FrontendOptimizationListener
from dynreact.lots_optimization import FrontendOptimizationListener

dash.register_page(__name__, path="/lots/create2")
translations_key = "lots2"


# TODO option to record optimizaiton history including lots information and possibility to replay/step to specific optimization steps
# TODO option to initialize optimization from existing result
# TODO init method existing solution
def layout(*args, **kwargs):
    # init_stores(*args, **kwargs)
    process: str|None = kwargs.get("process")  # should also trigger process selction via dash_app
    running, running_proc = check_running_optimization()
    if running:
        process = running_proc
    iterations: int = int(kwargs.get("iterations", 100))  # TODO configurable default per process step?
    horizon: int = int(kwargs.get("horizon", 24))  # planning horizon in hours
    init_method: Literal["heuristic", "duedate"] = kwargs.get("init")
    if init_method is None:
        init_method = "heuristic"
    tab: Literal["targets", "orders", "settings"] = kwargs.get("tab")
    if tab is None:
        tab = "targets"
    #horizon: int = int(kwargs.get("horizon", 24))  # planning horizon in hours # required at all?
    site = state.get_site()
    excluded_processes = [] if site.lot_creation is None or site.lot_creation.processes is None else \
            [proc for proc, config in site.lot_creation.processes.items() if config.plannable == False]
    procs = [p for p in site.processes if p.name_short not in excluded_processes]
    snap = GuiUtils.format_snapshot(kwargs["snapshot"], None, state=state) if "snapshot" in kwargs else None
    layout = html.Div([
        html.H1("Lot creation", id="lots2-title"),
        # ======= Top row: snapshot and process selector =========
        html.Div([
            html.Div([html.Div("Snapshot: "), GuiUtils.create_snapshots_selector_prev_next(translations_key)]),
            html.Div([html.Div("Process: ", id="lots2-process-selector-label"), GuiUtils.create_process_selector(translations_key, set_options=True)]),
            # TODO display here the state of the optimization for the selected process
            # has it been run yet, which settings, etc.?
            # html.Div([html.Div("Results: "), html.Div(id="create_result")]),
            html.Div([
                html.Progress(),
                html.Div("Optimization running", id="lots2-running-label")
            ], id="lots2-running-indicator", hidden=True),
            html.Div([
                dcc.Link(html.Button("View solutions", id="lots2-link-sol-btn", className="dynreact-button"), id="lots2-link-solutions", href="/dash/lots/planned", target="_blank")
            ], id="lots2-link-solutions-wrapper", hidden=True),
        ], className="lots2-selector-flex"),
        html.Div([
            # ===== Settings tabs =========
            html.Div([
                html.Div([
                    html.Button("Targets", id="lots2-tabbutton-targets", className="lots2-tab-button", title="Specify the production targets per plant"),
                    html.Button("Orders", id="lots2-tabbutton-orders", className="lots2-tab-button",title="Fill the order backlog"),
                    html.Button("Optimization", id="lots2-tabbutton-settings", className="lots2-tab-button",
                                title="Select the optimization settings, such as initialization method and number of iteration, and start the optimization"),
                    html.Div()
                ], className="lots-settings-header"),
                html.Div([
                    html.Div(targets_tab(horizon), id="lots2-tab-targets", hidden=True),
                    html.Div(orders_tab(), id="lots2-tab-orders", hidden=True),
                    html.Div(settings_tab(init_method, iterations), id="lots2-tab-settings", hidden=True),
                ], className="lots-settings-body"),
                html.Div([
                    html.Button("Back", id="lots2-tabsnav-prev", className="dynreact-button dynreact-button-small", title="Previous tab"),
                    html.Button("Next", id="lots2-tabsnav-next", className="dynreact-button dynreact-button-small", title="Next tab"),
                ], className="lots-settings-nav")
            ], id="lots2-settings-tabs", className="lots2-settings-tabs", hidden=True),  # hidden iff snapshot or process are unselected

            # For some reason this graph does not work when embedded into something else...
            #html.Div([
            #    html.H3("Objectives"),
                html.Div(
                    dcc.Graph(id="lots2-creation-objectives", config={"displayModeBar": False}, style={"height": 300}),
                    className="lots2-creation-graph", id="lots2-creation-graph")
            #    ])
        ], className="lots2-control-row"),
        lots_view("lots2", *args, **kwargs),
        ltp_init_dialog("lots2"),
        # ========= Stores ================
        dcc.Store(id="lots2-active-tab", data=tab),  # Literal["targets", "orders", "settings"]
        dcc.Store(id="lots2-iterations", data=str(iterations), storage_type="memory"),  # Literal["targets", "orders", "settings"]
        dcc.Store(id="lots2-planning-itv-start", storage_type="memory"),  # datetime   # receives the value from the datetime selector
        dcc.Store(id="lots2-planning-itv-start2", storage_type="memory"),  # datetime  # initializes the datetime selector
        dcc.Store(id="lots2-orders-data", storage_type="memory"),  # a dict with keys "snapshot", "process", "orders_selected_cnt", "orders_selected_weight"
        dcc.Store(id="lots2-orders-backlog-structure-data", storage_type="memory"),  # { mat category id: { name: str, classes: { mat class id: {name: cl name, weight: aggregated weight} } } }
        dcc.Store(id="lots2-lots-data", storage_type="memory"),    # rowData, list of dicts, one row per lot; input for swim lane
        dcc.Store(id="lots2-objectives-history", storage_type="memory"),     # optimization results, objective function
        dcc.Store(id="lots2-target-weight", data=0, storage_type="memory"),  # number in tons; updated only on tab change and process change
        dcc.Store(id="lots2-dummy-undefined", storage_type="memory"),
        dcc.Store(id="lots2-shifts", storage_type="memory"),
        #     result_data = {
        #         "ltp_start_time": datetime,
        #         "ltp_solution_id": str,
        #         "planning_start_time": datetime,
        #         "planning_start_by_equipment": dict[int, datetime],
        #         "targets": ProductionTargets,
        #         "ltp_solution": MidTermTargets
        #     }
        dcc.Store(id="lots2-ltp-selected-solution", storage_type="memory"),  # serialized solution + some metadata tbd
        #     settings = {
        #         plant_id: {
        #             total_value: float|int,
        #             predecessor_lot: str|None,
        #             lot_range: tuple[float, float]|None
        #         }
        #     }
        dcc.Store(id="lots2-plant-settings", storage_type="memory"),  # dictionary
        dcc.Store(id="lots2-active-plants", storage_type="memory", data=tuple()),    # Sequence[int], never None

        dcc.Interval(id="lots2-interval", interval=3_600_000),  # for polling when optimization is running

        # Material structure setpoints
        ####################
        structure_portfolio_popup(111222),
        dcc.Store(id="lots2-material-setpoints-user", data=None, storage_type="memory"),  # dictionary
        dcc.Store(id="lots2-material-setpoints-ltp-row", data=None, storage_type="memory"),  # dictionary; changes upon row selection in ltp-popup
        dcc.Store(id="lots2-material-setpoints-ltp", data=None, storage_type="memory"),  # dictionary; changes upon clicking Accept in ltp-popup
        dcc.Store(id="lots2-material-setpoints-memory", storage_type="memory"),  # dictionary; seldom None; consolidated from user and ltp version
        dcc.Store(id="lots2-material-setpoints", data=None, storage_type="memory"), # dictionary; the final material structure selected
        # Same as above, but intended for display to the user
        #  { mat category id: { name: str, classes: { mat class id: {name: cl name, weight: aggregated weight} } } }
        dcc.Store(id="lots2-material-setpoints-repr", data=None, storage_type="memory"), # version for display
        dcc.Store(id="lots2-material-setpoints-ltp-repr", storage_type="memory"),  # version for display
        ####################

        dcc.Store(id="lots2-custom-priority-store", data=None, storage_type="memory"),
    ], id="lots2")
    return layout


def targets_tab(horizon: int):
    #checklist_dict = [{"label": "Use lot weight range ?", "value": ""}]
    checklist_dict = [{"value": ""}]    # unchecked

    return [
        html.Div([
            html.Div("Planning horizon", id="lots2-horizon-label"),
            html.Div([
                dcc.Input(type="number", id="lots2-horizon-hours", min=1, max=1024, value=horizon),
                html.Div("hours", id="lots2-horizon-label-hours")
            ])
        ], className="lots2-horizon"),
        html.Br(),
        html.Div([
            html.Div("Planning start", id="lots2-planning-start-label"),
            dcc.Input(type="date", id="lots2-planning-itv-start-date"),
            dcc.Input(type="time", id="lots2-planning-itv-start-time")
        ], className="lot2-planning-start"),
        html.Div([
            html.Div([
                html.H4("Target production / t", id="lots2-target-amount-header"),
                html.Div([
                    html.Button("Initialize: LTP", id="lots2-targets-init-ltp", className="dynreact-button dynreact-button-small", title="Derive from long term planning."),
                    # html.Button("Initialize: lots", id="lots2-targets-init-lots", className="dynreact-button dynreact-button-small", title="Derive from currently planned lots."),
                ], className="lots2-target-buttons"),
                html.Div([
                    html.Div(dcc.Checklist(id="lots2-check-use-lot-range", options=checklist_dict, value=[], className="lots2-checkbox")),
                    html.Div("Use lot weight range ?", id="lots2-check-use-lot-range-label",
                             title="Check to specify target weight ranges for the new lots to be created."),
                ], className="lots2-use-range-checkbox"),
                html.Div([
                    html.Div(dcc.Checklist(id="lots2-check-append_to_lot", options=checklist_dict, value=[],className="lots2-checkbox")),
                    html.Div("Append to existing lots?", id="lots2-check-append_to_lot-label",
                             title="Instead of creating new lots, add orders to an existing lot (select via \"Previous lot\" column)"),
                ], className="lots2-use-range-checkbox"),
                html.Div(id="lots2-details-plants", className="lots2-plants-targets grid-items-4"),
                html.Div([
                    html.Span("Total production: ", id="lots2-plant-targets-sum-label"),
                    html.Span(id="lots2-plant-targets-sum"),
                    html.Span("t"),
                ]),
                html.Div([
                    html.Div("Structure planning: ", id="lots2-check-material-planning-label"),
                    dcc.Checklist(id="lots2-check-material-planning", options=checklist_dict, value=[""])
                ], className="lots2-structure-toggle"), #
                html.Div([
                    html.Div(html.Button("Structure planning", id="lots2-structure-btn", className="dynreact-button"), className="lots2-target-buttons2"),
                    #html.Div(dcc.Textarea(id="lots2-structure-logging", value="", className="lots2-textarea")),
                    html.Div(id="lots2-materials-state"),
                ], id="lots2-materials-panel"),

                # html.Div(dcc.Input(type="number", id="lots2-structure-sum", style={"visibility": "hidden"}))
                #html.Div(dcc.Input(type="number", id="lots2-structure-sum", style={"visibility": "visible"}))
            ]), html.Div([
                html.H4("Plant performance models"),
                html.Div(id="lots2-details-performance-models", className="lots2-performance-models")
            ], id="lots2-details-performance-wrapper", hidden=True),
        ], className="lots2-production-performance-split"),
    ]


def orders_tab():
    checklist_dict = [{"value": ""}]    # unchecked
    return [
        html.Div([
            html.Div([
                html.H4("Order backlog", id="lots2-orders-backlog-header", title="Select orders for scheduling from the order backlog."),

                html.Div([
                    html.Span("Selected orders:", id="lots2-orders-backlog-count-label"),
                    html.Span(id="lots2-orders-backlog-count", className="left-space"),
                    html.Span(", total weight:", id="lots2-orders-backlog-weight-acc-label"),
                    html.Span(id="lots2-orders-backlog-weight-acc", className="left-space"),
                    html.Span("t (target:", id="lots2-orders-backlog-target-weight-label"),
                    html.Span(id="lots2-orders-backlog-target-weight", className="left-space"),
                    html.Span("t)")
                ], className="lots2-orders-selection-overview"),
                html.Br(),
                html.Div([
                    html.Span("Planning interval start:", id="lots2-itv-start-label"),
                    html.Span("", id="lots2-itv-start", className="left-space")
                ])
            ]),
            html.Div([
                html.Div([
                    html.Div("Backlog structure:", id="lots2-backlog-structure-widget-label"),
                    html.Div([
                        html.Div(id="lots2-backlog-structure-widget")
                    ]),
                ], className="lots2-orders-structure-subflex")
            ], id="lots2-orders-structure-overview")  # , hidden=True)  # only shown when structure targets are active
        ], className="lots2-orders-structure-flex"),

        html.Fieldset([
            html.Legend("Initialize orders", id="lots2-orders-backlog-init-label"),
            html.Div([
                html.Div("Select all available orders:", title="Add available orders to backlog", id="lots2-orders-backlog-init2-label"),
                html.Div(html.Button("Init", id="lots2-orders-backlog-init2", className="dynreact-button dynreact-button-small"), title="Add available orders to backlog"),
                html.Div(),
                html.Div("Clear backlog:", title="Clear order backlog", id="lots2-orders-backlog-clear2-label"),
                html.Div(html.Button("Clear", id="lots2-orders-backlog-clear2", className="dynreact-button dynreact-button-small"), title="Clear order backlog"),
                html.Div(),
            ], className="lots2-orders-init-menu2"),
        ]),

        html.Fieldset([
            html.Legend("Initialize orders"),
            html.Div([
                html.Div("Method:"),
                dcc.Dropdown(id="lots2-orders-init-method", className="lots2-orders-init-method", options=[
                    {"value": "active_process", "label": "Process", "title": "Select all orders at the selected processing stage"},
                    {"value": "active_plant", "label": "Plant", "title": "Select all orders located at the process plants"},
                    {"value": "inactive_lots", "label": "Inactive lots", "title": "Select orders assigned to inactive lots for the selected process"},
                    {"value": "active_lots", "label": "Active lots",  "title": "Select orders assigned to active lots for the selected process"},
                    # current_planning is not a good id here, would be better suited to active_lots
                    {"value": "current_planning", "label": "All lots", "title": "Select orders currently assigned to lots for the selected process"},
                ])
            ], className="lots2-orders-init-menu"),
            html.Div([
                html.Div([
                    html.Div("Exclude processed lots:", title="Exclude lots currently being processed?"),
                    html.Div(dcc.Checklist(options=[""], value=[""], id="lots2-init-submenu-processedlots-value"), title="Exclude lots currently being processed?"),
                    # Note: this one is always selected and disabled if the one above is selected
                    #html.Div("Exclude processed orders:", title="Exclude orders currently being processed?"),
                    #html.Div(dcc.Checklist(options=[""], value=[""], id="lots2-init-submenu-processedorders-value"), title="Exclude orders currently being processed?"),

                    # The two below should only be visible if method is active_process or active_plant
                    html.Div("Exclude active lots:", title="Exclude orders that are currently assigned to an active lot?", id="lots2-init-submenu-activelots-label"),
                    html.Div(dcc.Checklist(options=[""], value=[""], id="lots2-init-submenu-activelots-value"), title="Exclude orders that are currently assigned to an active lot?",  id="lots2-init-submenu-activelots"),
                    html.Div("Exclude released lots:", title="Exclude orders from lots that have been released for production?", id="lots2-init-submenu-releasedlots-label"),
                    html.Div(dcc.Checklist(options=[""], value=[""], id="lots2-init-submenu-releasedlots-value"), title="Exclude orders from lots that have been released for production?",
                             id="lots2-init-submenu-releasedlots"),
                    html.Div("Exclude all lots:", title="Exclude orders that are currently assigned to any lot?", id="lots2-init-submenu-alllots-label"),
                    html.Div(dcc.Checklist(options=[""], value=[], id="lots2-init-submenu-alllots-value"), title="Exclude orders that are currently assigned to any lot?",  id="lots2-init-submenu-alllots")
                ], className="lots2-orders-init-submenu1"),  # visible if and only if a main method is selected
                html.Div([
                    html.Div("Include lots from previous processes:", title="Include orders from active lots at previous process stages?"),
                    html.Div(dcc.Dropdown(id="lots2-init-prev-proc-selector_lot", className="lots2-order-lots-selector", multi=True)),
                    html.Div("Include all orders from previous processes:", title="Include orders from previous process stages, irrespectively of their planning status"),
                    html.Div(dcc.Dropdown(id="lots2-init-prev-proc-selector_all", className="lots2-order-lots-selector", multi=True))
                ], className="lots2-orders-init-submenu1")
            ], id="lots2-orders-init-submenu", className="lots2-orders-init-submenu", hidden=True),
            html.Div([
                html.Div(html.Button("Init", id="lots2-orders-backlog-init", className="dynreact-button dynreact-button-small"), title="Initialize orders from backlog"),
                html.Div(html.Button("Clear", id="lots2-orders-backlog-clear", className="dynreact-button dynreact-button-small"), title="Clear order backlog"),
            ], className="lots2-orders-init-buttons")
        ], className="lots2-orders-grouped-menu", hidden=True),

        # TODO hideable?, use icon (https://wiki.selfhtml.org/wiki/SVG/Tutorials/Icons)
        html.Fieldset([
            html.Legend("Lot-based selection", id="lots2-orders-lots-label"),
            html.Div([
                html.Div([
                    html.Div("Processes:", id="lots2-oders-lots-processes-label"),
                    dcc.Dropdown(id="lots2-oders-lots-processes", className="lots2-order-lots-selector", multi=True),
                    html.Div("Lots:", id="lots2-oders-lots-lots-label"),
                    dcc.Dropdown(id="lots2-oders-lots-lots", className="lots2-order-lots-selector", multi=True),
                    html.Div(["(", html.Div(id="lots2-orders-lots-order-selected"), "/", html.Div(id="lots2-orders-lots-order-total"),
                              html.Span("selected)", id="lots2-orders-lots-selected-str")], className="flex"),
                    html.Div(html.Button("Select orders", id="lots2-orders-backlog-add-logs",
                             className="dynreact-button dynreact-button-small", disabled=True), title="Add orders from selected lots to backlog"),
                    html.Div(html.Button("Deselect orders", id="lots2-orders-backlog-rm-logs",
                             className="dynreact-button dynreact-button-small", disabled=True), title="Remove orders from selected lots from backlog"),
                ], className="lots2-orders-lots-editor")
            ]) #, id="lots2-orders-backlog-settings")
        ], className="lots2-orders-grouped-menu"),
        html.Fieldset([
            html.Legend("Table operations", id="lots2-orders-backlog-table-header"),
            html.Div([
                html.Div([
                    html.Div("Backlog operations: ", id="lots2-orders-backlog-table-label2"),
                    # html.Div(html.Button("Clear", id="lots2-orders-backlog-clear", className="dynreact-button dynreact-button-small"),
                    #         title="Clear order backlog"),
                    html.Div(html.Button("Select visible", id="lots2-orders-select-visible",
                                         className="dynreact-button dynreact-button-small"),
                             title="Select all orders currently visible in the table. Set a column filter to restrict the visible orders/rows first."),
                    html.Div(html.Button("Deselect visible", id="lots2-orders-deselect-visible",
                                         className="dynreact-button dynreact-button-small"),
                             title="Deselect all orders currently visible in the table. Set a column filter to restrict the visible orders/rows first."),
                    html.Div(html.Button("Clear table filters", id="lots2-orders-clear-table-filters",
                                         className="dynreact-button dynreact-button-small"),  title="Clear table filters and show all rows."),
                    # html.Div(html.Button("Reset", id="lots2-orders-backlog-reset", className="dynreact-button dynreact-button-small"),
                    #         title="Reset order backlog to default selection"),
                    # TODO html.Div(html.Button("Undo", id="create-orders-backlog-undo", className="dynreact-button"))
                ], className="lots2-orders-backlog-settings-buttons"),
                html.Br(),
                html.Div([
                    html.Div(dcc.Checklist(id="lots2-check-hide-released-lots", options=order_backlog_checklist_options(None),
                                           value=["hide_released", "hide_unavailable", "hide_next_procs"],
                                           className="lots2-checkbox"))
                ], className="lots2-use-range-checkbox"),
            ])  # , id="lots2-orders-backlog-settings")
        ], className="lots2-orders-grouped-menu"),
        html.Br(),
        dash_ag.AgGrid(
            id="lots2-orders-table",
            columnDefs=[{"field": "id", "pinned": True}],
            rowData=[],
            getRowId="params.data.id",
            className="ag-theme-alpine",  # ag-theme-alpine-dark
            style={"height": "70vh", "width": "80vw", "margin-bottom": "5em"},
            columnSizeOptions={"defaultMinWidth": 125, "defaultMaxWidth": 150},  # important to set, since the sizeToFit is applied the first time when the grid is not visible yet
            columnSize="sizeToFit",   # need to reset this whenever the column definitions change
            #columnSize="responsiveSizeToFit",  # super annoying; but sizeToFit is not enough, since this is called already when the grid is still empty
            # tooltipField is not used, but it must match an existing field for the tooltip to be shown
            defaultColDef={"tooltipComponent": "CoilsTooltip", "tooltipField": "id"},
            dashGridOptions={"rowSelection": "multiple", "suppressRowClickSelection": True, "animateRows": False,}
                             #"tooltipShowDelay": 2_000, "tooltipInteraction": True,
                             #"popupParent": {"function": "setCoilPopupParent()"}},
            # "autoSize"  # "responsiveSizeToFit" => this leads to essentially vanishing column size
        ),

        html.Div(id="lots2-details-orders", className="lots2-details-orders"),

        # By default, we hide those orders, but the user may decide to display them
        html.Div(id="lots2-details-orders-hidden", className="lots2-details-orders", hidden=True),

        html.Fieldset([
            html.Legend("Custom orders priority", id="lots2-custom-priority-header"),
            html.Br(),
            html.Div([
                html.Div("Custom priority configuration: ", id="lots2-custom-prio-config-label"),
                html.Div(html.Button("Open custom priority", id="lots2-orders-custom-priority-open", title="Set custom orders priority in the table.",
                                     className="dynreact-button dynreact-button-small")),
                html.Div(html.Button("Clear custom priority", id="lots2-orders-custom-priority-clear", title="Clear custom orders priority in the table.",
                                     className="dynreact-button dynreact-button-small")),
                html.Div(html.Button("Save custom priority", id="lots2-orders-custom-priority-save",title="Save custom orders priority for use in optimisation.",
                                     className="dynreact-button dynreact-button-small")),
                html.Div(dcc.Textarea(id='lots2-prio-logging', value='', className="lots2-prio-textarea")) #&&&&
            ], className="lots2-orders-custom-prio-buttons"),

        ], className="lots2-custom-priority-config"),
        html.Br(),
        dash_ag.AgGrid(
            id="lots2-orders-custom-priority-table",
            columnDefs=[{"field": "id", "pinned": True},
                        {"field": "priority", "headerName": "Priority"},
                        {"field": "custom_priority", "headerName": "Custom Priority", "editable": True,
                        # 'cellEditor': 'agSelectCellEditor',
                        # 'cellEditorParams': {'values': [0, 1]},
                         'cellEditor': 'agNumberCellEditor',
                         'cellEditorParams': {'min': 0, 'max': 1},
                         "cellStyle": {'background-color': 'lightblue'}
                        },
                       ],
            rowData=[],
            getRowId="params.data.id",
            className="ag-theme-alpine",  # ag-theme-alpine-dark
            style={"height": "70vh", "width": "40vw", "margin-bottom": "5em"},
            columnSizeOptions={"defaultMinWidth": 125},
            columnSize="responsiveSizeToFit",
            # tooltipField is not used, but it must match an existing field for the tooltip to be shown
            defaultColDef={"tooltipComponent": "CoilsTooltip", "tooltipField": "id"},
            dashGridOptions={"rowSelection": "multiple", "suppressRowClickSelection": True, "animateRows": False,
                             "tooltipShowDelay": 100, "tooltipInteraction": True,
                             "popupParent": {"function": "setCoilPopupParent()"}},
        ),

    ]


def settings_tab(init_method: Literal["heuristic", "duedate", "snapshot", "result"]|None, iterations: int):
    energy_kpis = state.get_energy_kpi_services()
    energy_types = set([kpi.energy_type for kpi in energy_kpis.values()])
    energy_predictors: Mapping[EnergyType: EnergyService] ={k:v for k,v in {et: state.get_energy_service(et) for et in energy_types}.items() if v is not None}
    energy_kpis = {k:v for k,v in energy_kpis.items() if v.energy_type in energy_predictors}
    energy_kpi_comp_label = None
    energy_kpi_comp = None
    if len(energy_kpis) > 0:
        energy_kpi_comp_label = html.Div("Energy KPIs:")
        energy_kpi_comp = html.Div([
            html.Div(dcc.Checklist(options=[{"value": "", "label": service, "description": f"Use energy KPI service {service}?"}],
                     value=[""], id={"id": "lots2-energy-kpis", "service": service}),
                     title=f"Use energy KPI service {service}?") for service in energy_kpis.keys()
        ])
    return [
        html.H4("Lot creation settings", id="lots2-opti-tab-header"),

        # Initialization
        html.Div([
            html.Div("Initialization: ", id="lots2-opti-tab-init",
                     title="Specify the algorithm for the initialization of the lot creation."),
            dcc.Dropdown(id="lots2-init-selector", options=init_method_options(None),
                         value=init_method, className="lots2-init-selector"),
            # Existing results
            html.Div([
                html.Div("Solution:", id="lots2-existing-sols-label"),
                dcc.Dropdown(id="lots2-existing-sols")
            ], id="lots2-init-results-selector", className="lots2-existing-sol-selector lots2-panel-col", hidden=True),  # classes do not exist yet
            html.Div("Selected orders:", id="lots2-num-orders-label",
                     title="Number of orders selected for the lot creation"),
            html.Div(id="lots2-num-orders"),
            html.Div("Iterations:", id="lots2-iterations-value-label",
                     title="Specify the maximum number of optimization iterations to run."),
            html.Div([
                html.Div(id="lots2-iterations-value"),
                # Note that 0 iterations actually makes sense... it will result in an optimized arrangement into lots of the selected orders, without altering the order
                dcc.Input(type="range", id="lots2-num-iterations", min=0, max=1000, value=iterations, list="lots2-iterations-options")
            ], className="lots2-iterations-view"),
            energy_kpi_comp_label, energy_kpi_comp,
            html.Div("Comment:", id="lots2-comment-label",
                     title="Add a comment, explaining for instance the settings applied (target weights, orders included, etc)"),
            html.Div(
                html.Div(dcc.Textarea(rows=1, cols=10, placeholder="Add a comment", id="lots2-comment", value="",
                                      title="Add a comment, explaining for instance the settings applied (target weights, orders included, etc)"))),
            html.Div("Store:", id="lots2-store-results-label", title="Store results?"),
            html.Div(dcc.Checklist(options=[""], value=[""], id="lots2-store-results"), title="Store results?"),
        ], className="lots2-settings-tab-grid"),
        html.Div(id="lots2-warning-message", className="lots2-message-severe"),
        html.Div([
            html.Button("Start", id="lots2-start", className="dynreact-button", disabled=True),
            html.Button("Continue", id="lots2-continue", className="dynreact-button", hidden=True),
            html.Button("Stop", id="lots2-stop", className="dynreact-button", disabled=True)
        ], id="lots2-control-btns", className="lots2-control-btns"),
    ]


def structure_portfolio_popup(initial_weight: float):
    return html.Dialog(
        html.Div([
            html.H3("Structure Planning"),
            html.Div([
                html.Div("Sum lot weight / t:"),
                dcc.Input(type="number", id="lots2-weight-total", readOnly=True, min="0", value=initial_weight)
                #dcc.Input(type="number", id="lots2-weight-total",  min="0", value=initial_weight)
            ], className="lots2-weight-total"),
            # materials_table()
            html.Div(id="lots2-materials-grid"),
            html.Div(id="lots2-materials-subbuttons"),
            html.Div([
                html.Button("Accept", id="lots2-materials-accept", className="dynreact-button", title="Save settings for optimization"),
                html.Button("Clear", id="lots2-materials-clear", className="dynreact-button", title="Clear settings for optimization and set all settings to default"),
                html.Button("Set default", id="lots2-materials-setdefault", className="dynreact-button", title="Set all settings to default"),
                html.Button("Cancel", id="lots2-materials-cancel", className="dynreact-button", title="Cancel dialog")
            ], className="lots2-materials-buttons")
        ], title=""),
        id="lots2-structure-dialog", className="dialog-filled", open=False)

GuiUtils.create_snapshot_callbacks(translations_key)
GuiUtils.create_process_selector_callbacks(translations_key)


@callback(
          Output("lots2-settings-tabs", "hidden"),
          Output("lots2-shifts", "data"),
          Input({"role": "snapshot-selector", "page": translations_key}, "data"),
          Input({"role": "process-selector", "page": translations_key}, "value"),
)
def toggle_settings_tabs_visibility(snapshot: str|datetime|None, process: str|None):
    if not dash_authenticated(config):
        return True, None
    snapshot = DatetimeUtils.parse_date(snapshot)
    if snapshot is None or process is None:
        return True, None
    shifts: dict[int, Sequence[PlannedWorkingShift]] = \
        state.get_shifts_provider().load_all(snapshot, end=snapshot + timedelta(days=8), equipments=[e.id for e in state.get_site().get_process_equipment(process, do_raise=True)])
    shifts_serialized = {e: TypeAdapter(Sequence[PlannedWorkingShift]).dump_python(eq_shifts, exclude_unset=True, exclude_none=True, mode="json") for e, eq_shifts in shifts.items()}
    return False, shifts_serialized


# Change the active tab in the settings menu by clicking one of the selection buttons in the header
@callback(
          Output("lots2-active-tab", "data"),
          State("lots2-active-tab", "data"),
          Input("lots2-tabbutton-targets", "n_clicks"),
          Input("lots2-tabbutton-orders", "n_clicks"),
          Input("lots2-tabbutton-settings", "n_clicks"),
          Input("lots2-tabsnav-prev", "n_clicks"),
          Input("lots2-tabsnav-next", "n_clicks"),
          Input({"role": "process-selector", "page": translations_key}, "value"),
)
def select_settings_tab(active_tab: Literal["targets", "orders", "settings"]|None,  _, __, ___, ____, _v, v) -> Literal["targets", "orders", "settings"]:
    if not dash_authenticated(config):
        return None
    changed_ids: list[str] = GuiUtils.changed_ids(excluded_ids=[""])
    if len(changed_ids) == 0:  # initial callback
        return active_tab  # must not return no_update here, because it blocks dependent callbacks
    button_id = next((bid for bid in changed_ids if bid.startswith("lots2-tabbutton-")), None)
    if button_id is None and any("\"selected-process\"" in c for c in changed_ids):
        button_id = "lots2-tabbutton-targets"
    new_active_tab: Literal["targets", "orders", "settings"] = "targets"
    if button_id is not None:
        new_active_tab = button_id[len("lots2-tabbutton-"):]
    elif active_tab is not None:
        nav_button_id = next((bid for bid in changed_ids if bid.startswith("lots2-tabsnav-")), None)
        if nav_button_id is not None:
            is_prev: bool = nav_button_id.endswith("prev")
            is_next = not is_prev and nav_button_id.endswith("next")
            if (is_prev and active_tab == "settings") or (is_next and active_tab == "targets"):
                new_active_tab = "orders"
            elif is_next and active_tab == "orders":
                new_active_tab = "settings"
    return new_active_tab


def _tab_button_class(selected: bool) -> str:
    name = "lots2-tab-button"
    if selected:
        name += " lots2-tab-button-active"
    return name

# The active tab in the settings menu changed
@callback(
    # The three tab containers
Output("lots2-tab-targets", "hidden"),
    Output("lots2-tab-orders", "hidden"),
    Output("lots2-tab-settings", "hidden"),
    # The three tab header buttons
    Output("lots2-tabbutton-targets", "className"),
    Output("lots2-tabbutton-orders", "className"),
    Output("lots2-tabbutton-settings", "className"),
    Output("lots2-tabsnav-prev", "hidden"),
    Output("lots2-tabsnav-next", "hidden"),
    # Input: the selected tab
    Input("lots2-active-tab", "data"))
def select_settings_tab(active_tab: Literal["targets", "orders", "settings"]|None):
    targets_selected: bool = active_tab == "targets"
    orders_selected: bool = active_tab == "orders"
    settings_selected: bool = active_tab == "settings"
    previous_hidden: bool = active_tab is None or active_tab == "targets"
    next_hidden: bool = active_tab is None or active_tab == "settings"
    return not targets_selected, not orders_selected, not settings_selected, \
        _tab_button_class(targets_selected), _tab_button_class(orders_selected), _tab_button_class(settings_selected), \
        previous_hidden, next_hidden


@callback(
    # show or hide the selected structure targets overview
    Output("lots2-orders-structure-overview", "hidden"),
    Output("lots2-orders-backlog-structure-data", "data"),
    Input("lots2-active-tab", "data"),
    Input("lots2-orders-table", "selectedRows"),
    State({"role": "snapshot-selector", "page": translations_key}, "data"),
    State({"role": "process-selector", "page": translations_key}, "value"),
)
def show_structure_overview(active_tab: Literal["targets", "orders", "settings"]|None,
                            selected_rows: list[dict[str, any]] | None,
                            snapshot_id: str, process: str):
    if not dash_authenticated(config) or not process or not snapshot_id:
        return True, None
    snapshot = DatetimeUtils.parse_date(snapshot_id)
    snapshot_obj = state.get_snapshot(snapshot)
    if snapshot_obj is None:
        return True, None
    show_structure: bool = True # active_tab == "orders" and use_lot_structure  # also useful when structure selection is not active
    selected_order_ids: list[str] = [row["id"] if isinstance(row, dict) else row for row in selected_rows] if selected_rows is not None else []
    selected_orders: list[Order] = [snapshot_obj.get_order(o, do_raise=True) for o in selected_order_ids if o != "ids"]
    agg_by_plant = None
    try:
        mat_agg = MaterialAggregation(state.get_site(), state.get_snapshot_provider())
        agg_by_plant = mat_agg.aggregate_categories_by_plant(snapshot_obj, selected_orders)
    except:
        traceback.print_exc()
        return True, None
    agg: dict[str, dict[str, float]] = mat_agg.aggregate(agg_by_plant)  # outer key: category, inner key: mat class
    categories = state.get_site().material_categories
    applicable_cats: list[str] = [c.id for c in categories if c.process_steps is None or process in c.process_steps]
    agg2 = {}
    for cat, results in agg.items():
        if cat not in applicable_cats:
            continue
        cat_obj = next(c for c in categories if c.id == cat)
        cat_res = { "name": cat_obj.name or cat_obj.id, "classes": {}}
        agg2[cat] = cat_res
        classes = cat_res["classes"]
        for clz, weight in results.items():
            clz_obj = next(c for c in cat_obj.classes if c.id == clz)
            classes[clz] = {"weight": weight, "name": clz_obj.name or clz_obj.id }
    return not show_structure, agg2


clientside_callback(
    ClientsideFunction(
        namespace="lots2",
        function_name="setBacklogStructureOverview"
    ),
    Output("lots2-orders-structure-overview", "title"),
    Input("lots2-orders-backlog-structure-data", "data"),   # dict[str, dict[str, float]]
    Input("lots2-material-setpoints", "data"),
    State("lots2-backlog-structure-widget", "id"),
)



@callback(
    Output("lots2-ltp-table", "rowData"),
    Input("lots2-targets-init-ltp", "n_clicks"),
    State({"role": "snapshot-selector", "page": translations_key}, "data"),
    State({"role": "process-selector", "page": translations_key}, "value"),
    State("lots2-horizon-hours", "value"),
)
def ltp_table_opened(_, snapshot: str, process: str, horizon_hours: int):
    if not dash_authenticated(config) or process is None or snapshot is None:
        return []
    snapshot = DatetimeUtils.parse_date(snapshot)
    if snapshot is None or horizon_hours is None:
        return []
    persistence: ResultsPersistence = state.get_results_persistence_aggregate()
    all_start_times: Sequence[datetime] = persistence.start_times_ltp(start=snapshot - timedelta(days=32), end=snapshot + timedelta(minutes=1), sort="desc")
    starttimes_solutions: dict[datetime, Sequence[str]] = {starttime: persistence.solutions_ltp(starttime) for starttime in all_start_times}
    columns = []
    idx = 0
    # XXX loading all solutions into memory! => very inefficient
    for start, solution_ids0 in starttimes_solutions.items():
        for solution_id in solution_ids0:
            sol, storages = persistence.load_ltp(start, solution_id)
            if sol.period[1] <= snapshot:
                continue
            columns.append({
                "id": solution_id,
                "start_time_full": DatetimeUtils.format(state.as_timezone(sol.period[0])),
                "end_time_full": DatetimeUtils.format(state.as_timezone(sol.period[1])),
                "start_time": sol.period[0].date(),
                "end_time": sol.period[1].date(),
                "shift_duration": (sol.sub_periods[0][1] - sol.sub_periods[0][0]) / timedelta(hours=1),
                "total_production": sol.total_production,
                "production_per_shift": sol.total_production / len(sol.sub_periods)   # TODO rounded representation?
                #"delete": ""   # not possible
            })
            idx += 1
    return columns


@callback(
    Output("lots2-material-setpoints-ltp-row", "data"),
    Output("lots2-ltp-popup-total", "children"),
    Output("lots2-ltp-popup-summary", "hidden"),
    Input("lots2-ltp-selected-solution", "data")
)
def ltp_table_row_selected(ltp_solution: dict[str, any]|None):
    if not ltp_solution or "targets" not in ltp_solution:
        return None, None, True
    targets = ProductionTargets.model_validate(ltp_solution["targets"])
    ltp_structure = targets.material_weights
    sum_value = None
    if ltp_structure:
        ltp_structure = {key: 0 if isinstance(val, float|int) and val < 1e-4 else val for key, val in ltp_structure.items()}
        ltp_structure["_sum"] = sum(t.total_weight for t in targets.target_weight.values())
        sum_value = ltp_structure["_sum"]
    return ltp_structure, sum_value, False

@callback(
    Output("lots2-material-setpoints-memory", "clear_data"),
    Input("lots2-materials-clear", "n_clicks"),
    Input({"role": "process-selector", "page": translations_key}, "value"),
)
def clear_setpoints(n_click_clear, process: str|None) -> bool:
    if n_click_clear is not None and n_click_clear > 0:
        return True
    if process is not None:
        return True
    return False

@callback(
    Output("lots2-ltp-selected-solution", "data"),
    Output("lots2-ltp-submit", "disabled"),
    Input("lots2-ltp-table", "selectedRows"),
    State({"role": "snapshot-selector", "page": translations_key}, "data"),
    State({"role": "process-selector", "page": translations_key}, "value"),
    State("lots2-horizon-hours", "value"),
    State("lots2-planning-itv-start", "data"),
)
def ltp_row_selected(selected_rows: list[dict[str, any]]|None, snapshot: datetime|str|None, process: str|None,
                     horizon_hours: int, plant_components: list[Component]|None):
    snapshot = DatetimeUtils.parse_date(snapshot)
    if not dash_authenticated(config) or not selected_rows or len(selected_rows) == 0 or snapshot is None or process is None:
        return None, True
    row = selected_rows[0]
    start_time = DatetimeUtils.parse_date(row.get("start_time_full"))
    solution_id = row.get("id")
    solution = state.get_results_persistence_aggregate().load_ltp(start_time, solution_id) if start_time is not None and solution_id is not None else None
    if solution is None:
        return None, True
    snap_obj = state.get_snapshot(time=snapshot)
    snap_provider = state.get_snapshot_provider()
    horizon = timedelta(hours=horizon_hours)
    num_shifts: int = max(1, floor(horizon_hours / 8))
    targets, overall_start, start_by_equipment = ModelUtils.mid_term_targets_from_ltp_result(solution[0], process, snap_obj, horizon, num_shifts, state.get_site(), snap_provider)
    overall_start = state.as_timezone(overall_start)
    ltp_solution_serialized = solution[0].model_dump(exclude_unset=True, exclude_none=True, mode="json")
    result_data = {
        "ltp_start_time": row.get("start_time_full"),
        "ltp_solution_id": solution_id,
        "planning_start_time": DatetimeUtils.format(overall_start),
        "planning_start_by_equipment": {e: DatetimeUtils.format(state.as_timezone(start)) for e, start in start_by_equipment.items()},
        "targets": targets.model_dump(exclude_unset=True, exclude_none=True, mode="json"),
        "ltp_solution": ltp_solution_serialized
    }
    return result_data, False



@callback(
    Output("lots2-details-plants", "children"),
    Output("lots2-details-plants", "className"),
    Output("lots2-check-use-lot-range", "value"),
    #Output("lots2-planning-itv-start-date", "value"),
    #Output("lots2-planning-itv-start-time", "value"),
    Output("lots2-material-setpoints-ltp", "data"),
    State({"role": "snapshot-selector", "page": translations_key}, "data"),
    State("lots2-horizon-hours", "value"),
    State("lots2-details-plants", "children"),
    State("lots2-planning-itv-start", "data"),
    State("lots2-ltp-selected-solution", "data"),
    Input({"role": "process-selector", "page": translations_key}, "value"),
    # Input("lots2-active-tab", "data"),
    # Input("lots2-targets-init-lots", "n_clicks"),
    Input("lots2-ltp-submit", "n_clicks"),
    Input("lots2-check-use-lot-range", "value"),
    Input("lang", "data")
)
def update_plants(snapshot: str,
                  horizon_hours: int,
                  components: list[Component]|None,
                  current_start: datetime|None,
                  ltp_solution: dict[str, any]|None,
                  process: str,
                  #active_tab: Literal["targets", "orders", "settings"]|None,
                  _,  # __,
                  use_lot_range0: list[Literal[""]],
                  lang: str|None
                  ) -> tuple[list[Component], list[any], list[Literal[""]], str, str, dict|None]:
    changed = GuiUtils.changed_ids()
    process_changed = any("\"process-selector\"" in c for c in changed)
    use_lot_range: bool = len(use_lot_range0) > 0 and not process_changed
    init_lot_size_from_settings: bool = False
    site = state.get_site()
    if process_changed and site.lot_creation is not None and process in site.lot_creation.processes and site.lot_creation.processes[process].lot_sizes is not None:
        use_lot_range = True
        init_lot_size_from_settings = True
    if use_lot_range:
        my_parent_classname = "lots2-plants-targets grid-items-6"
    else:
        my_parent_classname = "lots2-plants-targets grid-items-4"
    snapshot = DatetimeUtils.parse_date(snapshot)
    snapshot_obj = state.get_snapshot(snapshot)
    ltp_structure = dash.no_update
    if not dash_authenticated(config) or process is None or snapshot_obj is None:  # or active_tab != "targets":
        return no_update, my_parent_classname, no_update, ltp_structure  # no_update, no_update, ltp_structure
    is_ltp_init = "lots2-ltp-submit" in changed and ltp_solution is not None   # TODO already contains all the relevant data
    re_init: bool = "lots2-targets-init-lots" in changed or is_ltp_init
    init_dates = current_start is None or re_init or process_changed
    toggle_lot_range: bool = "lots2-check-use-lot-range" in changed
    site = state.get_site()
    plants: list[Equipment] = site.get_process_equipment(process)
    is_de: bool = lang and lang.startswith("de")
    elements = [html.Div(), html.Div("Anlage" if is_de else "Equipment"),
                html.Div("Produktion (t)" if is_de else "Production / t"),
                html.Div("Vorheriges Los" if is_de else "Previous lot", title="Das vorherige Los definiert den Startpunkt der Loserzeugung" if is_de else \
                             "The previous lot defines the starting point for the lot creation.")]
    if use_lot_range:
        elements.extend([html.Div("Min-Losgröße (t)" if is_de else "Min lot size / t"),
                         html.Div("Max-Losgröße (t)" if is_de else "Max lot size / t")])
    targets: ProductionTargets|None = None
    targets0 = None
    if not is_ltp_init:
        has_targets: bool = site.lot_creation is not None and process in site.lot_creation.processes and site.lot_creation.processes[process].total_size is not None
        if has_targets:
            targets0 = site.lot_creation.processes[process].total_size
        else:    # TODO alternatively, we should determine targets based on the plant capacities and planning duration
            _, targets = state.get_snapshot_solution(process, snapshot, timedelta(hours=horizon_hours))
    else:
        # targets = _targets_from_ltp(selected_rows[0], process, snapshot, horizon_hours)
        # targets = _targets_from_ltp(selected_rows[0], process, snapshot_obj, num_shifts, site, state.get_snapshot_provider(), horizon_hours)
        targets = ProductionTargets.model_validate(ltp_solution["targets"])
        ltp_structure = targets.material_weights
        if ltp_structure:
            ltp_structure = {key: 0 if isinstance(val, float|int) and val < 1e-4 else val for key, val in ltp_structure.items()}
            ltp_structure["_sum"] = sum(t.total_weight for t in targets.target_weight.values())

    target_weights: dict[int, float] = {plant: t.total_weight for plant, t in targets.target_weight.items()} if targets is not None else \
                targets0 if isinstance(targets0, Mapping) else {plant.id: targets0 for plant in plants}
    lots: dict[int, list[Lot]] = snapshot_obj.lots
    sp = state.get_snapshot_provider()
    now = DatetimeUtils.now()
    shifts_provider = state.get_shifts_provider()
    max_end_time = snapshot_obj.timestamp + timedelta(days=8)  # TODO quite arbitrary
    zero_duration = timedelta()
    earliest_start = max_end_time
    for plant in plants:
        if components is not None and not re_init:
            # get vals from components
            existing = next((c for c in components if c.get("props").get("data-plant") == str(plant.id)), None)
            if existing is not None:
                existing_index = components.index(existing)
                elements.append(components[existing_index - 2])
                elements.append(components[existing_index - 1])
                elements.append(existing)
                elements.append(components[existing_index + 1])
                if use_lot_range:
                    settings = site.lot_creation.processes[process].lot_sizes if site.lot_creation is not None and process in site.lot_creation.processes else None
                    min_val = 0 if settings is None else settings.min if isinstance(settings, TargetLotSize) else settings.get(plant.id, TargetLotSize(min=0, max=0)).min
                    max_val = 0 if settings is None else settings.max if isinstance(settings, TargetLotSize) else settings.get(plant.id, TargetLotSize(min=0, max=0)).max
                    div2 = html.Div(
                        dcc.Input(id={"role": "plant-lotmin", "id": plant.id},
                        type="number", min="0", value=str(min_val), placeholder="Lot size minimum in t"),
                        title="Lot size minimum in t", className="lot2-size-min", style={'display': 'block'},
                        **{"data-plant": str(plant.id), "data-default": str(0)})

                    div3 = html.Div(
                        dcc.Input(id={"role": "plant-lotmax", "id": plant.id},
                        type="number", min="0", value=str(max_val), placeholder="Lot size maximum in t"),
                        title="Lot size maximum in t", className="lot2-size-max", style={'display': 'block'},
                        **{"data-plant": str(plant.id), "data-default": str(0)})

                    found_in_components = False
                    for c in components:
                        if c.get("props").get("data-plant") == str(plant.id):
                            if c.get("props").get("className") == "lot2-size-min":
                                elements.append(c)
                                found_in_components = True
                            if c.get("props").get("className") == "lot2-size-max":
                                elements.append(c)
                    if not found_in_components:  # append empty elements
                        elements.append(div2)
                        elements.append(div3)
                continue
        # set start vals
        target = round(target_weights.get(plant.id, 0.))
        checkbox = html.Div(dcc.Checklist(id={"role": "plant-checked", "id": plant.id}, options=[""], value=[""] if target > 0 else []),
                            title="Include plant " + str(plant.name_short if plant.name_short is not None else plant.id) + " in planning?")
        elements.append(checkbox)
        elements.append(GuiUtils.plant_element(plant))
        target_div = html.Div(dcc.Input(type="number", min="0", value=str(target), id={"role": "plant-input", "id": plant.id}, placeholder="Target production in t"),
                       title="Target production in t", className="create-plant-input", **{"data-plant": str(plant.id), "data-default": str(target) })
        elements.append(target_div)
        current_lots: list[Lot] = lots.get(plant.id)
        prev_lot_obj = None
        dummy_end = datetime(year=3000, month=1,day=1, tzinfo=timezone.utc)
        if current_lots is not None and len(current_lots) > 0:
            # sort by completeness and lot end time
            lot_entries: list[tuple[Lot, bool, datetime|None]] = sorted([(lot, lot.active, lot.end_time) for lot in current_lots],   # (lot, sp.is_lot_complete(lot), lot.end_time)
                                                                        key=lambda tp: (-1 if tp[1] else 0, now - (tp[2] or dummy_end)))
            value = lot_entries[0][0].id if lot_entries[0][1] else None  # preselect the last complete lot
            # This should also work, but it does not => leads to an infinite loop => WHY? => this would allow us to style options differently depending on whether the lot is complete or not
            # "label": html.Span([lot[0].id], title=_lot_info(lot[0]), className="lots2-option-grey" if not lot[1] else "")
            prev_lot = html.Div(
                dcc.Dropdown(id={"role": "plant-lot", "id": plant.id},
                             placeholder="Select a lot",
                             options=[{"value": "", "label": "", "title": "No predecessor defined."}] +
                                     [{"value": lot[0].id, "label": [lot[0].id], "title": _lot_info(lot[0])} for lot in lot_entries],
                             value=value
                ),
                title="The previous lot defines the starting point for the lot creation.", className="lots2-order-lots-prevlot", **{"data-plant": str(plant.id)}
                #  => Select does not even support value retrieval, and does not preserve selection upon re-attachement
                #html.Select(className="lots2-order-lots-prevlot",
                #    children=[html.Option(value="", label="", title="No predecessor defined.")]+[html.Option(value=lot.id, label=lot.id, title=lot.id) for lot in current_lots],
                #    title="The previous lot defines the starting point for the lot creation.")
            )
            if value:
                prev_lot_obj = lot_entries[0][0]
            elements.append(prev_lot)
        else:
            elements.append(html.Div())
        start_time = prev_lot_obj.end_time if prev_lot_obj is not None else snapshot_obj.timestamp
        shifts: Sequence[PlannedWorkingShift] = [shift for shift in shifts_provider.load(plant.id, start_time, max_end_time, limit=250) if shift.worktime > zero_duration]
        if len(shifts) == 0:
            fraction_duration = 0
        else:
            actual_plant_start_time = max(shifts[0].period[0], start_time)
            if actual_plant_start_time < earliest_start:
                earliest_start = actual_plant_start_time
            plant_period = (actual_plant_start_time, actual_plant_start_time + timedelta(hours=horizon_hours))
            total_duration = ModelUtils.shifts_working_duration(shifts, plant_period[0], plant_period[1])
            fraction_duration = total_duration / (plant_period[1] - plant_period[0])
        if init_dates and fraction_duration < 1:
            target = fraction_duration * target
            target_div.value = str(target)
            if fraction_duration <= 0:
                checkbox.value = []
        if use_lot_range:
            settings = site.lot_creation.processes[process].lot_sizes if site.lot_creation is not None and process in site.lot_creation.processes else None
            min_val = 0 if settings is None else settings.min if isinstance(settings, TargetLotSize) else settings.get(plant.id, TargetLotSize(min=0, max=0)).min
            max_val = 0 if settings is None else settings.max if isinstance(settings, TargetLotSize) else settings.get(plant.id, TargetLotSize(min=0, max=0)).max
            div2 = html.Div(dcc.Input(id={"role": "plant-lotmin", "id": plant.id},
                            type="number", min="0", value=str(min_val), placeholder="Lot size minimum in t"),
                            title="Lot size minimum in t", className="lot2-size-min",
                            style={'display': 'block'},
                            **{"data-plant": str(plant.id), "data-default": str(target)})

            div3 = html.Div(dcc.Input(id={"role": "plant-lotmax", "id": plant.id},
                            type="number", min="0", value=str(max_val), placeholder="Lot size maximum in t"),
                            title="Lot size maximum in t", className="lot2-size-max",
                            style={'display': 'block'},
                            **{"data-plant": str(plant.id), "data-default": str(target)})
            elements.append(div2)
            elements.append(div3)

    # TODO display total tonnes
    # my_parent_classname for formatting purpose
    # todo if input-selector HAS CHANGED ??
    checked_use_lot_range = ([""] if use_lot_range else []) if process_changed else no_update
    #if is_ltp_init:
    #    start_date, start_time = DatetimeUtils.format(state.as_timezone(DatetimeUtils.parse_date(ltp_solution["planning_start_time"])), use_zone=False).split("T")
    #elif not init_dates:
    #    start_date = no_update
    #    start_time = no_update
    #else:
    #    start_date, start_time = DatetimeUtils.format(state.as_timezone(earliest_start), use_zone=False).split("T")
    return elements, my_parent_classname, checked_use_lot_range, ltp_structure # start_date, start_time, ltp_structure

@callback(
         Output("lots2-planning-itv-start", "data"),
         Output("lots2-itv-start", "children"),
        Input("lots2-planning-itv-start-date", "value"),
        Input("lots2-planning-itv-start-time", "value"),
)
def start_time_changed(date: str|None, time: str|None):
    if date is None or time is None:
        return None, None
    dt_time_str = date + "T" + time
    #dt_time = DatetimeUtils.parse_date(dt_time_str).replace(tzinfo=datetime.now().astimezone().tzinfo)
    #return dt_time_str, DatetimeUtils.format(dt_time.astimezone(), use_zone=False).replace("T", " ")
    return dt_time_str, dt_time_str.replace("T", " ")

def _targets_from_ltp(selected_row: dict[str, any], process: str, snapshot: Snapshot,
            num_shifts: int, site: Site, snapshot_provider: SnapshotProvider, horizon_hours: int,
            equipment_ids: Sequence[int] | None=None) -> ProductionTargets:
    start_time_ltp = DatetimeUtils.parse_date(selected_row.get("start_time_full"))
    solution_ltp = selected_row.get("id")
    persistence: ResultsPersistence = state.get_results_persistence()
    mid_term, storage = persistence.load_ltp(start_time_ltp, solution_ltp)
    targets, _, __ = ModelUtils.mid_term_targets_from_ltp_result(mid_term, process, snapshot, timedelta(hours=horizon_hours), num_shifts, site, snapshot_provider, equipment_ids=equipment_ids)
    # targets: ProductionTargets = ModelUtils.mid_term_targets_from_ltp_result_deprecated(mid_term, process, start_time, start_time + timedelta(hours=horizon_hours))
    return targets


@callback(
          Output("lots2-material-setpoints-memory", "data"),
          Input("lots2-material-setpoints-ltp", "data"),
          Input("lots2-target-weight", "data"),
          Input({"role": "process-selector", "page": translations_key}, "value"),
          Input("lots2-active-plants", "data"),
          Input("lots2-material-setpoints-user", "data"),
          State("lots2-material-setpoints-memory", "data"),
)
def ltp_submit(ltp_structure: dict[str, float]|None, target_weight: float|None, process: str|None, active_plants: Sequence[int],
                                                user_structure: dict[str, float]|None, old_structure: dict[str, float]|None):
    if not target_weight or not process or not dash_authenticated(config):
        return None
    changed = GuiUtils.changed_ids()
    process_changed = any("\"process-selector\"" in c for c in changed)
    plants_changed = "lots2-active-plants" in changed
    ltp_structure_set: bool = ltp_structure is not None and "lots2-material-setpoints-ltp" in changed and not process_changed
    user_structure_set: bool = not ltp_structure_set and user_structure is not None and "lots2-material-setpoints-user" in changed and not process_changed
    cats = [cat for cat in state.get_site().material_categories if cat.process_steps is None or process in cat.process_steps]
    site = state.get_site()
    equipment = [site.get_equipment(e, do_raise=True) for e in active_plants]
    mat_by_cats: dict[str, Sequence[MaterialClass]] = {cat.id: [mat for mat in cat.classes if any(e.material_constraints is None or e.material_constraints.excluded is None \
                                                                or mat.id not in e.material_constraints.excluded for e in equipment)] for cat in cats}
    all_mats: Sequence[str] = [mat.id for mats in mat_by_cats.values() for mat in mats]
    old_sum = old_structure.get("_sum", 0) if old_structure is not None else 0
    new_sum = target_weight
    if new_sum < 0.1:
        return None
    new_structure = old_structure
    if ltp_structure_set:
        new_structure = dict(ltp_structure)
    elif user_structure_set:
        new_structure = dict(user_structure)
    elif not process_changed and not plants_changed and old_structure is not None and old_sum > 0:
        if abs(new_sum - old_sum) < 0.1:
            return dash.no_update
        factor = new_sum / old_sum
        new_structure = {key: val * factor for key, val in old_structure.items()}
    if new_structure is None:
        return new_structure
    # adapt to selected process and plants: not all material classes may be present
    for cat, mats in mat_by_cats.items():
        cat_obj = next(c for c in cats if c.id == cat)
        all_cat_mats = [cl.id for cl in cat_obj.classes]
        reported_mats = [mat for mat in new_structure.keys() if mat in all_cat_mats]
        if len(all_cat_mats) == len(mats) or len(reported_mats) == 0:
            continue
        reported_mats_matching = [mat for mat in reported_mats if mat in all_mats]
        for mat in (m for m in reported_mats if m not in reported_mats_matching):
            new_structure.pop(mat, None)
        if len(reported_mats_matching) == 0:
            continue
        sum_matching_mats = sum(new_structure.get(mat) for mat in reported_mats_matching)
        missing = target_weight - sum_matching_mats
        if sum_matching_mats > target_weight/2 and missing / sum_matching_mats < 0.01:
            continue
        factors = {mat: new_structure[mat]/sum_matching_mats for mat in reported_mats_matching}
        for mat in reported_mats_matching:
            new_structure[mat] = new_structure[mat] + factors[mat] * missing
    for cat in (c for c in state.get_site().material_categories if c.id not in mat_by_cats):
        for cl in cat.classes:
            new_structure.pop(cl.id, None)
    return new_structure

@callback(
          Output("lots2-material-setpoints", "data"),
          Input("lots2-material-setpoints-memory", "data"),
          Input("lots2-check-material-planning", "value"),
)
def final_structure_changed(structure: dict[str, float]|None, structure_checked: Sequence[Literal[""]]|None):
    return structure if structure_checked and len(structure_checked) > 0 else None


@callback(
          Output("lots2-materials-panel", "hidden"),
          Input("lots2-check-material-planning", "value"),
)
def structure_visibility_changed(structure_checked: Sequence[Literal[""]]|None):
    return not structure_checked or len(structure_checked) == 0


@callback(
          Output("lots2-orders-backlog-init", "disabled"),
          Output("lots2-orders-backlog-init", "title"),
          Output("lots2-orders-init-submenu", "hidden"),
          # These are only visible for certain init methods
            Output("lots2-init-submenu-activelots-label", "hidden"),
            Output("lots2-init-submenu-activelots", "hidden"),
            Output("lots2-init-submenu-releasedlots-label", "hidden"),
            Output("lots2-init-submenu-releasedlots", "hidden"),
            Output("lots2-init-submenu-alllots-label", "hidden"),
            Output("lots2-init-submenu-alllots", "hidden"),

            Output("lots2-init-submenu-processedlots-value", "value"),
            #Output("lots2-init-submenu-processedorders-value", "value"),
            Output("lots2-init-submenu-alllots-value", "value"),
            Output("lots2-init-submenu-activelots-value", "value"),
          Input("lots2-orders-init-method", "value"),
        Input("lots2-init-submenu-processedlots-value", "value"),
        # Input("lots2-init-submenu-processedorders-value", "value"),
          Input("lots2-init-submenu-alllots-value", "value"),
          Input("lots2-init-submenu-activelots-value", "value"),
          Input("lots2-init-submenu-releasedlots-value", "value"),
)
def init_method_changed(method: Literal["active_process", "active_plant", "inactive_lots", "active_lots", "current_planning"]|None,
                      processed_lots: list[Literal[""]], all_lots_value: list[Literal[""]], active_lots_value: list[Literal[""]], released_lots_value: list[Literal[""]]):
    if method is None or method == "":
        return True, "Select an initialization method first.", True, True, True, True, True, True, True, [], [], []
    hide_lots_submenu: bool = method != "active_process" and method != "active_plant"
    changed_ids = GuiUtils.changed_ids()
    method_changed = "lots2-orders-init-method" in changed_ids
    if method_changed:
        all_lots_value = []
        active_lots_value = [""] if method != "active_lots" else []
        processed_lots = [""]
        #processed_orders = [""]
    # TODO!

    return False, "Initialize orders using the " + str(method) + " method.", False, \
            hide_lots_submenu, hide_lots_submenu,hide_lots_submenu,hide_lots_submenu, hide_lots_submenu, hide_lots_submenu, \
            processed_lots, all_lots_value, active_lots_value


@callback(
    Output("lots2-init-prev-proc-selector_lot", "options"),
    Output("lots2-init-prev-proc-selector_lot", "value"),
    Output("lots2-init-prev-proc-selector_all", "options"),
    Output("lots2-init-prev-proc-selector_all", "value"),
    Input({"role": "process-selector", "page": translations_key}, "value"),
    Input("lots2-orders-init-method", "value")  # this one is not really needed, but for some reason the initial callback does not work here
)
def set_predecessor_procs_for_backlog_init(process: str|None, _):
    if not process or not dash_authenticated(config):
        return [], [], [], []
    predecessors = _find_predecessor_processes(process, skip_self=True)
    options = [{"value": p.name_short, "label": p.name_short, "title": p.name or p.name_short} for p in predecessors]
    settings = state.get_site().lot_creation
    selected_all = []
    selected_lot = []
    if settings is not None and settings.processes is not None and process in settings.processes and settings.processes[process].order_backlog is not None:
        backlog_settings = settings.processes[process].order_backlog
        if backlog_settings.default_select_predecessors_all is not None:
            selected_all = list(backlog_settings.default_select_predecessors_all)
        if backlog_settings.default_select_predecessors_lot is not None:
            selected_lot = list(backlog_settings.default_select_predecessors_lot)
    return options, selected_lot, list(options), selected_all


def _find_predecessor_processes(process: str|None, recursive: bool = True, skip_self: bool=False) -> list[Process]:
    if not process:
        return []
    site = state.get_site()
    proc = site.get_process(process)
    if proc is None:
        return []
    all_processes = site.processes
    predecessors = [proc]
    new_predecessors = list(predecessors)
    while len(new_predecessors) > 0:
        proc_names = [p.name_short for p in new_predecessors]
        new_predecessors = [proc for proc in all_processes if proc.next_steps is not None and
                            proc not in predecessors and
                            next((p for p in proc.next_steps if p in proc_names), None) is not None]
        predecessors.extend(new_predecessors)
        if not recursive:
            break
    if skip_self:
        predecessors.pop(0)
    return predecessors


@callback(
    Output("lots2-oders-lots-processes", "options"),
    Output("lots2-oders-lots-processes", "value"),
    Output("lots2-oders-lots-lots", "options"),
    Input("lots2-oders-lots-processes", "value"),
    Input("lots2-orders-data", "data"),
    Input("lots2-active-tab", "data"),
    Input("lots2-check-hide-released-lots", "value"),
    # Input("create-details-trigger", "n_clicks"), # => TODO replace maybe by tab state?
    Input({"role": "process-selector", "page": translations_key}, "value"),
    State({"role": "snapshot-selector", "page": translations_key}, "data"),
)
def order_backlog_lots_operation(selected_processes, order_data: dict[str, str] | None, active_tab: Literal["targets", "orders", "settings"]|None,
                                 check_hide_list: list[Literal["hide_released"]], process: str, snapshot: str):
    snapshot = DatetimeUtils.parse_date(snapshot)
    if not dash_authenticated(config) or process is None or snapshot is None:
        return {}, None, {}  # must not return None for dropdown options
    snapshot_serialized: str = DatetimeUtils.format(snapshot)
    snapshot_obj = state.get_snapshot(snapshot)
    if snapshot_obj is None or len(snapshot_obj.orders) == 0:
        return {}, None, {}
    process_changed = "selected-process" in GuiUtils.changed_ids()
    if active_tab != "orders" and not process_changed:
        return no_update, no_update, no_update
    update_selection: bool = selected_processes is None or process_changed or (order_data is not None and order_data.get("snapshot") != snapshot_serialized)
    if update_selection:
        selected_processes = [p.name_short for p in _find_predecessor_processes(process, recursive=False, skip_self=False)]
    snapshot_provider: SnapshotProvider = state.get_snapshot_provider()
    hide_released_lots: bool = "hide_released" in check_hide_list
    site = state.get_site()
    predecessors = _find_predecessor_processes(process)
    processes_options = [{"label": p.name_short, "value": p.name_short, "title": p.name} for p in predecessors]
    selected_plants = [plant.id for proc in selected_processes for plant in site.get_process_equipment(proc)]
    existing_lots = [lot for plant, lots in snapshot_obj.lots.items() if plant in selected_plants for lot in lots]
    if hide_released_lots:  # FIXME this is only relevant for the current process step, not previous ones!
        existing_lots = [lot for lot in existing_lots if site.get_equipment(lot.equipment, do_raise=True).process != process or snapshot_provider.is_lot_reschedulable(lot)]
    lots_options = sorted([{"label": lot.id, "value": lot.id, "title": _lot_info(lot)} for lot in existing_lots], key=lambda d: d["label"] )
    return processes_options, selected_processes, lots_options


@callback(
    Output("lots2-orders-backlog-add-logs", "disabled"),
    Output("lots2-orders-backlog-rm-logs", "disabled"),
    Output("lots2-orders-lots-order-selected", "children"),
    Output("lots2-orders-lots-order-total", "children"),
    Input("lots2-oders-lots-lots", "value"),
    Input("lots2-orders-table", "selectedRows"),
    Input({"role": "process-selector", "page": translations_key}, "value"),
    State({"role": "snapshot-selector", "page": translations_key}, "data"),
    config_prevent_initial_callbacks=True
)
def lot_buttons_disabled_check(selected_lots: list[str]|None, selected_rows: list[dict[str, any]]|None, process: str|None, snapshot: str|None):
    if not dash_authenticated(config) or process is None or snapshot is None:
        return None, None, None, None
    snapshot = DatetimeUtils.parse_date(snapshot)
    snapshot_obj = state.get_snapshot(snapshot)
    disabled = selected_lots is None or len(selected_lots) == 0 or snapshot_obj is None
    if disabled:
        return disabled, disabled, 0, 0
    if isinstance(selected_rows, dict):
        selected_rows = selected_rows.get("ids")
    selected_orders: list[str] = [row["id"] if isinstance(row, dict) else row for row in selected_rows] if selected_rows is not None else []
    lots_affected: list[Lot] = [lot for lots in snapshot_obj.lots.values() for lot in lots if lot.id in selected_lots]
    orders_affected: set[str] = {order for lot in lots_affected for order in lot.orders}
    total_orders = len(orders_affected)
    selected_orders_cnt = len([o for o in orders_affected if o in selected_orders])
    return disabled, disabled, selected_orders_cnt, total_orders

@callback(
    Output("lots2-orders-data", "data"),
    Input({"role": "snapshot-selector", "page": translations_key}, "data"),
    Input({"role": "process-selector", "page": translations_key}, "value"),
    Input("lots2-orders-table", "selectedRows"),
    State("lots2-orders-data", "data"),
)
def update_backlog_state(snapshot: str, process: str, rows: list[dict[str, any]]|None, orders_data: dict[str, str]|None):
    snapshot = DatetimeUtils.parse_date(snapshot)
    if snapshot is None or process is None or not dash_authenticated(config):
        return None
    snapshot_serialized: str = DatetimeUtils.format(snapshot)
    update_selection: bool = orders_data is None or orders_data.get("process") != process \
                             or orders_data.get("snapshot") != snapshot_serialized
    if update_selection:
        orders_data = {"process": process, "snapshot": snapshot_serialized}
    if rows is None:
        orders_data.pop("orders_selected_cnt", None)
        orders_data.pop("orders_selected_weight", None)
        return orders_data
    orders_data["orders_selected_cnt"] = len(rows)
    if isinstance(rows, dict):
        rows = rows.get("ids", [])
    if len(rows) == 0:
        orders_data["orders_selected_weight"] = 0
        return orders_data
    is_dicts = isinstance(rows[0], dict)
    if is_dicts:
        weight = sum(row.get("actual_weight", 0) for row in rows)
    else:
        weight = 0
        snap_obj = state.get_snapshot(snapshot)
        for row in rows:
            order_obj = snap_obj.get_order(row)
            if order_obj is not None:
                weight += order_obj.actual_weight
    orders_data["orders_selected_weight"] = weight
    return orders_data


@callback(
            Output("lots2-orders-table", "columnDefs"),
            Output("lots2-orders-table", "rowData"),
            Output("lots2-orders-table", "selectedRows"),
            Output("lots2-orders-table", "columnSize"),
            #Output("lots2-itv-start", "children"),
            # Output("lots2-orders-data", "data"),

            Input({"role": "snapshot-selector", "page": translations_key}, "data"),
            Input({"role": "process-selector", "page": translations_key}, "value"),
            Input("lots2-active-tab", "data"),
            Input("lots2-check-hide-released-lots", "value"),
            Input("lots2-orders-backlog-init", "n_clicks"),
            Input("lots2-orders-backlog-init2", "n_clicks"),
            Input("lots2-orders-backlog-clear", "n_clicks"),
            Input("lots2-orders-backlog-clear2", "n_clicks"),
            Input("lots2-orders-select-visible", "n_clicks"),
            Input("lots2-orders-deselect-visible", "n_clicks"),
            Input("lots2-orders-backlog-add-logs", "n_clicks"),
            Input("lots2-orders-backlog-rm-logs", "n_clicks"),
            Input("lang", "data"),
            State("lots2-orders-data", "data"),
            State("lots2-oders-lots-lots", "value"),
            State("lots2-orders-table", "selectedRows"),
            State("lots2-orders-table", "virtualRowData"),
            State("lots2-horizon-hours", "value"),
            State("lots2-orders-init-method", "value"),
            State("lots2-init-submenu-processedlots-value", "value"),
            #State("lots2-init-submenu-processedorders-value", "value"),
            State("lots2-init-submenu-alllots-value", "value"),
            State("lots2-init-submenu-activelots-value", "value"),
            State("lots2-init-submenu-releasedlots-value", "value"),
            State("lots2-init-prev-proc-selector_lot", "value"),
            State("lots2-init-prev-proc-selector_all", "value"),
            State("lots2-details-plants", "children"),
            State("lots2-planning-itv-start", "data")
)
def update_orders(snapshot: str, process: str, tab: str|None, check_hide_list: list[Literal["hide_released", "hide_unavailable", "hide_next_procs"]],
                  _1, _2, _3, _4, _5, _6, _7, _8, lang: str|None,
                  orders_data: dict[str, str]|None, selected_lots: list[str],
                  selected_rows: list[dict[str, any]]|None, filtered_rows: list[dict[str, any]]|None, horizon_hours: int,
                  init_method: Literal["active_process", "active_plant", "inactive_lots", "active_lots", "current_planning"]|None,
                  processed_lots: list[Literal[""]], all_lots_value: list[Literal[""]], active_lots_value: list[Literal[""]], released_lots_value: list[Literal[""]],
                  selected_prev_steps_lot: list[str], selected_prev_steps_all: list[str], plants_components: list[Component]|None, planning_start: str|None):
    if not dash_authenticated(config):
        return None, None, None, None
    snapshot = DatetimeUtils.parse_date(snapshot)
    if snapshot is None or process is None or planning_start is None:
        return None, None, None, "sizeToFit"
    snapshot_provider = state.get_snapshot_provider()
    snapshot_serialized: str = DatetimeUtils.format(snapshot)
    snapshot_obj = state.get_snapshot(snapshot)
    changed_ids: list[str] = GuiUtils.changed_ids()
    tab_changed = "lots2-active-tab" in changed_ids
    if tab_changed and tab != "orders":
        return dash.no_update, dash.no_update, dash.no_update, "sizeToFit"
    is_clear_command: bool = "lots2-orders-backlog-clear" in changed_ids or "lots2-orders-backlog-clear2" in changed_ids
    is_init_command: bool = "lots2-orders-backlog-init" in changed_ids
    is_init_command2: bool = "lots2-orders-backlog-init2" in changed_ids
    update_selection: bool = orders_data is None or orders_data.get("process") != process \
                             or orders_data.get("snapshot") != snapshot_serialized
    if update_selection:
        orders_data = {"process": process, "snapshot": snapshot_serialized}
    hide_released_lots: bool = "hide_released" in check_hide_list
    hide_next_procs: bool = "hide_next_procs" in check_hide_list
    hide_unavailable: bool = "hide_unavailable" in check_hide_list
    site = state.get_site()
    processes_by_ids = {p.name_short: p for p in site.processes}
    all_processes = list(processes_by_ids.keys())
    proc_idx = all_processes.index(process)
    # xxx
    previous_processes = all_processes[:proc_idx]
    previous_processes.reverse()
    prev_procs, next_procs = _previous_and_next_process_ids(site.processes, process)
    prev_process_ids: list[int] = [pid for p in prev_procs for pid in p.process_ids]
    follow_up_process_ids: list[int] = [pid for p in next_procs for pid in p.process_ids]
    all_lots: dict[str, Lot] = {lot.id: lot for lots in snapshot_obj.lots.values() for lot in lots}
    _none_type = type(None)

    def _is_numeric(tp: type|None):
        if tp == float or tp == int:
            return True
        if tp == str or tp == bool or tp == _none_type:
            return False
        if isinstance(tp, types.UnionType):
            args: tuple[Any, ...] = get_args(tp)
            return float in args or int in args
        return False

    is_de = lang and lang.startswith("de")

    def column_def_for_field(field: str, info: FieldInfo):
        filter_id = "agNumberColumnFilter" if _is_numeric(info.annotation) else "agDateColumnFilter" if info.annotation == datetime or info.annotation == date else "agTextColumnFilter"
        col_def = {"field": field, "filter": filter_id, "filterParams": {"buttons": ["reset"]}}
        if field == "lots":
            col_def["filterParams"]["maxNumConditions"] = 50
        return col_def

    fields = [column_def_for_field(key, info) for key, info in snapshot_obj.orders[0].model_fields.items() if (key not in ["material_properties", "lot", "lot_position", "material_status", "follow_up_processes" ])] + \
             ([column_def_for_field(key, info) for key, info in snapshot_obj.orders[0].material_properties.model_fields.items()] if isinstance(snapshot_obj.orders[0].material_properties, BaseModel) else [])

    plants = {p.id: p for p in site.equipment}
    value_formatter_object = {"function": "formatCell(params.value)"}
    for field in fields:
        if field["field"] == "id":
            field["pinned"] = True
            field["headerName"] = "Id"
            field["checkboxSelection"] = True
            # field["headerCheckboxSelection"] = True # This option is difficult to understand: it also selects rows which are currently hidden
        if field["field"] in ["active_processes", "coil_status", "follow_up_processes", "material_status", "actual_weight", "material_classes", "equipment_performance"]:
            field["valueFormatter"] = value_formatter_object
        if field["field"] == "current_equipment":
            field["headerName"]  = "Anlage" if is_de else "Equipment"
    # FIXME tooltipField not working?
    fields.append({"field": "lot_info", "headerName": "Los" if is_de else "Lot", "tooltipField": "lot_info", "headerTooltip": "Los an der ausgewählten Anlagenstufe" if is_de else "Lot of the selected processing stage", "filter":  "agTextColumnFilter"})
    fields.append({"field": "prev_lot_info", "headerName": "Vorgängerlos" if is_de else "Lot: previous", "tooltipField": "prev_lot_info", "headerTooltip": "Los an der Vorgängerstufe" if is_de else "Lot of the previous processing stage", "filter": "agTextColumnFilter"})
    fields.append({"field": "availability", "headerName": "Verfügbarkeit" if is_de else "Availability", "headerTooltip": "Auftragsverfügbarkeit" if is_de else "Order availability", "filter": "agDateColumnFilter"})

    current_process_index = next((idx for idx, proc in enumerate(site.processes) if proc.name_short == process), None)

    processes: list[list[int]] = [p.process_ids for p in site.processes]
    num_processes = len(processes)
    all_procs = site.processes
    procs_by_id: dict[int, Process] = {}
    for proc in all_procs:
        for p_id in proc.process_ids:
            procs_by_id[p_id] = proc
    proc_obj = site.get_process(process, do_raise=True)
    # current_process_idx: int = all_procs.index(proc_obj)
    prev_processes = [p.name_short for p in site.processes if p.next_steps is not None and process in p.next_steps]
    prev_process_ids = [pid for p in prev_procs for pid in p.process_ids]
    follow_up_process_ids = [pid for p in next_procs for pid in p.process_ids]
    current_process_ids = proc_obj.process_ids

    #current_process_index = processes.index(site.get_process(process, do_raise=True).process_ids)
    process_plants: list[list[int]] = [sorted([plant.id for plant in site.get_process_equipment(proc.name_short)]) for proc in site.processes]

    def process_index_for_proc_id(proc_id: int) -> int:
        return next((idx for idx, proc in enumerate(processes) if proc_id in proc), num_processes)

    def process_index_for_order(o: Order) -> int:
        process_indices: list[int] = [process_index_for_proc_id(p) for p in o.current_processes]
        if len(process_indices) == 0:  # Should not happen
            return 10_000
        min_idx = min(process_indices)
        max_idx = max(process_indices)
        if min_idx > current_process_index:
            return 5000 + min_idx
        if max_idx < current_process_index:
            return 1000 - max_idx
        if max_idx > current_process_index:
            return 500 + max_idx
        if min_idx < current_process_index:
            return 100 - min_idx
        plants: list[int] = process_plants[min_idx]
        plant_idx = plants.index(o.current_equipment[0]) if o.current_equipment is not None and o.current_equipment[0] in plants else len(plants)
        return plant_idx

    current_process_plants: list[int] = process_plants[current_process_index]
    #actual_start_time = min(plant_start_times.values()) if len(plant_start_times) > 0 else snapshot
    actual_start_time = DatetimeUtils.parse_date(planning_start).replace(tzinfo=datetime.now().astimezone().tzinfo).astimezone(tz=timezone.utc)
    end_time = actual_start_time + timedelta(hours=horizon_hours)
    period: tuple[datetime, datetime] = (actual_start_time, end_time)
    plant_targets, _1, previous_lot_by_plant, _3 = target_values_from_settings(process, period, current_process_plants, False, plants_components)
    current_process_plants = [p for p in plant_targets.target_weight.keys()] if plant_targets is not None else []
    if len(current_process_plants) == 0:
        return None, None, None, "sizeToFit"
    temporary_restrictions = state.get_temporary_restrictions()
    orders = LotsOptimizationAlgo.orders_apply_temporary_constraints(snapshot_obj.orders, temporary_restrictions, equipment=current_process_plants)
    orders_filtered = [order for order in orders if any(plant in current_process_plants for plant in order.allowed_equipment)]
    orders_sorted = sorted(orders_filtered, key=process_index_for_order)
    order_ids = {o.id: o for o in orders_sorted}
    new_selected_rows = {"ids": []}
    transport_times = site.transport_times.transport_times if site.transport_times is not None else None
    #plant_start_times: dict[int, datetime] = {plant: snapshot for plant in current_process_plants}
    #if previous_lot_by_plant is not None and len(previous_lot_by_plant) > 0:
    #    for plant, lot in previous_lot_by_plant.items():
    #        pred_lot: Lot | None = next((l for l in snapshot_obj.lots.get(plant, tuple()) if l.id == lot), None)
    #        if pred_lot is not None and pred_lot.end_time is not None and pred_lot.end_time > snapshot:
    #            plant_start_times[plant] = pred_lot.end_time
    if is_init_command:
        if init_method is None:
            return no_update, no_update, no_update, no_update, no_update, no_update
        if init_method == "active_process":
            method = [OrderInitMethod.ACTIVE_PROCESS]
        elif init_method == "active_plant":
            method = [OrderInitMethod.ACTIVE_PLANT]
        elif init_method == "inactive_lots":
            method = [OrderInitMethod.INACTIVE_LOTS]
        elif init_method == "current_planning":
            method = [OrderInitMethod.CURRENT_PLANNING]
        elif init_method == "active_lots":
            method = [OrderInitMethod.CURRENT_PLANNING, OrderInitMethod.OMIT_INACTIVE_LOTS]
        if len(processed_lots) > 0:
            method.append(OrderInitMethod.OMIT_CURRENT_LOT)
        if init_method != "current_planning" and method != "inactive_lots" and method != "active_lots" and len(all_lots_value) > 0:
            method.append(OrderInitMethod.OMIT_ACTIVE_LOTS)
            method.append(OrderInitMethod.OMIT_INACTIVE_LOTS)
        if init_method != "current_planning" and method != "active_lots" and len(active_lots_value) > 0:
            method.append(OrderInitMethod.OMIT_ACTIVE_LOTS)
        if init_method != "current_planning" and len(released_lots_value) > 0:
            method.append(OrderInitMethod.OMIT_RELEASED_LOTS)
        eligible_orders: list[str] = state.get_snapshot_provider().eligible_orders(snapshot_obj, process, (snapshot, snapshot + timedelta(hours=horizon_hours)),
                                            method=method, include_previous_processes_all=selected_prev_steps_all, include_previous_processes_planned=selected_prev_steps_lot)
        # maintain old selection, if appropriate
        if not update_selection and selected_rows is not None:
            eligible_orders = eligible_orders + [row for row in  (row0["id"] if isinstance(row0, dict) else row0 for row0 in selected_rows) if row not in eligible_orders]
        # filter orders matching for selected process
        eligible_orders = [o for o in eligible_orders if o in order_ids]

        new_selected_rows = {"ids": eligible_orders}
    elif is_init_command2:
        # adapt planning start time according to frozen lots
        eligible_orders = state.get_snapshot_provider().eligible_orders2(snapshot_obj, process, (actual_start_time, end_time),
                                            equipment=current_process_plants, transport_times=transport_times, temporary_restrictions=temporary_restrictions)
        if not update_selection and selected_rows is not None:
            eligible_orders = eligible_orders + [row for row in (row0["id"] if isinstance(row0, dict) else row0 for row0 in selected_rows) if row not in eligible_orders]
        # filter orders matching for selected process
        eligible_orders = [o for o in eligible_orders if o in order_ids]
        new_selected_rows = {"ids": eligible_orders}
    elif not update_selection and not is_clear_command:
        new_selected_rows = {"ids": [row["id"] if isinstance(row, dict) else row for row in selected_rows] if selected_rows is not None else []}
        is_lot_based_update = ("lots2-orders-backlog-add-logs" in changed_ids or "lots2-orders-backlog-rm-logs" in changed_ids) and selected_lots is not None
        is_filtered_view_based_update = ("lots2-orders-select-visible" in changed_ids or "lots2-orders-deselect-visible" in changed_ids) and filtered_rows is not None
        if is_lot_based_update:
            lots_affected: list[Lot] = [lot for lots in snapshot_obj.lots.values() for lot in lots if lot.id in selected_lots]
            orders_affected: list[str] = [order for lot in lots_affected for order in lot.orders]
            is_removal: bool = "lots2-orders-backlog-rm-logs" in changed_ids
            if is_removal:
                new_selected_rows["ids"] = [order for order in new_selected_rows["ids"] if order not in orders_affected]
            else:
                new_selected_rows["ids"] = new_selected_rows["ids"] + [order for order in orders_affected if order not in new_selected_rows["ids"]]
        elif is_filtered_view_based_update:
            orders_affected: list[str] = [row["id"] if isinstance(row, dict) else row for row in filtered_rows]
            is_removal: bool = "lots2-orders-deselect-visible" in changed_ids
            if is_removal:
                new_selected_rows["ids"] = [order for order in new_selected_rows["ids"] if order not in orders_affected]
            else:
                new_selected_rows["ids"] = new_selected_rows["ids"] + [order for order in orders_affected if order not in new_selected_rows["ids"]]
    #if is_init_command:
    #    # TODO1
    selected_ids: list[str] = new_selected_rows["ids"]
    _availability_by_order: dict[str, datetime|None] = {}

    def availability_for_order(order: str) -> datetime|None:
        if order in _availability_by_order:
            return _availability_by_order[order]
        o = order_ids[order]
        if o.lots is None:
            return None
        prev_lot_proc = next((p for p in prev_processes if p in o.lots), None)
        prev_lot_id = o.lots.get(prev_lot_proc)
        prev_lot = all_lots.get(prev_lot_id)
        if prev_lot is None or prev_lot.end_time is None or not prev_lot.active:   # or not snapshot_provider.is_lot_complete(prev_lot):
            _availability_by_order[order] = None
            return None
        end_time = prev_lot.end_time
        try:
            lt_times = snapshot_provider.get_order_lot_times(snapshot_obj.timestamp, o.id)
        except NotImplementedError:
            lt_times = None
        if lt_times is not None and len(lt_times) > 0 and prev_lot_proc in lt_times[o.id]:
            end_time = lt_times[o.id][prev_lot_proc].end
            if transport_times is not None:
                previous_lot = o.lots[prev_lot_proc]
                start_equipment = next((e for e in site.equipment if e.process == prev_lot_proc and e.id in snapshot_obj.lots and
                                                    any(lt.id == previous_lot for lt in snapshot_obj.lots[e.id])), None)
                if start_equipment is not None:
                    t_times = [t for t in (transport_times(start_equipment.id, eq) for eq in current_process_plants if eq in o.allowed_equipment) if t is not None]
                    max_transport: timedelta = max(t_times) if len(t_times) > 0 else timedelta()
                    end_time = end_time + max_transport
        _availability_by_order[order] = end_time
        return end_time

    #orders_data["orders"] = selected_ids
    if hide_next_procs or hide_released_lots or hide_unavailable:

        def _filter_order(o: Order) -> bool:
            if hide_next_procs:
                #process_ids = o.current_processes
                #order_processes = [procs_by_id.get(p_id) for p_id in process_ids if p_id in procs_by_id]
                #is_at_follow_up_proc: bool = any(all_procs.index(p) > current_process_idx for p in order_processes)
                is_at_follow_up_proc: bool = any(p in follow_up_process_ids for p in o.current_processes)
                if is_at_follow_up_proc:
                    return False
            if hide_released_lots:
                lot = snapshot_obj.get_order_lot(site, o.id, process)
                if lot is not None and not snapshot_provider.is_lot_reschedulable(lot):
                    return False
            if hide_unavailable:
                if not all(p in current_process_ids or p in follow_up_process_ids for p in o.current_processes):
                    end_time = availability_for_order(o.id)
                    has_lot_in_time = end_time is not None and end_time <= actual_start_time
                    return has_lot_in_time
            return True
        orders_sorted = [o for o in orders_sorted if _filter_order(o)]

    def order_to_json(o: Order):
        as_dict = o.model_dump(exclude_none=True, exclude_unset=True)
        for key in ["lots", "lot_positions"]:
            if key in as_dict:
                as_dict[key] = json.dumps(as_dict[key])
        if o.allowed_equipment is not None:
            as_dict["allowed_equipment"] = [plants[p].name_short if p in plants else str(p) for p in o.allowed_equipment]
        if o.current_equipment is not None:
            as_dict["current_equipment"] = [plants[p].name_short if p in plants else str(p) for p in o.current_equipment]
        if isinstance(o.material_properties, BaseModel):
            as_dict.update(o.material_properties.model_dump(exclude_none=True, exclude_unset=True))
        elif isinstance(o.material_properties, dict):
            as_dict.update(o.material_properties)
        if o.lots is not None:
            lot = snapshot_obj.get_order_lot(site, o.id, process)
            if lot is not None:
                as_dict["lot_info"] = _lot_info(lot)
            prev_lot_proc = next((p for p in previous_processes if p in o.lots), None)
            prev_lot_id = o.lots.get(prev_lot_proc)
            prev_lot = all_lots.get(prev_lot_id)
            if prev_lot is not None:
                as_dict["prev_lot_info"] = _lot_info(prev_lot)
                availability = availability_for_order(o.id)
                if availability is not None:
                    as_dict["availability"] = DatetimeUtils.format(state.as_timezone(availability), use_zone=False).replace("T", " ")
        return as_dict
    sorted_orders = [order_to_json(order) for order in orders_sorted]
    order_ids2 = [o.id for o in orders_sorted]
    weight = sum(o.actual_weight for o in orders_sorted if o.id in selected_ids)
    orders_data["orders_selected_cnt"] = len([o for o in selected_ids if o in order_ids2])
    orders_data["orders_selected_weight"] = weight
    first_orders = sorted_orders[0:min(5, len(sorted_orders))]
    try:
        relevant_fields: list[str]|None = state.get_cost_provider().relevant_fields(site.get_equipment(current_process_plants[0]))
        if relevant_fields is not None:
            def field_sort_id(f: dict[str, Any]) -> int:
                _id = f.get("field")
                if not _id:
                    return 1000
                is_material_prop = False
                if _id not in relevant_fields:
                    mat_id = "material_properties." + _id
                    is_material_prop = mat_id in relevant_fields
                field_id = mat_id if is_material_prop else _id
                if field_id in relevant_fields and next((o for o in first_orders if o.get(_id) is not None), None) is not None:
                    return relevant_fields.index(field_id)
                if field_id == "current_equipment":
                    return -4
                if field_id == "lot_info":
                    return -3
                if field_id == "prev_lot_info":
                    return -2
                if field_id == "availability":
                    return -1
                return 1000
            fields.sort(key=field_sort_id)
    except:
        pass
    #start_time_formatted = DatetimeUtils.format(actual_start_time.astimezone(), use_zone=False).replace("T", " ") if actual_start_time is not None else None
    return fields, sorted_orders, new_selected_rows, "sizeToFit"   #, start_time_formatted  # , orders_data

# Old filter has the form {}, or {"lots": {'filterType': 'text', 'type': 'contains', 'filter': '"DGL04.81"'}}
@callback(
    Output("lots2-orders-table", "filterModel"),
    Output("lots2-oders-lots-lots", "value"),
    Output("lots2-orders-clear-table-filters", "disabled"),
    Input("lots2-orders-clear-table-filters", "n_clicks"),
    Input("lots2-oders-lots-lots", "value"),
    Input("lots2-orders-table", "filterModel"),
)
def update_table_filters(_, selected_lots: list[str]|None, old_filter):
    if not dash_authenticated(config):
        return dash.no_update, dash.no_update, dash.no_update
    changed_ids: list[str] = GuiUtils.changed_ids()
    if "lots2-orders-clear-table-filters" in changed_ids:
        return {"model": {}}, [], True
    old_filter = old_filter if old_filter is not None else {}
    if "lots2-oders-lots-lots" in changed_ids:
        old_filter.pop("lots", None)
        if selected_lots is not None and len(selected_lots) > 0:
            if len(selected_lots) == 1:
                old_filter["lots"] = {"filterType": "text", "type": "contains", "filter": "\"" + selected_lots[0] + "\""}
            else:
                old_filter["lots"] = {"filterType": "text", "operator": "OR", "conditions":
                        [{"filterType": "text", "type": "contains", "filter": "\"" + lot + "\""} for lot in selected_lots]}
        return old_filter, dash.no_update, len(old_filter) == 0
    return dash.no_update, dash.no_update, len(old_filter) == 0


#@callback(
#    Output("lots2-structure-logging", "value"),
#    # Output("lots2-structure-sum", "value"),
#    Input("lots2-material-setpoints", "data")
#)
#def show_userinput_structure_planning( json_data):
#    result_structure_planning = str(json_data)
#    def get_sum_from_setpoints():
#        # calc sum for one column
#        colsum = 0
#        if json_data is not None:
#            site = state.get_site()
#            material_categories = site.material_categories
#            cat0 = material_categories[0]
#            for myclass in cat0.classes:
#                if myclass.id in json_data.keys():
#                    colsum = colsum + json_data.get(myclass.id)
#        return colsum
#
#    sum_setpoints = get_sum_from_setpoints()
#    return result_structure_planning   # , sum_setpoints

@callback(
    Output("lots2-orders-custom-priority-table", "rowData"),
    State("lots2-orders-table", "selectedRows"),
    Input("lots2-orders-custom-priority-open", "n_clicks"),
    Input("lots2-orders-custom-priority-clear", "n_clicks")
)
def show_orders_priority_table(selected_rows: list[dict[str, any]]|None, _1, _2):
    order_rows = selected_rows
    if order_rows is not None:
        for o in order_rows:
            o["custom_priority"] = o["priority"]
    return order_rows

@callback(
    Output("lots2-custom-priority-store", "clear_data"), #&&&&
    Input("lots2-orders-custom-priority-clear", "n_clicks"),
)
def clear_orders_priority_table(_1):
    my_clear = True
    return my_clear

@callback(
    Output("lots2-custom-priority-store", "data"),        #Store
    State("lots2-orders-custom-priority-table", "rowData"),
    Input("lots2-orders-custom-priority-save", "n_clicks"),
)
def save_orders_priority_table(custom_rows: list[dict[str, any]]|None, _):
    # take only some cols
    custom_rows_short = [{key: row[key] for key in {'id', 'priority', 'custom_priority'}} for row in custom_rows]
    # to use in dash Store json only
    custom_rows_json = json.dumps(custom_rows_short)
    # just save to store
    return custom_rows_json

@callback(
    Output("lots2-prio-logging", "value"),
    Input("lots2-custom-priority-store", "data")
)
def show_userinput_custom_prio( custom_prio):
    # just test logging
    result_custom_prio = str(custom_prio)
    return result_custom_prio


@callback(
    Output("lots2-orders-backlog-count", "children"),
    Output("lots2-num-orders", "children"),
    Output("lots2-orders-backlog-weight-acc", "children"),
    Input("lots2-orders-data", "data"),
)
def orders_updated(orders_data: dict[str, str]|None):
    if not dash_authenticated(config):
        return None, None, None
    if orders_data is None:
        return 0, 0, 0
    cnt = orders_data.get("orders_selected_cnt", 0)
    weight = orders_data.get("orders_selected_weight", 0)
    return cnt, cnt, f"{weight:.2f}"


clientside_callback(
    ClientsideFunction(
        namespace="dialog",
        function_name="showModal"
    ),
    Output("lots2-ltp-dialog", "title"),
    Input("lots2-targets-init-ltp", "n_clicks"),
    State("lots2-ltp-dialog", "id"),
)

clientside_callback(
    ClientsideFunction(
        namespace="dialog",
        function_name="closeModal"
    ),
    Output("lots2-ltp-cancel", "title"),
    Input("lots2-ltp-cancel", "n_clicks"),
    State("lots2-ltp-dialog", "id")
)

clientside_callback(
    ClientsideFunction(
        namespace="dialog",
        function_name="closeModal"
    ),
    Output("lots2-ltp-table", "title"),
    #Input("lots2-ltp-table", "selectedRows"),
    Input("lots2-ltp-submit", "n_clicks"),
    State("lots2-ltp-dialog", "id")
)

@callback(
    Output("lots2-objectives-history", "data"),
    Output("lots2-lots-data", "data"),
    Output("lots2-lotsview-header", "hidden"),
    State({"role": "snapshot-selector", "page": translations_key}, "data"),
    State({"role": "process-selector", "page": translations_key}, "value"),
    Input("lots2-interval", "n_intervals"),
    Input("lots2-init-selector", "value"),
    #Input("lots2-existing-sols", "value")
)
def update_solution_state(snapshot: str|datetime|None, process: str|None, _, selected_init_method: str|None):  # , selected_solution: str|None):
    selected_solution = None
    changed_ids: list[str] = GuiUtils.changed_ids()
    solution_selected: bool = selected_init_method == "result" and "lots2-existing-sols" in changed_ids  # TODO this is not implemented here yet
    history: list[float] | None = None
    solution: ProductionPlanning | None = None
    opti_state = state.get_lot_creator()
    is_snap_solution: bool = False
    snapshot = DatetimeUtils.parse_date(snapshot)
    lot_creation_listener = opti_state.listener()
    is_listener_solution: bool = lot_creation_listener is not None and process == opti_state.listener().process()
    if solution_selected and snapshot is not None and process is not None and selected_solution is not None:
        optimization_state: LotsOptimizationState|None = state.get_results_persistence().load(snapshot, process, selected_solution)
        history = [h.total_value for h in optimization_state.history]
        solution = optimization_state.current_solution
    elif is_listener_solution:  # lot_creation_listener is not None :
        history = lot_creation_listener.history()
        solution, _ = lot_creation_listener.solution()
    else:
        lots_hidden = snapshot is None or process is None  #  or selected_init_method is None or (selected_init_method == "result" and selected_solution is None)
        if lots_hidden:
            return None, None, True
        horizon = timedelta(days=1)  # ?
        #if selected_init_method == "duedate":
        #    solution, _ = state.get_due_date_solution(process, snapshot, horizon)
        #else:
        # Display the current snapshot solution
        solution, _ = state.get_snapshot_solution(process, snapshot, horizon)
        obj = state.get_cost_provider().process_objective_function(solution).total_value
        history = [obj]
        is_snap_solution = True
    lots_data = prepare_lots_for_lot_view(snapshot, process, solution, is_snap_solution=is_snap_solution, preprend_snapshot=is_listener_solution)
    return history, lots_data, False


@callback(
    Output("lots2-creation-objectives", "figure"),
    #Output("lots2-creation-graph", "hidden"),
    Input("lots2-objectives-history", "data"),
)
def update_figure(history: list[float]|None):
    lot_creation_listener = None if history is not None else state.get_lot_creator().listener()
    if history is None and lot_creation_listener is None:
        return px.line() #, False
    history = history if history is not None else lot_creation_listener.history()
    df = pd.DataFrame({"iteration": range(len(history)), "objective": history})
    return px.line(df, markers=True, x="iteration", y="objective") #, False




# It would be nice to extract this from the huge function below, but it would inevitably lead to circular dependencies
#@callback(
#          Output("lots2-iterations-value", "children"),
#          Output("lots2-num-iterations", "value"),
#          Input("lots2-iterations", "data"),
#)
#def set_iterations(iterations: str):
#    try:
#        iterations_int = int(float(iterations))
#        if iterations_int <= 0:
#            raise Exception("Number iterations must not be negative")
#        return iterations_int, iterations_int
#    except:
#        return "", ""


@callback(Output("lots2-start", "disabled"),
          Output("lots2-stop", "disabled"),
          Output("lots2-continue", "hidden"),
          #Output("lots2-process-selector", "value"),  # causes a lot of problems
          Output({"role": "process-selector", "page": translations_key}, "disabled"),  # ok?
          #Output("lots2-process-selector", "disabled"),  #
          Output("lots2-num-iterations", "value"),
          Output("lots2-iterations", "data"),
          Output("lots2-iterations-value", "children"),

          Output("lots2-init-results-selector", "hidden"),
          Output("lots2-init-selector", "value"),
          Output("lots2-existing-sols", "options"),
          Output("lots2-existing-sols", "value"),

          Output("lots2-existing-sols", "disabled"),
          #Output("lots2-init-selector", "disabled"),   # unsupported option

          Output("lots2-control-btns", "title"),
          Output("lots2-interval", "interval"),
          Output("lots2-running-indicator", "hidden"),
          Output("lots2-warning-message", "children"),
          Output("lots2-warning-message", "className"),

          State({"role": "snapshot-selector", "page": translations_key}, "data"),
          State("lots2-planning-itv-start", "data"),
          State("lots2-check-use-lot-range", "value"),
          State("lots2-check-append_to_lot", "value"),
          State("lots2-details-plants", "children"),
          State("lots2-details-performance-models", "children"),
          #State("lots2-settings-popup-data", "data"),
          State("lots2-orders-table", "selectedRows"),
          State("lots2-comment", "value"),

          State("lots2-orders-data", "data"),  # we'd like to make this an Input, but it leads to circular dependencies with process_selector
          State("lots2-store-results", "value"),
          #State("lots2-structure-sum", "value"),
          State("lots2-material-setpoints", "data"),
          State("lots2-custom-priority-store", "data"),
          State("lots2-details-plants", "children"),
          State({"id": "lots2-energy-kpis", "service": ALL}, "id"),
          State({"id": "lots2-energy-kpis", "service": ALL}, "value"),

          Input("lots2-active-tab", "data"),                               # as a workaround for the above problem we trigger on tab changes
          Input("lots2-target-weight", "data"),
          # Input instead of State because we validate the values and disable the start button if it is invalid
          Input("lots2-horizon-hours", "value"),
          Input("lots2-num-iterations", "value"),
          Input("lots2-iterations", "data"),
          Input({"role": "process-selector", "page": translations_key}, "value"),
          Input("lots2-init-selector", "value"),
          Input("lots2-existing-sols", "value"),
          Input("lots2-start", "n_clicks"),
          Input("lots2-stop", "n_clicks"),
          Input("lots2-continue", "n_clicks"),
          Input("lots2-interval", "n_intervals"),
          Input("lang", "data")
          )
def process_changed(snapshot: datetime|None,
                    period_start,
                    use_lot_range0: list[Literal[""]],
                    append_to_lots0: list[Literal[""]],
                    target_elements: list[Component]|None,
                    perf_model_elements: list[Component]|None,
                    selected_order_rows: list[dict[str, any]] | None,
                    create_comment: str|None,
                    order_data: dict[str, Any] | None,  # keys "snapshot", "process", "orders_selected_cnt", "orders_selected_weight"
                    store_results0: list[Literal[""]],
                    #structure_sum: int|None,
                    material_structure: dict[str, any]|None,
                    orders_custom_priority_json: str|None,
                    components: list[Component]|None,
                    energy_kpi_services: Sequence[Mapping[str, str]] | None,
                    energy_kpi_service_checkstatus: Sequence[Sequence[Literal[""]]]|None,
                    _tab: Literal["targets", "orders", "settings"],
                    target_weight: float,
                    horizon_hours: int,
                    iterations: float|str,
                    iterations_stored: int|None,
                    process: str,
                    selected_init_method: Literal["heuristic", "duedate", "snapshot", "result"]|None,
                    existing_solution: str|dash._callback.NoUpdate|None,
                    _, __, ___, _v, lang: str|None
                    ):
    kpi_services: Sequence[str]|None = None
    if energy_kpi_services is not None and energy_kpi_service_checkstatus is not None:
        energy_service_indices = [idx for idx, check in enumerate(energy_kpi_service_checkstatus) if "" in check]
        kpi_services = [energy_kpi_services[idx]["service"] for idx in energy_service_indices]
        if len(kpi_services) == 0:
            kpi_services = None
    warning_message = ""
    warning_class = "lots2-message-severe"

    #process_out = dash.no_update  #default, process_out = process only if changed inside

    # check structure_sum vs details_sum
    def _structure_calc_sum( components: list[Component] | None, process: str | None):
        plants = state.get_site().get_process_equipment(process)
        total_weight, message = target_values_sum(process=process, plants=[p.id for p in plants], components=components)
        return total_weight
    details_sum = _structure_calc_sum(components, process)
    structure_sum = None if material_structure is None else material_structure.get("_sum")
    if structure_sum is not None and structure_sum > 0 and details_sum > 0:
        diff = 2 * abs(structure_sum - details_sum) / (structure_sum + details_sum)
        if diff > 0.01:
            warning_message = f"Warning : Weight sum has changed, please open StructurePlanning again and select \"Accept\""

    # prepare using primary_category
    site = state.get_site()
    def _get_primary_category(process_name) -> str | None:
        #structure_planning = site.structure_planning
        if not site.lot_creation or not site.lot_creation.processes or process_name not in site.lot_creation.processes:
            return None
        structure_planning = site.lot_creation.processes[process_name].structure
        return structure_planning.primary_category if structure_planning is not None else None

    def _get_primary_classes(process_name) -> list[str] | None:
        #structure_planning = site.structure_planning
        if not site.lot_creation or not site.lot_creation.processes or process_name not in site.lot_creation.processes:
            return None
        structure_planning = site.lot_creation.processes[process_name].structure
        return structure_planning.primary_classes if structure_planning is not None else None

    orders_custom_priority = None
    if orders_custom_priority_json is not None:
        orders_custom_priority_all = json.loads(orders_custom_priority_json)  # in Store as json -> list of dicts
        orders_custom_priority = {order["id"]: order["custom_priority"] for order in orders_custom_priority_all if order["priority"] != order["custom_priority"]}
        if not orders_custom_priority:  #{}
            orders_custom_priority = None

    primary_category = _get_primary_category(process)
    primary_classes = _get_primary_classes(process)
    use_lot_range: bool = len(use_lot_range0) > 0
    append_to_lots: bool = len(append_to_lots0) > 0
    interval = 3_600_000
    if not dash_authenticated(config):
        return (True, True, True, #  process_out,
                True, iterations, iterations, iterations, True, selected_init_method, [],
                existing_solution, True, "Not authenticated", interval, True, warning_message or "Not authenticated", warning_class)
    store_results: bool = len(store_results0) > 0
    changed_ids: list[str] = GuiUtils.changed_ids()
    # if running, then use configured iterations from run
    used_iterations = iterations if "lots2-num-iterations" in changed_ids else iterations_stored
    iterations = int(float(used_iterations)) if used_iterations is not None else 100

    snapshot = DatetimeUtils.parse_date(snapshot)
    is_running, proc_running = check_running_optimization()
    process_in = process
    if is_running:
        process = proc_running
        #if process != process_in:
        #    process_out = process
    elif "selected-process" in changed_ids:  # ensure graph output is removed  # TODO
        existing_solution = None
        # update iterations
        lc = site.lot_creation
        if lc is not None:
            iterations0 = lc.processes[process].default_iterations if process in lc.processes and lc.processes[process].default_iterations is not None else lc.default_iterations
            if iterations0 is not None:
                iterations = iterations0

    selection_disabled: bool = False
    results = []
    existing_solutions: list[str]|dash._callback.NoUpdate = state.get_results_persistence().solutions(snapshot, process) if \
        (process is not None and snapshot is not None) and (selected_init_method is None or selected_init_method == "result") else dash.no_update
    if isinstance(existing_solutions, list) and len(existing_solutions) > 0:
        results = [{"label": sol, "value": sol, "title": sol} for sol in existing_solutions]
    result_selector_hidden: bool = selected_init_method != "result"
    stop_disabled = check_stop_optimization(changed_ids)
    is_de: bool = lang and lang.startswith("de")
    if is_running and not stop_disabled:
        interval = 3000
        selection_disabled = True
        #for result in results:  # TODO not working
        #    result["disabled"] = True
        #settings_trigger_hidden = selected_init_method == "result"
        running_msg = "Optimierung läuft" if is_de else "Optimization running"
        return (True, stop_disabled, True, #process_out,
                True, iterations, iterations, iterations, result_selector_hidden, selected_init_method, results,
                existing_solution, selection_disabled, running_msg, interval, False, warning_message, warning_class)
    if horizon_hours is None or iterations is None or process is None or snapshot is None:
        title = ("Bitte zunächst eine Anlagenstufe auswählen" if is_de else "Select a process first") if process is None \
            else ("Bitte zunächst einen Snapshot auswählen" if is_de else "Select a snapshot first") if snapshot is None \
            else ("Bitte ein gültiges Planungsintervall eingeben" if is_de else "Enter valid planning horizon")
        warning_message = warning_message if warning_message else title
        return (True, stop_disabled, True, #process_out,
                False, iterations, iterations, iterations, True, selected_init_method, [], None,
                selection_disabled, title, interval, True, warning_message, warning_class)
    if selected_init_method is None:
        if len(existing_solutions) > 0:
            selected_init_method = "result"
        else:
            selected_init_method = "heuristic"
    cntable, cnt_proc = continue_possible()
    continue_hidden = not cntable or cnt_proc != process
    # TODO orders > 1 or orders > 0
    orders_unselected: bool = order_data is None or not order_data.get("orders_selected_cnt", 0) > 0 or \
                              order_data.get("process") != process or order_data.get("snapshot") != DatetimeUtils.format(snapshot)
    plant_targets_unset: bool = target_elements is None and selected_init_method != "result"
    if orders_unselected or plant_targets_unset:
        title = ("Bitte zunächst den Auftragsvorrat auswählen" if is_de else "Select orders first") if orders_unselected \
            else ("Bitte zunächst die Anlagenziele auswählen" if is_de else "Set plant targets first")
        warning_message = warning_message if warning_message else title
        return (True, stop_disabled, continue_hidden, #process_out,
                False, iterations, iterations, iterations, True, selected_init_method, [], None,
                selection_disabled, title, interval, True, warning_message, warning_class)
    result_selector_hidden = selected_init_method != "result"
    # here start optimization
    start_disabled, error_msg, info_msg = check_start_optimization(changed_ids, process, snapshot, iterations, period_start, horizon_hours, selected_init_method,
                existing_solution if selected_init_method == "result" else None, use_lot_range, append_to_lots, target_elements, perf_model_elements, material_structure,
                orders_custom_priority, selected_order_rows, create_comment, kpi_services, store_results, _tab)
    if len(warning_message) == 0 and info_msg is not None:
        warning_message = info_msg
    continue_started = False
    if not start_disabled:
        continue_started, info_msg = continue_optimization(changed_ids, process, iterations, store_results)
        if len(warning_message) == 0 and info_msg is not None:
            warning_message = info_msg
        if continue_started:
            start_disabled = True
    if selected_init_method == "result" and existing_solution is None:
        if start_disabled or len(existing_solutions) == 0 or "create-existing-sols" in changed_ids:  # trying to start the optimization, or explicitly deselected solution id # TODO check
            title = ("Bestehende Lösung auswählen" if is_de else "Select an existing result") if len(results) > 0 else \
                ("Keine Lösungen vorhanden, bitte eine andere Initialisierungsmethode auswählen." if is_de else "No previous results avaialable, select a different initialization method.")
            warning_message = warning_message if warning_message else title
            return (True, stop_disabled, True, #process_out,
                    False, iterations, iterations, iterations, False, selected_init_method, results, existing_solution,
                    selection_disabled, title, interval, True, warning_message, warning_class)
        existing_solution = existing_solutions[-1]  # ?
    existing_solution = existing_solution if selected_init_method == "result" else dash.no_update
    stop_disabled = not start_disabled
    if start_disabled:  # just started the optimization
        interval = 3000
        selection_disabled = True
        #for result in results:  # TODO not working
        #    result["disabled"] = True
    process_selection_disabled = not stop_disabled
    running_indicator_hidden = not start_disabled
    continue_hidden = continue_hidden or start_disabled
    #settings_trigger_hidden = selected_init_method == "result"
    #settings_trigger_disabled = start_disabled

    if warning_message is not None and len(warning_message) > 0:
        start_disabled = True
    elif error_msg is not None:
        warning_message = error_msg
    backlog_weight = order_data.get("orders_selected_weight", 0) if order_data is not None else 0
    if (warning_message is None or warning_message == "") and _tab == "settings" and target_weight is not None and target_weight > backlog_weight:
        warning_message = f"Auftragsvorrat von {backlog_weight:.1f}t reicht nicht für die geplanten {target_weight:.1f}t." if is_de else \
                f"Order backlog of {backlog_weight:.1f}t does not cover the targeted {target_weight:.1f}t."
        warning_class = "lots2-message-warn"
    return (start_disabled, stop_disabled, continue_hidden, #process_out,
            process_selection_disabled, iterations, iterations, iterations, result_selector_hidden,
            selected_init_method, results, existing_solution, selection_disabled, "Start/stop planning optimization", interval, running_indicator_hidden,
            warning_message, warning_class)

def continue_possible() -> tuple[bool, str|None]:
    return state.get_lot_creator().continue_possible()

def check_running_optimization() -> tuple[bool, str|None]:
    return state.get_lot_creator().is_running()

def check_stop_optimization(changed_ids: list[str]) -> bool:
    opti_state = state.get_lot_creator()
    if "lots2-stop" in changed_ids:
        opti_state.stop()
        return True
    return not opti_state.is_running()[0]


def continue_optimization(changed_ids: list[str], process: str|None, iterations: int|None, store_results: bool) -> tuple[bool, str|None]:
    try_continue: bool = "lots2-continue" in changed_ids
    if not try_continue:
        return False, None
    opti_state = state.get_lot_creator()
    cnt, proc = opti_state.continue_possible()
    if not cnt:
        return False, "Cannot continue optimization, " + ("still running or no optimization active")
    if process != proc:
        return False, f"Existing optimization was for a different process: {proc}"
    return opti_state.continue_optimization(iterations, store_results)


#TODO take into account planning horizon / horizon hours?
def check_start_optimization(changed_ids: list[str], process: str|None, snapshot: datetime|None, iterations: int|None, period_start: str|None,
                             horizon_hours: int, selected_init_method: Literal["heuristic", "duedate", "snapshot", "result"],
                             existing_solution: str|None,
                             use_lot_range: bool,
                             append_to_lots: bool,  # TODO
                             plant_target_components: list[Component]|None,
                             perf_model_components: list[Component]|None,
                             material_structure: dict[str, any]|None,
                             orders_custom_priority: dict[str, int]|None,
                             #order_data: dict[str, str] | None,
                             selected_order_rows: list[dict[str, any]]|None,
                             create_comment: str|None,
                             energy_kpi_service_ids: Sequence[str]|None,
                             store_results: bool, tab: Literal["targets", "orders", "settings"]) -> tuple[bool, str|None, str | None]:
    """
    :return:
        - bool: whether the optimization is running
        - str: an error message
        - str: user info message GUI
    """
    is_running, _ = state.get_lot_creator().is_running()
    if process is None or snapshot is None:
        return is_running, None, None
    snapshot_obj = state.get_snapshot(snapshot)
    horizon = timedelta(hours=horizon_hours)
    start_time = DatetimeUtils.parse_date(period_start) or snapshot_obj.timestamp
    period: tuple[datetime, datetime] = (start_time, start_time + horizon)
    is_start_command = "lots2-start" in changed_ids and not is_running
    if append_to_lots and not is_running and tab == "settings":  # only if tab is settings to avoid too frequent updates
        # fail if there is a plant without selected lot
        plants = state.get_site().get_process_equipment(process)
        targets, targets_customized, predecessor_lots, info_msg = target_values_from_settings(process, period,[p.id for p in plants],use_lot_range, plant_target_components)
        if targets is not None:
            plants_without_lot = [p for p in targets.target_weight.keys() if p not in predecessor_lots]
            if len(plants_without_lot) > 0:
                site = state.get_site()
                return False, None, f"No lot selected for equipment(s) {[site.get_equipment(p).name_short for p in plants_without_lot]}"
            for plant, weight in targets.target_weight.items():
                lot_id: str = predecessor_lots[plant]
                lot_obj = next((lot for lot in snapshot_obj.lots.get(plant, []) if lot.id == lot_id), None)
                if lot_obj is None:
                    error = f"Lot {lot_id} not found for plant {plant}"
                    return False, error, error
                if lot_obj.weight is not None and plant in targets.target_weight and targets.target_weight[plant].total_weight <= lot_obj.weight:
                    return False, None, f"Scheduled target weight {targets.target_weight[plant].total_weight:.2f} t for equipment {plant} is " + \
                            f"less than the existing lot size {lot_obj.weight:.2f} t for lot {lot_id}"
    if is_start_command:
        try:
            snapshot_obj = state.get_snapshot(snapshot)
            horizon = timedelta(hours=horizon_hours)
            persistence = state.get_results_persistence()
            optimization_state: LotsOptimizationState | None = None
            initial_solution: ProductionPlanning|None = None
            best_solution: ProductionPlanning|None = None
            history: list[ObjectiveFunction]|None = None
            targets: ProductionTargets|None = None
            targets_customized: bool = False
            orders: list[str]|None = None
            optimization_algo: LotsOptimizationAlgo = state.get_lots_optimization()
            parameters: dict[str, any]|None = None
            perf_models: list[PlantPerformanceModel] = None
            energy_kpi_services: dict[EnergyKpi, dict[EnergyType, EnergyKpiService]] | None = None
            energy_services: Mapping[EnergyType, EnergyService] | None = None

            if energy_kpi_service_ids is not None:
                all_kpi_services = [service for s_id, service in state.get_energy_kpi_services().items() if s_id in energy_kpi_service_ids]
                energy_kpi_services = {}
                energy_types = set()
                for kpi in all_kpi_services:
                    if kpi.kpi not in energy_kpi_services:
                        energy_kpi_services[kpi.kpi] = {}
                    energy_kpi_services[kpi.kpi][kpi.energy_type] = kpi
                    energy_types.add(kpi.energy_type)
                energy_services = {et: state.get_energy_service(et) for et in energy_types}
            if existing_solution is not None:
                optimization_state = persistence.load(snapshot, process, existing_solution)
                initial_solution = optimization_state.current_solution
                targets = initial_solution.get_targets()
                best_solution = optimization_state.best_solution
                history = optimization_state.history
                parameters = optimization_state.parameters
                perf_model_ids = parameters.get("performance_models", []) if parameters is not None else []
                if len(perf_model_ids) > 0:
                    perf_models = [model for model in state.get_plant_performance_models() if model.id() in perf_model_ids]
            else:
                plants = state.get_site().get_process_equipment(process)

                targets, targets_customized, predecessor_lots, info_msg = target_values_from_settings(process, period, [p.id for p in plants], use_lot_range, plant_target_components)
                if info_msg is not None:
                    return is_running, None, info_msg
                if material_structure is not None and len(material_structure) > 0:
                    targets.material_weights = material_structure
                perf_models = performance_models_from_elements(process, perf_model_components)
                snapshot_serialized: str = DatetimeUtils.format(snapshot)
                orders: list[str] = [row["id"] if isinstance(row, dict) else row for row in selected_order_rows]
                predecessor_orders = {} if predecessor_lots is not None else None
                assignments = None if not append_to_lots else {}
                if predecessor_lots is not None:
                    for plant, lot_id in predecessor_lots.items():
                        lot_obj = next((lot for lot in snapshot_obj.lots.get(plant, []) if lot.id == lot_id), None)
                        if lot_obj is None:
                            raise Exception(f"Lot {lot_id} not found for plant {plant}")
                        if len(lot_obj.orders) > 0:
                            predecessor_orders[plant] = lot_obj.orders[-1]   # last order of the lot
                            if append_to_lots:
                                for idx, o in enumerate(lot_obj.orders):
                                    assignments[o] = OrderAssignment(order=o, equipment=plant, lot=lot_id, lot_idx=idx+1)
                if append_to_lots:   # use existing lots (one per equipment) and append orders to those
                    for o in (o for o in orders if o not in assignments):
                        assignments[o] = OrderAssignment(order=o, equipment=-1, lot="", lot_idx=-1)
                    initial_solution = state.get_cost_provider().evaluate_order_assignments(process, assignments, targets, snapshot_obj,
                                                            orders_custom_priority=orders_custom_priority, previous_orders=predecessor_orders)
                elif selected_init_method == "duedate":
                    initial_solution, targets = optimization_algo.due_dates_solution(process, snapshot_obj, horizon, state.get_cost_provider(),
                                                    targets=targets, orders=orders, previous_orders=predecessor_orders)
                elif selected_init_method == "snapshot":
                    initial_solution, targets = optimization_algo.snapshot_solution(process, snapshot_obj, horizon, state.get_cost_provider(),
                                             targets=targets, orders=orders, previous_orders=predecessor_orders)
                else:  # init = heuristic
                    initial_solution, targets = optimization_algo.heuristic_solution(process, snapshot_obj, horizon, state.get_cost_provider(),
                                state.get_snapshot_provider(), targets, orders, start_orders=None,  # TODO start orders
                                orders_custom_priority=orders_custom_priority, previous_orders=predecessor_orders)
                parameters = {
                    "targets": "snapshot" if not targets_customized else "custom",
                    "horizon_hours": horizon_hours,
                    "target_production": sum(t.total_weight for t in targets.target_weight.values()),
                    "initialization": selected_init_method if not append_to_lots else "append_to_lots",
                    "performance_models": [model.id() for model in perf_models]
                }
            if len(targets.target_weight) == 0 or sum(t.total_weight for t in targets.target_weight.values()) <= 0:
                raise Exception("Nothing scheduled")  # TODO display it somewhere
            if len(initial_solution.order_assignments) == 0:
                raise Exception("No orders included")  # TODO
            if create_comment is not None and len(create_comment) > 0 and parameters is not None:
                parameters["comment"] = create_comment
            shifts: Mapping[int, Sequence[PlannedWorkingShift]] = state.get_shifts_provider().load_all(targets.period[0], targets.period[0] + timedelta(days=8), equipments=list(targets.target_weight.keys()), limit=250)
            optimization: LotsOptimizer[any] = optimization_algo.create_instance(process,
                    snapshot_obj, state.get_cost_provider(), targets=targets, initial_solution=initial_solution, min_due_date=None,
                    best_solution=best_solution, history=history, parameters=parameters, orders=orders, performance_models=perf_models,
                    orders_custom_priority=orders_custom_priority, shifts=shifts,
                    energy_kpi_services=energy_kpi_services, energy_services=energy_services
            )   # TODO due date?
            time_id: str = DatetimeUtils.format(DatetimeUtils.now(), use_zone=False).replace("-", "").replace(":", "").replace("T", "")
            lot_creation_listener = FrontendOptimizationListener(id=process + "_" + time_id if existing_solution is None else existing_solution,
                persistence=persistence, store_results=store_results, optimization=optimization, initial_state=optimization_state, parameters=parameters)
            running, err = state.get_lot_creator().start(process, snapshot, lot_creation_listener, optimization, iterations)
            return running, err, None
        except Exception as e:
            traceback.print_exc()
            error_msg = str(e)
            return state.get_lot_creator().is_running()[0], error_msg, "Internal error: " + error_msg
    return state.get_lot_creator().is_running()[0], None, None


@callback(Output("lots2-target-weight", "data"),
         Output("lots2-plant-settings", "data"),
         Input({"role": "plant-checked", "id": ALL}, "id"),
         Input({"role": "plant-checked", "id": ALL}, "value"),
         Input({"role": "plant-input", "id": ALL}, "value"),
         Input({"role": "plant-lot", "id": ALL}, "value"),
         Input({"role": "plant-lotmin", "id": ALL}, "value"),
         Input({"role": "plant-lotmax", "id": ALL}, "value"))
def plant_settings_changed0(plants, checked: Sequence[Sequence[Literal[""]]], inputs: Sequence[str|float], selected_lots: Sequence[str|None],
              lots_min: Sequence[float|None]|None, lots_max: Sequence[float|None]|None):
    if "lots2-active-tab" in GuiUtils.changed_ids():
        return dash.no_update, dash.no_update
    plants_checked = [len(c) > 0 for c in checked]
    total_values = [0 if not plants_checked[idx] or not GuiUtils.is_numeric(inp) else float(inp) for idx, inp in enumerate(inputs)]
    lots_range = None
    if len(lots_min) == len(lots_max) and len(lots_min) == len(plants_checked):
        lots_range = ((float(mn), float(mx)) if checked and GuiUtils.is_numeric(mn) and GuiUtils.is_numeric(mx) else None
                                                                for checked, mn, mx in zip(plants_checked, lots_min, lots_max))
        lots_range = [min_max if min_max is None or min_max[0] <= min_max[1] else None for min_max in lots_range]
    plant_settings = {}
    for idx, p_id_dict in enumerate(plants):
        if not plants_checked[idx] or total_values[idx] <= 0:
            continue
        total = total_values[idx]
        predecessor = selected_lots[idx]
        p_lot_range = lots_range[idx] if lots_range is not None else None
        plant_settings[p_id_dict["id"]] = {"total_value": total, "predecessor_lot": predecessor, "lot_range": p_lot_range}
    return sum(total_values), plant_settings

@callback(
          Output("lots2-active-plants", "data"),
          Output("lots2-planning-itv-start2", "data"),
          Input("lots2-plant-settings", "data"),
          State("lots2-active-plants", "data"),
          State({"role": "snapshot-selector", "page": translations_key}, "data"),
)
def plant_settings_changed(settings: dict[int, Any]|None, active_plants: Sequence[str], snapshot: str|None) -> tuple[Sequence[int], str]:
    if settings is None or len(settings) == 0:
        return tuple(), snapshot
    num_current = len(active_plants)
    num_new = len(settings) if settings is not None else 0

    if num_current == num_new and all(p in settings for p in active_plants):
        active_plants = dash.no_update
    else:
        active_plants = tuple(int(p) for p in settings.keys())
    snap_obj = state.get_snapshot(time=DatetimeUtils.parse_date(snapshot))
    _empty = tuple()
    if snap_obj is not None:
        start_time = None  # snap_obj.timestamp
        for plant, p_settings in settings.items():
            prev_lot = p_settings.get("predecessor_lot")
            lot = next((lt for lt in snap_obj.lots.get(int(plant), _empty) if lt.id == prev_lot), None) if prev_lot is not None else None
            lot_end = lot.end_time if lot is not None and lot.end_time is not None else snap_obj.timestamp
            if start_time is None or lot_end < start_time:
                start_time = lot_end
        if start_time is None:
            start_time = snap_obj.timestamp
    else:
        start_time = DatetimeUtils.now()
    if isinstance(start_time, datetime):
        start_time = DatetimeUtils.format(state.as_timezone(start_time))
    return active_plants, start_time


@callback(
    Output("lots2-planning-itv-start-date", "value"),
          Output("lots2-planning-itv-start-time", "value"),
          Input("lots2-planning-itv-start2", "data"),
)
def planning_start_changed2(start: str|None):
    start = DatetimeUtils.parse_date(start)
    if start is None:
        return dash.no_update,dash.no_update
    return DatetimeUtils.format(state.as_timezone(start), use_zone=False).split("T")

# Swimlane related callbacks

clientside_callback(
    ClientsideFunction(
        namespace="createlots",
        function_name="showLotsSwimlane"
    ),
    Output("lots2-lots-swimlane", "title"),
    Input("lots2-lots-data", "data"),
    State("lots2-shifts", "data"),
    State("lots2-lots-swimlane", "id"),
    State({"role": "process-selector", "page": translations_key}, "value"),
    State("lots2-swimlane-mode", "value")
)

# TODO move to components.py?
clientside_callback(
    ClientsideFunction(
        namespace="createlots",
        function_name="setLotsSwimlaneMode"
    ),
    Output("lots2-lotsview-header", "title"),
    Input("lots2-swimlane-mode", "value"),
    State("lots2-lots-swimlane", "id")
)

# modal dialog
clientside_callback(
    ClientsideFunction(
        namespace="lots2",
        function_name="setMaterialSetpoints"
    ),
    Output("lots2-material-setpoints-user", "data"),
    Input("lots2-materials-accept", "n_clicks"),
    State("lots2-materials-grid", "id"),
    #config_prevent_initial_callbacks=True
)

# reset material grid set default
clientside_callback(
    ClientsideFunction(
        namespace="lots2",
        function_name="resetMaterialGrid"
    ),
    # in theory it should be ok to have no ouput, but it does not work # https://dash.plotly.com/advanced-callbacks#callbacks-with-no-outputs
    Output("lots2-materials-grid", "dir"),
    Input("lots2-materials-setdefault", "n_clicks"),
    State("lots2-weight-total", "value"),
    State("lots2-materials-grid", "id"),
)

# reset material grid set default #NEU
clientside_callback(
    ClientsideFunction(
        namespace="lots2",
        function_name="clearMaterialGrid"
    ),
    # in theory it should be ok to have no ouput, but it does not work # https://dash.plotly.com/advanced-callbacks#callbacks-with-no-outputs
    Output("lots2-materials-grid", "lang"),
    Input("lots2-materials-clear", "n_clicks"),
    State("lots2-weight-total", "value"),
    State("lots2-materials-grid", "id"),
)

clientside_callback(
    ClientsideFunction(
        namespace="lots2",
        function_name="initMaterialGrid2"
    ),
    Output("lots2-materials-grid", "title"),
    Input("lots2-structure-btn", "n_clicks"),
    State({"role": "process-selector", "page": translations_key}, "value"),
    State("lots2-target-weight", "data"),
    State("lots2-material-setpoints-memory", "data"),
    State("lots2-materials-grid", "id"),
    prevent_initial_call=True,
)

clientside_callback(
    ClientsideFunction(
        namespace="lots2",
        function_name="setBacklogStructureOverview"
    ),
    Output("lots2-materials-state", "title"),
    Input("lots2-material-setpoints-repr", "data"),
    State("lots2-dummy-undefined", "data"),
    State("lots2-materials-state", "id"),
)

clientside_callback(
    ClientsideFunction(
        namespace="lots2",
        function_name="setBacklogStructureOverview"
    ),
    Output("lots2-ltp-popup-structure", "title"),
    Input("lots2-material-setpoints-ltp-repr", "data"),
    State("lots2-dummy-undefined", "data"),
    State("lots2-ltp-popup-structure", "id"),
)


#  { mat category id: { name: str, classes: { mat class id: {name: cl name, weight: aggregated weight} } } }
@callback(
          Output("lots2-material-setpoints-repr", "data"),
          Input("lots2-material-setpoints", "data")
)
def structure_settings_changed(structure: dict[str, float]|None) -> dict[str, Any]|None:
    return _structure_to_repr(structure)

@callback(
          Output("lots2-material-setpoints-ltp-repr", "data"),
          Input("lots2-material-setpoints-ltp-row", "data")
)
def structure_settings_changed2(structure: dict[str, float]|None) -> dict[str, Any]|None:
    return _structure_to_repr(structure)


def _structure_to_repr(structure: dict[str, float]|None) -> dict[str, Any]|None:
    if structure is None:
        return None
    result = {}
    for cat in state.get_site().material_categories:
        class_dict = {}
        for clzz in (c for c in cat.classes if c.id in structure):
            class_dict[clzz.id] = {"name": clzz.name or clzz.id, "weight": structure.get(clzz.id, 0.)}
        if len(class_dict) > 0:
            result[cat.id] = {"name": cat.name or cat.id, "classes": class_dict}
    return result if len(result) > 0 else None


clientside_callback(
    ClientsideFunction(
        namespace="dialog",
        function_name="showModal"
    ),
    Output("lots2-structure-dialog", "title"),
    Input("lots2-structure-btn", "n_clicks"),
    State("lots2-structure-dialog", "id")
)

clientside_callback(
    ClientsideFunction(
        namespace="dialog",
        function_name="closeModal"
    ),
    Output("lots2-materials-cancel", "title"),
    Input("lots2-materials-cancel", "n_clicks"),
    State("lots2-structure-dialog", "id"),
    State("lots2-materials-cancel", "title"),
)

clientside_callback(
    ClientsideFunction(
        namespace="dialog",
        function_name="closeModal"
    ),
    Output("lots2-materials-accept", "title"),
    Input("lots2-materials-accept", "n_clicks"),
    State("lots2-structure-dialog", "id"),
    State("lots2-materials-accept", "title"),
)

@callback(
    Output("lots2-weight-total", "value"),
    Input("lots2-structure-btn", "n_clicks"),
    State("lots2-target-weight", "data")
)
def structure_update(_, target: float|None):
    return target

#@callback(
#    Output("lots2-target-weight", "data"),
#    Input("lots2-active-tab", "data"),
#    State("lots2-process-selector", "value"),
#    State("lots2-details-plants", "children"),
#)
#def target_value_update(active_tab: Literal["targets", "orders", "settings"]|None, process: str|None, components: list[Component]|None):
#    plants = state.get_site().get_process_equipment(process)
#    total_weight, message = target_values_sum(process=process, plants=[p.id for p in plants], components=components)
#    return total_weight



@callback(
    Output("lots2-orders-backlog-target-weight", "children"),
    Output("lots2-plant-targets-sum", "children"),
    Input("lots2-target-weight", "data")  # updated on tab changes and when the process changes
)
def target_value_update_backlog(target_value: float):
    if not isinstance(target_value, float|int):
        target_value = 0
    formatted_sum = f"{target_value:.2f}" if int(target_value) != target_value else str(target_value)
    return formatted_sum, formatted_sum


@callback(
    Output("lots2-swimlane-mode", "options"),
    Input("lang", "data")
)
def lang_changed_swimlane(lang: str|None):
    return lots_view_options(lang)


def target_values_from_settings(process: str, period: tuple[datetime, datetime], plants: list[int], use_lot_range: bool, components: list[Component]|None) -> tuple[ProductionTargets|None, bool, dict[int, str], str|None]:
    """
    :return: targets, indicator if default values have been changed, selected predecessor lot by plant , message
    """
    message = None
    if components is None:
        return None, False, None, None

    #all components for this plant
    components_by_plant = {plant: [c for c in components if c.get("props").get("data-plant") == str(plant)] for plant in plants}
    component_by_plant = {plant: cmps[0] if len(cmps) > 0 else None for plant, cmps in components_by_plant.items()}
    if None in component_by_plant.values():  # Need a component for every process plant # why?
        return None, False, None, None

    def plant_included(plant0: int) -> bool:
        # the structure per plant is something like this: <checkbox/><div (plant_element)/><div data-plant=plant.id><input tons></div>,
        # therefore components[components.index(component_by_plant.get(plant0)) - 2] is the checkbox indicating if the plant is active
        return len(components[components.index(component_by_plant.get(plant0)) - 2].get("props").get("children").get("props").get("value")) > 0

    plant_active: dict[int, bool] = {plant: plant_included(plant) for plant in plants}

    def plant_get_lot_range(plant0: int) -> tuple[float|None, float|None]:
        plant_components = components_by_plant[plant0]
        min_component = next(c for c in plant_components if c.get("props").get("className") == "lot2-size-min")
        max_component = next(c for c in plant_components if c.get("props").get("className") == "lot2-size-max")
        min_val = None
        max_val = None
        try:
            min_val = float(min_component.get("props").get("children").get("props").get("value"))
        except TypeError:
            pass
        try:
            max_val = float(max_component.get("props").get("children").get("props").get("value"))
        except TypeError:
            pass
        if max_val == 0:
            return None, None
        return min_val, max_val

    try:
        try:
            target_values: dict[int, float] = {plant: float(c.get("props").get("children").get("props").get("value")) for plant, c in component_by_plant.items()
                                         if plant_active[plant]}
        except TypeError:
            message = "Target production: enter a value"
            return None, False, None, message
        #for target_value in target_values.values():
        #    if target_value == 0:
        #        message = "Target production has to be > 0"
        #        return None, False, message
        if use_lot_range:
            # first check and return onerror
            plant_lot_ranges: dict[int, tuple[float|None, float|None]] = {plant: plant_get_lot_range(plant) for plant in plants if plant_active[plant]}
            for_removal: list[int] = []
            for plant, lot_range in plant_lot_ranges.items():
                has_min = lot_range[0] is not None
                has_max = lot_range[1] is not None
                if has_min != has_max:
                    message = f"Lot range: only min or max has been set for plant {plant}"
                    break
                if has_min and has_max:
                    if lot_range[1] <= lot_range[0]:
                        message = f"Lot range: max has to be greater than min: min={lot_range[0]}, max={lot_range[1]}"
                        break
                if not has_min:
                    for_removal.append(plant)
            if message is not None:
                return None, False, None, message
            else:
                for plant in for_removal:
                    plant_lot_ranges.pop(plant)
                targets: dict[int, EquipmentProduction] = {plant: EquipmentProduction(equipment=plant, total_weight=value,
                                                        lot_weight_range=plant_lot_ranges.get(plant)) for plant, value in target_values.items()}
        else:
            targets: dict[int, EquipmentProduction] = {plant: EquipmentProduction(equipment=plant, total_weight=value,
                                                    lot_weight_range=None) for plant, value in target_values.items()}
        targets = {plant: prod for plant, prod in targets.items() if prod.total_weight > 0}
        changed_plants = [plant for plant, c in component_by_plant.items() if
                          c.get("props").get("children").get("props").get("value") != c.get("props").get("data-default")
                          and plant_active[plant]]
        predecessor_components: dict[int, Component|None] = {plant: next((c for c in components if c.get("props").get("className") == "lots2-order-lots-prevlot"), None) for plant, components in components_by_plant.items()}
        predecessor_lots: dict[int, str] = {p: lot for p, lot  in {p: _selected_dropdown_value(c) for p, c in predecessor_components.items()}.items() if lot is not None}
        return ProductionTargets(process=process, target_weight=targets, period=period), len(changed_plants) > 0, predecessor_lots, message
    except ValueError as e:
        traceback.print_exc()
        return None, False, None, str(e)


@callback(
    Output("lots2-check-hide-released-lots", "options"),
    Input("lang", "data"),
)
def order_backlog_checklist_options(lang: str|None):
    is_de: bool = lang and lang.startswith("de")
    return [{"value": "hide_released", "label": "Freigegebene Lose ausblenden" if is_de else "Hide released lots"},
               {"value": "hide_unavailable", "label": "Nicht verfügbare Aufträge ausblenden" if is_de else "Hide unavailable orders"},
               {"value": "hide_next_procs", "label": "Aufträge an nachfolgenden Produktionsstufen ausblenden" if is_de else "Hide orders at later process steps"}]

@callback(
    Output("lots2-init-selector", "options"),
    Input("lang", "data"),
)
def init_method_options(lang: str|None):
    is_de: bool = lang and lang.startswith("de")
    return [
        {"value": "heuristic", "label": "Heuristisch" if is_de else "Heuristic",
             "title": "Eine heuristische Initialisierung mit einer plausiblen Anordnung von Aufträgen, die jedoch globale Kosten ignoriert." if is_de else
                    "A heuristic initialization that aims to start with a reasonable assignment of orders already, with low costs, but ignoring global constraints."},
        {"value": "duedate", "label": "Fälligkeitsdatum" if is_de else "Due date",
            "title": "Initialisierung basierend auf dem Fälligkeitsdatum der Aufträge" if is_de else
                    "Initialization based on the due dates of orders."},
        {"value": "snapshot", "label": "Snapshot", "title":
            "Initialisierung basierend auf dem aktuellen Snapshot. Nur zum Testen mit Aufträgen aus aktiven Snapshot-Losen." if is_de else
            "Initialization based on planning in current snapshot. This only makes sense if the order selection contains a significant number of orders in currently active lots"},
    ]


def _selected_dropdown_value(c: dict|None) -> str | None:
    if c is None or "props" not in c:
        return None
    props = c.get("props").get("children").get("props")
    result = props.get("value", None)
    if result == "":
        result = None
    return result


def target_values_sum(process: str, plants: list[int], components: list[Component] | None) -> tuple[float | None, str | None]:
    """
    :return: targets, indicator if default values have been changed, message
    """
    # keep process to see if process has changed

    message = None
    if components is None:
        return None, None

    #target_values: dict[int, float] = {plant: 0 for plant in plants}

    #all components for this plant
    components_by_plant = {plant: [c for c in components if c.get("props").get("data-plant") == str(plant)] for plant in plants}
    component_by_plant = {plant: cmps[0] if len(cmps) > 0 else None for plant, cmps in components_by_plant.items()}
    if None in component_by_plant.values():  # Need a component for every process plant # why?
        return None,  None

    def plant_included(plant0: int) -> bool:
        # the structure per plant is something like this: <checkbox/><div (plant_element)/><div data-plant=plant.id><input tons></div>,
        # therefore components[components.index(component_by_plant.get(plant0)) - 2] is the checkbox indicating if the plant is active
        return len(components[components.index(component_by_plant.get(plant0)) - 2].get("props").get("children").get("props").get("value")) > 0

    plant_active: dict[int, bool] = {plant: plant_included(plant) for plant in plants}

    try:
        try:
            target_values: dict[int, float] = {plant: float(c.get("props").get("children").get("props").get("value")) for plant, c in component_by_plant.items()
                                         if plant_active[plant]}
            target_list = list(target_values.values())
        except TypeError:
            message = "Target production: enter a value"
            return None, message
        return sum(target_list), message
    except Exception as e:
        traceback.print_exc()
        return 0, str(e)


def performance_models_from_elements(process: str, components: list[Component]|None) -> list[PlantPerformanceModel]:
    models = [model for model in state.get_plant_performance_models() if process in model.applicable_processes_and_plants()[0]]
    if components is None:
        return models
    model_components: dict[str, Component] = {comp.get("props").get("data-perfmod"): comp for comp in (c for c in components if c.get("props").get("data-perfmod") is not None) }

    def is_active(element: Component) -> bool:
        # components[components.index(component_by_plant.get(plant0)) + 1] is the checkbox indicating if the plant is active
        return len(element.get("props").get("children").get("props").get("value")) > 0

    active_model_ids: list[str] = [model for model, element in model_components.items() if is_active(element)]
    return [model for model in models if model.id() in active_model_ids]

def _lot_info(lot: Lot) -> str:
    result = f"{lot.id} [status={lot.status}, active={lot.active}"
    if lot.status > 1 and lot.end_time is not None:
        result += f", ends={DatetimeUtils.format(lot.end_time.astimezone(), use_zone=False)}"
    if hasattr(lot, "priority"):
        result += f", priority={getattr(lot, 'priority')}"
    if lot.weight is not None:
        result += f", weight={lot.weight:.2f} t"
    if lot.comment is not None:
        result += f", comment={lot.comment}"
    result += "]"
    return result


def _previous_and_next_process_ids(processes: Sequence[Process], proc: str, prev_incl: bool=True, next_incl: bool=True) -> tuple[list[Process]|None, list[Process]|None]:
    previous_procs = None
    next_procs = None
    if prev_incl:
        previous_procs = [p for p in processes if p.next_steps is not None and proc in p.next_steps]
        if len(previous_procs) > 0:
            previous_procs = [p for dp in previous_procs for p in _previous_and_next_process_ids(processes, dp.name_short, next_incl=False)[0]] + previous_procs
    if next_incl:
        p0 = next(p for p in processes if p.name_short == proc)
        next_procs = [p for p in processes if p.name_short in p0.next_steps] if p0.next_steps is not None else []
        if len(next_procs) > 0:
            next_procs = next_procs + [p for dp in next_procs for p in _previous_and_next_process_ids(processes, dp.name_short, prev_incl=False)[1]]
    return previous_procs, next_procs

