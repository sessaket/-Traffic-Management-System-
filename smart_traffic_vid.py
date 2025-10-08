#!/usr/bin/env python3
"""
Smart Traffic — emoji legend video renderer (8-minute demo)
- Trams & buses get soft priority; emergency gets immediate preemption
- Pedestrian walk phase with bikes
- Emoji legend overlay + timed captions (repeated over 8 minutes)
- Exports MP4 using imageio (no audio)

Legend (exact colors you asked for):
🚗 blue    = cars
🚌 orange  = buses (soft priority)
🚋 purple  = tram (corridor priority)
🚓 red     = emergency (instant green)
🚶 white   = pedestrians (walk phase)
🚴 green   = bicycles (walk phase)
"""
from __future__ import annotations
import os
import math
import time
import random
import argparse
from typing import List, Dict, Optional, Tuple
import numpy as np

# --- Set headless before importing pygame
def set_headless(no_window: bool):
    if no_window:
        os.environ["SDL_VIDEODRIVER"] = "dummy"
    os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
    os.environ["SDL_VIDEO_ALLOW_HIGH_DPI"] = "1"
    os.environ["SDL_HINT_RENDER_SCALE_QUALITY"] = "1"
    os.environ["SDL_VIDEO_CENTERED"] = "1"


def parse_arguments():
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(description="Smart Traffic video with emoji legend")
    parser.add_argument("--no-window", action="store_true", 
                       help="render without opening a window")
    parser.add_argument("--seconds", type=float, default=480.0, 
                       help="video duration seconds (default 8 min)")
    parser.add_argument("--fps", type=int, default=30, 
                       help="frames per second")
    parser.add_argument("--out", type=str, default="traffic_demo.mp4", 
                       help="output mp4 file")
    parser.add_argument("--seed", type=int, default=11, 
                       help="random seed")
    args, _ = parser.parse_known_args()
    return args


args = parse_arguments()
set_headless(args.no_window)

import pygame
import imageio.v2 as imageio
from enum import Enum
from dataclasses import dataclass


# ----------------------- CONFIG -----------------------
class Config:
    WINDOW_WIDTH = 1100
    WINDOW_HEIGHT = 720
    FPS = args.fps
    
    # Background traffic (moderate)
    SPAWN_RATE = {
        "NORTH": 0.22,
        "SOUTH": 0.22, 
        "EAST": 0.22,
        "WEST": 0.28
    }
    
    # Signal timing
    MIN_GREEN = 3.0
    MAX_GREEN = 16.0
    YELLOW_DURATION = 3.0
    ALL_RED_DURATION = 1.0
    PED_WALK_TIME = 8.0
    PED_MAX_WAIT = 20.0
    
    # Adaptive control
    EXTEND_STEP = 2.0
    EXTEND_CAP = 8.0
    STARVATION_LIMIT = 20.0
    PRESSURE_WEIGHT_NEAR = 1.0
    PRESSURE_WEIGHT_FAR = 0.5
    QUEUE_NEAR = 110.0
    
    # Physics
    CAR_SPEED = 44.0
    BUS_SPEED = 38.0
    TRAM_SPEED = 36.0
    ACCEL = 28.0
    DECEL = 55.0
    MIN_HEADWAY = 34.0
    STOP_DISTANCE = 48.0
    AGGRESSIVE_VIOLATION_PROB = 0.0
    
    # Sizes
    LANE_WIDTH = 40
    INTERSECTION_SIZE = 160
    CAR_W, CAR_L = 20, 30
    BUS_W, BUS_L = 24, 46
    TRAM_W, TRAM_L = 30, 120
    
    # Limits
    MAX_VEHICLES_ON_SCREEN = 80
    MAX_CROSSERS_ON_SCREEN = 30
    
    # Colors (RGB) — match legend text
    BG = (38, 40, 46)
    ROAD = (76, 78, 82)
    LANE = (255, 255, 255)
    STOP_LINE = (255, 215, 90)
    CROSSWALK = (250, 250, 250)
    
    CAR = (120, 170, 255)     # blue
    BUS = (255, 180, 80)      # orange
    TRAM = (190, 150, 255)    # purple
    EMS = (255, 120, 120)     # red family box (with 🚓 icon)
    
    GREEN = (40, 220, 40)
    YELLOW = (255, 230, 40)
    RED = (230, 40, 40)
    
    TEXT = (245, 245, 245)
    UI_BG = (20, 22, 26)
    LEG_BG = (22, 24, 28)
    BAR_BG = (60, 60, 60)
    BAR = (120, 180, 255)
    BTN_BG = (40, 44, 52)
    BTN_HL = (60, 66, 78)
    BTN_OUT = (90, 90, 100)
    RAIL = (220, 220, 225)
    RAIL_TIE = (255, 255, 255)
    
    PED = (255, 255, 255)     # white
    BIKE = (120, 230, 120)    # green
    CAPTION_BG = (0, 0, 0, 160)  # translucent
    
    RANDOM_SEED = args.seed


# -------------------- ENUMS / DATA --------------------
class Direction(Enum):
    NORTH = 0
    EAST = 1
    SOUTH = 2
    WEST = 3


class LightState(Enum):
    RED = 0
    YELLOW = 1
    GREEN = 2


class TrafficPhase(Enum):
    NS_GREEN = 0
    NS_YELLOW = 1
    EW_GREEN = 2
    EW_YELLOW = 3
    ALL_RED = 4
    PED_WALK = 5


class VehicleType(Enum):
    CAR = 0
    EMERGENCY = 1
    BUS = 2
    TRAM = 3


@dataclass
class Vehicle:
    x: float
    y: float
    direction: Direction
    vtype: VehicleType
    lane: int = 0
    speed: float = 0.0
    target_speed: float = 0.0
    counted: bool = False
    violation_logged: bool = False
    turning: bool = False
    turn_progress: float = 0.0


@dataclass
class Walker:
    x: float
    y: float
    axis: str
    sign: int
    speed: float
    is_bike: bool
    progress: float = 0.0


@dataclass
class Metrics:
    vehicles_served: int = 0
    total_wait_time: float = 0.0
    vehicles_counted: int = 0
    violations: int = 0
    emergency_preemptions: int = 0
    ped_crossings: int = 0
    phase_changes: int = 0
    
    def avg_wait(self) -> float:
        return self.total_wait_time / max(1, self.vehicles_counted)


