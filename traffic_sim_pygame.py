#!/usr/bin/env python3
"""
SMART TRAFFIC MANAGEMENT SYSTEM SIMULATION (Updated, single file)
=================================================================

CONTROLS:
- P: Request pedestrian crossing
- E: Spawn emergency vehicle
- B: Spawn bus/tram (PT) vehicle
- R: Reset metrics
- S: Save screenshot
- ESC / close window: Quit (saves CSV log)

WHAT'S INCLUDED
- Adaptive timing with min/max guardrails + anti-starvation
- Emergency preemption (safe, after min-green)
- Bus/Tram (PT) soft priority
- Pedestrian exclusive walk, bounded wait
- Simple car-following & spawn spacing
- HUD with pressure bars, metrics, and status
- CSV event & final metrics log on exit (run_log.csv)

TUNING (this version is set to be lively for demos):
- Higher spawn rates
- Vehicles a bit faster
- Shorter min/max green so adaptation is obvious
"""

from __future__ import annotations
import pygame
import random
import math
import time
import csv
from enum import Enum
from dataclasses import dataclass
from typing import List, Dict, Optional, Tuple

# =============================================================================
# CONFIGURATION
# =============================================================================

class Config:
    # Display
    WINDOW_WIDTH = 1200
    WINDOW_HEIGHT = 800
    FPS = 60

    # Spawn rates (veh/s) — HIGHER for a busy demo
    SPAWN_RATE = {
        "NORTH": 0.80,
        "SOUTH": 0.70,
        "EAST":  0.70,
        "WEST":  0.90,
    }
    EMERGENCY_SPAWN_RATE = 0.010  # background probability
    PT_SPAWN_RATE = 0.12          # auto-spawn buses/trams (set 0 to disable)
    PT_DETECT_DISTANCE = 260.0

    # Signal timings — QUICKER to showcase adaptation
    MIN_GREEN = 5.0
    MAX_GREEN = 20.0
    YELLOW_DURATION = 3.0
    ALL_RED_DURATION = 1.0
    PED_WALK_TIME = 8.0
    PED_MAX_WAIT = 25.0

    # Adaptive logic
    EXTEND_STEP = 2.5
    EXTEND_CAP = 10.0
    STARVATION_LIMIT = 20.0
    PRESSURE_WEIGHT_NEAR = 1.0
    PRESSURE_WEIGHT_FAR  = 0.5
    QUEUE_NEAR = 120.0

    # Vehicle physics — FASTER so they reach the box sooner
    VEHICLE_SPEED = 48.0
    VEHICLE_ACCEL = 28.0
    VEHICLE_DECEL = 55.0
    MIN_HEADWAY = 28.0
    STOP_DISTANCE = 48.0
    AGGRESSIVE_VIOLATION_PROB = 0.02

    # Dimensions
    LANE_WIDTH = 40
    VEHICLE_LENGTH = 30
    VEHICLE_WIDTH = 20
    INTERSECTION_SIZE = 160

    # Colors
    BG = (42, 45, 50)
    ROAD = (74, 74, 74)
    LANE = (230, 230, 230)
    STOP_LINE = (255, 210, 70)
    CROSSWALK = (240, 240, 240)
    CAR = (100, 160, 220)
    EMERGENCY = (255, 120, 120)
    PT = (255, 180, 80)  # bus/tram
    GREEN = (0, 200, 0)
    YELLOW = (240, 220, 0)
    RED = (220, 0, 0)
    TEXT = (245, 245, 245)
    UI_BG = (28, 30, 34)
    BAR_BG = (60, 60, 60)
    BAR = (120, 180, 255)

    # Random
    RANDOM_SEED = 12345

# =============================================================================
# ENUMS & DATA CLASSES
# =============================================================================

class Direction(Enum):
    NORTH = 0
    EAST  = 1
    SOUTH = 2
    WEST  = 3

class LightState(Enum):
    RED = 0
    YELLOW = 1
    GREEN = 2

class TrafficPhase(Enum):
    NS_GREEN  = 0
    NS_YELLOW = 1
    EW_GREEN  = 2
    EW_YELLOW = 3
    ALL_RED   = 4
    PED_WALK  = 5

class VehicleType(Enum):
    NORMAL = 0
    EMERGENCY = 1
    PT = 2  # Bus/Tram public transport (soft priority)

