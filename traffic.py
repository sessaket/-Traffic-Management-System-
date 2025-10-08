#!/usr/bin/env python3
"""
SMART TRAFFIC MANAGEMENT SYSTEM SIMULATION
==========================================

CONTROLS:
- P: Toggle pedestrian crossing request
- E: Spawn emergency vehicle from random direction
- R: Reset all metrics
- S: Save screenshot (optional feature)
- ESC: Quit and save CSV log

FEATURES DEMONSTRATED:
1. Adaptive timing: Green light duration adjusts based on queue lengths
2. Emergency priority: Ambulance/police get immediate priority
3. Pedestrian safety: Exclusive pedestrian phases with no vehicle conflicts
4. Violation detection: Cars running red lights are logged
5. Metrics dashboard: Live statistics display

The system uses a 4-way intersection with 2 lanes per direction (straight + right turn).
Traffic is generated randomly with configurable rates per direction.
All events are logged to console and saved to 'run_log.csv' on exit.
"""

import pygame
import random
import math
import time
import csv
from enum import Enum
from dataclasses import dataclass
from typing import List, Dict
import sys

# =============================================================================
# CONFIGURATION
# =============================================================================

class Config:
    # Display settings
    WINDOW_WIDTH = 1200
    WINDOW_HEIGHT = 800
    FPS = 60
    
    # Traffic generation (vehicles per second per direction)
    SPAWN_RATE_NORTH = 0.3
    SPAWN_RATE_SOUTH = 0.25
    SPAWN_RATE_EAST = 0.2
    SPAWN_RATE_WEST = 0.35
    
    # Emergency vehicle spawn rate (very low)
    EMERGENCY_SPAWN_RATE = 0.01
    
    # Traffic light timing (seconds)
    MIN_GREEN = 5.0
    MAX_GREEN = 30.0
    YELLOW_DURATION = 3.0
    ALL_RED_DURATION = 1.0
    PEDESTRIAN_WALK_TIME = 8.0
    
    # Vehicle physics
    VEHICLE_SPEED = 30  # pixels/second
    VEHICLE_ACCEL = 20  # pixels/second²
    VEHICLE_DECEL = 40  # pixels/second²
    STOP_DISTANCE = 50  # pixels before stop line
    
    # Dimensions
    LANE_WIDTH = 40
    VEHICLE_LENGTH = 30
    VEHICLE_WIDTH = 20
    INTERSECTION_SIZE = 160
    
    # Colors
    COLOR_BACKGROUND = (50, 50, 50)
    COLOR_ROAD = (80, 80, 80)
    COLOR_LANE_MARKER = (255, 255, 255)
    COLOR_STOP_LINE = (255, 255, 0)
    COLOR_CROSSWALK = (255, 255, 255)
    COLOR_VEHICLE = (100, 150, 200)
    COLOR_EMERGENCY = (255, 100, 100)
    COLOR_PEDESTRIAN = (200, 100, 200)
    COLOR_GREEN = (0, 255, 0)
    COLOR_YELLOW = (255, 255, 0)
    COLOR_RED = (255, 0, 0)
    COLOR_TEXT = (255, 255, 255)
    COLOR_UI_BG = (30, 30, 30)
    
    # Random seed for reproducible behavior
    RANDOM_SEED = 12345
    
    # Violation probability (aggressive drivers)
    VIOLATION_PROBABILITY = 0.02

# =============================================================================
# ENUMS AND DATA STRUCTURES
# =============================================================================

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
    NS_GREEN = 0      # North-South green
    NS_YELLOW = 1     # North-South yellow
    EW_GREEN = 2      # East-West green  
    EW_YELLOW = 3     # East-West yellow
    ALL_RED = 4       # All red safety phase
    PED_WALK = 5      # Pedestrian walk phase

class VehicleType(Enum):
    NORMAL = 0
    EMERGENCY = 1

@dataclass
class Vehicle:
    x: float
    y: float
    direction: Direction
    vehicle_type: VehicleType
    speed: float = 0.0
    target_speed: float = Config.VEHICLE_SPEED
    lane: int = 0  # 0=straight, 1=right turn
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
    
    def get_avg_wait_time(self) -> float:
        return self.total_wait_time / max(1, self.vehicles_counted)