# ------------------ CONTROLLER (signals) --------------
class TrafficController:
    """Manages traffic signal phases and priority logic."""
    
    def __init__(self):
        self.phase = TrafficPhase.NS_GREEN
        self.phase_time = 0.0
        self.adaptive_extension = 0.0
        self.last_green = TrafficPhase.NS_GREEN
        self.ped_request = False
        self.ped_wait_time = 0.0
        self.pending_emergency: Optional[Direction] = None
        self.pending_pt: Optional[str] = None
        self.time_since_ns = 0.0
        self.time_since_ew = 0.0

    def update(self, dt: float, queues: Dict[Direction, Tuple[int, int]],
               emergency_dirs: List[Direction], pt_corridors: List[str]) -> bool:
        """Update controller state and return True if phase changed."""
        self.phase_time += dt
        
        # Track starvation times
        if self.phase not in (TrafficPhase.NS_GREEN, TrafficPhase.NS_YELLOW):
            self.time_since_ns += dt
        else:
            self.time_since_ns = 0.0
            
        if self.phase not in (TrafficPhase.EW_GREEN, TrafficPhase.EW_YELLOW):
            self.time_since_ew += dt
        else:
            self.time_since_ew = 0.0
        
        # Update pedestrian wait time
        if self.ped_request:
            self.ped_wait_time += dt
            
        # Update priority requests
        self.pending_emergency = emergency_dirs[0] if emergency_dirs else None
        self.pending_pt = pt_corridors[0] if pt_corridors else None
        
        # State machine
        if self.phase == TrafficPhase.NS_GREEN:
            return self._handle_green_phase(queues, True)
        elif self.phase == TrafficPhase.EW_GREEN:
            return self._handle_green_phase(queues, False)
        elif self.phase == TrafficPhase.NS_YELLOW:
            return self._transition_if(self.phase_time >= Config.YELLOW_DURATION, 
                                     TrafficPhase.ALL_RED)
        elif self.phase == TrafficPhase.EW_YELLOW:
            return self._transition_if(self.phase_time >= Config.YELLOW_DURATION, 
                                     TrafficPhase.ALL_RED)
        elif self.phase == TrafficPhase.ALL_RED:
            return self._handle_all_red()
        elif self.phase == TrafficPhase.PED_WALK:
            return self._transition_if(self.phase_time >= Config.PED_WALK_TIME, 
                                     self._get_other_green())
        return False

    def _calculate_pressure(self, queues: Dict[Direction, Tuple[int, int]], 
                          is_ns: bool) -> float:
        """Calculate traffic pressure for given corridor."""
        dirs = (Direction.NORTH, Direction.SOUTH) if is_ns else (Direction.EAST, Direction.WEST)
        near_queue = sum(queues[d][0] for d in dirs)
        far_queue = sum(queues[d][1] for d in dirs)
        return near_queue * Config.PRESSURE_WEIGHT_NEAR + far_queue * Config.PRESSURE_WEIGHT_FAR

    def _handle_green_phase(self, queues: Dict[Direction, Tuple[int, int]], 
                          is_ns: bool) -> bool:
        """Handle green phase logic with adaptive timing."""
        min_green, max_green = Config.MIN_GREEN, Config.MAX_GREEN
        
        green_pressure = self._calculate_pressure(queues, is_ns)
        opposite_pressure = self._calculate_pressure(queues, not is_ns)
        
        # Extend green if traffic is heavier in this direction
        if (green_pressure > opposite_pressure and 
            self.adaptive_extension < Config.EXTEND_CAP and 
            self.phase_time < max_green):
            self.adaptive_extension = min(Config.EXTEND_CAP, 
                                        self.adaptive_extension + Config.EXTEND_STEP)
        
        target_green = min(max_green, min_green + self.adaptive_extension)
        
        # Emergency preemption
        if self._should_preempt_for_emergency(is_ns):
            if self.phase_time >= min_green:
                return self._transition_to_yellow(is_ns)
        
        # Transit priority (soft)
        if self._should_handle_transit_priority(is_ns):
            if self.pending_pt == ("NS" if is_ns else "EW"):
                # Extend current green
                if (self.adaptive_extension < Config.EXTEND_CAP and 
                    self.phase_time < max_green):
                    self.adaptive_extension = min(Config.EXTEND_CAP, 
                                                self.adaptive_extension + Config.EXTEND_STEP)
                    target_green = min(max_green, min_green + self.adaptive_extension)
            else:
                # Cut green for opposite direction
                if self.phase_time >= min_green:
                    return self._transition_to_yellow(is_ns)
        
        # Pedestrian priority
        if (self.ped_request and 
            self.ped_wait_time >= Config.PED_MAX_WAIT and 
            self.phase_time >= min_green):
            return self._transition_to_yellow(is_ns)
        
        # Anti-starvation check
        starved_time = self.time_since_ew if is_ns else self.time_since_ns
        is_starved = starved_time > Config.STARVATION_LIMIT
        
        # Normal phase termination conditions
        should_end = (self.phase_time >= target_green or 
                     is_starved or 
                     (opposite_pressure > green_pressure * 1.7 and 
                      self.phase_time >= min_green))
        
        if should_end:
            return self._transition_to_yellow(is_ns)
        
        return False

    def _should_preempt_for_emergency(self, is_ns: bool) -> bool:
        """Check if emergency vehicle requires preemption."""
        if self.pending_emergency is None:
            return False
        emergency_is_ns = self.pending_emergency in (Direction.NORTH, Direction.SOUTH)
        return emergency_is_ns != is_ns

    def _should_handle_transit_priority(self, is_ns: bool) -> bool:
        """Check if transit priority should be applied."""
        return self.pending_pt is not None

    def _handle_all_red(self) -> bool:
        """Handle all-red phase logic."""
        if self.phase_time < Config.ALL_RED_DURATION:
            return False
        
        # Pedestrian phase has priority
        if self.ped_request:
            self.ped_request = False
            self.ped_wait_time = 0.0
            return self._transition_to(TrafficPhase.PED_WALK)
        
        # Emergency preemption
        if self.pending_emergency in (Direction.NORTH, Direction.SOUTH):
            return self._transition_to(TrafficPhase.NS_GREEN)
        if self.pending_emergency in (Direction.EAST, Direction.WEST):
            return self._transition_to(TrafficPhase.EW_GREEN)
        
        # Transit priority
        if self.pending_pt == "NS":
            return self._transition_to(TrafficPhase.NS_GREEN)
        if self.pending_pt == "EW":
            return self._transition_to(TrafficPhase.EW_GREEN)
        
        # Default: alternate to other direction
        return self._transition_to(self._get_other_green())

    def _get_other_green(self) -> TrafficPhase:
        """Get the opposite green phase."""
        return (TrafficPhase.EW_GREEN if self.last_green == TrafficPhase.NS_GREEN 
                else TrafficPhase.NS_GREEN)

    def _transition_to(self, new_phase: TrafficPhase) -> bool:
        """Transition to new phase."""
        if new_phase in (TrafficPhase.NS_GREEN, TrafficPhase.EW_GREEN):
            self.last_green = new_phase
        
        self.phase = new_phase
        self.phase_time = 0.0
        
        # Reset adaptive extension when leaving green phase
        if new_phase not in (TrafficPhase.NS_GREEN, TrafficPhase.EW_GREEN):
            self.adaptive_extension = 0.0
        
        return True

    def _transition_to_yellow(self, is_ns: bool) -> bool:
        """Transition to yellow phase."""
        yellow_phase = TrafficPhase.NS_YELLOW if is_ns else TrafficPhase.EW_YELLOW
        return self._transition_to(yellow_phase)

    def _transition_if(self, condition: bool, new_phase: TrafficPhase) -> bool:
        """Transition if condition is met."""
        return self._transition_to(new_phase) if condition else False

    def request_pedestrian_phase(self):
        """Request pedestrian phase."""
        self.ped_request = True

    def get_light_state(self, direction: Direction) -> LightState:
        """Get light state for given direction."""
        if self.phase in (TrafficPhase.ALL_RED, TrafficPhase.PED_WALK):
            return LightState.RED
        
        if direction in (Direction.NORTH, Direction.SOUTH):
            if self.phase == TrafficPhase.NS_GREEN:
                return LightState.GREEN
            elif self.phase == TrafficPhase.NS_YELLOW:
                return LightState.YELLOW
            else:
                return LightState.RED
        else:
            if self.phase == TrafficPhase.EW_GREEN:
                return LightState.GREEN
            elif self.phase == TrafficPhase.EW_YELLOW:
                return LightState.YELLOW
            else:
                return LightState.RED


