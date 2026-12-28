"""
Standard-Compliant Single-Machine OPC-UA Server Simulator for uretOS Virtual Shopfloor.
Located in tools/ as a companion utility for trial periods and testing.

Aufbau: Eine simulierte Maschine ist in der Klasse `Machine` gekapselt (OPC-UA-Unterbau, Zustand, Zaehler, Spindel,
Steuerlogik). main() baut Server und Namespaces und haelt eine Liste von Maschinen.

Konfiguration (Umgebungsvariablen):
  MACHINES=n            Anzahl der Maschinen in diesem Server (Standard 1 = Verhalten wie bisher)
  MACHINE_NAME          bei n=1 der Maschinenname, bei n>1 der Basisname: <MACHINE_NAME>-01 ... -<n>
  MACHINE_NAMES=a,b,c   optionale Liste freier Namen (bestimmt dann auch n; Namen muessen eindeutig sein)
  SERIAL                bei n=1 die Seriennummer, bei n>1 der Praefix: <SERIAL>-01 ... (daraus leiten sich Startwerte ab)
  SERVER_NAME           Name des Servers fuer mDNS (Standard: MACHINE_NAME)
  MDNS=0                mDNS-Ankuendigung abschalten (Standard 1), z. B. damit Connector-Boxen einen Test-Server nicht entdecken

Steuer-API (HTTP, Port PORT+4000):
  GET  /opc/state, POST /opc/set                 betreffen die ERSTE Maschine (wie bisher)
  GET  /opc/machines                             Zustand aller Maschinen
  GET  /opc/machines/<Name>/state                Zustand einer Maschine
  POST /opc/machines/<Name>/set                  Werte einer Maschine setzen

Address space (Schritt 1):

Objects
├── Machines                                   (ns=Machinery)   OPC 40001-1: Einstiegspunkt aller Maschinen
│   └── <MACHINE_NAME>  --Organizes-->  (dieselbe Maschine wie unter DeviceSet, kein zweiter Knoten)
└── DeviceSet                                  (ns=DI)          DI-Sicht, vorerst beibehalten
    └── <MACHINE_NAME>                         (ns=custom)
        ├── Identification                     (ns=DI)
        │   ├── Manufacturer / Model / SerialNumber / ProductInstanceUri   (ns=DI)
        ├── DeviceHealth                       (ns=DI)       Int32, DI DeviceHealthEnumeration
        ├── MachineryItemState                 (ns=Machinery)
        │   └── CurrentState                                 LocalizedText
        ├── MachineryOperationMode             (ns=Machinery)
        │   └── CurrentState                                 LocalizedText
        ├── Monitoring                         (ns=MachineTool)
        │   ├── MachineTool                    (ns=MachineTool)
        │       └── OperationCounters          (ns=DI, per HasAddIn)
        │           ├── PowerOnDuration        (ns=DI, Property)  Duration (Double, ms), monoton wachsend
        │           ├── OperationDuration      (ns=DI, Property)  Duration (Double, ms), waechst nur waehrend der Produktion
        │           └── PartsProducedInLifetime (ns=MachineTool)  UInt64, zaehlt nur waehrend der Produktion
        │   ├── MainSpindle                    (ns=custom)  <MonitoredElement>, SpindleMonitoringType
        │   │   ├── Name                       (ns=MachineTool, Property)  String
        │   │   └── IsRotating                 (ns=MachineTool)  Boolean, dreht im Bearbeitungsabschnitt jedes Teilezyklus
        │   └── Process                        (ns=Machinery, Folder)  OPC 40001-1 Einstiegspunkt fuer Prozesswerte
        │       └── SpindleSpeed               (ns=custom)  <ProcessValueType> (OPC 40001-2)
        │           ├── SignalTag              (ns=PADIM, Property)  String
        │           └── AnalogSignal           (ns=PADIM)  Double [r/min], mit EngineeringUnits + EURange
        └── ParameterSet                       (ns=DI)
            └── Temperature                    (ns=custom)  Double, °C
"""
from __future__ import annotations

import json
import logging
import os
import random
import socket
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote
from opcua import Server, ua
from zeroconf import ServiceInfo, Zeroconf

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("opc-machine-sim")

