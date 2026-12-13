"""Jenkins lifecycle regressions: LOG-only checks must not require REST snapshots."""
import json
from unittest.mock import MagicMock, patch

import pytest
from requests.exceptions import HTTPError

from dynreact.shortterm import short_term_planning as planning


@pytest.fixture(autouse=True)
def isolate_runtime_environment(monkeypatch):
    for key in ("TOPIC_GEN", "TOPIC_CALLBACK", "KAFKA_TOPIC_PREFIX", "KAFKA_IP", "VB"):
        monkeypatch.delenv(key, raising=False)


def cli_args(general_agents, equipments):
    return dict(verbose=0, runningWait="0", cloningWait="0", auctionWait="0",
                exitWait="0", counterbidWait="0", smallWait="0",
                rungagents=general_agents, equipments=equipments,
                snapshot="2025-01-18T08:00:00Z", nmaterials=0, start_time=None)


def test_empty_order_scope_never_loads_a_snapshot():
    with patch.object(planning, "DataSetup", side_effect=HTTPError("snapshot service unavailable")) as data:
        assert planning._equipment_order_scope([], "unavailable-snapshot", 0) == {}
    data.assert_not_called()


@pytest.mark.parametrize("general_agents", [100, 111])
def test_jenkins_startup_scenarios_succeed_when_rest_is_unavailable(general_agents):
    """Reproduce scenarios 00/01 with a failing REST service and mocked Docker/Kafka."""
    handlers = [MagicMock() for _ in range(3)]
    for handler in handlers:
        handler.list_tracked_containers.return_value = [{"status": "running"}]
    with (patch.object(planning, "initialize_keysearch_from_runtime"),
          patch.object(planning, "Producer"),
          patch.object(planning, "run_general_agents", return_value=handlers) as launch,
          patch.object(planning, "sleep"),
          patch.object(planning, "create_callback_consumer") as reader,
          patch.object(planning, "create_auction", return_value=("DYN_TEST", 0)) as create,
          patch.object(planning, "DataSetup", side_effect=HTTPError("HTTP 500")) as data,
          patch.object(planning, "start_auction") as start,
          patch.object(planning, "end_auction") as end,
          patch.object(planning, "clean_agents") as clean):
        assert planning.execute_short_term_planning(cli_args(general_agents, [])) == {}
    launch.assert_called_once()
    assert create.call_args.kwargs["preserve_assigned"] is False
    data.assert_not_called()
    start.assert_not_called()
    reader.return_value.close.assert_called_once()
    assert end.call_args.kwargs["topic"] == "DYN_TEST"
    assert clean.call_args.args[2] == str(general_agents)


@pytest.mark.parametrize("materials", [None, []])
def test_log_only_creation_has_no_snapshot_or_transport_dependency(materials):
    """Scenario 02 uses the real creator rather than the patched 00/01 creator."""
    admin = MagicMock()
    with (patch.object(planning, "DataSetup", side_effect=HTTPError("HTTP 500")) as data,
          patch.object(planning, "get_transport_times", side_effect=HTTPError("HTTP 500")) as transport,
          patch.object(planning, "topic_exist", return_value=False),
          patch.object(planning, "sendmsgtopic") as sent):
        topic, agents = planning.create_auction([], MagicMock(), 0, act="LOG-ONLY",
                                              materials=materials, admin_client=admin)
    assert agents == 1
    data.assert_not_called()
    transport.assert_not_called()
    admin.create_topics.assert_called_once()
    assert [(call.kwargs["action"], call.kwargs["dest"]) for call in sent.call_args_list] == [
        ("CREATE", "LOG:dynGEN"), ("WRITE", f"LOG:{topic}")]