# --------------------- SIMULATION ---------------------
class TrafficSimulation:
    """Main simulation class handling all traffic entities."""
    
    def __init__(self):
        random.seed(Config.RANDOM_SEED)
        self.controller = TrafficController()
        self.metrics = Metrics()
        self.vehicles: List[Vehicle] = []
        self.emergencies: List[Vehicle] = []
        self.waiting_pedestrians_ns = 0
        self.waiting_pedestrians_ew = 0
        self.waiting_bikes_ns = 0
        self.waiting_bikes_ew = 0
        self.crossing_walkers: List[Walker] = []
        
        # Intersection geometry
        self.center_x = Config.WINDOW_WIDTH // 2
        self.center_y = Config.WINDOW_HEIGHT // 2
        self.intersection_half = Config.INTERSECTION_SIZE // 2
        
        # Stop line positions
        self.stop_lines = {
            Direction.NORTH: self.center_y + self.intersection_half + Config.STOP_DISTANCE,
            Direction.SOUTH: self.center_y - self.intersection_half - Config.STOP_DISTANCE,
            Direction.EAST: self.center_x - self.intersection_half - Config.STOP_DISTANCE,
            Direction.WEST: self.center_x + self.intersection_half + Config.STOP_DISTANCE,
        }

    def update(self, dt: float, auto_ped_rate: float = 0.01):
        """Update entire simulation."""
        # Automatic pedestrian generation
        if random.random() < auto_ped_rate * dt:
            self.waiting_pedestrians_ns += 1
        if random.random() < auto_ped_rate * dt:
            self.waiting_pedestrians_ew += 1
        
        self._spawn_background_traffic(dt)
        self._update_all_vehicles(dt)
        
        queues = self._calculate_queue_lengths()
        emergency_dirs = self._get_closest_emergency_directions(220.0)
        pt_corridors = self._get_public_transport_corridors(260.0)
        
        phase_changed = self.controller.update(dt, queues, emergency_dirs, pt_corridors)
        if phase_changed:
            self.metrics.phase_changes += 1
            if self.controller.phase == TrafficPhase.PED_WALK:
                self._launch_pedestrian_crossing()
        
        self._update_crossing_walkers(dt)
        self._check_traffic_violations()
        self._remove_off_screen_vehicles()

    def _spawn_background_traffic(self, dt: float):
        """Spawn background traffic according to configured rates."""
        for direction_name, rate in Config.SPAWN_RATE.items():
            if random.random() < rate * dt:
                direction = Direction[direction_name]
                self._spawn_vehicle(direction, VehicleType.CAR)

    def spawn_emergency(self, direction: Optional[Direction] = None):
        """Spawn emergency vehicle."""
        direction = direction or random.choice(list(Direction))
        self._spawn_vehicle(direction, VehicleType.EMERGENCY)
        self.metrics.emergency_preemptions += 1

    def spawn_bus(self, direction: Optional[Direction] = None):
        """Spawn bus."""
        direction = direction or random.choice(list(Direction))
        self._spawn_vehicle(direction, VehicleType.BUS)

    def spawn_tram_wave(self):
        """Spawn trams in both directions."""
        self._spawn_tram(Direction.EAST)
        self._spawn_tram(Direction.WEST)

    def add_waiting_pedestrians(self, count: int = 6):
        """Add waiting pedestrians."""
        count = max(0, count)
        self.waiting_pedestrians_ns += count // 2
        self.waiting_pedestrians_ew += count - count // 2

    def add_waiting_bikes(self, count: int = 4):
        """Add waiting cyclists."""
        count = max(0, count)
        self.waiting_bikes_ns += count // 2
        self.waiting_bikes_ew += count - count // 2

    def request_pedestrian_crossing(self):
        """Request pedestrian crossing phase."""
        self.controller.request_pedestrian_phase()

    def _spawn_vehicle(self, direction: Direction, vehicle_type: VehicleType):
        """Spawn a vehicle in the specified direction."""
        lane = random.randint(0, 1)
        x, y = self._get_spawn_position(direction, lane)
        
        if not self._is_spawn_position_clear(direction, x, y):
            return
        
        # Set target speed based on vehicle type
        speed_map = {
            VehicleType.CAR: Config.CAR_SPEED,
            VehicleType.BUS: Config.BUS_SPEED,
            VehicleType.TRAM: Config.TRAM_SPEED,
            VehicleType.EMERGENCY: Config.CAR_SPEED * 1.25
        }
        target_speed = speed_map[vehicle_type]
        
        vehicle = Vehicle(
            x=x, y=y, direction=direction, vtype=vehicle_type,
            lane=lane, target_speed=target_speed
        )
        
        if vehicle_type == VehicleType.TRAM:
            vehicle.speed = target_speed * 0.9
        
        self.vehicles.append(vehicle)
        if vehicle_type == VehicleType.EMERGENCY:
            self.emergencies.append(vehicle)
        
        # Limit vehicles on screen
        if len(self.vehicles) > Config.MAX_VEHICLES_ON_SCREEN:
            self.vehicles = self.vehicles[-Config.MAX_VEHICLES_ON_SCREEN:]

    def _spawn_tram(self, direction: Direction):
        """Spawn tram at screen edge."""
        y = self.center_y
        x = (-Config.TRAM_L if direction == Direction.EAST 
             else Config.WINDOW_WIDTH + Config.TRAM_L)
        
        vehicle = Vehicle(
            x=x, y=y, direction=direction, vtype=VehicleType.TRAM,
            lane=0, target_speed=Config.TRAM_SPEED
        )
        vehicle.speed = vehicle.target_speed * 0.9
        self.vehicles.append(vehicle)

    def _get_spawn_position(self, direction: Direction, lane: int) -> Tuple[float, float]:
        """Calculate spawn position for vehicle."""
        if direction == Direction.NORTH:
            x = self.center_x + (lane - 0.5) * Config.LANE_WIDTH
            y = Config.WINDOW_HEIGHT + 30
        elif direction == Direction.SOUTH:
            x = self.center_x - (lane - 0.5) * Config.LANE_WIDTH
            y = -30
        elif direction == Direction.EAST:
            x = -30
            y = self.center_y + (lane - 0.5) * Config.LANE_WIDTH
        else:  # WEST
            x = Config.WINDOW_WIDTH + 30
            y = self.center_y - (lane - 0.5) * Config.LANE_WIDTH
        
        return x, y

    def _is_spawn_position_clear(self, direction: Direction, x: float, y: float) -> bool:
        """Check if spawn position is clear of other vehicles."""
        min_distance = max(Config.MIN_HEADWAY * 1.5, Config.CAR_L * 2)
        
        for vehicle in self.vehicles:
            if vehicle.direction != direction:
                continue
            if math.hypot(vehicle.x - x, vehicle.y - y) < min_distance:
                return False
        
        return True

    def _update_all_vehicles(self, dt: float):
        """Update all vehicles."""
        for vehicle in self.vehicles:
            self._update_vehicle(vehicle, dt)

    def _update_vehicle(self, vehicle: Vehicle, dt: float):
        """Update individual vehicle physics and behavior."""
        if vehicle.vtype == VehicleType.TRAM:
            self._update_tram(vehicle, dt)
            return
        
        # Regular vehicle logic
        should_stop = self._should_vehicle_stop(vehicle)
        front_vehicle = self._get_front_vehicle(vehicle)
        
        # Car following behavior
        if front_vehicle:
            gap = max(0.0, self._calculate_gap(vehicle, front_vehicle) - Config.MIN_HEADWAY)
            if gap < 40:
                vehicle.target_speed = min(vehicle.target_speed, max(10.0, gap))
        else:
            # Reset to normal speed when no vehicle ahead
            speed_map = {
                VehicleType.BUS: Config.BUS_SPEED,
                VehicleType.EMERGENCY: Config.CAR_SPEED * 1.25,
                VehicleType.CAR: Config.CAR_SPEED
            }
            vehicle.target_speed = speed_map[vehicle.vtype]
        
        # Signal compliance
        if should_stop and not self._is_past_stop_line(vehicle):
            vehicle.speed = max(0.0, vehicle.speed - Config.DECEL * dt)
            if vehicle.speed < 0.8:
                vehicle.speed = 0.0
                self.metrics.total_wait_time += dt
        else:
            # Accelerate towards target speed
            if vehicle.speed < vehicle.target_speed:
                vehicle.speed = min(vehicle.target_speed, 
                                  vehicle.speed + Config.ACCEL * dt)
        
        # Movement
        if vehicle.lane == 1:
            self._update_turning_vehicle(vehicle, dt)
        else:
            self._move_vehicle_linear(vehicle, dt)
        
        # Count vehicles passing through intersection
        if self._is_in_intersection(vehicle) and not vehicle.counted:
            vehicle.counted = True
            self.metrics.vehicles_served += 1
            self.metrics.vehicles_counted += 1

    def _update_tram(self, vehicle: Vehicle, dt: float):
        """Special update logic for trams."""
        light_state = self.controller.get_light_state(vehicle.direction)
        distance_to_stop = self._calculate_distance_to_stop_line(vehicle)
        stopping_distance = (vehicle.speed ** 2) / (2 * Config.DECEL) + 20.0
        
        if light_state == LightState.GREEN or self._is_past_stop_line(vehicle):
            if vehicle.speed < vehicle.target_speed:
                vehicle.speed = min(vehicle.target_speed, 
                                  vehicle.speed + Config.ACCEL * dt)
        else:
            if distance_to_stop <= stopping_distance:
                vehicle.speed = max(0.0, vehicle.speed - Config.DECEL * dt)
            else:
                if vehicle.speed < vehicle.target_speed:
                    vehicle.speed = min(vehicle.target_speed, 
                                      vehicle.speed + Config.ACCEL * dt)
        
        self._move_vehicle_linear(vehicle, dt)
        
        if self._is_in_intersection(vehicle) and not vehicle.counted:
            vehicle.counted = True
            self.metrics.vehicles_served += 1
            self.metrics.vehicles_counted += 1

    def _move_vehicle_linear(self, vehicle: Vehicle, dt: float):
        """Move vehicle in straight line."""
        distance = vehicle.speed * dt
        
        if vehicle.direction == Direction.NORTH:
            vehicle.y -= distance
        elif vehicle.direction == Direction.SOUTH:
            vehicle.y += distance
        elif vehicle.direction == Direction.EAST:
            vehicle.x += distance
        else:  # WEST
            vehicle.x -= distance

    def _update_turning_vehicle(self, vehicle: Vehicle, dt: float):
        """Update vehicle making a right turn."""
        if not vehicle.turning:
            if self._is_past_stop_line(vehicle):
                vehicle.turning = True
        
        if not vehicle.turning:
            self._move_vehicle_linear(vehicle, dt)
            return
        
        # Turn logic
        radius = self.intersection_half * 0.9
        arc_length = vehicle.speed * dt
        total_arc = math.pi * radius / 2
        
        vehicle.turn_progress = min(1.0, vehicle.turn_progress + arc_length / (total_arc + 1e-6))
        
        # Calculate turn center and angle based on entry direction
        turn_configs = {
            Direction.NORTH: {
                'center': (self.center_x - self.intersection_half, 
                          self.center_y + self.intersection_half),
                'start_angle': -math.pi / 2,
                'new_direction': Direction.WEST
            },
            Direction.SOUTH: {
                'center': (self.center_x + self.intersection_half, 
                          self.center_y - self.intersection_half),
                'start_angle': math.pi / 2,
                'new_direction': Direction.EAST
            },
            Direction.EAST: {
                'center': (self.center_x + self.intersection_half, 
                          self.center_y + self.intersection_half),
                'start_angle': math.pi,
                'new_direction': Direction.NORTH
            },
            Direction.WEST: {
                'center': (self.center_x - self.intersection_half, 
                          self.center_y - self.intersection_half),
                'start_angle': 0.0,
                'new_direction': Direction.SOUTH
            }
        }
        
        config = turn_configs[vehicle.direction]
        center = config['center']
        angle = config['start_angle'] + vehicle.turn_progress * (math.pi / 2)
        
        vehicle.x = center[0] + radius * math.cos(angle)
        vehicle.y = center[1] + radius * math.sin(angle)
        
        if vehicle.turn_progress >= 1.0:
            vehicle.direction = config['new_direction']
            vehicle.turning = False

    def _get_front_vehicle(self, vehicle: Vehicle) -> Optional[Vehicle]:
        """Find the vehicle directly ahead in same lane."""
        best_vehicle = None
        best_gap = float("inf")
        
        for other in self.vehicles:
            if (other is vehicle or 
                other.vtype == VehicleType.TRAM or
                other.direction != vehicle.direction or
                other.lane != vehicle.lane):
                continue
            
            # Calculate gap based on direction
            if vehicle.direction == Direction.NORTH and other.y < vehicle.y:
                gap = vehicle.y - other.y
            elif vehicle.direction == Direction.SOUTH and other.y > vehicle.y:
                gap = other.y - vehicle.y
            elif vehicle.direction == Direction.EAST and other.x > vehicle.x:
                gap = other.x - vehicle.x
            elif vehicle.direction == Direction.WEST and other.x < vehicle.x:
                gap = vehicle.x - other.x
            else:
                continue
            
            if gap < best_gap:
                best_gap = gap
                best_vehicle = other
        
        return best_vehicle

    def _calculate_gap(self, follower: Vehicle, leader: Vehicle) -> float:
        """Calculate gap between two vehicles."""
        if follower.direction in (Direction.NORTH, Direction.SOUTH):
            return abs(follower.y - leader.y) - Config.CAR_L
        return abs(follower.x - leader.x) - Config.CAR_L

    def _should_vehicle_stop(self, vehicle: Vehicle) -> bool:
        """Determine if vehicle should stop at intersection."""
        if vehicle.vtype == VehicleType.EMERGENCY:
            return False
        
        if vehicle.vtype == VehicleType.TRAM:
            return self.controller.get_light_state(vehicle.direction) != LightState.GREEN
        
        light_state = self.controller.get_light_state(vehicle.direction)
        
        if light_state == LightState.RED:
            return True
        
        if light_state == LightState.YELLOW:
            distance_to_stop = self._calculate_distance_to_stop_line(vehicle)
            stopping_distance = (vehicle.speed ** 2) / (2 * Config.DECEL) + 6.0
            return distance_to_stop > stopping_distance
        
        return False

    def _calculate_distance_to_stop_line(self, vehicle: Vehicle) -> float:
        """Calculate distance to stop line."""
        if vehicle.direction == Direction.NORTH:
            return vehicle.y - self.stop_lines[Direction.NORTH]
        elif vehicle.direction == Direction.SOUTH:
            return self.stop_lines[Direction.SOUTH] - vehicle.y
        elif vehicle.direction == Direction.EAST:
            return self.stop_lines[Direction.EAST] - vehicle.x
        else:  # WEST
            return vehicle.x - self.stop_lines[Direction.WEST]

    def _is_past_stop_line(self, vehicle: Vehicle) -> bool:
        """Check if vehicle has passed the stop line."""
        return self._calculate_distance_to_stop_line(vehicle) <= 0.0

    def _is_in_intersection(self, vehicle: Vehicle) -> bool:
        """Check if vehicle is in intersection box."""
        return (self.center_x - self.intersection_half <= vehicle.x <= 
                self.center_x + self.intersection_half and
                self.center_y - self.intersection_half <= vehicle.y <= 
                self.center_y + self.intersection_half)

    def _calculate_queue_lengths(self) -> Dict[Direction, Tuple[int, int]]:
        """Calculate queue lengths (near, far) for each direction."""
        queues = {direction: [0, 0] for direction in Direction}
        
        for vehicle in self.vehicles:
            if vehicle.vtype == VehicleType.TRAM:
                continue
            
            if vehicle.speed < 6.0 and not self._is_past_stop_line(vehicle):
                distance = self._calculate_distance_to_stop_line(vehicle)
                queue_index = 0 if distance < Config.QUEUE_NEAR else 1
                queues[vehicle.direction][queue_index] += 1
        
        return {d: (queues[d][0], queues[d][1]) for d in Direction}

    def _get_closest_emergency_directions(self, max_distance: float) -> List[Direction]:
        """Get directions of closest emergency vehicles."""
        closest_emergency = None
        closest_distance = float('inf')
        
        for vehicle in self.emergencies:
            distance = math.hypot(vehicle.x - self.center_x, vehicle.y - self.center_y)
            if distance <= max_distance and distance < closest_distance:
                closest_distance = distance
                closest_emergency = vehicle.direction
        
        return [closest_emergency] if closest_emergency else []

    def _get_public_transport_corridors(self, max_distance: float) -> List[str]:
        """Get corridors with approaching public transport."""
        ns_priority = False
        ew_priority = False
        
        for vehicle in self.vehicles:
            if vehicle.vtype not in (VehicleType.BUS, VehicleType.TRAM):
                continue
            
            distance = math.hypot(vehicle.x - self.center_x, vehicle.y - self.center_y)
            if distance > max_distance:
                continue
            
            if vehicle.vtype == VehicleType.TRAM:
                ew_priority = True
            else:  # BUS
                if vehicle.direction in (Direction.NORTH, Direction.SOUTH):
                    ns_priority = True
                else:
                    ew_priority = True
        
        corridors = []
        if ns_priority:
            corridors.append("NS")
        if ew_priority:
            corridors.append("EW")
        
        return corridors

    def _launch_pedestrian_crossing(self):
        """Launch pedestrians and cyclists during walk phase."""
        # Launch pedestrians
        ns_peds = max(0, min(self.waiting_pedestrians_ns, 8))
        ew_peds = max(0, min(self.waiting_pedestrians_ew, 8))
        
        self.waiting_pedestrians_ns = max(0, self.waiting_pedestrians_ns - ns_peds)
        self.waiting_pedestrians_ew = max(0, self.waiting_pedestrians_ew - ew_peds)
        
        # NS pedestrians cross EW
        for _ in range(ns_peds):
            sign = 1 if random.random() < 0.5 else -1
            walker = Walker(
                x=self.center_x - self.intersection_half,
                y=self.center_y + sign * self.intersection_half,
                axis='EW',
                sign=sign,
                speed=45.0,
                is_bike=False
            )
            self.crossing_walkers.append(walker)
        
        # EW pedestrians cross NS
        for _ in range(ew_peds):
            sign = 1 if random.random() < 0.5 else -1
            walker = Walker(
                x=self.center_x + sign * self.intersection_half,
                y=self.center_y - self.intersection_half,
                axis='NS',
                sign=sign,
                speed=45.0,
                is_bike=False
            )
            self.crossing_walkers.append(walker)
        
        # Launch cyclists
        ns_bikes = max(0, min(self.waiting_bikes_ns, 6))
        ew_bikes = max(0, min(self.waiting_bikes_ew, 6))
        
        self.waiting_bikes_ns = max(0, self.waiting_bikes_ns - ns_bikes)
        self.waiting_bikes_ew = max(0, self.waiting_bikes_ew - ew_bikes)
        
        # NS cyclists cross EW
        for _ in range(ns_bikes):
            sign = 1 if random.random() < 0.5 else -1
            walker = Walker(
                x=self.center_x - self.intersection_half,
                y=self.center_y + sign * self.intersection_half,
                axis='EW',
                sign=sign,
                speed=70.0,
                is_bike=True
            )
            self.crossing_walkers.append(walker)
        
        # EW cyclists cross NS
        for _ in range(ew_bikes):
            sign = 1 if random.random() < 0.5 else -1
            walker = Walker(
                x=self.center_x + sign * self.intersection_half,
                y=self.center_y - self.intersection_half,
                axis='NS',
                sign=sign,
                speed=70.0,
                is_bike=True
            )
            self.crossing_walkers.append(walker)

    def _update_crossing_walkers(self, dt: float):
        """Update pedestrians and cyclists crossing."""
        remaining_walkers = []
        
        for walker in self.crossing_walkers:
            if self.controller.phase == TrafficPhase.PED_WALK:
                distance = walker.speed * dt
                crossing_distance = Config.INTERSECTION_SIZE
                walker.progress = min(1.0, walker.progress + distance / crossing_distance)
                
                if walker.axis == 'EW':
                    walker.x = (self.center_x - self.intersection_half + 
                              walker.progress * Config.INTERSECTION_SIZE)
                    walker.y = self.center_y + walker.sign * self.intersection_half
                else:  # NS
                    walker.y = (self.center_y - self.intersection_half + 
                              walker.progress * Config.INTERSECTION_SIZE)
                    walker.x = self.center_x + walker.sign * self.intersection_half
            
            if walker.progress < 1.0:
                remaining_walkers.append(walker)
            else:
                self.metrics.ped_crossings += 1
        
        self.crossing_walkers = remaining_walkers[:Config.MAX_CROSSERS_ON_SCREEN]

    def _check_traffic_violations(self):
        """Check for red light violations."""
        for vehicle in self.vehicles:
            if (vehicle.vtype != VehicleType.CAR or 
                vehicle.violation_logged):
                continue
            
            if (self._is_past_stop_line(vehicle) and 
                self.controller.get_light_state(vehicle.direction) == LightState.RED):
                if random.random() < Config.AGGRESSIVE_VIOLATION_PROB:
                    vehicle.violation_logged = True
                    self.metrics.violations += 1

    def _remove_off_screen_vehicles(self):
        """Remove vehicles that have left the screen."""
        margin = 80
        vehicles_to_remove = []
        
        for vehicle in self.vehicles:
            if (vehicle.x < -margin or 
                vehicle.x > Config.WINDOW_WIDTH + margin or
                vehicle.y < -margin or 
                vehicle.y > Config.WINDOW_HEIGHT + margin):
                vehicles_to_remove.append(vehicle)
        
        for vehicle in vehicles_to_remove:
            self.vehicles.remove(vehicle)
            if vehicle in self.emergencies:
                self.emergencies.remove(vehicle)