# =============================================================================
# TRAFFIC LIGHT CONTROLLER
# =============================================================================

class TrafficLightController:
    def __init__(self):
        self.current_phase = TrafficPhase.NS_GREEN
        self.phase_timer = 0.0
        self.pedestrian_request = False
        self.emergency_request = None
        self.adaptive_extension = 0.0
        self._last_green_phase = TrafficPhase.NS_GREEN
        
    def update(self, dt: float, queue_lengths: Dict, emergency_vehicles: List[Vehicle]) -> bool:
        self.phase_timer += dt
        phase_changed = False
        
        self._check_emergency_requests(emergency_vehicles)
        
        if self.current_phase == TrafficPhase.NS_GREEN:
            phase_changed = self._handle_ns_green(queue_lengths)
        elif self.current_phase == TrafficPhase.NS_YELLOW:
            phase_changed = self._handle_yellow(TrafficPhase.ALL_RED)
        elif self.current_phase == TrafficPhase.EW_GREEN:
            phase_changed = self._handle_ew_green(queue_lengths)
        elif self.current_phase == TrafficPhase.EW_YELLOW:
            phase_changed = self._handle_yellow(TrafficPhase.ALL_RED)
        elif self.current_phase == TrafficPhase.ALL_RED:
            phase_changed = self._handle_all_red()
        elif self.current_phase == TrafficPhase.PED_WALK:
            phase_changed = self._handle_pedestrian_walk()
            
        return phase_changed
    
    def _check_emergency_requests(self, emergency_vehicles: List[Vehicle]):
        if not emergency_vehicles:
            self.emergency_request = None
            return
            
        closest_distance = float('inf')
        closest_direction = None
        
        for vehicle in emergency_vehicles:
            distance = self._get_distance_to_intersection(vehicle)
            if distance < closest_distance and distance < 200:
                closest_distance = distance
                closest_direction = vehicle.direction
                
        self.emergency_request = closest_direction
    
    def _get_distance_to_intersection(self, vehicle: Vehicle) -> float:
        center_x, center_y = Config.WINDOW_WIDTH // 2, Config.WINDOW_HEIGHT // 2
        return math.sqrt((vehicle.x - center_x)**2 + (vehicle.y - center_y)**2)
    
    def _handle_ns_green(self, queue_lengths: Dict) -> bool:
        if self.emergency_request in [Direction.EAST, Direction.WEST]:
            if self.phase_timer >= Config.MIN_GREEN:
                return self._change_phase(TrafficPhase.NS_YELLOW)
        
        ns_demand = queue_lengths.get(Direction.NORTH, 0) + queue_lengths.get(Direction.SOUTH, 0)
        ew_demand = queue_lengths.get(Direction.EAST, 0) + queue_lengths.get(Direction.WEST, 0)
        
        if ns_demand > ew_demand and self.phase_timer < Config.MAX_GREEN:
            self.adaptive_extension = min(5.0, Config.MAX_GREEN - self.phase_timer)
        
        target_duration = Config.MIN_GREEN + self.adaptive_extension
        
        if self.phase_timer >= target_duration or (ew_demand > ns_demand * 2 and self.phase_timer >= Config.MIN_GREEN):
            return self._change_phase(TrafficPhase.NS_YELLOW)
            
        return False
    
    def _handle_ew_green(self, queue_lengths: Dict) -> bool:
        if self.emergency_request in [Direction.NORTH, Direction.SOUTH]:
            if self.phase_timer >= Config.MIN_GREEN:
                return self._change_phase(TrafficPhase.EW_YELLOW)
        
        ns_demand = queue_lengths.get(Direction.NORTH, 0) + queue_lengths.get(Direction.SOUTH, 0)
        ew_demand = queue_lengths.get(Direction.EAST, 0) + queue_lengths.get(Direction.WEST, 0)
        
        if ew_demand > ns_demand and self.phase_timer < Config.MAX_GREEN:
            self.adaptive_extension = min(5.0, Config.MAX_GREEN - self.phase_timer)
        
        target_duration = Config.MIN_GREEN + self.adaptive_extension
        
        if self.phase_timer >= target_duration or (ns_demand > ew_demand * 2 and self.phase_timer >= Config.MIN_GREEN):
            return self._change_phase(TrafficPhase.EW_YELLOW)
            
        return False
    
    def _handle_yellow(self, next_phase: TrafficPhase) -> bool:
        if self.phase_timer >= Config.YELLOW_DURATION:
            return self._change_phase(next_phase)
        return False
    
    def _handle_all_red(self) -> bool:
        if self.phase_timer >= Config.ALL_RED_DURATION:
            if self.pedestrian_request:
                return self._change_phase(TrafficPhase.PED_WALK)
            elif self.emergency_request in [Direction.NORTH, Direction.SOUTH]:
                return self._change_phase(TrafficPhase.NS_GREEN)
            elif self.emergency_request in [Direction.EAST, Direction.WEST]:
                return self._change_phase(TrafficPhase.EW_GREEN)
            else:
                if self._last_green_phase == TrafficPhase.NS_GREEN:
                    return self._change_phase(TrafficPhase.EW_GREEN)
                else:
                    return self._change_phase(TrafficPhase.NS_GREEN)
        return False
    
    def _handle_pedestrian_walk(self) -> bool:
        if self.phase_timer >= Config.PEDESTRIAN_WALK_TIME:
            self.pedestrian_request = False
            return self._change_phase(TrafficPhase.NS_GREEN)
        return False
    
    def _change_phase(self, new_phase: TrafficPhase) -> bool:
        if new_phase in [TrafficPhase.NS_GREEN, TrafficPhase.EW_GREEN]:
            self._last_green_phase = new_phase
            
        self.current_phase = new_phase
        self.phase_timer = 0.0
        self.adaptive_extension = 0.0
        print(f"Traffic phase changed to: {new_phase.name}")
        return True
    
    def get_light_state(self, direction: Direction) -> LightState:
        if self.current_phase == TrafficPhase.PED_WALK:
            return LightState.RED
        elif self.current_phase == TrafficPhase.ALL_RED:
            return LightState.RED
        elif direction in [Direction.NORTH, Direction.SOUTH]:
            if self.current_phase == TrafficPhase.NS_GREEN:
                return LightState.GREEN
            elif self.current_phase == TrafficPhase.NS_YELLOW:
                return LightState.YELLOW
            else:
                return LightState.RED
        else:
            if self.current_phase == TrafficPhase.EW_GREEN:
                return LightState.GREEN
            elif self.current_phase == TrafficPhase.EW_YELLOW:
                return LightState.YELLOW
            else:
                return LightState.RED
    
    def request_pedestrian_crossing(self):
        self.pedestrian_request = True
        print("Pedestrian crossing requested")