@dataclass
class Vehicle:
    x: float
    y: float
    direction: Direction
    vehicle_type: VehicleType
    lane: int = 0
    speed: float = 0.0
    target_speed: float = Config.VEHICLE_SPEED
    waiting_time: float = 0.0
    has_stopped: bool = False
    violation_logged: bool = False
    counted: bool = False

@dataclass
class Metrics:
    vehicles_served: int = 0
    total_wait_time: float = 0.0
    vehicles_counted: int = 0
    violations: int = 0
    emergency_preemptions: int = 0
    pedestrian_crossings: int = 0
    phase_changes: int = 0
    sim_time: float = 0.0

    def avg_wait(self) -> float:
        return self.total_wait_time / max(1, self.vehicles_counted)

# =============================================================================
# CONTROLLER
# =============================================================================

class Controller:
    """Adaptive controller with emergency preemption & PT soft priority."""
    def __init__(self):
        self.phase = TrafficPhase.NS_GREEN
        self.t = 0.0
        self.adapt_extend = 0.0
        self.last_green = TrafficPhase.NS_GREEN

        self.ped_request = False
        self.ped_wait = 0.0

        self.pending_emerg: Optional[Direction] = None
        self.pending_pt: Optional[Direction] = None

        self.time_since_ns = 0.0
        self.time_since_ew = 0.0

    def update(
        self,
        dt: float,
        queues: Dict[Direction, Tuple[int, int]],
        emerg_dirs: List[Direction],
        pt_dirs: List[Direction]
    ) -> bool:
        self.t += dt
        self.time_since_ns += dt if self.phase not in (TrafficPhase.NS_GREEN, TrafficPhase.NS_YELLOW) else 0.0
        self.time_since_ew += dt if self.phase not in (TrafficPhase.EW_GREEN, TrafficPhase.EW_YELLOW) else 0.0
        self.ped_wait += dt if self.ped_request else 0.0

        self.pending_emerg = emerg_dirs[0] if emerg_dirs else None
        self.pending_pt = pt_dirs[0] if pt_dirs else None

        if self.phase == TrafficPhase.NS_GREEN:
            return self._handle_green(queues, ns=True)
        if self.phase == TrafficPhase.EW_GREEN:
            return self._handle_green(queues, ns=False)
        if self.phase == TrafficPhase.NS_YELLOW:
            return self._to_if(self.t >= Config.YELLOW_DURATION, TrafficPhase.ALL_RED)
        if self.phase == TrafficPhase.EW_YELLOW:
            return self._to_if(self.t >= Config.YELLOW_DURATION, TrafficPhase.ALL_RED)
        if self.phase == TrafficPhase.ALL_RED:
            return self._after_all_red()
        if self.phase == TrafficPhase.PED_WALK:
            return self._to_if(self.t >= Config.PED_WALK_TIME, self._other_green())
        return False

    def _pressure(self, queues: Dict[Direction, Tuple[int, int]], ns: bool) -> float:
        dirs = (Direction.NORTH, Direction.SOUTH) if ns else (Direction.EAST, Direction.WEST)
        near = sum(queues[d][0] for d in dirs)
        far  = sum(queues[d][1] for d in dirs)
        return near * Config.PRESSURE_WEIGHT_NEAR + far * Config.PRESSURE_WEIGHT_FAR

    def _handle_green(self, queues, ns: bool) -> bool:
        min_g, max_g = Config.MIN_GREEN, Config.MAX_GREEN
        gp = self._pressure(queues, ns)
        op = self._pressure(queues, not ns)

        # adaptive extension if current corridor has more pressure
        if gp > op and self.adapt_extend < Config.EXTEND_CAP and self.t < max_g:
            self.adapt_extend = min(Config.EXTEND_CAP, self.adapt_extend + Config.EXTEND_STEP)
        target = min(max_g, min_g + self.adapt_extend)

        # emergency preemption: if opposite corridor emergency and min green served, go yellow
        if self.pending_emerg is not None:
            emerg_in_ns = self.pending_emerg in (Direction.NORTH, Direction.SOUTH)
            if emerg_in_ns != ns and self.t >= min_g:
                return self._to(TrafficPhase.NS_YELLOW if ns else TrafficPhase.EW_YELLOW)

        # PT soft priority:
        if self.pending_pt is not None:
            pt_in_ns = self.pending_pt in (Direction.NORTH, Direction.SOUTH)
            if (pt_in_ns and ns) or ((not pt_in_ns) and (not ns)):
                # extend a bit more but still respect max green
                if self.adapt_extend < Config.EXTEND_CAP and self.t < max_g:
                    self.adapt_extend = min(Config.EXTEND_CAP, self.adapt_extend + Config.EXTEND_STEP)
                target = min(max_g, min_g + self.adapt_extend)
            else:
                # PT on opposing corridor: if we've met min green, go to yellow sooner
                if self.t >= min_g:
                    return self._to(TrafficPhase.NS_YELLOW if ns else TrafficPhase.EW_YELLOW)

        # ped force-serve if waited too long (only after min green)
        if self.ped_request and self.ped_wait >= Config.PED_MAX_WAIT and self.t >= min_g:
            return self._to(TrafficPhase.NS_YELLOW if ns else TrafficPhase.EW_YELLOW)

        starved = (self.time_since_ew if ns else self.time_since_ns) > Config.STARVATION_LIMIT
        if self.t >= target or starved or (op > gp * 1.7 and self.t >= min_g):
            return self._to(TrafficPhase.NS_YELLOW if ns else TrafficPhase.EW_YELLOW)
        return False

    def _after_all_red(self) -> bool:
        if self.t < Config.ALL_RED_DURATION:
            return False
        # priority order after all-red: ped -> emergency -> PT -> alternate
        if self.ped_request:
            self.ped_wait = 0.0
            self.ped_request = False
            return self._to(TrafficPhase.PED_WALK)
        if self.pending_emerg in (Direction.NORTH, Direction.SOUTH):
            return self._to(TrafficPhase.NS_GREEN)
        if self.pending_emerg in (Direction.EAST, Direction.WEST):
            return self._to(TrafficPhase.EW_GREEN)
        if self.pending_pt in (Direction.NORTH, Direction.SOUTH):
            return self._to(TrafficPhase.NS_GREEN)
        if self.pending_pt in (Direction.EAST, Direction.WEST):
            return self._to(TrafficPhase.EW_GREEN)
        # alternate
        return self._to(self._other_green())

    def _other_green(self) -> TrafficPhase:
        return TrafficPhase.EW_GREEN if self.last_green == TrafficPhase.NS_GREEN else TrafficPhase.NS_GREEN

    def _to(self, new_phase: TrafficPhase) -> bool:
        if new_phase in (TrafficPhase.NS_GREEN, TrafficPhase.EW_GREEN):
            self.last_green = new_phase
            if new_phase == TrafficPhase.NS_GREEN: self.time_since_ns = 0.0
            else: self.time_since_ew = 0.0
        self.phase = new_phase
        self.t = 0.0
        if new_phase not in (TrafficPhase.NS_GREEN, TrafficPhase.EW_GREEN):
            self.adapt_extend = 0.0
        return True

    def _to_if(self, cond: bool, new_phase: TrafficPhase) -> bool:
        return self._to(new_phase) if cond else False

    def request_ped(self):
        self.ped_request = True

    def light_for(self, d: Direction) -> LightState:
        if self.phase in (TrafficPhase.ALL_RED, TrafficPhase.PED_WALK):
            return LightState.RED
        if d in (Direction.NORTH, Direction.SOUTH):
            if self.phase == TrafficPhase.NS_GREEN: return LightState.GREEN
            if self.phase == TrafficPhase.NS_YELLOW: return LightState.YELLOW
            return LightState.RED
        else:
            if self.phase == TrafficPhase.EW_GREEN: return LightState.GREEN
            if self.phase == TrafficPhase.EW_YELLOW: return LightState.YELLOW
            return LightState.RED