# ---------------------- RENDERER ----------------------
class TrafficRenderer:
    """Handles all rendering operations."""
    
    def __init__(self, screen: pygame.Surface):
        self.screen = screen
        pygame.font.init()
        
        # Try to load emoji-compatible fonts
        font_preferences = [
            "Segoe UI Emoji",
            "Noto Color Emoji", 
            "Arial Unicode MS",
            "Segoe UI Symbol"
        ]
        
        self.font_main = self._load_preferred_font(font_preferences, 20)
        self.font_small = self._load_preferred_font(font_preferences, 16)

    def _load_preferred_font(self, font_names: List[str], size: int):
        """Load font from preference list."""
        for name in font_names:
            try:
                return pygame.font.SysFont(name, size)
            except Exception:
                continue
        return pygame.font.Font(None, size)

    def draw_frame(self, simulation: TrafficSimulation, caption_text: str = ""):
        """Draw complete frame."""
        self.screen.fill(Config.BG)
        self._draw_road_infrastructure(simulation)
        self._draw_traffic_signals(simulation.controller)
        self._draw_vehicles(simulation.vehicles)
        self._draw_crossing_walkers(simulation.crossing_walkers)
        self._draw_legend()
        
        if caption_text:
            self._draw_caption(caption_text)
        
        pygame.display.flip()

    def _draw_road_infrastructure(self, simulation: TrafficSimulation):
        """Draw roads, lanes, stop lines, and crosswalks."""
        cx, cy = simulation.center_x, simulation.center_y
        half = simulation.intersection_half
        
        # Main roads
        pygame.draw.rect(self.screen, Config.ROAD, 
                        (cx - Config.LANE_WIDTH, 0, 
                         Config.LANE_WIDTH * 2, Config.WINDOW_HEIGHT))
        pygame.draw.rect(self.screen, Config.ROAD, 
                        (0, cy - Config.LANE_WIDTH, 
                         Config.WINDOW_WIDTH, Config.LANE_WIDTH * 2))
        
        # Intersection
        pygame.draw.rect(self.screen, Config.ROAD, 
                        (cx - half, cy - half, 
                         Config.INTERSECTION_SIZE, Config.INTERSECTION_SIZE))
        
        # Lane markings (dashed lines)
        self._draw_dashed_lane_markings(cx, cy, half)
        
        # Stop lines
        self._draw_stop_lines(simulation.stop_lines, cx, cy)
        
        # Crosswalks
        self._draw_crosswalks(cx, cy, half)
        
        # Tram rails
        self._draw_tram_rails(cx, cy, half)

    def _draw_dashed_lane_markings(self, cx: int, cy: int, half: int):
        """Draw dashed lane markings."""
        dash_length, gap_length = 10, 10
        
        # Vertical lane markings
        for y in range(0, cy - half, dash_length + gap_length):
            pygame.draw.rect(self.screen, Config.LANE, (cx - 1, y, 2, dash_length))
        for y in range(cy + half, Config.WINDOW_HEIGHT, dash_length + gap_length):
            pygame.draw.rect(self.screen, Config.LANE, (cx - 1, y, 2, dash_length))
        
        # Horizontal lane markings
        for x in range(0, cx - half, dash_length + gap_length):
            pygame.draw.rect(self.screen, Config.LANE, (x, cy - 1, dash_length, 2))
        for x in range(cx + half, Config.WINDOW_WIDTH, dash_length + gap_length):
            pygame.draw.rect(self.screen, Config.LANE, (x, cy - 1, dash_length, 2))

    def _draw_stop_lines(self, stop_lines: Dict[Direction, float], cx: int, cy: int):
        """Draw stop lines at intersection approaches."""
        for direction, position in stop_lines.items():
            if direction in (Direction.NORTH, Direction.SOUTH):
                pygame.draw.rect(self.screen, Config.STOP_LINE, 
                               (cx - Config.LANE_WIDTH, int(position), 
                                Config.LANE_WIDTH * 2, 3))
            else:
                pygame.draw.rect(self.screen, Config.STOP_LINE, 
                               (int(position), cy - Config.LANE_WIDTH, 
                                3, Config.LANE_WIDTH * 2))

    def _draw_crosswalks(self, cx: int, cy: int, half: int):
        """Draw pedestrian crosswalks."""
        crosswalk_stripe_width = 8
        
        # North-South crosswalks
        for i in (-1, 1):
            y = cy + i * half
            for x in range(cx - half, cx + half, crosswalk_stripe_width * 2):
                pygame.draw.rect(self.screen, Config.CROSSWALK, 
                               (x, y - crosswalk_stripe_width // 2, 
                                crosswalk_stripe_width, crosswalk_stripe_width))
        
        # East-West crosswalks
        for i in (-1, 1):
            x = cx + i * half
            for y in range(cy - half, cy + half, crosswalk_stripe_width * 2):
                pygame.draw.rect(self.screen, Config.CROSSWALK, 
                               (x - crosswalk_stripe_width // 2, y, 
                                crosswalk_stripe_width, crosswalk_stripe_width))

    def _draw_tram_rails(self, cx: int, cy: int, half: int):
        """Draw tram railway tracks."""
        rail_y = cy
        
        # Rails
        pygame.draw.rect(self.screen, Config.RAIL, (0, rail_y - 6, Config.WINDOW_WIDTH, 4))
        pygame.draw.rect(self.screen, Config.RAIL, (0, rail_y + 6, Config.WINDOW_WIDTH, 4))
        
        # Railway ties
        for x in range(cx - half - 60, cx + half + 60, 24):
            pygame.draw.rect(self.screen, Config.RAIL_TIE, (x, rail_y - 10, 4, 20))

    def _draw_vehicles(self, vehicles: List[Vehicle]):
        """Draw all vehicles with appropriate colors and emojis."""
        for vehicle in vehicles:
            # Vehicle properties based on type
            if vehicle.vtype == VehicleType.EMERGENCY:
                color, width, height, emoji = Config.EMS, Config.CAR_W, Config.CAR_L, "🚓"
            elif vehicle.vtype == VehicleType.BUS:
                color, width, height, emoji = Config.BUS, Config.BUS_W, Config.BUS_L, "🚌"
            elif vehicle.vtype == VehicleType.TRAM:
                color, emoji = Config.TRAM, "🚋"
                if vehicle.direction in (Direction.EAST, Direction.WEST):
                    width, height = Config.TRAM_L, Config.TRAM_W
                else:
                    width, height = Config.TRAM_W, Config.TRAM_L
            else:  # CAR
                color, width, height, emoji = Config.CAR, Config.CAR_W, Config.CAR_L, "🚗"
            
            # Draw vehicle body
            vehicle_rect = pygame.Rect(
                int(vehicle.x - width // 2),
                int(vehicle.y - height // 2),
                int(width),
                int(height)
            )
            border_radius = 4 if vehicle.vtype == VehicleType.TRAM else 3
            pygame.draw.rect(self.screen, color, vehicle_rect, border_radius=border_radius)
            
            # Draw emoji
            emoji_surface = self.font_small.render(emoji, True, (10, 10, 10))
            self.screen.blit(emoji_surface, (vehicle_rect.x + 2, vehicle_rect.y + 2))

    def _draw_crossing_walkers(self, walkers: List[Walker]):
        """Draw pedestrians and cyclists crossing."""
        for walker in walkers:
            emoji = "🚴" if walker.is_bike else "🚶"
            color = Config.BIKE if walker.is_bike else Config.PED
            radius = 6 if walker.is_bike else 5
            
            # Draw background circle
            pygame.draw.circle(self.screen, color, 
                             (int(walker.x), int(walker.y)), radius)
            
            # Draw emoji
            emoji_surface = self.font_small.render(emoji, True, (20, 20, 20))
            self.screen.blit(emoji_surface, 
                           (int(walker.x) - 6, int(walker.y) - 16))

    def _draw_traffic_signals(self, controller: TrafficController):
        """Draw traffic light signals."""
        cx, cy = Config.WINDOW_WIDTH // 2, Config.WINDOW_HEIGHT // 2
        light_size, signal_box_size = 14, 24
        
        # Signal positions around intersection
        signal_positions = {
            Direction.NORTH: (cx + 30, cy - 50),
            Direction.SOUTH: (cx - 30, cy + 50),
            Direction.EAST: (cx + 50, cy + 30),
            Direction.WEST: (cx - 50, cy - 30)
        }
        
        for direction, (x, y) in signal_positions.items():
            # Signal box
            pygame.draw.rect(self.screen, (55, 55, 55), 
                           (x - signal_box_size, y - signal_box_size, 
                            signal_box_size * 2, signal_box_size * 3))
            
            # Light states
            light_state = controller.get_light_state(direction)
            light_colors = [Config.RED, Config.YELLOW, Config.GREEN]
            
            for i, base_color in enumerate(light_colors):
                light_y = y - signal_box_size + i * signal_box_size
                is_active = (light_state.value == i)
                
                if is_active:
                    color = base_color
                else:
                    # Dim inactive lights
                    color = (base_color[0] // 6, base_color[1] // 6, base_color[2] // 6)
                
                pygame.draw.circle(self.screen, color, (x, light_y), light_size // 2)

    def _draw_legend(self):
        """Draw the emoji legend box."""
        padding = 8
        legend_box = pygame.Rect(10, 10, 420, 180)
        
        # Semi-transparent background
        legend_surface = pygame.Surface((legend_box.w, legend_box.h), pygame.SRCALPHA)
        legend_surface.fill((Config.LEG_BG[0], Config.LEG_BG[1], Config.LEG_BG[2], 220))
        self.screen.blit(legend_surface, (legend_box.x, legend_box.y))
        
        # Title
        self._render_text(self.font_main, "Smart Traffic (Emoji Legend)", 
                         (legend_box.x + padding, legend_box.y + padding), Config.TEXT)
        
        # Legend entries
        y_pos = legend_box.y + padding + 26
        legend_entries = [
            ("🚗 blue car", Config.CAR, "cars"),
            ("🚌 orange bus", Config.BUS, "public transport (soft priority)"),
            ("🚋 purple tram", Config.TRAM, "corridor priority"),
            ("🚓 red emergency", Config.EMS, "instant green preemption"),
            ("🚶 white pedestrian", Config.PED, "walk phase"),
            ("🚴 green bicycle", Config.BIKE, "walk phase"),
        ]
        
        for label, color, description in legend_entries:
            # Color indicator
            pygame.draw.rect(self.screen, color, 
                           (legend_box.x + padding, y_pos + 4, 18, 10))
            
            # Text
            self._render_text(self.font_small, f"{label} — {description}", 
                            (legend_box.x + padding + 26, y_pos), Config.TEXT)
            y_pos += 22
        
        # Light meanings
        self._render_text(self.font_small, 
                         "🚦 Lights:  🔴 stop   🟡 prepare   🟢 go", 
                         (legend_box.x + padding, y_pos), Config.TEXT)

    def _draw_caption(self, text: str):
        """Draw caption text at bottom of screen."""
        if not text:
            return
        
        margin = 10
        caption_height = 46
        screen_width, screen_height = Config.WINDOW_WIDTH, Config.WINDOW_HEIGHT
        
        # Semi-transparent background
        caption_surface = pygame.Surface((screen_width, caption_height), pygame.SRCALPHA)
        caption_surface.fill(Config.CAPTION_BG)
        self.screen.blit(caption_surface, (0, screen_height - caption_height - margin))
        
        # Caption text
        self._render_text(self.font_main, text, 
                         (16, screen_height - caption_height - margin + 12), 
                         (255, 255, 255))

    def _render_text(self, font, text: str, position: Tuple[int, int], color: Tuple[int, int, int]):
        """Render text at specified position."""
        text_surface = font.render(text, True, color)
        self.screen.blit(text_surface, position)


# ------------------------- TIMELINE -------------------
def build_demonstration_timeline(total_seconds: float) -> List[Tuple[float, str, str]]:
    """Build repeating demonstration timeline for the video."""
    events = []
    current_time = 1.0
    
    while current_time < total_seconds - 4.0:
        # Tram priority demonstration
        events.append((current_time, "Tram priority demo 🚋 on E–W corridor", "tram"))
        current_time += 20.0
        
        # Pedestrian and bicycle crossing
        events.append((current_time, 
                      "Ped & bike request 🚶🚴 — scheduling WALK phase", "peds"))
        current_time += 15.0
        
        # Emergency preemption
        events.append((current_time, 
                      "Emergency vehicle 🚓 — preempting to give instant green", "ems"))
        current_time += 18.0
        
        # Bus soft priority
        events.append((current_time, 
                      "Bus approaching 🚌 — adaptive green (soft priority)", "bus"))
        current_time += 15.0
        
        # Second tram wave
        events.append((current_time, "Another tram wave 🚋 to show throughput", "tram"))
        current_time += 12.0
        
        # More pedestrians
        events.append((current_time, 
                      "More pedestrians & bikes 🚶🚴 — safe WALK", "peds"))
        current_time += 20.0
        
        # System summary
        events.append((current_time, 
                      "System balancing efficiency & safety ✅", "note"))
        current_time += 10.0
    
    # Final summary
    events.append((total_seconds - 5.0, 
                  "Summary: fewer stops, safer crossings, priority when needed ✅", 
                  "note"))
    
    events.sort(key=lambda x: x[0])
    return events


# ------------------------- MAIN APP -------------------
def execute_demonstration_action(simulation: TrafficSimulation, action_type: str):
    """Execute demonstration action based on timeline event."""
    if action_type == "tram":
        simulation.spawn_tram_wave()
    elif action_type == "peds":
        simulation.add_waiting_pedestrians(8)
        simulation.add_waiting_bikes(3)
        simulation.request_pedestrian_crossing()
    elif action_type == "ems":
        # Vary direction to test different scenarios
        simulation.spawn_emergency(random.choice(list(Direction)))
    elif action_type == "bus":
        simulation.spawn_bus(random.choice(list(Direction)))
    # "note" type just displays caption without action


def main():
    """Main application entry point."""
    random.seed(Config.RANDOM_SEED)
    pygame.init()
    
    # Setup display
    display_flags = 0 if args.no_window else (pygame.SCALED | pygame.DOUBLEBUF)
    screen = pygame.display.set_mode((Config.WINDOW_WIDTH, Config.WINDOW_HEIGHT), 
                                   display_flags)
    pygame.display.set_caption("Smart Traffic — emoji video render (8 min)")
    
    clock = pygame.time.Clock()
    simulation = TrafficSimulation()
    renderer = TrafficRenderer(screen)
    
    # Build demonstration timeline
    timeline = build_demonstration_timeline(args.seconds)
    next_event_index = 0
    active_caption = ""
    caption_timer = 0.0
    caption_duration = 4.0
    
    # Video export setup
    fixed_dt = 1.0 / Config.FPS
    total_frames = int(args.seconds * Config.FPS)
    video_writer = imageio.get_writer(args.out, fps=Config.FPS, quality=8)
    
    try:
        for frame_index in range(total_frames):
            current_time = frame_index / Config.FPS
            
            # Process timeline events
            while (next_event_index < len(timeline) and 
                   current_time >= timeline[next_event_index][0]):
                _, caption_text, action_type = timeline[next_event_index]
                active_caption = caption_text
                caption_timer = caption_duration
                execute_demonstration_action(simulation, action_type)
                next_event_index += 1
            
            # Update caption timer
            if caption_timer > 0.0:
                caption_timer -= fixed_dt
                if caption_timer <= 0.0:
                    active_caption = ""
            
            # Update simulation and render
            simulation.update(fixed_dt)
            renderer.draw_frame(simulation, active_caption)
            
            # Capture frame for video
            frame_array = pygame.surfarray.array3d(screen)  # (width, height, 3)
            frame_array = np.transpose(frame_array, (1, 0, 2))  # -> (height, width, 3)
            video_writer.append_data(frame_array)
            
            # Handle window events if visible
            if not args.no_window:
                for event in pygame.event.get():
                    if event.type == pygame.QUIT:
                        raise KeyboardInterrupt
                clock.tick(Config.FPS)
    
    except KeyboardInterrupt:
        print("Rendering interrupted, finalizing video...")
    
    finally:
        video_writer.close()
        pygame.quit()
        print(f"Video saved: {args.out}")


if __name__ == "__main__":
    main()