def test_equipment_availability_is_independent_of_the_auction_start():
    configs = {
        "7": {"start_time": "2026-01-01T08:00:00Z"},
        "8": {"start_time": "2026-01-01T09:00:00Z"},
    }
    admin = MagicMock()
    with (patch.object(planning, "DataSetup") as data,
          patch.object(planning, "topic_exist", return_value=False),
          patch.object(planning, "sendmsgtopic") as sent):
        data.return_value.get_equipment_throughputs.return_value = {"7": 80, "8": 60}
        planning.create_auction(
            ["7", "8"], MagicMock(), 0, materials=[], equip_configs=configs, admin_client=admin,
            auction_start_time="2026-01-01T08:30:00Z",
        )
    payloads = [call.kwargs["payload"] for call in sent.call_args_list if call.kwargs["action"] == "CREATE"]
    assert [payload["start_time"] for payload in payloads] == ["2026-01-01T08:30:00Z"] * 3
    assert [payload["site_throughput_tph"] for payload in payloads[1:]] == [80, 60]
    assert [payload["available_from"] for payload in payloads[1:]] == [
        "2026-01-01T08:00:00Z", "2026-01-01T09:00:00Z",
    ]


@pytest.mark.parametrize("preserve_assigned", [False, True])
def test_cli_exports_results_with_auction_start_time(tmp_path, preserve_assigned):
    output = tmp_path / "auction.json"
    args = cli_args(0, ["7"])
    args["results_json"] = str(output)
    args["preserve_assigned"] = preserve_assigned
    response = {"start_time": "2026-01-01T08:00:00Z", "results": {"7": [{"id": "o1"}]}}
    with (patch.object(planning, "initialize_keysearch_from_runtime"),
          patch.object(planning, "Producer"),
          patch.object(planning, "sleep"),
          patch.object(planning, "create_callback_consumer"),
          patch.object(planning, "create_auction", return_value=("dynAuction", 2)) as create,
          patch.object(planning, "_equipment_order_scope", return_value={"7": {"o1"}}),
          patch.object(planning, "start_auction"),
          patch.object(planning, "ask_results", return_value=response) as ask,
          patch.object(planning, "end_auction"),
          patch.object(planning, "clean_agents")):
        assert planning.execute_short_term_planning(args) == response["results"]

    assert create.call_args.kwargs["preserve_assigned"] is preserve_assigned
    assert ask.call_args.kwargs["include_start_time"] is True
    assert json.loads(output.read_text(encoding="utf-8")) == response


def test_snapshot_error_in_real_auction_is_reported_and_cleans_the_lifecycle():
    """REST is still required for production auctions; a 500 must not become success."""
    with (patch.object(planning, "initialize_keysearch_from_runtime"),
          patch.object(planning, "Producer"),
          patch.object(planning, "sleep"),
          patch.object(planning, "create_callback_consumer") as reader,
          patch.object(planning, "create_auction", return_value=("dynAuction", 2)),
          patch.object(planning, "DataSetup", side_effect=HTTPError("HTTP 500")),
          patch.object(planning, "start_auction") as start,
          patch.object(planning, "end_auction") as end,
          patch.object(planning, "clean_agents") as clean):
        with pytest.raises(HTTPError, match="HTTP 500"):
            planning.execute_short_term_planning(cli_args(0, ["7"]))
    start.assert_not_called()
    reader.return_value.close.assert_called_once()
    assert end.call_args.kwargs["topic"] == "dynAuction"
    clean.assert_called_once()