# =============================================================================
# SIMULATION
# =============================================================================

class Simulation:
    def __init__(self):
        self.vehicles: List[Vehicle] = []
        self.emergencies: List[Vehicle] = []
        self.ctrl = Controller()
        self.metrics = Metrics()
        self.events: List[Dict] = []

        self.cx = Config.WINDOW_WIDTH // 2
        self.cy = Config.WINDOW_HEIGHT // 2
        self.half = Config.INTERSECTION_SIZE // 2

        self.stop_lines = {
            Direction.NORTH: self.cy + self.half + Config.STOP_DISTANCE,
            Direction.SOUTH: self.cy - self.half - Config.STOP_DISTANCE,
            Direction.EAST:  self.cx - self.half - Config.STOP_DISTANCE,
            Direction.WEST:  self.cx + self.half + Config.STOP_DISTANCE,
        }

        random.seed(Config.RANDOM_SEED)

    # ---------- main tick ----------
    def update(self, dt: float):
        self.metrics.sim_time += dt
        self._spawn(dt)
        self._tick_vehicles(dt)
        queues = self._queue_split()
        emerg_dirs = self._closest_dirs(self.emergencies, 220.0)
        pt_dirs = self._pt_dirs(max_dist=Config.PT_DETECT_DISTANCE)
        changed = self.ctrl.update(dt, queues, emerg_dirs, pt_dirs)
        if changed:
            self.metrics.phase_changes += 1
            self._log("phase_change", "", f"-> {self.ctrl.phase.name}")
        self._check_violations()
        self._cull()

    # ---------- spawning ----------
    def _spawn(self, dt: float):
        for dname, rate in Config.SPAWN_RATE.items():
            if random.random() < rate * dt:
                self._try_spawn(Direction[dname], VehicleType.NORMAL)
        if random.random() < Config.EMERGENCY_SPAWN_RATE * dt:
            self._try_spawn(random.choice(list(Direction)), VehicleType.EMERGENCY)
            self.metrics.emergency_preemptions += 1
        if Config.PT_SPAWN_RATE > 0 and random.random() < Config.PT_SPAWN_RATE * dt:
            self._try_spawn(random.choice(list(Direction)), VehicleType.PT)

    def spawn_emergency(self):
        self._try_spawn(random.choice(list(Direction)), VehicleType.EMERGENCY)
        self.metrics.emergency_preemptions += 1

    def spawn_pt(self):
        self._try_spawn(random.choice(list(Direction)), VehicleType.PT)

    def _spawn_pos(self, d: Direction, lane: int) -> Tuple[float, float]:
        if d == Direction.NORTH:
            x = self.cx + (lane - 0.5) * Config.LANE_WIDTH; y = Config.WINDOW_HEIGHT + Config.VEHICLE_LENGTH
        elif d == Direction.SOUTH:
            x = self.cx - (lane - 0.5) * Config.LANE_WIDTH; y = -Config.VEHICLE_LENGTH
        elif d == Direction.EAST:
            x = -Config.VEHICLE_LENGTH; y = self.cy + (lane - 0.5) * Config.LANE_WIDTH
        else:
            x = Config.WINDOW_WIDTH + Config.VEHICLE_LENGTH; y = self.cy - (lane - 0.5) * Config.LANE_WIDTH
        return x, y

    def _spawn_ok(self, d: Direction, x: float, y: float) -> bool:
        for v in self.vehicles:
            if v.direction != d: continue
            if math.hypot(v.x - x, v.y - y) < max(Config.MIN_HEADWAY * 1.5, Config.VEHICLE_LENGTH * 2):
                return False
        return True

    def _try_spawn(self, d: Direction, vtype: VehicleType):
        lane = random.randint(0, 1)
        x, y = self._spawn_pos(d, lane)
        if not self._spawn_ok(d, x, y): return
        v = Vehicle(x=x, y=y, direction=d, vehicle_type=vtype, lane=lane)
        if vtype == VehicleType.EMERGENCY:
            v.target_speed = Config.VEHICLE_SPEED * 1.2
        elif vtype == VehicleType.PT:
            v.target_speed = Config.VEHICLE_SPEED * 0.9
        self.vehicles.append(v)
        if vtype == VehicleType.EMERGENCY:
            self.emergencies.append(v)
            self._log("emergency_spawn", d.name, "Emergency vehicle")
        if vtype == VehicleType.PT:
            self._log("pt_spawn", d.name, "PT vehicle (bus/tram)")

    # ---------- vehicle dynamics ----------
    def _front_vehicle(self, v: Vehicle) -> Optional[Vehicle]:
        best = None; best_gap = float("inf")
        for u in self.vehicles:
            if u is v or u.direction != v.direction or u.lane != v.lane: continue
            if v.direction == Direction.NORTH and u.y < v.y:
                gap = v.y - u.y
            elif v.direction == Direction.SOUTH and u.y > v.y:
                gap = u.y - v.y
            elif v.direction == Direction.EAST and u.x > v.x:
                gap = u.x - v.x
            elif v.direction == Direction.WEST and u.x < v.x:
                gap = v.x - u.x
            else:
                continue
            if gap < best_gap:
                best_gap = gap; best = u
        return best

    def _tick_vehicles(self, dt: float):
        for v in self.vehicles:
            must_stop = self._should_stop(v)

            front = self._front_vehicle(v)
            if front:
                gap = max(0.0, self._gap(v, front) - Config.MIN_HEADWAY)
                if gap < 40:
                    v.target_speed = min(v.target_speed, max(10.0, gap))
                else:
                    v.target_speed = Config.VEHICLE_SPEED * (1.2 if v.vehicle_type == VehicleType.EMERGENCY else (0.9 if v.vehicle_type == VehicleType.PT else 1.0))
            else:
                v.target_speed = Config.VEHICLE_SPEED * (1.2 if v.vehicle_type == VehicleType.EMERGENCY else (0.9 if v.vehicle_type == VehicleType.PT else 1.0))

            if must_stop and not self._past_stop(v):
                v.speed = max(0.0, v.speed - Config.VEHICLE_DECEL * dt)
                if v.speed < 0.8:
                    v.speed = 0.0; v.has_stopped = True; v.waiting_time += dt
            else:
                if v.speed < v.target_speed:
                    v.speed = min(v.target_speed, v.speed + Config.VEHICLE_ACCEL * dt)

            if v.direction == Direction.NORTH: v.y -= v.speed * dt
            elif v.direction == Direction.SOUTH: v.y += v.speed * dt
            elif v.direction == Direction.EAST:  v.x += v.speed * dt
            else:                                v.x -= v.speed * dt

            if v.speed == 0.0 and not self._past_stop(v):
                self.metrics.total_wait_time += dt

            if self._in_box(v) and not v.counted:
                v.counted = True
                self.metrics.vehicles_served += 1
                self.metrics.vehicles_counted += 1

    def _gap(self, f: Vehicle, l: Vehicle) -> float:
        if f.direction in (Direction.NORTH, Direction.SOUTH):
            return abs(f.y - l.y) - Config.VEHICLE_LENGTH
        return abs(f.x - l.x) - Config.VEHICLE_LENGTH

    def _should_stop(self, v: Vehicle) -> bool:
        if v.vehicle_type == VehicleType.EMERGENCY:
            return False
        light = self.ctrl.light_for(v.direction)
        if light == LightState.RED:
            return True
        if light == LightState.YELLOW:
            dist = self._dist_to_stop(v)
            stopping = (v.speed ** 2) / (2 * Config.VEHICLE_DECEL) + 6.0
            return dist > stopping
        return False

    # ---------- geometry ----------
    def _dist_to_stop(self, v: Vehicle) -> float:
        if v.direction == Direction.NORTH: return v.y - self.stop_lines[Direction.NORTH]
        if v.direction == Direction.SOUTH: return self.stop_lines[Direction.SOUTH] - v.y
        if v.direction == Direction.EAST:  return self.stop_lines[Direction.EAST] - v.x
        return v.x - self.stop_lines[Direction.WEST]

    def _past_stop(self, v: Vehicle) -> bool:
        return self._dist_to_stop(v) <= 0.0

    def _in_box(self, v: Vehicle) -> bool:
        return (self.cx - self.half <= v.x <= self.cx + self.half and
                self.cy - self.half <= v.y <= self.cy + self.half)

    # ---------- queues & priority sensing ----------
    def _queue_split(self) -> Dict[Direction, Tuple[int, int]]:
        res: Dict[Direction, List[int]] = {d: [0, 0] for d in Direction}
        for v in self.vehicles:
            if v.speed < 6.0 and not self._past_stop(v):
                dist = self._dist_to_stop(v)
                if dist < Config.QUEUE_NEAR: res[v.direction][0] += 1
                else:                         res[v.direction][1] += 1
        return {d: (res[d][0], res[d][1]) for d in Direction}

    def _closest_dirs(self, arr: List[Vehicle], max_dist: float) -> List[Direction]:
        closest: Optional[Tuple[float, Direction]] = None
        for v in arr:
            dist = math.hypot(v.x - self.cx, v.y - self.cy)
            if dist <= max_dist and (closest is None or dist < closest[0]):
                closest = (dist, v.direction)
        return [closest[1]] if closest else []

    def _pt_dirs(self, max_dist: float) -> List[Direction]:
        seen = set()
        for v in self.vehicles:
            if v.vehicle_type != VehicleType.PT: continue
            dist = math.hypot(v.x - self.cx, v.y - self.cy)
            if dist <= max_dist:
                seen.add(v.direction)
        return list(seen)

    # ---------- violations & cleanup ----------
    def _check_violations(self):
        for v in self.vehicles:
            if v.vehicle_type == VehicleType.NORMAL and not v.violation_logged:
                if self._past_stop(v) and self.ctrl.light_for(v.direction) == LightState.RED:
                    if random.random() < Config.AGGRESSIVE_VIOLATION_PROB:
                        v.violation_logged = True
                        self.metrics.violations += 1
                        self._log("violation", v.direction.name, "Red light violation")

    def _cull(self):
        margin = 60
        gone: List[Vehicle] = []
        for v in self.vehicles:
            if v.x < -margin or v.x > Config.WINDOW_WIDTH + margin or v.y < -margin or v.y > Config.WINDOW_HEIGHT + margin:
                gone.append(v)
        for v in gone:
            self.vehicles.remove(v)
            if v in self.emergencies: self.emergencies.remove(v)

    # ---------- actions & logging ----------
    def request_ped(self):
        self.ctrl.request_ped()
        self.metrics.pedestrian_crossings += 1

    def reset_metrics(self):
        self.metrics = Metrics()
        self.events.clear()
        print("Metrics reset")

    def _log(self, etype: str, direction: str, desc: str):
        self.events.append({
            "timestamp": time.time(),
            "type": etype,
            "direction": direction,
            "description": desc
        })
        print(f"[{etype}] {direction} - {desc}")

    def save_log(self):
        name = "run_log.csv"
        try:
            with open(name, "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["Timestamp", "Event Type", "Direction", "Description"])
                for e in self.events:
                    w.writerow([
                        time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["timestamp"])),
                        e["type"], e.get("direction", ""), e["description"]
                    ])
                w.writerow([])
                w.writerow(["", "final_metrics", "", f"Vehicles served: {self.metrics.vehicles_served}"])
                w.writerow(["", "final_metrics", "", f"Avg wait: {self.metrics.avg_wait():.2f}s"])
                w.writerow(["", "final_metrics", "", f"Violations: {self.metrics.violations}"])
                w.writerow(["", "final_metrics", "", f"Emergency preemptions: {self.metrics.emergency_preemptions}"])
                w.writerow(["", "final_metrics", "", f"Ped crossings: {self.metrics.pedestrian_crossings}"])
                w.writerow(["", "final_metrics", "", f"Phase changes: {self.metrics.phase_changes}"])
            print(f"Log saved -> {name}")
        except Exception as ex:
            print(f"Error saving log: {ex}")