MACHINE_NAME = os.environ.get("MACHINE_NAME", "VirtualCNC-01")
MANUFACTURER = os.environ.get("MANUFACTURER", "uretOS Robotics")
MODEL = os.environ.get("MODEL", "V-Mill 500")
SERIAL = os.environ.get("SERIAL", "UR-2026-001")
PORT = int(os.environ.get("PORT", "4840"))
CONTROL_PORT = int(os.environ.get("CONTROL_PORT", str(PORT + 4000)))
AUTO_TEMP_PAUSE_SEC = float(os.environ.get("AUTO_TEMP_PAUSE_SEC", "15.0"))
# Optional: Startwert der Betriebsstunden explizit setzen (Default: aus der Seriennummer abgeleitet)
POWER_ON_HOURS_START = os.environ.get("POWER_ON_HOURS_START")
# Teilezaehler: Zykluszeit/Startwert/Werkzeugwechsel-Wahrscheinlichkeit/Zufalls-Seed fuer Tests ueberschreibbar
CYCLE_TIME_SEC = os.environ.get("CYCLE_TIME_SEC")
PARTS_START = os.environ.get("PARTS_START")
TOOL_CHANGE_PROB = float(os.environ.get("TOOL_CHANGE_PROB", "0.04"))
SIM_SEED = os.environ.get("SIM_SEED")
# Name des Servers (mDNS-Dienst); Standard: MACHINE_NAME
SERVER_NAME = os.environ.get("SERVER_NAME", MACHINE_NAME)
# mDNS-Ankuendigung (Standard an); MDNS=0 schaltet sie ab
MDNS_ENABLED = os.environ.get("MDNS", "1").strip().lower() not in ("0", "false", "no", "off")


class _MdnsDisabled(Exception):
    pass
# Spindeldrehzahl: Bereich "min-max" in U/min ueberschreibbar (Default: Fraesmaschinen 4000-9000, sonst 1200-3000)
SPINDLE_RPM_RANGE = os.environ.get("SPINDLE_RPM_RANGE")

# OPC 10000-100 (DI): DeviceHealthEnumeration
HEALTH_NAMES = {
    0: "NORMAL",
    1: "FAILURE",
    2: "CHECK_FUNCTION",
    3: "OFF_SPEC",
    4: "MAINTENANCE_REQUIRED",
}
HEALTH_BY_NAME = {name: value for value, name in HEALTH_NAMES.items()}

# Komfort-Mapping für E2E-Tests: POST /opc/set {"status": "ok|warning|error"}
STATUS_TO_HEALTH = {"ok": 0, "warning": 2, "error": 1}
HEALTH_TO_STATUS = {0: "ok", 1: "error", 2: "warning", 3: "warning", 4: "warning"}

# OPC 40001-1 (Machinery)
ITEM_STATES = ("Executing", "NotExecuting", "OutOfService")
OPERATION_MODES = ("None", "Processing", "Setup")


def parse_health(value) -> int:
    """Akzeptiert Enum-Name ('CHECK_FUNCTION'), Zahl (2) oder ok/warning/error."""
    if isinstance(value, bool):
        raise ValueError("health must not be bool")
    if isinstance(value, int):
        if value in HEALTH_NAMES:
            return value
        raise ValueError(f"unknown DeviceHealth value {value}")
    text = str(value).strip()
    if text.lower() in STATUS_TO_HEALTH:
        return STATUS_TO_HEALTH[text.lower()]
    if text.upper() in HEALTH_BY_NAME:
        return HEALTH_BY_NAME[text.upper()]
    if text.isdigit() and int(text) in HEALTH_NAMES:
        return int(text)
    raise ValueError(f"unknown DeviceHealth value '{value}'")


def parse_choice(value, allowed: tuple[str, ...], label: str) -> str:
    for candidate in allowed:
        if str(value).strip().lower() == candidate.lower():
            return candidate
    raise ValueError(f"unknown {label} '{value}', allowed: {list(allowed)}")


def read_text(var) -> str:
    val = var.get_value()
    return val.Text if isinstance(val, ua.LocalizedText) else str(val)


def initial_power_on_hours(serial: str) -> float:
    """Plausibler, pro Seriennummer reproduzierbarer Startwert der Betriebsstunden (2000.0 .. 24999.9 h)."""
    if POWER_ON_HOURS_START:
        return float(POWER_ON_HOURS_START)
    return 2000.0 + (zlib.crc32(serial.encode("utf-8")) % 230000) / 10.0