@pytest.mark.parametrize("auction_weight", [None, 0.0, 0.247237965])
def test_real_creation_still_loads_snapshot_and_transport_for_selected_materials(auction_weight):
    from dynreact.shortterm.agents.equipment import material_weight_tons

    material_params = {"id": "MAT-1", "weight": 0.1, "order": {"target_weight": 150.0}}
    weights = None if auction_weight is None else {"MAT-1": auction_weight}
    admin = MagicMock()
    with (patch.object(planning, "DataSetup") as data,
          patch.object(planning, "get_transport_times", return_value={}) as transport,
          patch.object(planning, "topic_exist", return_value=False),
          patch.object(planning, "sendmsgtopic") as sent):
        data.return_value.last_snapshot = "requested-snapshot"
        data.return_value.get_material_params.return_value = material_params
        _, count = planning.create_auction(["7"], MagicMock(), 0, act="REAL",
                                          snapshot="requested-snapshot", materials=["MAT-1"],
                                          admin_client=admin, material_weights=weights)
    assert count == 3
    data.assert_called_once_with(verbose=0, snapshot_time="requested-snapshot")
    data.return_value.get_material_params.assert_called_once_with("MAT-1")
    transport.assert_called_once()
    equipment = next(call.kwargs for call in sent.call_args_list if call.kwargs["dest"] == "EQUIPMENT:dynGEN")
    assert equipment["payload"]["snapshot"] == "requested-snapshot"
    log = next(call.kwargs for call in sent.call_args_list if call.kwargs["dest"] == "LOG:dynGEN")
    assert equipment["payload"]["start_time"] == log["payload"]["start_time"]
    material = next(call.kwargs for call in sent.call_args_list if call.kwargs["dest"] == "MATERIAL:dynGEN")
    sent_params = material["payload"]["params"]
    assert sent_params["order"]["target_weight"] == 150.0
    assert "auction_weight_tons" not in material_params
    assert material_weight_tons(sent_params) == (150.0 if auction_weight is None else auction_weight)


def test_oss_order_and_coil_selections_use_their_own_tonnage():
    from unittest.mock import Mock

    from dynreact.base.model import Material, Snapshot

    def coil(material_id, equipment_id, equipment_name, weight):
        return Material(id=material_id, order="O", weight=weight, current_process=1,
                        current_equipment=equipment_id, current_equipment_name=equipment_name)

    snapshot = Snapshot.model_construct(material=[
        coil("outside", 9, "OTHER", 100.0),
        coil("a1", 1, "A", 0.25),
        coil("a2", 1, "A", 0.75),
        coil("b1", 2, "B", 8.0),
    ])
    site = Mock()
    assert planning.oss_auction_material_weights(snapshot, site, ["A"], "Orders", ["O"], []) == {"a1": 1.0}
    assert planning.oss_auction_material_weights(snapshot, site, ["A", "B"], "Orders", ["O"], []) == {
        "a1": 1.0, "b1": 8.0
    }
    assert planning.oss_auction_material_weights(snapshot, site, ["A"], "Materials", ["a1", "a2"], []) == {
        "a1": 0.25, "a2": 0.75
    }
    site.get_equipment_by_name.return_value.id = 1
    site.get_equipment_by_name.return_value.storage_in = "S"
    with patch.object(Snapshot, "get_material_equipment", return_value=["b1"]):
        assert planning.oss_auction_material_weights(snapshot, site, ["A"], "Orders", [], ["O"]) == {"b1": 8.0}


def test_result_normalization_preserves_distinct_materials_from_same_order():
    first = {"id": "O", "auction_material_id": "a1", "round": 1}
    second = {"id": "O", "auction_material_id": "a2", "round": 2}
    latest = {**first, "round": 3}
    assert planning.normalize_auction_results({"1": [first, second, latest]}) == {"1": [latest, second]}


@pytest.mark.parametrize("preserve_assigned", [False, True])
def test_material_creation_carries_preserve_assigned_only_when_enabled(preserve_assigned):
    with (patch.object(planning, "DataSetup") as data,
          patch.object(planning, "get_transport_times", return_value={}),
          patch.object(planning, "topic_exist", return_value=False),
          patch.object(planning, "sendmsgtopic") as sent):
        data.return_value.get_material_params.return_value = {"id": "MAT-1"}
        planning.create_auction([10, "11"], MagicMock(), 0, act="REAL", materials=["MAT-1"],
                                admin_client=MagicMock(), preserve_assigned=preserve_assigned)
    material = next(call.kwargs for call in sent.call_args_list if call.kwargs["dest"] == "MATERIAL:dynGEN")
    assert material["payload"].get("preserve_assigned") == (["10", "11"] if preserve_assigned else None)