# =============================================================================
# TRAFFIC SIMULATION
# =============================================================================

class TrafficSimulation:
    def __init__(self):
        self.vehicles = []
        self.emergency_vehicles = []
        self.traffic_light = TrafficLightController()
        self.metrics = Metrics()
        self.spawn_timers = {direction: 0.0 for direction in Direction}
        self.emergency_spawn_timer = 0.0
        self.log_events = []
        
        self.center_x = Config.WINDOW_WIDTH // 2
        self.center_y = Config.WINDOW_HEIGHT // 2
        self.intersection_half = Config.INTERSECTION_SIZE // 2
        
        self.stop_lines = {
            Direction.NORTH: self.center_y + self.intersection_half + Config.STOP_DISTANCE,
            Direction.SOUTH: self.center_y - self.intersection_half - Config.STOP_DISTANCE,
            Direction.EAST: self.center_x - self.intersection_half - Config.STOP_DISTANCE,
            Direction.WEST: self.center_x + self.intersection_half + Config.STOP_DISTANCE,
        }
        
        random.seed(Config.RANDOM_SEED)
    
    def update(self, dt: float):
        self._spawn_vehicles(dt)
        self._update_vehicles(dt)
        queue_lengths = self._calculate_queue_lengths()
        phase_changed = self.traffic_light.update(dt, queue_lengths, self.emergency_vehicles)
        if phase_changed:
            self.metrics.phase_changes += 1
        self._check_violations()
        self._remove_exited_vehicles()
    
    def _spawn_vehicles(self, dt: float):
        spawn_rates = {
            Direction.NORTH: Config.SPAWN_RATE_NORTH,
            Direction.SOUTH: Config.SPAWN_RATE_SOUTH,
            Direction.EAST: Config.SPAWN_RATE_EAST,
            Direction.WEST: Config.SPAWN_RATE_WEST,
        }
        
        for direction, rate in spawn_rates.items():
            if random.random() < rate * dt:
                self._spawn_vehicle(direction, VehicleType.NORMAL)
        
        if random.random() < Config.EMERGENCY_SPAWN_RATE * dt:
            direction = random.choice(list(Direction))
            self._spawn_vehicle(direction, VehicleType.EMERGENCY)
    
    def _spawn_vehicle(self, direction: Direction, vehicle_type: VehicleType):
        lane = random.randint(0, 1)
        
        if direction == Direction.NORTH:
            x = self.center_x + (lane - 0.5) * Config.LANE_WIDTH
            y = Config.WINDOW_HEIGHT + Config.VEHICLE_LENGTH
        elif direction == Direction.SOUTH:
            x = self.center_x - (lane - 0.5) * Config.LANE_WIDTH
            y = -Config.VEHICLE_LENGTH
        elif direction == Direction.EAST:
            x = -Config.VEHICLE_LENGTH
            y = self.center_y + (lane - 0.5) * Config.LANE_WIDTH
        elif direction == Direction.WEST:
            x = Config.WINDOW_WIDTH + Config.VEHICLE_LENGTH
            y = self.center_y - (lane - 0.5) * Config.LANE_WIDTH
        
        vehicle = Vehicle(
            x=x, y=y, direction=direction, vehicle_type=vehicle_type, lane=lane,
            target_speed=Config.VEHICLE_SPEED * (1.2 if vehicle_type == VehicleType.EMERGENCY else 1.0)
        )
        
        self.vehicles.append(vehicle)
        
        if vehicle_type == VehicleType.EMERGENCY:
            self.emergency_vehicles.append(vehicle)
            print(f"Emergency vehicle spawned from {direction.name}")
    
    def _update_vehicles(self, dt: float):
        for vehicle in self.vehicles:
            self._update_single_vehicle(vehicle, dt)
    
    def _update_single_vehicle(self, vehicle: Vehicle, dt: float):
        should_stop = self._should_vehicle_stop(vehicle)
        
        if should_stop and not self._is_vehicle_past_stop_line(vehicle):
            vehicle.speed = max(0, vehicle.speed - Config.VEHICLE_DECEL * dt)
            if vehicle.speed < 1.0:
                vehicle.speed = 0
                vehicle.has_stopped = True
                vehicle.waiting_time += dt
        else:
            if vehicle.speed < vehicle.target_speed:
                vehicle.speed = min(vehicle.target_speed, vehicle.speed + Config.VEHICLE_ACCEL * dt)
        
        if vehicle.direction == Direction.NORTH:
            vehicle.y -= vehicle.speed * dt
        elif vehicle.direction == Direction.SOUTH:
            vehicle.y += vehicle.speed * dt
        elif vehicle.direction == Direction.EAST:
            vehicle.x += vehicle.speed * dt
        elif vehicle.direction == Direction.WEST:
            vehicle.x -= vehicle.speed * dt
        
        if vehicle.speed == 0 and not self._is_vehicle_past_stop_line(vehicle):
            self.metrics.total_wait_time += dt
        
        if self._is_vehicle_in_intersection(vehicle) and not vehicle.counted:
            self.metrics.vehicles_served += 1
            self.metrics.vehicles_counted += 1
            vehicle.counted = True
    
    def _should_vehicle_stop(self, vehicle: Vehicle) -> bool:
        if vehicle.vehicle_type == VehicleType.EMERGENCY:
            return False
        
        light_state = self.traffic_light.get_light_state(vehicle.direction)
        
        if light_state == LightState.RED:
            return True
        elif light_state == LightState.YELLOW:
            distance_to_stop = self._get_distance_to_stop_line(vehicle)
            stopping_distance = (vehicle.speed ** 2) / (2 * Config.VEHICLE_DECEL)
            return distance_to_stop > stopping_distance + 10
        
        return False
    
    def _get_distance_to_stop_line(self, vehicle: Vehicle) -> float:
        if vehicle.direction == Direction.NORTH:
            return vehicle.y - self.stop_lines[Direction.NORTH]
        elif vehicle.direction == Direction.SOUTH:
            return self.stop_lines[Direction.SOUTH] - vehicle.y
        elif vehicle.direction == Direction.EAST:
            return self.stop_lines[Direction.EAST] - vehicle.x
        elif vehicle.direction == Direction.WEST:
            return vehicle.x - self.stop_lines[Direction.WEST]
        return 0
    
    def _is_vehicle_past_stop_line(self, vehicle: Vehicle) -> bool:
        return self._get_distance_to_stop_line(vehicle) <= 0
    
    def _is_vehicle_in_intersection(self, vehicle: Vehicle) -> bool:
        return (self.center_x - self.intersection_half <= vehicle.x <= self.center_x + self.intersection_half and
                self.center_y - self.intersection_half <= vehicle.y <= self.center_y + self.intersection_half)
    
    def _calculate_queue_lengths(self) -> Dict:
        queue_lengths = {direction: 0 for direction in Direction}
        
        for vehicle in self.vehicles:
            if (vehicle.speed < 5.0 and 
                not self._is_vehicle_past_stop_line(vehicle) and
                self._get_distance_to_stop_line(vehicle) < 200):
                queue_lengths[vehicle.direction] += 1
        
        return queue_lengths
    
    def _check_violations(self):
        for vehicle in self.vehicles:
            if (not vehicle.violation_logged and 
                vehicle.vehicle_type == VehicleType.NORMAL and
                self._is_vehicle_past_stop_line(vehicle) and
                self.traffic_light.get_light_state(vehicle.direction) == LightState.RED):
                
                if random.random() < Config.VIOLATION_PROBABILITY:
                    self.metrics.violations += 1
                    vehicle.violation_logged = True
                    
                    event = {
                        'timestamp': time.time(),
                        'type': 'violation',
                        'direction': vehicle.direction.name,
                        'description': f'Red light violation from {vehicle.direction.name}'
                    }
                    self.log_events.append(event)
                    print(f"RED LIGHT VIOLATION: {vehicle.direction.name} approach")
    
    def _remove_exited_vehicles(self):
        margin = 50
        vehicles_to_remove = []
        
        for vehicle in self.vehicles:
            if (vehicle.x < -margin or vehicle.x > Config.WINDOW_WIDTH + margin or
                vehicle.y < -margin or vehicle.y > Config.WINDOW_HEIGHT + margin):
                vehicles_to_remove.append(vehicle)
        
        for vehicle in vehicles_to_remove:
            self.vehicles.remove(vehicle)
            if vehicle in self.emergency_vehicles:
                self.emergency_vehicles.remove(vehicle)
    
    def spawn_emergency_vehicle(self):
        direction = random.choice(list(Direction))
        self._spawn_vehicle(direction, VehicleType.EMERGENCY)
        self.metrics.emergency_preemptions += 1
    
    def request_pedestrian_crossing(self):
        self.traffic_light.request_pedestrian_crossing()
        self.metrics.pedestrian_crossings += 1
    
    def reset_metrics(self):
        self.metrics = Metrics()
        self.log_events = []
        print("Metrics reset")
    
    def save_log(self):
        filename = 'run_log.csv'
        try:
            with open(filename, 'w', newline='') as csvfile:
                writer = csv.writer(csvfile)
                writer.writerow(['Timestamp', 'Event Type', 'Direction', 'Description'])
                
                for event in self.log_events:
                    writer.writerow([
                        time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(event['timestamp'])),
                        event['type'],
                        event.get('direction', ''),
                        event['description']
                    ])
                
                writer.writerow(['', 'final_metrics', '', f'Vehicles served: {self.metrics.vehicles_served}'])
                writer.writerow(['', 'final_metrics', '', f'Avg wait time: {self.metrics.get_avg_wait_time():.1f}s'])
                writer.writerow(['', 'final_metrics', '', f'Violations: {self.metrics.violations}'])
                writer.writerow(['', 'final_metrics', '', f'Emergency preemptions: {self.metrics.emergency_preemptions}'])
                
            print(f"Log saved to {filename}")
        except Exception as e:
            print(f"Error saving log: {e}")