# =============================================================================
# RENDERING
# =============================================================================

class Renderer:
    def __init__(self, screen: pygame.Surface):
        self.screen = screen
        pygame.font.init()
        self.f8  = pygame.font.Font(None, 18)
        self.f12 = pygame.font.Font(None, 22)

    def render(self, sim: Simulation):
        self.screen.fill(Config.BG)
        self._roads(sim)
        self._vehicles(sim.vehicles)
        self._signals(sim.ctrl)
        self._hud(sim)
        pygame.display.flip()

    def _roads(self, sim: Simulation):
        cx, cy, hi = sim.cx, sim.cy, sim.half
        pygame.draw.rect(self.screen, Config.ROAD, (cx - Config.LANE_WIDTH, 0, Config.LANE_WIDTH*2, Config.WINDOW_HEIGHT))
        pygame.draw.rect(self.screen, Config.ROAD, (0, cy - Config.LANE_WIDTH, Config.WINDOW_WIDTH, Config.LANE_WIDTH*2))
        pygame.draw.rect(self.screen, Config.ROAD, (cx - hi, cy - hi, Config.INTERSECTION_SIZE, Config.INTERSECTION_SIZE))
        # lane dashes
        for y in range(0, cy - hi, 20): pygame.draw.rect(self.screen, Config.LANE, (cx - 1, y, 2, 10))
        for y in range(cy + hi, Config.WINDOW_HEIGHT, 20): pygame.draw.rect(self.screen, Config.LANE, (cx - 1, y, 2, 10))
        for x in range(0, cx - hi, 20): pygame.draw.rect(self.screen, Config.LANE, (x, cy - 1, 10, 2))
        for x in range(cx + hi, Config.WINDOW_WIDTH, 20): pygame.draw.rect(self.screen, Config.LANE, (x, cy - 1, 10, 2))
        # stop lines
        for d, pos in sim.stop_lines.items():
            if d in (Direction.NORTH, Direction.SOUTH):
                pygame.draw.rect(self.screen, Config.STOP_LINE, (cx - Config.LANE_WIDTH, pos, Config.LANE_WIDTH*2, 3))
            else:
                pygame.draw.rect(self.screen, Config.STOP_LINE, (pos, cy - Config.LANE_WIDTH, 3, Config.LANE_WIDTH*2))
        # crosswalks
        cw = 8
        for i in (-1, 1):
            y = cy + i*hi
            for x in range(cx - hi, cx + hi, cw*2):
                pygame.draw.rect(self.screen, Config.CROSSWALK, (x, y - cw//2, cw, cw))
        for i in (-1, 1):
            x = cx + i*hi
            for y in range(cy - hi, cy + hi, cw*2):
                pygame.draw.rect(self.screen, Config.CROSSWALK, (x - cw//2, y, cw, cw))

    def _vehicles(self, vehicles: List[Vehicle]):
        for v in vehicles:
            if v.vehicle_type == VehicleType.EMERGENCY: color = Config.EMERGENCY
            elif v.vehicle_type == VehicleType.PT:      color = Config.PT
            else:                                       color = Config.CAR
            rect = pygame.Rect(v.x - Config.VEHICLE_WIDTH//2, v.y - Config.VEHICLE_LENGTH//2,
                               Config.VEHICLE_WIDTH, Config.VEHICLE_LENGTH)
            pygame.draw.rect(self.screen, color, rect)
            if v.vehicle_type == VehicleType.EMERGENCY:
                pygame.draw.circle(self.screen, (255, 255, 255), (int(v.x), int(v.y)), 3)

    def _signals(self, ctrl: Controller):
        cx, cy = Config.WINDOW_WIDTH//2, Config.WINDOW_HEIGHT//2
        L, S = 14, 24
        positions = {
            Direction.NORTH: (cx + 30, cy - 50),
            Direction.SOUTH: (cx - 30, cy + 50),
            Direction.EAST:  (cx + 50, cy + 30),
            Direction.WEST:  (cx - 50, cy - 30),
        }
        for d, (x, y) in positions.items():
            st = ctrl.light_for(d)
            pygame.draw.rect(self.screen, (55, 55, 55), (x - S, y - S, S*2, S*3))
            colors = [Config.RED, Config.YELLOW, Config.GREEN]
            for i, c in enumerate(colors):
                cyy = y - S + i*S
                on = (st.value == (2 - i))
                col = c if on else (c[0]//6, c[1]//6, c[2]//6)
                pygame.draw.circle(self.screen, col, (x, cyy), L//2)

    def _hud(self, sim: Simulation):
        x, y, w, h = 10, 10, 310, 460
        pygame.draw.rect(self.screen, Config.UI_BG, (x-6, y-6, w+12, h+12), border_radius=6)
        self._t(self.f12, "Smart Traffic Control", (x, y), Config.TEXT); y += 28

        left = self._left(sim.ctrl)
        self._t(self.f8, f"Phase: {sim.ctrl.phase.name}", (x, y), Config.TEXT); y += 20
        self._t(self.f8, f"Time left: {left:.1f}s", (x, y), Config.TEXT); y += 26

        qs = sim._queue_split()
        self._t(self.f8, "Pressure (near/far):", (x, y), Config.TEXT); y += 20
        for d in (Direction.NORTH, Direction.SOUTH, Direction.EAST, Direction.WEST):
            near, far = qs[d]; total = near + far
            self._bar((x, y, 230, 12), min(1.0, total/10.0))
            self._t(self.f8, f"{d.name[:1]}: {near}/{far}", (x+240, y-4), Config.TEXT)
            y += 18

        y += 6
        mets = [
            f"Vehicles served: {sim.metrics.vehicles_served}",
            # Show '--' until at least one vehicle counted:
            f"Avg wait: {f'{sim.metrics.avg_wait():.1f}s' if sim.metrics.vehicles_counted > 0 else '--'}",
            f"Violations: {sim.metrics.violations}",
            f"Emergency events: {sim.metrics.emergency_preemptions}",
            f"Ped crossings: {sim.metrics.pedestrian_crossings}",
            f"Phase changes: {sim.metrics.phase_changes}",
        ]
        self._t(self.f8, "Metrics:", (x, y), Config.TEXT); y += 20
        for t in mets: self._t(self.f8, t, (x, y), Config.TEXT); y += 18

        y += 6
        self._t(self.f8, "Controls:", (x, y), Config.TEXT); y += 20
        for t in ("P - Pedestrian request", "E - Spawn emergency", "B - Spawn bus/tram",
                  "R - Reset metrics", "S - Save screenshot", "ESC - Quit & save log"):
            self._t(self.f8, t, (x, y), Config.TEXT); y += 18

        y += 8
        self._t(self.f8, "Status:", (x, y), Config.TEXT); y += 20
        if sim.ctrl.ped_request:
            self._t(self.f8, "🚶 Pedestrian waiting", (x, y), (255, 210, 120)); y += 18
        if sim.ctrl.pending_emerg is not None:
            self._t(self.f8, f"🚨 Emergency: {sim.ctrl.pending_emerg.name}", (x, y), (255, 120, 120)); y += 18
        if sim.ctrl.pending_pt is not None:
            self._t(self.f8, f"🚌 PT priority: {sim.ctrl.pending_pt.name}", (x, y), (255, 200, 120)); y += 18

    def _t(self, font, s, pos, col): self.screen.blit(font.render(s, True, col), pos)
    def _bar(self, rect, frac):
        x, y, w, h = rect
        pygame.draw.rect(self.screen, Config.BAR_BG, (x, y, w, h), border_radius=3)
        pygame.draw.rect(self.screen, Config.BAR, (x, y, int(w*max(0.0, min(frac, 1.0))), h), border_radius=3)

    def _left(self, c: Controller) -> float:
        if c.phase in (TrafficPhase.NS_GREEN, TrafficPhase.EW_GREEN):
            return max(0.0, min(Config.MAX_GREEN, Config.MIN_GREEN + c.adapt_extend) - c.t)
        if c.phase in (TrafficPhase.NS_YELLOW, TrafficPhase.EW_YELLOW):
            return max(0.0, Config.YELLOW_DURATION - c.t)
        if c.phase == TrafficPhase.ALL_RED:
            return max(0.0, Config.ALL_RED_DURATION - c.t)
        if c.phase == TrafficPhase.PED_WALK:
            return max(0.0, Config.PED_WALK_TIME - c.t)
        return 0.0

# =============================================================================
# APP
# =============================================================================

class App:
    def __init__(self):
        pygame.init()
        self.screen = pygame.display.set_mode((Config.WINDOW_WIDTH, Config.WINDOW_HEIGHT))
        pygame.display.set_caption("Smart Traffic (AI Concept Demo)")
        self.clock = pygame.time.Clock()
        self.running = True
        self.sim = Simulation()
        self.r = Renderer(self.screen)

    def run(self):
        print(__doc__)
        while self.running:
            dt = self.clock.tick(Config.FPS) / 1000.0
            self._events()
            self.sim.update(dt)
            self.r.render(self.sim)
        self.sim.save_log()
        pygame.quit()

    def _events(self):
        for e in pygame.event.get():
            if e.type == pygame.QUIT:
                self.running = False
            elif e.type == pygame.KEYDOWN:
                if e.key == pygame.K_ESCAPE: self.running = False
                elif e.key == pygame.K_p:    self.sim.request_ped()
                elif e.key == pygame.K_e:    self.sim.spawn_emergency()
                elif e.key == pygame.K_b:    self.sim.spawn_pt()
                elif e.key == pygame.K_r:    self.sim.reset_metrics()
                elif e.key == pygame.K_s:    self._screenshot()

    def _screenshot(self):
        try:
            ts = time.strftime("%Y%m%d_%H%M%S")
            name = f"traffic_screenshot_{ts}.png"
            pygame.image.save(self.screen, name)
            print(f"Screenshot saved: {name}")
        except Exception as ex:
            print(f"Screenshot error: {ex}")

def main():
    try:
        App().run()
    except Exception as ex:
        print(f"Fatal error: {ex}")
        input("Press Enter to exit...")

if __name__ == "__main__":
    main()