def machine_profile(serial: str) -> tuple[float, float]:
    """Pro Seriennummer reproduzierbar: (mittlere Zykluszeit je Teil in s: 36..54, Auslastung: 0.45..0.65)."""
    cycle = 36.0 + (zlib.crc32((serial + ":cycle").encode("utf-8")) % 1801) / 100.0
    util = 0.45 + (zlib.crc32((serial + ":util").encode("utf-8")) % 2001) / 10000.0
    if CYCLE_TIME_SEC:
        cycle = float(CYCLE_TIME_SEC)
    return cycle, util


class PartCounter:
    """Teilezaehler: pro Teil eine schwankende Zykluszeit; zaehlt nur, solange produziert wird."""

    def __init__(self, start: int, cycle_mean_sec: float, rng: random.Random, tool_change_prob: float = 0.04):
        self.count = int(start)
        self.mean = float(cycle_mean_sec)
        self.rng = rng
        self.tool_change_prob = tool_change_prob
        self.progress = 0.0
        self.cycle = self._next_cycle()

    def _next_cycle(self) -> float:
        # Streuung von Teil zu Teil (ca. 4 %), gelegentlich ein laengerer Zyklus (Werkzeug-/Teilewechsel)
        base = self.mean * min(1.2, max(0.85, self.rng.gauss(1.0, 0.04)))
        # Die Spindel dreht nur im Bearbeitungsabschnitt (75..85 % des Grundzyklus); der Rest sowie ein
        # eventueller Werkzeugwechsel ist Stillstand (Teile laden/entladen).
        cut = base * self.rng.uniform(0.75, 0.85)
        extra = self.rng.uniform(25.0, 90.0) if self.rng.random() < self.tool_change_prob else 0.0
        cycle = base + extra
        self.stand = cycle - cut
        # Anderes Teileprogramm -> andere Solldrehzahl (80..100 % der Maschinen-Basisdrehzahl)
        self.rpm_factor = self.rng.uniform(0.8, 1.0)
        return cycle

    def rotating(self, producing: bool) -> bool:
        """Spindel dreht, wenn produziert wird und der Stillstandsanteil des aktuellen Zyklus vorbei ist."""
        return producing and self.progress >= self.stand

    def advance(self, dt: float, producing: bool) -> int:
        """Schreibt dt Sekunden fort, liefert die Zahl neu fertiggestellter Teile."""
        if not producing:
            return 0
        self.progress += dt
        made = 0
        while self.progress >= self.cycle:
            self.progress -= self.cycle
            self.count += 1
            made += 1
            self.cycle = self._next_cycle()
        return made


def spindle_profile(serial: str, machine_name: str) -> tuple[float, float]:
    """(Basisdrehzahl in U/min, Maximaldrehzahl fuer EURange), je Seriennummer reproduzierbar."""
    lo, hi = (4000.0, 9000.0) if "MILL" in machine_name.upper() else (1200.0, 3000.0)
    if SPINDLE_RPM_RANGE:
        lo, hi = (float(x) for x in SPINDLE_RPM_RANGE.split("-"))
    base = round(lo + (zlib.crc32((serial + ":rpm").encode("utf-8")) % 1001) / 1000.0 * (hi - lo), -1)
    return base, round(hi * 1.15, -2)


class SpindleSpeed:
    """Istdrehzahl: faehrt mit begrenzter Beschleunigung hoch, laeuft aus, rauscht leicht um den Sollwert."""

    def __init__(self, base_rpm: float, rng: random.Random):
        self.rpm = 0.0
        self.accel = base_rpm / 3.0   # ca. 3 s bis zur Solldrehzahl
        self.decel = base_rpm / 4.0   # ca. 4 s Auslauf
        self.rng = rng

    def step(self, dt: float, target: float) -> None:
        if target > self.rpm:
            self.rpm = min(target, self.rpm + self.accel * dt)
        else:
            self.rpm = max(target, self.rpm - self.decel * dt)

    def reading(self, target: float) -> float:
        """Messwert: 0 im Stillstand, sonst Rauschen (0,4 % im Beharrungszustand, 0,1 % waehrend der Rampe)."""
        if self.rpm <= 0.0:
            return 0.0
        sigma = 0.004 if abs(self.rpm - target) < 1e-6 else 0.001
        return round(max(0.0, self.rpm * (1.0 + self.rng.gauss(0.0, sigma))), 1)


def is_producing(item_state_var, health_var) -> bool:
    """Produziert wird, solange MachineryItemState = Executing und DeviceHealth nicht FAILURE ist."""
    return read_text(item_state_var) == "Executing" and int(health_var.get_value()) != HEALTH_BY_NAME["FAILURE"]


