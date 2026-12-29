import os.path
import pickle
from datetime import datetime, timezone
import glob
from pathlib import Path
from typing import Literal, Iterator, Sequence

import pandas as pd

from dynreact.base.NotApplicableException import NotApplicableException
from dynreact.base.SnapshotProvider import SnapshotProvider
from dynreact.base.impl.DatetimeUtils import DatetimeUtils
from dynreact.base.model import Snapshot, Site, Equipment, Process, Material, Order, Lot, LotTimes


class FileSnapshotProvider(SnapshotProvider):
    """
    Can read snapshot from json or pickle files and also store in those file types
    """

    _FILE_TYPES = ["csv", "json", "pickle"]
    _DATETIME_FORMAT = "%Y-%m-%dT%H_%M"

    def __init__(self, uri: str, site: Site,
                 file_type: Literal["csv", "json", "pickle"] = "csv"):  # TODO how to pass parameters?
        super().__init__(uri, site)
        # Only lowercase the scheme part, NOT the file path (which is case-sensitive)
        scheme_part = "default+file:"
        if uri.lower().startswith(scheme_part):
            # Extract path preserving its original case
            folder = uri[len(scheme_part):]
        else:
            raise NotApplicableException("Unexpected URI for file snapshot provider: " + str(uri))
        
        self._folder = folder
        self._file_type: Literal["csv", "json", "pickle"] = file_type
        Path(self._folder).mkdir(parents=True, exist_ok=True)
        self._snapshot_ids: dict[str, datetime] = {}
        self._snapshots: dict[datetime, Snapshot] = {}
        self._material_lot_times: dict[datetime, dict[str, dict[str, LotTimes]]] = {}
        self._snapshot_index_complete: bool = False
        self._latest_snapshot_file: str | None = None
        self._latest_snapshot_id: datetime | None = None

    @staticmethod
    def _extract_timestamp(fl: str) -> datetime | None:
        last_sep = fl.rfind("/")
        file0 = (fl if last_sep < 0 else fl[last_sep + 1:]).lower()
        dot = file0.rfind(".")
        if dot < 0 or not file0.startswith("snapshot_"):
            return None
        
        # Extract the part between "snapshot_" and the file extension
        file_middle = file0[len("snapshot_"):dot]
        
        # Try format: snapshot_YYYY-MM-DDTHH_MM (old format with dashes/underscores)
        try:
            return datetime.strptime(file_middle, FileSnapshotProvider._DATETIME_FORMAT).astimezone(tz=timezone.utc)
        except (ValueError, TypeError):
            pass
        
        # Try format: snapshot_N6179_8_20250201000000 (new format with equipment ID + YYYYMMDDHHMMSS)
        # Extract the last 14 characters which should be YYYYMMDDHHMMSS
        if len(file_middle) >= 14:
            timestamp_str = file_middle[-14:]  # Last 14 chars: YYYYMMDDHHMMSS
            try:
                return datetime.strptime(timestamp_str, "%Y%m%d%H%M%S").astimezone(tz=timezone.utc)
            except (ValueError, TypeError):
                pass

        # Try format: snapshot_YYYYMMDDHHMM (compact format without seconds)
        if len(file_middle) >= 12:
            timestamp_str = file_middle[-12:]  # Last 12 chars: YYYYMMDDHHMM
            try:
                return datetime.strptime(timestamp_str, "%Y%m%d%H%M").astimezone(tz=timezone.utc)
            except (ValueError, TypeError):
                pass

        return None

    def snapshots(self, start_time: datetime, end_time: datetime, order: Literal["asc", "desc"] = "asc") -> Iterator[datetime]:
        if not self._snapshot_index_complete or len(self._snapshot_ids) == 0:
            file_types = ",".join(FileSnapshotProvider._FILE_TYPES)
            glob_pattern = os.path.join(self._folder, f"*.[{file_types}]*")
            glob_matches = sorted(glob.glob(glob_pattern, recursive=False))
            matches = [f for f in (f.replace("\\", "/") for f in glob_matches) if "snapshot" in f and ("/" not in f or f.rindex("/") < f.rindex("snapshot"))]
            num_matches: int = len(matches)
            if num_matches == 1:
                ts: datetime | None = FileSnapshotProvider._extract_timestamp(matches[0])
                if ts is None:
                    ts = DatetimeUtils.now().replace(second=0, microsecond=0)
                self._snapshot_ids[matches[0]] = ts
            else:
                for file in matches:
                    ts: datetime | None = FileSnapshotProvider._extract_timestamp(file)
                    if ts is None:
                        continue
                    self._snapshot_ids[file] = ts
            self._snapshot_index_complete = True
        timestamps = sorted({ts for ts in self._snapshot_ids.values() if start_time <= ts < end_time})
        return reversed(timestamps) if order == "desc" else iter(timestamps)

    def current_snapshot_id(self) -> datetime | None:
        if self._latest_snapshot_id is not None:
            return self._latest_snapshot_id

        file_types = tuple(f".{ext}" for ext in FileSnapshotProvider._FILE_TYPES)
        latest_ts: datetime | None = None
        latest_file: str | None = None

        try:
            with os.scandir(self._folder) as entries:
                for entry in entries:
                    if not entry.is_file():
                        continue
                    name = entry.name.lower()
                    if not name.startswith("snapshot_") or not name.endswith(file_types):
                        continue
                    file_path = entry.path.replace("\\", "/")
                    ts = FileSnapshotProvider._extract_timestamp(file_path)
                    if ts is None:
                        continue
                    if latest_ts is None or ts > latest_ts:
                        latest_ts = ts
                        latest_file = file_path
        except FileNotFoundError:
            return None

        self._latest_snapshot_id = latest_ts
        self._latest_snapshot_file = latest_file
        if latest_ts is not None and latest_file is not None:
            self._snapshot_ids.setdefault(latest_file, latest_ts)
        return latest_ts

    def load(self, *args, time: datetime | None = None, **kwargs) -> Snapshot | None:
        timestamp = time
        if timestamp is None:
            timestamp = self.previous(time=time)
        if timestamp is None:
            return None
        if len(self._snapshots) > 0:
            for ts, snap in self._snapshots.items():
                if timestamp == ts:
                    return snap
        for file, ts in self._snapshot_ids.items():
            if timestamp == ts:
                snap = self._read_file(file, timestamp, *args, **kwargs)
                if snap is not None:
                    self._snapshots[ts] = snap
                    return snap
        if timestamp == self._latest_snapshot_id and self._latest_snapshot_file is not None:
            snap = self._read_file(self._latest_snapshot_file, timestamp, *args, **kwargs)
            if snap is not None:
                self._snapshots[timestamp] = snap
                self._snapshot_ids.setdefault(self._latest_snapshot_file, timestamp)
                return snap
        if not self._snapshot_index_complete:
            list(self.snapshots(
                start_time=datetime.fromtimestamp(0, tz=timezone.utc),
                end_time=datetime(year=3000, month=1, day=1, tzinfo=timezone.utc),
                order="desc",
            ))
            for file, ts in self._snapshot_ids.items():
                if timestamp == ts:
                    snap = self._read_file(file, timestamp, *args, **kwargs)
                    if snap is not None:
                        self._snapshots[ts] = snap
                        return snap
        return None

    def _read_file(self, fl: str, timestamp: datetime, *args, **kwargs) -> Snapshot | None:
        if fl.lower().endswith("csv") or ("content_type" in kwargs and kwargs["content_type"] == "text/csv"):
            return self._read_csv(fl, timestamp)
        if "content_type" not in kwargs and fl.endswith(".pickle"):
            kwargs["content_type"] = "application/python-pickle"  # not a standard type, but everything ending in "pickle" is recognized by the pydantic module
        snapshot = Snapshot.parse_file(fl, *args, **kwargs)
        return snapshot

    def get_order_lot_times(self, snapshot: datetime | None = None, order: str|Sequence[str]|None=None) -> dict[str, dict[str, LotTimes]]|None:
        snap = self.load(time=snapshot)
        if snap is None or not self._material_lot_times.get(snap.timestamp):
            raise NotImplementedError
        order_ids = (order, ) if isinstance(order, str) else order
        return {o.id: {process: LotTimes(id=o.id, process=process, start=start, end=end, processing_time=end-start)
                       for process, (start, end) in o.lot_start_end_times.items()}
                for o in snap.orders if o.lot_start_end_times and (order_ids is None or o.id in order_ids)}

    def get_material_lot_times(self, snapshot: datetime | None = None, material: str|Sequence[str]|None=None) -> dict[str, dict[str, LotTimes]]|None:
        snap = self.load(time=snapshot)
        times = self._material_lot_times.get(snap.timestamp) if snap is not None else None
        if not times:
            raise NotImplementedError
        if material is None:
            return times
        if isinstance(material, str):
            material = (material, )
        return {m: times[m] for m in material if m in times}

    @staticmethod
    def _parse_time(value: str|float|None, timestamp: datetime, field: str, row_id: str) -> datetime|None:
        """Parse an absolute date or an offset to the snapshot timestamp, such as +2h; empty values return None"""
        if not isinstance(value, str) or not value.strip():
            return None
        value = value.strip()
        offset = DatetimeUtils.parse_duration(value[1:]) if value.startswith("+") else None
        result = timestamp + offset if offset is not None else DatetimeUtils.parse_date(value)
        if result is None:
            raise Exception(f"Invalid {field} {value} for {row_id}, expected a date or +<n> with unit s, m, h, d or w")
        return result

    def _read_csv(self, file: str, timestamp: datetime) -> Snapshot:
        frame: pd.DataFrame = pd.read_csv(file, sep=";", dtype={"id": str, "order": str, "process": "Int64", "order_position": "Int64",
                                                                "order_priority": "Int64", "lot": str, "lot_start": str, "lot_end": str})
        col_names = frame.columns
        material_cols: dict[str, int] = {c[len("material_"):]: idx for idx, c in enumerate(col_names) if c.startswith("material_")}
        plants: dict[str, Equipment] = {p.name_short: p for p in self._site.equipment}
        processes: list[Process] = self._site.processes
        coils: list[Material] = []
        orders: dict[str, Order] = {}
        lot_materials: dict[tuple[int, str], list[tuple[Material, datetime, datetime]]] = {}
        # inline_coils: dict[int, list[InlineCoil]] = {}
        categories = self._site.material_categories

        for row in frame.itertuples(index=False):
            if isinstance(row.plant,float):
                plant_name = None
            else:
                plant_name: str = row.plant if len(row.plant) > 0 else None
            plant: int | None = None
            if plant_name in plants:  # e.g. if the production stage is not considered
                plant = plants[plant_name].id
            process_id = int(row.process)
            process = next((p for p in processes if process_id in p.process_ids), None)
            if process is None:
                raise Exception(f"Process not found for coil {row.id}, process id {process_id}")
            order = row.order
            weight = float(row.weight)
            c = Material(id=row.id, order=order, current_equipment=plant, current_equipment_name=plant_name,
                         current_process=process_id, current_process_name=process.name_short,
                         weight=weight, order_position=int(row.order_position), current_storage=row.storage)
            coils.append(c)
            lot_start = self._parse_time(getattr(row, "lot_start", None), timestamp, "lot_start", f"material {row.id}")
            lot_end = self._parse_time(getattr(row, "lot_end", None), timestamp, "lot_end", f"material {row.id}")
            lot = getattr(row, "lot", None)
            if plant is not None and isinstance(lot, str) and lot_start is not None and lot_end is not None:
                lot_materials.setdefault((plant, lot), []).append((c, lot_start, lot_end))
            o = orders.get(order)
            # TODO inline coils, etc
            if o is None:
                allowed_plants = [int(p) for p in row.allowed_plants.split(",")]
                due_date = self._parse_time(getattr(row, "order_due_date", None), timestamp, "order_due_date", f"order {order}")
                priority = getattr(row, "order_priority", None)
                o = Order(id=order, due_date=due_date, current_processes=[process_id], allowed_equipment=allowed_plants,
                          active_processes={process_id: "PENDING"}, actual_weight=weight,
                          target_weight=float(row.order_weight), material_classes={},
                          priority=int(priority) if pd.notna(priority) else 0,
                          material_properties={col: row[idx] for col, idx in material_cols.items()})
                for cat in categories:
                    clzz = self.material_class_for_order(o, cat)
                    if clzz is not None:
                        o.material_classes[cat.id] = clzz.id
                orders[order] = o
                if plant is not None:
                    o.current_equipment = [plant]
            else:
                o.actual_weight += weight
                if process not in o.current_processes:
                    o.current_processes.append(process_id)
                    o.current_processes = sorted(o.current_processes)
                    o.active_processes[process_id] = "PENDING"
                if plant is not None:
                    if o.current_equipment is None:
                        o.current_equipment = []
                    if plant not in o.current_equipment:
                        o.current_equipment.append(plant)
        plant_processes: dict[int, str] = {p.id: p.process for p in self._site.equipment}
        lots: dict[int, list[Lot]] = {}
        material_lot_times: dict[str, dict[str, LotTimes]] = {}
        for (plant, lot_id), entries in sorted(lot_materials.items(), key=lambda lot: min(start for _, start, _ in lot[1])):
            process_name = plant_processes[plant]
            order_times: dict[str, tuple[datetime, datetime]] = {}
            material_weights: dict[str, float] = {}
            for coil, start, end in sorted(entries, key=lambda e: e[1]):
                first, last = order_times.get(coil.order, (start, end))
                order_times[coil.order] = (min(first, start), max(last, end))
                for clzz in orders[coil.order].material_classes.values():
                    material_weights[clzz] = material_weights.get(clzz, 0.) + coil.weight
                material_lot_times[coil.id] = {process_name: LotTimes(id=coil.id, process=process_name, start=start, end=end, processing_time=end-start)}
            for idx, (order_id, times) in enumerate(order_times.items()):
                o = orders[order_id]
                o.lots = {**(o.lots or {}), process_name: lot_id}
                o.lot_positions = {**(o.lot_positions or {}), process_name: idx + 1}
                o.lot_start_end_times = {**(o.lot_start_end_times or {}), process_name: times}
            lots.setdefault(plant, []).append(
                Lot(id=lot_id, equipment=plant, active=True, status=1, orders=list(order_times),
                    weight=sum(coil.weight for coil, _, _ in entries), material_weights=material_weights,
                    start_time=min(start for _, start, _ in entries), end_time=max(end for _, _, end in entries)))
        self._material_lot_times[timestamp] = material_lot_times
        # TODO inline_coils?
        snapshot = Snapshot(timestamp=timestamp, orders=list(orders.values()), material=coils, lots=lots, inline_material={})
        return snapshot

    def store(self, snapshot: Snapshot, *args, **kwargs):  # TODO json
        formatted = snapshot.timestamp.strftime(FileSnapshotProvider._DATETIME_FORMAT)
        file_type = self._file_type
        fl = os.path.join(self._folder, "snapshot_" + formatted + "." + self._file_type)
        lower = fl.lower()
        if file_type is None:
            if lower.endswith(".json"):
                file_type = "json"
            elif lower.endswith(".pkle"):
                file_type = "pickle"
        if file_type is None:
            raise Exception("Unknown file type " + str(fl))
        if file_type == "json":
            json_string: str = snapshot.json(exclude_none=True)
            with open(fl, "w") as writer:
                writer.write(json_string)
        elif file_type == "pickle":
            with open(fl, "wb") as writer:
                pickle.dump(snapshot, writer, pickle.HIGHEST_PROTOCOL)  # highest protocol reasonable?
        else:
            raise Exception("Unknown file type " + str(fl))


if __name__ == "__main__":
    provider = FileSnapshotProvider("default+file:./data/sample", None)
    print(list(provider.snapshots(datetime.fromtimestamp(0, tz=timezone.utc), datetime.fromtimestamp(999_999_999, tz=timezone.utc))))