# =============================================================================
# RENDERING
# =============================================================================

class Renderer:
    def __init__(self, screen):
        self.screen = screen
        pygame.font.init()
        self.font_small = pygame.font.Font(None, 18)
        self.font_medium = pygame.font.Font(None, 22)
        self.font_large = pygame.font.Font(None, 28)
    
    def render(self, simulation: TrafficSimulation):
        self.screen.fill(Config.COLOR_BACKGROUND)
        self._render_intersection(simulation)
        self._render_vehicles(simulation.vehicles)
        self._render_traffic_lights(simulation.traffic_light)
        self._render_ui(simulation)
        pygame.display.flip()
    
    def _render_intersection(self, simulation):
        center_x = Config.WINDOW_WIDTH // 2
        center_y = Config.WINDOW_HEIGHT // 2
        half_intersection = Config.INTERSECTION_SIZE // 2
        
        # Draw roads
        pygame.draw.rect(self.screen, Config.COLOR_ROAD,
                        (center_x - Config.LANE_WIDTH, 0, Config.LANE_WIDTH * 2, Config.WINDOW_HEIGHT))
        pygame.draw.rect(self.screen, Config.COLOR_ROAD,
                        (0, center_y - Config.LANE_WIDTH, Config.WINDOW_WIDTH, Config.LANE_WIDTH * 2))
        
        # Draw intersection
        pygame.draw.rect(self.screen, Config.COLOR_ROAD,
                        (center_x - half_intersection, center_y - half_intersection,
                         Config.INTERSECTION_SIZE, Config.INTERSECTION_SIZE))
        
        # Draw lane markings
        for y in range(0, center_y - half_intersection, 20):
            pygame.draw.rect(self.screen, Config.COLOR_LANE_MARKER, (center_x - 1, y, 2, 10))
        for y in range(center_y + half_intersection, Config.WINDOW_HEIGHT, 20):
            pygame.draw.rect(self.screen, Config.COLOR_LANE_MARKER, (center_x - 1, y, 2, 10))
        for x in range(0, center_x - half_intersection, 20):
            pygame.draw.rect(self.screen, Config.COLOR_LANE_MARKER, (x, center_y - 1, 10, 2))
        for x in range(center_x + half_intersection, Config.WINDOW_WIDTH, 20):
            pygame.draw.rect(self.screen, Config.COLOR_LANE_MARKER, (x, center_y - 1, 10, 2))
        
        # Draw stop lines
        for direction, pos in simulation.stop_lines.items():
            if direction == Direction.NORTH:
                pygame.draw.rect(self.screen, Config.COLOR_STOP_LINE,
                                (center_x - Config.LANE_WIDTH, pos, Config.LANE_WIDTH * 2, 3))
            elif direction == Direction.SOUTH:
                pygame.draw.rect(self.screen, Config.COLOR_STOP_LINE,
                                (center_x - Config.LANE_WIDTH, pos, Config.LANE_WIDTH * 2, 3))
            elif direction == Direction.EAST:
                pygame.draw.rect(self.screen, Config.COLOR_STOP_LINE,
                                (pos, center_y - Config.LANE_WIDTH, 3, Config.LANE_WIDTH * 2))
            elif direction == Direction.WEST:
                pygame.draw.rect(self.screen, Config.COLOR_STOP_LINE,
                                (pos, center_y - Config.LANE_WIDTH, 3, Config.LANE_WIDTH * 2))
        
        # Draw crosswalks
        crosswalk_width = 8
        for i in range(-1, 2, 2):
            y = center_y + i * half_intersection
            for x in range(center_x - half_intersection, center_x + half_intersection, crosswalk_width * 2):
                pygame.draw.rect(self.screen, Config.COLOR_CROSSWALK,
                                (x, y - crosswalk_width//2, crosswalk_width, crosswalk_width))
        
        for i in range(-1, 2, 2):
            x = center_x + i * half_intersection
            for y in range(center_y - half_intersection, center_y + half_intersection, crosswalk_width * 2):
                pygame.draw.rect(self.screen, Config.COLOR_CROSSWALK,
                                (x - crosswalk_width//2, y, crosswalk_width, crosswalk_width))
    
    def _render_vehicles(self, vehicles):
        for vehicle in vehicles:
            color = Config.COLOR_EMERGENCY if vehicle.vehicle_type == VehicleType.EMERGENCY else Config.COLOR_VEHICLE
            
            rect = pygame.Rect(
                vehicle.x - Config.VEHICLE_WIDTH // 2,
                vehicle.y - Config.VEHICLE_LENGTH // 2,
                Config.VEHICLE_WIDTH,
                Config.VEHICLE_LENGTH
            )
            pygame.draw.rect(self.screen, color, rect)
            
            # Draw direction arrow
            if vehicle.vehicle_type == VehicleType.EMERGENCY:
                pygame.draw.circle(self.screen, (255, 255, 255), 
                                 (int(vehicle.x), int(vehicle.y)), 3)
    
    def _render_traffic_lights(self, traffic_light):
        center_x = Config.WINDOW_WIDTH // 2
        center_y = Config.WINDOW_HEIGHT // 2
        light_size = 15
        light_spacing = 25
        
        # Traffic light positions
        positions = {
            Direction.NORTH: (center_x + 30, center_y - 50),
            Direction.SOUTH: (center_x - 30, center_y + 50),
            Direction.EAST: (center_x + 50, center_y + 30),
            Direction.WEST: (center_x - 50, center_y - 30),
        }
        
        for direction, (x, y) in positions.items():
            light_state = traffic_light.get_light_state(direction)
            
            # Draw light background
            pygame.draw.rect(self.screen, (50, 50, 50), (x - light_spacing, y - light_spacing, light_spacing * 2, light_spacing * 3))
            
            # Draw lights
            colors = [Config.COLOR_RED, Config.COLOR_YELLOW, Config.COLOR_GREEN]
            for i, color in enumerate(colors):
                light_y = y - light_spacing + i * light_spacing
                if light_state.value == (2 - i):  # Active light
                    pygame.draw.circle(self.screen, color, (x, light_y), light_size // 2)
                else:  # Inactive light
                    dark_color = tuple(c // 4 for c in color)
                    pygame.draw.circle(self.screen, dark_color, (x, light_y), light_size // 2)
    
    def _render_ui(self, simulation):
        ui_x = 10
        ui_y = 10
        line_height = 25
        
        # UI Background
        ui_width = 280
        ui_height = 400
        pygame.draw.rect(self.screen, Config.COLOR_UI_BG, (ui_x - 5, ui_y - 5, ui_width, ui_height))
        
        # Title
        text = self.font_medium.render("Smart Traffic Control", True, Config.COLOR_TEXT)
        self.screen.blit(text, (ui_x, ui_y))
        ui_y += line_height * 1.5
        
        # Current phase
        phase_text = f"Phase: {simulation.traffic_light.current_phase.name}"
        time_left = 0
        if simulation.traffic_light.current_phase == TrafficPhase.NS_GREEN:
            time_left = Config.MIN_GREEN + simulation.traffic_light.adaptive_extension - simulation.traffic_light.phase_timer
        elif simulation.traffic_light.current_phase == TrafficPhase.EW_GREEN:
            time_left = Config.MIN_GREEN + simulation.traffic_light.adaptive_extension - simulation.traffic_light.phase_timer
        elif simulation.traffic_light.current_phase == TrafficPhase.NS_YELLOW:
            time_left = Config.YELLOW_DURATION - simulation.traffic_light.phase_timer
        elif simulation.traffic_light.current_phase == TrafficPhase.EW_YELLOW:
            time_left = Config.YELLOW_DURATION - simulation.traffic_light.phase_timer
        elif simulation.traffic_light.current_phase == TrafficPhase.ALL_RED:
            time_left = Config.ALL_RED_DURATION - simulation.traffic_light.phase_timer
        elif simulation.traffic_light.current_phase == TrafficPhase.PED_WALK:
            time_left = Config.PEDESTRIAN_WALK_TIME - simulation.traffic_light.phase_timer
        
        text = self.font_small.render(phase_text, True, Config.COLOR_TEXT)
        self.screen.blit(text, (ui_x, ui_y))
        ui_y += line_height
        
        text = self.font_small.render(f"Time left: {time_left:.1f}s", True, Config.COLOR_TEXT)
        self.screen.blit(text, (ui_x, ui_y))
        ui_y += line_height * 1.5
        
        # Queue lengths
        queue_lengths = simulation._calculate_queue_lengths()
        text = self.font_small.render("Queue Lengths:", True, Config.COLOR_TEXT)
        self.screen.blit(text, (ui_x, ui_y))
        ui_y += line_height
        
        for direction in Direction:
            count = queue_lengths.get(direction, 0)
            text = self.font_small.render(f"  {direction.name}: {count}", True, Config.COLOR_TEXT)
            self.screen.blit(text, (ui_x, ui_y))
            ui_y += line_height
        
        ui_y += line_height * 0.5
        
        # Metrics
        text = self.font_small.render("Metrics:", True, Config.COLOR_TEXT)
        self.screen.blit(text, (ui_x, ui_y))
        ui_y += line_height
        
        metrics_text = [
            f"Vehicles served: {simulation.metrics.vehicles_served}",
            f"Avg wait time: {simulation.metrics.get_avg_wait_time():.1f}s",
            f"Violations: {simulation.metrics.violations}",
            f"Emergency events: {simulation.metrics.emergency_preemptions}",
            f"Pedestrian crossings: {simulation.metrics.pedestrian_crossings}",
            f"Phase changes: {simulation.metrics.phase_changes}"
        ]
        
        for metric in metrics_text:
            text = self.font_small.render(metric, True, Config.COLOR_TEXT)
            self.screen.blit(text, (ui_x, ui_y))
            ui_y += line_height
        
        ui_y += line_height
        
        # Controls
        text = self.font_small.render("Controls:", True, Config.COLOR_TEXT)
        self.screen.blit(text, (ui_x, ui_y))
        ui_y += line_height
        
        controls_text = [
            "P - Request pedestrian crossing",
            "E - Spawn emergency vehicle",
            "R - Reset metrics",
            "S - Save screenshot",
            "ESC - Quit and save log"
        ]
        
        for control in controls_text:
            text = self.font_small.render(control, True, Config.COLOR_TEXT)
            self.screen.blit(text, (ui_x, ui_y))
            ui_y += line_height
        
        # Status indicators
        ui_y += line_height
        text = self.font_small.render("Status:", True, Config.COLOR_TEXT)
        self.screen.blit(text, (ui_x, ui_y))
        ui_y += line_height
        
        if simulation.traffic_light.pedestrian_request:
            text = self.font_small.render("🚶 Pedestrian waiting", True, (255, 200, 0))
            self.screen.blit(text, (ui_x, ui_y))
            ui_y += line_height
            
        if simulation.traffic_light.emergency_request:
            text = self.font_small.render(f"🚨 Emergency: {simulation.traffic_light.emergency_request.name}", True, (255, 100, 100))
            self.screen.blit(text, (ui_x, ui_y))
            ui_y += line_height

# =============================================================================
# MAIN APPLICATION
# =============================================================================

class SmartTrafficApp:
    def __init__(self):
        pygame.init()
        self.screen = pygame.display.set_mode((Config.WINDOW_WIDTH, Config.WINDOW_HEIGHT))
        pygame.display.set_caption("Smart Traffic Management System")
        self.clock = pygame.time.Clock()
        
        self.simulation = TrafficSimulation()
        self.renderer = Renderer(self.screen)
        self.running = True
        
        print(__doc__)  # Print the instructions
    
    def run(self):
        while self.running:
            dt = self.clock.tick(Config.FPS) / 1000.0  # Convert to seconds
            
            self.handle_events()
            self.simulation.update(dt)
            self.renderer.render(self.simulation)
        
        self.simulation.save_log()
        pygame.quit()
    
    def handle_events(self):
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                self.running = False
            elif event.type == pygame.KEYDOWN:
                if event.key == pygame.K_ESCAPE:
                    self.running = False
                elif event.key == pygame.K_p:
                    self.simulation.request_pedestrian_crossing()
                elif event.key == pygame.K_e:
                    self.simulation.spawn_emergency_vehicle()
                elif event.key == pygame.K_r:
                    self.simulation.reset_metrics()
                elif event.key == pygame.K_s:
                    self.save_screenshot()
    
    def save_screenshot(self):
        try:
            timestamp = time.strftime('%Y%m%d_%H%M%S')
            filename = f'traffic_screenshot_{timestamp}.png'
            pygame.image.save(self.screen, filename)
            print(f"Screenshot saved: {filename}")
        except Exception as e:
            print(f"Error saving screenshot: {e}")

def main():
    try:
        app = SmartTrafficApp()
        app.run()
    except Exception as e:
        print(f"Error running simulation: {e}")
        input("Press Enter to exit...")

if __name__ == "__main__":
    main()