def add_machinery_state(parent, idx: int, name: str, initial: str):
    """Vereinfachte Zustandsmaschine: Objekt <name> mit Variable CurrentState (LocalizedText)."""
    obj = parent.add_object(idx, name)
    current = obj.add_variable(idx, "CurrentState", ua.LocalizedText(initial))
    current.set_writable()
    return current


def resolve_machine_configs(machine_name: str, serial: str, env=None) -> list[tuple[str, str]]:
    """Liefert (Name, Seriennummer) je Maschine. Bei genau einer Maschine bleibt alles wie bisher (MACHINE_NAME/SERIAL)."""
    env = os.environ if env is None else env
    names_env, n_env = env.get("MACHINE_NAMES"), env.get("MACHINES")
    if names_env:
        names = [x.strip() for x in names_env.split(",") if x.strip()]
        if not names:
            raise SystemExit("MACHINE_NAMES ist leer")
        if n_env and int(n_env) != len(names):
            raise SystemExit(f"MACHINES={n_env} passt nicht zu MACHINE_NAMES ({len(names)} Namen)")
    else:
        n = int(n_env) if n_env else 1
        if n < 1:
            raise SystemExit("MACHINES muss mindestens 1 sein")
        names = [machine_name] if n == 1 else [f"{machine_name}-{i:02d}" for i in range(1, n + 1)]
    if len(set(names)) != len(names):
        raise SystemExit(f"Maschinennamen muessen eindeutig sein: {names}")
    if len(names) == 1:
        return [(names[0], serial)]
    return [(name, f"{serial}-{i:02d}") for i, name in enumerate(names, start=1)]


class Namespaces:
    """Namespace-Indizes des Servers (gemeinsam fuer alle Maschinen). Die Reihenfolge der Registrierung bleibt stabil."""

    def __init__(self, server: Server):
        self.di = server.register_namespace("http://opcfoundation.org/UA/DI/")
        self.machinery = server.register_namespace("http://opcfoundation.org/UA/Machinery/")
        self.custom = server.register_namespace("http://uretos.io/opcua/machine")
        # MachineTool-Namespace: dort liegen Monitoring/MachineTool (OPC 40501-1). Eine echte Werkzeugmaschine
        # registriert ihn immer; Clients erkennen daran den Maschinentyp.
        self.machine_tool = server.register_namespace("http://opcfoundation.org/UA/MachineTool/")
        # PADIM (OPC 30081): dort liegen AnalogSignal und SignalTag der Process Values (OPC 40001-2).
        self.padim = server.register_namespace("http://opcfoundation.org/UA/PADIM/")


