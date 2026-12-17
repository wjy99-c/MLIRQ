"""Zoned digital neutral-atom reference model. All lengths in um, times in us."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations, permutations
import json
import math

from qiskit import QuantumCircuit

from .core import Change, IRSpec, PassSpec
from .portable import PORTABLE, digest, source_record

PLACED, SCHEDULE, PACKAGE = "atom.placed", "atom.schedule", "atom.json"
_CAP = ("atom.zoned.serial",)


def _real(x):
    return type(x) in (int, float) and math.isfinite(x)


def _index(x, size):
    return type(x) is int and 0 <= x < size


@dataclass(frozen=True)
class AtomArchitecture:
    name: str
    revision: str
    storage: list
    interaction: list
    min_spacing_um: float
    radius_um: float
    speed_um_us: float
    duration_us: dict
    capabilities = frozenset(_CAP)

    def __post_init__(self):
        if (not isinstance(self.storage, list) or not self.storage
                or not isinstance(self.interaction, list) or len(self.interaction) < 2):
            raise ValueError("Need storage and two interaction sites")
        if (not isinstance(self.duration_us, dict)
                or set(self.duration_us) != {"h", "x", "rz", "cz", "measure"}
                or not all(_real(x) and x > 0 for x in
                           [self.min_spacing_um, self.radius_um, self.speed_um_us,
                            *self.duration_us.values()])
                or self.min_spacing_um > self.radius_um):
            raise ValueError("Invalid geometry, duration or speed")
        if (any(not isinstance(p, list) or len(p) != 2 or not all(map(_real, p))
                for p in self.sites)
                or any(math.dist(a, b) < self.min_spacing_um
                       for a, b in combinations(self.sites, 2))):
            raise ValueError("Invalid site coordinates or spacing")

    @property
    def sites(self):
        return self.storage + self.interaction

    def describe(self):
        return dict(vars(self), model=_CAP[0])


def _clearance(start, end, point):
    """Distance to the closest point on the entire closed segment."""
    dx, dy = end[0] - start[0], end[1] - start[1]
    px, py = point[0] - start[0], point[1] - start[1]
    t = max(0.0, min(1.0, (px*dx + py*dy) / (dx*dx + dy*dy)))
    return math.hypot(px - t*dx, py - t*dy)


def _can_move(device, occupied, a, b):
    sites = device.sites
    return (b not in occupied
            and all(_clearance(sites[a], sites[b], sites[s]) >= device.min_spacing_um
                    for s in occupied if s != a))


def _can_cz(device, occupied, a, b):
    sites = device.sites
    return (min(a, b) >= len(device.storage)
            and math.dist(sites[a], sites[b]) <= device.radius_um
            and all(math.dist(sites[s], sites[target]) > device.radius_um
                    for s in occupied if s not in (a, b) for target in (a, b)))


def _fields(row, required):
    if not isinstance(row, dict) or set(row) != required:
        raise ValueError(f"Expected fields {sorted(required)}")


def _placement(home, device):
    if (not isinstance(home, list)
            or any(not _index(s, len(device.storage)) for s in home)
            or len(set(home)) != len(home)):
        raise ValueError("Invalid storage placement")


def replay(program, device):
    """Rebuild occupancy, gate stream and resource totals solely from the schedule."""
    _fields(program, {"schema", "device", "source_sha256", "home", "clbits",
                      "global_phase_rad", "events"})
    if (program["schema"] != "mlirq.atom.v1"
            or digest(program["device"]) != digest(device.describe())):
        raise ValueError("Atom schema or device mismatch")
    home, bits, events = program["home"], program["clbits"], program["events"]
    _placement(home, device)
    key = program["source_sha256"]
    if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("Invalid atom source digest")
    if (type(bits) is not int or bits < 0 or not isinstance(events, list)
            or not _real(program["global_phase_rad"])):
        raise ValueError("Invalid schedule header")
    positions = home.copy()
    circuit = QuantumCircuit(len(home), bits, global_phase=program["global_phase_rad"])
    measured, written = set(), set()
    now, distance, moves, previous = 0.0, 0.0, 0, -1
    fields = {"gate", "source_id", "atoms", "sites", "start_us", "end_us"}
    extra = {"move": {"to"}, "rz": {"angle_rad"}, "measure": {"clbit"}}
    sites = device.sites
    for event in events:
        if not isinstance(event, dict) or event.get("gate") not in (
                "move", "cz", "h", "rz", "x", "measure"):
            raise ValueError("Unknown atom event")
        op = event["gate"]
        _fields(event, fields | extra.get(op, set()))
        qs, loc = event["atoms"], event["sites"]
        start, end, sid = event["start_us"], event["end_us"], event["source_id"]
        if (type(sid) is not int or sid < 0 or sid not in (previous, previous + 1)
                or not _real(start) or not _real(end) or start < now or end <= start):
            raise ValueError("Invalid source order or time overlap")
        previous = sid
        if (not isinstance(qs, list) or len(qs) != (2 if op == "cz" else 1)
                or any(not _index(q, len(home)) for q in qs) or len(set(qs)) != len(qs)
                or not isinstance(loc, list) or any(not _index(s, len(sites)) for s in loc)
                or loc != [positions[q] for q in qs]):
            raise ValueError("Atom identity or site mismatch")
        if measured and op != "measure":
            raise ValueError("Nonterminal readout")
        q, a = qs[0], loc[0]
        if op == "move":
            b = event["to"]
            if not _index(b, len(sites)) or not _can_move(device, positions, a, b):
                raise ValueError("Occupied destination or path collision")
            length = math.dist(sites[a], sites[b])
            duration = length / device.speed_um_us
            positions[q] = b
            moves += 1
            distance += length
        else:
            duration = device.duration_us[op]
            if op == "cz":
                if not _can_cz(device, positions, *loc):
                    raise ValueError("CZ outside interaction zone, range or spectator limit")
                circuit.cz(*qs)
            elif op == "measure":
                c = event["clbit"]
                if (a != home[q] or not _index(c, bits) or q in measured or c in written):
                    raise ValueError("Invalid storage readout")
                measured.add(q)
                written.add(c)
                circuit.measure(q, c)
            elif op == "rz":
                if not _real(event["angle_rad"]):
                    raise ValueError("Invalid RZ")
                circuit.rz(event["angle_rad"], q)
            elif op == "h":
                circuit.h(q)
            else:
                circuit.x(q)
        if not math.isclose(end - start, duration, rel_tol=1e-9, abs_tol=1e-10):
            raise ValueError("Event duration disagrees with device")
        now = end
    if positions != home:
        raise ValueError("Atoms not returned to storage")
    return circuit, dict(moves=moves, distance_um=distance, finish_us=now,
                         final_sites=positions, cz=circuit.count_ops().get("cz", 0))



@dataclass(frozen=True)
class Placement:
    circuit: QuantumCircuit
    home: list
    device_sha256: str
    source_sha256: str


def _place(circuit, ctx):
    if circuit.num_qubits > len(ctx.architecture.storage):
        raise ValueError("Insufficient storage")
    home = list(range(circuit.num_qubits))
    value = Placement(circuit, home, digest(ctx.architecture.describe()),
                      ctx.analyses["portable.manifest"]["source_sha256"])
    return Change(value, {"home": home, "device_sha256": value.device_sha256})


def _verify_placement(value, device):
    if (not isinstance(value, Placement) or value.device_sha256 != digest(device.describe())
            or value.source_sha256 != digest(source_record(value.circuit))
            or len(value.home) != value.circuit.num_qubits):
        raise ValueError("Stale atom placement")
    _placement(value.home, device)


def _route(device, home, pair):
    """Try both move orders and all directed pairs; reverse the path for return."""
    zone = range(len(device.storage), len(device.sites))
    for q, r in (pair, pair[::-1]):
        for a, b in permutations(zone, 2):
            occupied = set(home)
            if not _can_move(device, occupied, home[q], a):
                continue
            occupied.remove(home[q])
            occupied.add(a)
            if not _can_move(device, occupied, home[r], b):
                continue
            occupied.remove(home[r])
            occupied.add(b)
            if _can_cz(device, occupied, a, b):
                return [(q, a), (r, b)]
    raise ValueError(f"No safe serial straight-line route for atoms {pair}")


def _schedule(placed, ctx):
    device, home = ctx.architecture, placed.home
    record = source_record(placed.circuit)
    positions, events = home.copy(), []
    sites = device.sites

    def emit(gate, qs, **args):
        loc = [positions[q] for q in qs]
        start = events[-1]["end_us"] if events else 0.0
        if gate == "move":
            duration = math.dist(sites[loc[0]], sites[args["to"]]) / device.speed_um_us
            positions[qs[0]] = args["to"]
        else:
            duration = device.duration_us[gate]
        events.append(dict(source_id=row["id"], gate=gate, atoms=qs, sites=loc,
                           start_us=start, end_us=start + duration, **args))

    for row in record["instructions"]:
        op, qs = row["gate"], row["qubits"]
        if op in ("cz", "cx"):
            if op == "cx":
                emit("h", qs[1:])
            route = _route(device, home, qs)
            for q, destination in route:
                emit("move", [q], to=destination)
            emit("cz", qs)
            for q, _ in reversed(route):
                emit("move", [q], to=home[q])
            if op == "cx":
                emit("h", qs[1:])
        elif op == "measure":
            emit(op, qs, clbit=row["clbits"][0])
        elif op == "rz":
            emit(op, qs, angle_rad=row["params"][0])
        else:
            emit(op, qs)
    program = dict(schema="mlirq.atom.v1", device=device.describe(), home=home,
                   clbits=record["clbits"], global_phase_rad=record["global_phase"],
                   source_sha256=placed.source_sha256, events=events)
    return Change(program, {"events": len(events)})


def _emit(program, ctx):
    payload = json.dumps(program, sort_keys=True, allow_nan=False).encode()
    return Change(payload, {"program_sha256": digest(program)})


def _strict_object(entries):
    obj = dict(entries)
    if len(obj) != len(entries):
        raise ValueError("Duplicate JSON key")
    return obj


def _parse(payload, device):
    if not isinstance(payload, bytes):
        raise ValueError("Expected an atom JSON byte stream")
    program = json.loads(payload.decode("utf-8"), object_pairs_hook=_strict_object)
    circuit, metrics = replay(program, device)
    return program, circuit, metrics


def decode_atom(payload, device, source):
    """Replay bytes, then check source binding, logical identities and readout."""
    program, circuit, metrics = _parse(payload, device)
    record = source_record(source)
    if (program["source_sha256"] != digest(record) or len(program["home"]) != record["qubits"]
            or program["clbits"] != record["clbits"]
            or program["global_phase_rad"] != record["global_phase"]):
        raise ValueError("Atom source mismatch")
    expected = []
    for row in record["instructions"]:
        op, qs, sid = row["gate"], row["qubits"], row["id"]
        if op == "cx":
            expected.extend([(sid, "h", qs[1:], None), (sid, "cz", qs, None),
                             (sid, "h", qs[1:], None)])
        else:
            arg = (row["clbits"] or row["params"] or [None])[0]
            expected.append((sid, op, qs, arg))
    for event in program["events"]:
        if event["gate"] == "move":
            sid = event["source_id"]
            if not _index(sid, len(record["instructions"])):
                raise ValueError("Move has no source")
            row = record["instructions"][sid]
            if row["gate"] not in ("cx", "cz") or event["atoms"][0] not in row["qubits"]:
                raise ValueError("Move unrelated to source")
    actual = [(e["source_id"], e["gate"], e["atoms"], e.get("angle_rad", e.get("clbit")))
              for e in program["events"] if e["gate"] != "move"]
    if actual != expected:
        raise ValueError("Changed source instruction or readout mapping")
    return circuit, metrics


def register_atom(registry):
    for name, layer, verify in ((PLACED, 1, _verify_placement),
                                (SCHEDULE, 2, replay), (PACKAGE, 3, _parse)):
        registry.register_ir(IRSpec(name, layer, verify, capabilities=_CAP))
    registry.register_pass(PassSpec("atom.place", PORTABLE, PLACED, _place,
                                    requires=("portable.manifest",)))
    registry.register_pass(PassSpec("atom.schedule", PLACED, SCHEDULE, _schedule))
    registry.register_pass(PassSpec("atom.emit", SCHEDULE, PACKAGE, _emit))