class Machine:
    """Eine simulierte Maschine: OPC-UA-Unterbau, Zustand, Zaehler, Spindel und Steuerlogik."""

    def __init__(
        self,
        ns: Namespaces,
        deviceset,
        machines_folder,
        name: str,
        manufacturer: str,
        model: str,
        serial: str,
        seed=None,
        temp_offset: float = 0.0,
        temp_phase: float = 0.0,
    ):
        """seed: Zufalls-Seed dieser Maschine (None = zufaellig); temp_offset/temp_phase: Versatz des Temperaturverlaufs,
        damit mehrere Maschinen im selben Prozess nicht identisch driften (bei einer einzelnen Maschine 0)."""
        self.temp_offset = temp_offset
        self.temp_phase = temp_phase
        self.name = name
        self.manufacturer = manufacturer
        self.model = model
        self.serial = serial
        self.lock = threading.Lock()
        idx_di, idx_mach, idx_custom, idx_mt, idx_padim = ns.di, ns.machinery, ns.custom, ns.machine_tool, ns.padim

        machine_node = deviceset.add_object(idx_custom, name)

        # Machinery (OPC 40001-1): Alle Maschinen muessen unter Objects/Machines auffindbar sein.
        # Dieselbe Maschine wird per Organizes-Referenz eingehaengt (kein zweiter Knoten, keine doppelten Werte).
        machines_folder.add_reference(machine_node, ua.ObjectIds.Organizes)

        # --- Identification (DI) ---
        ident_node = machine_node.add_object(idx_di, "Identification")
        ident_node.add_variable(idx_di, "Manufacturer", manufacturer)
        ident_node.add_variable(idx_di, "Model", model)
        ident_node.add_variable(idx_di, "SerialNumber", serial)
        ident_node.add_variable(idx_di, "ProductInstanceUri", f"urn:uretos:machine:{name}")

        # --- Health (DI): DeviceHealth, Default NORMAL ---
        self.health_var = machine_node.add_variable(
            idx_di, "DeviceHealth", ua.Variant(HEALTH_BY_NAME["NORMAL"], ua.VariantType.Int32)
        )
        self.health_var.set_writable()

        # --- Zustand / Betriebsmodus (Machinery) ---
        self.item_state_var = add_machinery_state(machine_node, idx_mach, "MachineryItemState", "Executing")
        self.op_mode_var = add_machinery_state(machine_node, idx_mach, "MachineryOperationMode", "Processing")

        # --- Monitoring (Machine Tools): MachineTool/OperationCounters/... ---
        # Betriebsdauer seit Inbetriebnahme: Duration = Double in Millisekunden, zaehlt nie zurueck.
        power_on_hours0 = initial_power_on_hours(serial)
        self.power_on_base_ms = power_on_hours0 * 3_600_000.0
        self.power_on_t0 = time.monotonic()
        monitoring_node = machine_node.add_object(idx_mt, "Monitoring")
        mt_monitoring_node = monitoring_node.add_object(idx_mt, "MachineTool")
        # OPC 40501-1 / 40001-1: 2:OperationCounters (DI-Namespace) haengt per HasAddIn (nicht HasComponent) an MachineTool.
        counters_node = mt_monitoring_node.add_object(idx_di, "OperationCounters")
        mt_monitoring_node.delete_reference(counters_node, ua.ObjectIds.HasComponent)
        # Achtung: python-opcua wandelt eine blanke Zahl >255 faelschlich in eine 1-Byte-NodeId um und bricht dann beim
        # Senden der Browse-Antwort ab. Deshalb hier ein vollstaendiges NodeId-Objekt uebergeben.
        mt_monitoring_node.add_reference(counters_node, ua.NodeId(ua.ObjectIds.HasAddIn))
        # 2:PowerOnDuration ist eine Property (HasProperty) im DI-Namespace.
        self.power_on_var = counters_node.add_property(
            idx_di,
            "PowerOnDuration",
            ua.Variant(self.power_on_base_ms, ua.VariantType.Double),
            datatype=ua.NodeId(ua.ObjectIds.Duration),
        )

        # Stueckzahl seit Inbetriebnahme (UInt64, ohne Qualitaetsinformation). Startwert passend zur Betriebsdauer:
        # Betriebsstunden x Auslastung x Teile pro Stunde (aus der mittleren Zykluszeit).
        self.cycle_mean_sec, utilization = machine_profile(serial)
        parts_start = (
            int(PARTS_START) if PARTS_START else int(power_on_hours0 * utilization * 3600.0 / self.cycle_mean_sec)
        )
        self.part_counter = PartCounter(
            parts_start, self.cycle_mean_sec, random.Random(seed if seed else None), TOOL_CHANGE_PROB
        )
        self.parts_var = counters_node.add_variable(
            idx_mt, "PartsProducedInLifetime", ua.Variant(parts_start, ua.VariantType.UInt64)
        )

        # 2:OperationDuration (DI, Property): Dauer, in der die Maschine eingeschaltet ist UND eine Taetigkeit ausfuehrt
        # (hier: produziert). Startwert = Betriebsstunden x Auslastung, passt damit zum Teilezaehler
        # (OperationDuration / Teile = mittlere Zykluszeit). Zaehlt nie zurueck.
        self.operation_ms = power_on_hours0 * utilization * 3_600_000.0
        self.operation_var = counters_node.add_property(
            idx_di,
            "OperationDuration",
            ua.Variant(self.operation_ms, ua.VariantType.Double),
            datatype=ua.NodeId(ua.ObjectIds.Duration),
        )

        # Spindel als <MonitoredElement> (SpindleMonitoringType) unter Monitoring: Name (Property) und IsRotating
        # liegen im MachineTool-Namespace; DisplayName = Wert von Name (Empfehlung der Spec).
        spindle_node = monitoring_node.add_object(idx_custom, "MainSpindle")
        spindle_node.set_attribute(
            ua.AttributeIds.DisplayName,
            ua.DataValue(ua.Variant(ua.LocalizedText("Main Spindle"), ua.VariantType.LocalizedText)),
        )
        spindle_node.add_property(idx_mt, "Name", "Main Spindle")
        self.spindle_var = spindle_node.add_variable(idx_mt, "IsRotating", ua.Variant(False, ua.VariantType.Boolean))

        # Prozesswert Spindeldrehzahl (OPC 40001-2 ProcessValueType) unter Monitoring/Process (OPC 40001-1).
        # Pflicht: SignalTag + AnalogSignal (PADIM-NS); AnalogSignal traegt EngineeringUnits + EURange (NS 0).
        self.base_rpm, max_rpm = spindle_profile(serial, name)
        process_folder = monitoring_node.add_folder(idx_mach, "Process")
        speed_node = process_folder.add_object(idx_custom, "SpindleSpeed")
        speed_node.add_property(idx_padim, "SignalTag", "MainSpindle.SpeedActual")
        self.speed_var = speed_node.add_variable(idx_padim, "AnalogSignal", ua.Variant(0.0, ua.VariantType.Double))
        rpm_unit = ua.EUInformation()
        rpm_unit.NamespaceUri = "http://www.opcfoundation.org/UA/units/un/cefact"
        rpm_unit.UnitId = 5059638  # UN/CEFACT "M46" = revolution per minute
        rpm_unit.DisplayName = ua.LocalizedText("r/min")
        rpm_unit.Description = ua.LocalizedText("revolution per minute")
        self.speed_var.add_property(
            ua.NodeId(0, idx_custom), ua.QualifiedName("EngineeringUnits", 0),
            ua.Variant(rpm_unit, ua.VariantType.ExtensionObject), datatype=ua.NodeId(ua.ObjectIds.EUInformation),
        )
        rpm_range = ua.Range()
        rpm_range.Low = 0.0
        rpm_range.High = max_rpm
        self.speed_var.add_property(
            ua.NodeId(0, idx_custom), ua.QualifiedName("EURange", 0),
            ua.Variant(rpm_range, ua.VariantType.ExtensionObject), datatype=ua.NodeId(ua.ObjectIds.Range),
        )
        self.speed_model = SpindleSpeed(self.base_rpm, random.Random(seed if seed else None))

        # --- Prozesswerte (DI ParameterSet) ---
        param_set = machine_node.add_object(idx_di, "ParameterSet")
        self.temp_var = param_set.add_variable(idx_custom, "Temperature", ua.Variant(38.5, ua.VariantType.Double))
        self.temp_var.set_writable()

        self.manual_state = {
            "current_temp": 38.5,
            "temp_pause_until": 0.0,
        }

    # ------------------------------------------------------------------ Zeitschritt
    def tick(self, now: float, dt: float) -> None:
        """Ein Simulationsschritt (ca. 1 s): Zaehler, Spindel, Drehzahl und Temperatur fortschreiben."""
        self.power_on_var.set_value(
            ua.Variant(self.power_on_base_ms + (now - self.power_on_t0) * 1000.0, ua.VariantType.Double)
        )
        with self.lock:
            producing = is_producing(self.item_state_var, self.health_var)
            if self.part_counter.advance(dt, producing):
                self.parts_var.set_value(ua.Variant(self.part_counter.count, ua.VariantType.UInt64))
            if producing:
                self.operation_ms += dt * 1000.0
                self.operation_var.set_value(ua.Variant(self.operation_ms, ua.VariantType.Double))
            rotating = self.part_counter.rotating(producing)
            self.spindle_var.set_value(ua.Variant(rotating, ua.VariantType.Boolean))
            target_rpm = round(self.base_rpm * self.part_counter.rpm_factor, -1) if rotating else 0.0
            self.speed_model.step(dt, target_rpm)
            self.speed_var.set_value(ua.Variant(self.speed_model.reading(target_rpm), ua.VariantType.Double))
        with self.lock:
            if now < self.manual_state["temp_pause_until"]:
                return
            current_temp = round(
                38.0 + ((time.time() + self.temp_phase) % 10) * 0.15 + (os.getpid() % 3) + self.temp_offset, 1
            )
            self.manual_state["current_temp"] = current_temp
            self.temp_var.set_value(ua.Variant(current_temp, ua.VariantType.Double))

    # ------------------------------------------------------------------ Zustand lesen
    def state(self) -> dict:
        with self.lock:
            paused_remaining = max(0.0, self.manual_state["temp_pause_until"] - time.monotonic())
            health = int(self.health_var.get_value())
            return {
                "machine_name": self.name,
                # abgeleitet aus DeviceHealth (Abwärtskompatibilität zu bisherigen E2E-Tests)
                "status": HEALTH_TO_STATUS.get(health, "warning"),
                "device_health": health,
                "device_health_name": HEALTH_NAMES.get(health, "UNKNOWN"),
                "machinery_item_state": read_text(self.item_state_var),
                "machinery_operation_mode": read_text(self.op_mode_var),
                "temperature": self.temp_var.get_value(),
                "power_on_hours": round(self.power_on_var.get_value() / 3_600_000.0, 2),
                "operation_hours": round(self.operation_var.get_value() / 3_600_000.0, 2),
                "parts_produced": int(self.parts_var.get_value()),
                "cycle_time_mean_sec": round(self.cycle_mean_sec, 2),
                "producing": is_producing(self.item_state_var, self.health_var),
                "spindle_rotating": bool(self.spindle_var.get_value()),
                "spindle_speed_rpm": round(self.speed_var.get_value(), 1),
                "auto_temp_paused": paused_remaining > 0,
                "auto_temp_pause_remaining_sec": round(paused_remaining, 2),
            }

    # ------------------------------------------------------------------ Werte setzen
    def apply_set(self, data: dict) -> dict:
        """Setzt Werte direkt am Simulator. ValueError/TypeError bei ungueltigen Werten (-> HTTP 400)."""
        updated = {}
        with self.lock:
            # "status" (ok|warning|error) ist ein Alias für "device_health"
            health_in = data.get("device_health", data.get("status"))
            if health_in is not None:
                health = parse_health(health_in)
                self.health_var.set_value(ua.Variant(health, ua.VariantType.Int32))
                updated["device_health"] = health
                updated["device_health_name"] = HEALTH_NAMES[health]
                updated["status"] = HEALTH_TO_STATUS[health]
                log.info("OPC DeviceHealth gesetzt [%s] -> %s (%d)", self.name, HEALTH_NAMES[health], health)

            if data.get("machinery_item_state") is not None:
                value = parse_choice(data["machinery_item_state"], ITEM_STATES, "machinery_item_state")
                self.item_state_var.set_value(ua.LocalizedText(value))
                updated["machinery_item_state"] = value
                log.info("OPC MachineryItemState gesetzt [%s] -> %s", self.name, value)

            if data.get("machinery_operation_mode") is not None:
                value = parse_choice(data["machinery_operation_mode"], OPERATION_MODES, "machinery_operation_mode")
                self.op_mode_var.set_value(ua.LocalizedText(value))
                updated["machinery_operation_mode"] = value
                log.info("OPC MachineryOperationMode gesetzt [%s] -> %s", self.name, value)

            if "temperature" in data and data["temperature"] is not None:
                new_temp = round(float(data["temperature"]), 1)
                self.temp_var.set_value(ua.Variant(new_temp, ua.VariantType.Double))
                self.manual_state["current_temp"] = new_temp
                self.manual_state["temp_pause_until"] = time.monotonic() + AUTO_TEMP_PAUSE_SEC
                updated["temperature"] = new_temp
                updated["auto_temp_paused_for_sec"] = AUTO_TEMP_PAUSE_SEC
                log.info(
                    "OPC Temperatur gesetzt [%s] -> %.1f °C (Auto-Drift pausiert für %.1fs)",
                    self.name,
                    new_temp,
                    AUTO_TEMP_PAUSE_SEC,
                )

            if data.get("resume_auto_temp") is True:
                self.manual_state["temp_pause_until"] = 0.0
                updated["auto_temp_paused"] = False
                log.info("OPC Auto-Temperatur freigegeben [%s]", self.name)
        return updated


def make_control_handler(machines: list[Machine], opc_port: int, control_port: int):
    by_name = {m.name: m for m in machines}

    def with_ports(state: dict) -> dict:
        return {"machine_name": state.pop("machine_name"), "opc_port": opc_port, "control_port": control_port, **state}

    class ControlHandler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _machine_route(self, action: str):
            """Liefert (matched, maschine) fuer /opc/machines/<Name>/<action>; matched=False -> Pfad passt nicht."""
            parts = [unquote(p) for p in self.path.strip("/").split("/")]
            if len(parts) == 4 and parts[0] == "opc" and parts[1] == "machines" and parts[3] == action:
                return True, by_name.get(parts[2])
            return False, None

        def do_GET(self) -> None:
            if self.path == "/opc/state":
                self._send_json(200, with_ports(machines[0].state()))
                return
            if self.path == "/opc/machines":
                self._send_json(
                    200,
                    {"opc_port": opc_port, "control_port": control_port, "machines": [m.state() for m in machines]},
                )
                return
            matched, machine = self._machine_route("state")
            if not matched:
                self._send_json(404, {"error": "not found"})
            elif machine is None:
                self._send_json(404, {"error": "unknown machine"})
            else:
                self._send_json(200, with_ports(machine.state()))

        def do_POST(self) -> None:
            if self.path == "/opc/set":
                machine = machines[0]
            else:
                matched, machine = self._machine_route("set")
                if not matched:
                    self._send_json(404, {"error": "not found"})
                    return
                if machine is None:
                    self._send_json(404, {"error": "unknown machine"})
                    return

            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                self._send_json(400, {"error": f"invalid json: {exc}"})
                return

            try:
                updated = machine.apply_set(data)
            except (ValueError, TypeError) as exc:
                self._send_json(400, {"error": str(exc)})
                return

            self._send_json(200, {"ok": True, "machine_name": machine.name, "updated": updated})

        def log_message(self, fmt: str, *args) -> None:
            return

    return ControlHandler


def main() -> None:
    configs = resolve_machine_configs(MACHINE_NAME, SERIAL)
    multi = len(configs) > 1

    server = Server()
    server.set_endpoint(f"opc.tcp://0.0.0.0:{PORT}")

    ns = Namespaces(server)
    objects = server.get_objects_node()
    deviceset = objects.add_object(ns.di, "DeviceSet")
    machines_folder = objects.add_folder(ns.machinery, "Machines")

    machines = []
    for name, serial in configs:
        if multi:
            # eigener Zufalls-Seed und eigener Temperaturverlauf je Maschine, sonst verhalten sich alle identisch
            seed = f"{SIM_SEED}:{name}" if SIM_SEED else None
            crc = zlib.crc32((serial + ":temp").encode("utf-8"))
            temp_offset, temp_phase = (crc % 61) / 10.0 - 3.0, float(crc % 10)
        else:
            seed, temp_offset, temp_phase = SIM_SEED, 0.0, 0.0
        machines.append(
            Machine(ns, deviceset, machines_folder, name, MANUFACTURER, MODEL, serial, seed, temp_offset, temp_phase)
        )

    server.start()
    if multi:
        log.info(
            "Standard-compliant OPC-UA Server '%s' with %d machines %s running on port %d",
            SERVER_NAME, len(machines), [m.name for m in machines], PORT,
        )
    else:
        log.info("Standard-compliant OPC-UA Server for '%s' running on port %d", MACHINE_NAME, PORT)

    control_server = ThreadingHTTPServer(
        ("0.0.0.0", CONTROL_PORT),
        make_control_handler(machines, PORT, CONTROL_PORT),
    )
    control_thread = threading.Thread(
        target=control_server.serve_forever,
        name=f"opc-control-{SERVER_NAME}",
        daemon=True,
    )
    control_thread.start()
    log.info("OPC Control HTTP endpoint for '%s' listening on port %d", SERVER_NAME if multi else MACHINE_NAME, CONTROL_PORT)

    zeroconf = None
    info = None
    try:
        if not MDNS_ENABLED:
            raise _MdnsDisabled()
        service_type = "_opcua-tcp._tcp.local."
        service_name = f"{SERVER_NAME}._opcua-tcp._tcp.local."

        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))
            local_ip = s.getsockname()[0]
        except Exception:
            local_ip = "127.0.0.1"
        finally:
            s.close()

        zc_ip_bytes = socket.inet_aton(local_ip)

        properties = {"manufacturer": MANUFACTURER, "model": MODEL, "serial": SERIAL}
        if multi:
            properties["machines"] = str(len(machines))
        info = ServiceInfo(
            service_type,
            service_name,
            addresses=[zc_ip_bytes],
            port=PORT,
            properties=properties,
            server=f"{SERVER_NAME.lower().replace(' ', '-')}.local.",
        )

        zeroconf = Zeroconf()
        zeroconf.register_service(info)
        log.info("mDNS service registered: %s at %s:%d", service_name, local_ip, PORT)
    except _MdnsDisabled:
        log.info("mDNS disabled (MDNS=0)")
    except Exception as exc:
        log.warning("Could not register mDNS service: %s", exc)

    try:
        last_tick = time.monotonic()
        while True:
            time.sleep(1)
            now = time.monotonic()
            dt, last_tick = min(now - last_tick, 5.0), now
            for m in machines:
                m.tick(now, dt)
    finally:
        control_server.shutdown()
        control_server.server_close()
        if zeroconf and info:
            zeroconf.unregister_service(info)
            zeroconf.close()
        server.stop()
        log.info("OPC-UA server stopped.")


if __name__ == "__main__":
    main()