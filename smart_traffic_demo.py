#!/usr/bin/env python3
# Smart Traffic — clickable spawner + emoji legend (pygame only)
from __future__ import annotations
import os, pygame, random, math, time
from enum import Enum
from dataclasses import dataclass
from typing import List, Dict, Optional, Tuple

# --- SDL/pygame hints (HiDPI + smooth) ---
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
os.environ["SDL_VIDEO_ALLOW_HIGH_DPI"] = "1"
os.environ["SDL_HINT_RENDER_SCALE_QUALITY"] = "1"
os.environ["SDL_VIDEO_CENTERED"] = "1"

# ----------------------- CONFIG -----------------------
class Config:
    WINDOW_WIDTH  = 1100
    WINDOW_HEIGHT = 720
    FPS = 60

    # Background traffic (moderate) — can be toggled ON/OFF in UI
    SPAWN_RATE = {"NORTH":0.24,"SOUTH":0.24,"EAST":0.24,"WEST":0.30}

    DEMO_MODE = False  # (unused when you click to spawn)

    AUTO_PEDESTRIAN_RATE = 0.00  # off (you can add peds via HUD/click)

    # Signals
    MIN_GREEN = 3.0
    MAX_GREEN = 16.0
    YELLOW_DURATION = 3.0
    ALL_RED_DURATION = 1.0
    PED_WALK_TIME = 8.0
    PED_MAX_WAIT  = 20.0

    # Adaptive
    EXTEND_STEP = 2.0
    EXTEND_CAP  = 8.0
    STARVATION_LIMIT = 20.0
    PRESSURE_WEIGHT_NEAR = 1.0
    PRESSURE_WEIGHT_FAR  = 0.5
    QUEUE_NEAR = 110.0

    # Physics
    CAR_SPEED  = 44.0
    BUS_SPEED  = 38.0
    TRAM_SPEED = 36.0
    ACCEL = 28.0
    DECEL = 55.0
    MIN_HEADWAY = 34.0
    STOP_DISTANCE = 48.0
    AGGRESSIVE_VIOLATION_PROB = 0.0

    # Sizes
    LANE_WIDTH = 40
    INTERSECTION_SIZE = 160
    CAR_W, CAR_L   = 20, 30
    BUS_W, BUS_L   = 24, 46
    TRAM_W, TRAM_L = 30, 120

    # Caps
    MAX_VEHICLES_ON_SCREEN = 120
    MAX_CROSSERS_ON_SCREEN = 40

    # Colors (match emoji legend)
    BG=(38,40,46); ROAD=(76,78,82); LANE=(255,255,255)
    STOP_LINE=(255,215,90); CROSSWALK=(250,250,250)
    CAR=(120,170,255)       # 🚗 blue
    BUS=(255,180,80)        # 🚌 orange
    TRAM=(190,150,255)      # 🚋 purple
    EMS=(255,120,120)       # 🚓 red
    GREEN=(40,220,40); YELLOW=(255,230,40); RED=(230,40,40)
    TEXT=(245,245,245); UI_BG=(24,26,30); BAR_BG=(60,60,60); BAR=(120,180,255)
    BTN_BG=(40,44,52); BTN_HL=(60,66,78); BTN_OUT=(90,90,100)
    RAIL=(220,220,225); RAIL_TIE=(255,255,255)
    PED=(255,255,255)       # 🚶 white
    BIKE=(120,230,120)      # 🚴 green

    RANDOM_SEED = 11

# -------------------- ENUMS / DATA --------------------
class Direction(Enum):
    NORTH=0; EAST=1; SOUTH=2; WEST=3

class LightState(Enum):
    RED=0; YELLOW=1; GREEN=2

class TrafficPhase(Enum):
    NS_GREEN=0; NS_YELLOW=1; EW_GREEN=2; EW_YELLOW=3; ALL_RED=4; PED_WALK=5

class VehicleType(Enum):
    CAR=0
    EMERGENCY=1
    BUS=2
    TRAM=3

@dataclass
class Vehicle:
    x: float; y: float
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
    x: float; y: float
    axis: str; sign: int
    speed: float
    is_bike: bool
    progress: float=0.0

@dataclass
class Metrics:
    vehicles_served:int=0
    total_wait_time:float=0.0
    vehicles_counted:int=0
    violations:int=0
    emergency_preemptions:int=0
    ped_crossings:int=0
    phase_changes:int=0
    def avg_wait(self)->float: return self.total_wait_time/max(1,self.vehicles_counted)

# --------------------- CONTROLLER ---------------------
class Controller:
    def __init__(self):
        self.phase=TrafficPhase.NS_GREEN
        self.t=0.0
        self.adapt=0.0
        self.last_green=TrafficPhase.NS_GREEN
        self.ped_request=False
        self.ped_wait=0.0
        self.pending_emerg:Optional[Direction]=None
        self.pending_pt:Optional[str]=None
        self.time_since_ns=0.0
        self.time_since_ew=0.0

    def update(self,dt:float,queues:Dict[Direction,Tuple[int,int]],
               emerg_dirs:List[Direction], pt_corridors:List[str])->bool:
        self.t+=dt
        self.time_since_ns += dt if self.phase not in (TrafficPhase.NS_GREEN,TrafficPhase.NS_YELLOW) else 0.0
        self.time_since_ew += dt if self.phase not in (TrafficPhase.EW_GREEN,TrafficPhase.EW_YELLOW) else 0.0
        self.ped_wait += dt if self.ped_request else 0.0
        self.pending_emerg = emerg_dirs[0] if emerg_dirs else None
        self.pending_pt = pt_corridors[0] if pt_corridors else None

        if   self.phase==TrafficPhase.NS_GREEN:  return self._green(queues,True)
        elif self.phase==TrafficPhase.EW_GREEN:  return self._green(queues,False)
        elif self.phase==TrafficPhase.NS_YELLOW: return self._to_if(self.t>=Config.YELLOW_DURATION,TrafficPhase.ALL_RED)
        elif self.phase==TrafficPhase.EW_YELLOW: return self._to_if(self.t>=Config.YELLOW_DURATION,TrafficPhase.ALL_RED)
        elif self.phase==TrafficPhase.ALL_RED:   return self._all_red()
        elif self.phase==TrafficPhase.PED_WALK:  return self._to_if(self.t>=Config.PED_WALK_TIME,self._other_green())
        return False

    def _pressure(self,queues,ns)->float:
        dirs=(Direction.NORTH,Direction.SOUTH) if ns else (Direction.EAST,Direction.WEST)
        near=sum(queues[d][0] for d in dirs); far=sum(queues[d][1] for d in dirs)
        return near*Config.PRESSURE_WEIGHT_NEAR + far*Config.PRESSURE_WEIGHT_FAR

    def _green(self,queues,ns:bool)->bool:
        min_g,max_g=Config.MIN_GREEN,Config.MAX_GREEN
        gp=self._pressure(queues,ns); op=self._pressure(queues,not ns)
        if gp>op and self.adapt<Config.EXTEND_CAP and self.t<max_g:
            self.adapt=min(Config.EXTEND_CAP,self.adapt+Config.EXTEND_STEP)
        target=min(max_g,min_g+self.adapt)

        # emergency on opposite corridor → cut after min green
        if self.pending_emerg is not None:
            emerg_ns=self.pending_emerg in (Direction.NORTH,Direction.SOUTH)
            if (emerg_ns!=ns) and self.t>=min_g:
                return self._to(TrafficPhase.NS_YELLOW if ns else TrafficPhase.EW_YELLOW)

        # bus/tram soft priority
        if self.pending_pt is not None:
            wants_ns = (self.pending_pt=="NS")
            if wants_ns==ns:
                if self.adapt<Config.EXTEND_CAP and self.t<max_g:
                    self.adapt=min(Config.EXTEND_CAP,self.adapt+Config.EXTEND_STEP)
                target=min(max_g,min_g+self.adapt)
            else:
                if self.t>=min_g:
                    return self._to(TrafficPhase.NS_YELLOW if ns else TrafficPhase.EW_YELLOW)

        if self.ped_request and self.ped_wait>=Config.PED_MAX_WAIT and self.t>=min_g:
            return self._to(TrafficPhase.NS_YELLOW if ns else TrafficPhase.EW_YELLOW)

        starved=(self.time_since_ew if ns else self.time_since_ns)>Config.STARVATION_LIMIT
        if self.t>=target or starved or (op>gp*1.7 and self.t>=min_g):
            return self._to(TrafficPhase.NS_YELLOW if ns else TrafficPhase.EW_YELLOW)
        return False

    def _all_red(self)->bool:
        if self.t<Config.ALL_RED_DURATION: return False
        if self.ped_request:
            self.ped_request=False; self.ped_wait=0.0
            return self._to(TrafficPhase.PED_WALK)
        if self.pending_emerg in (Direction.NORTH,Direction.SOUTH): return self._to(TrafficPhase.NS_GREEN)
        if self.pending_emerg in (Direction.EAST,Direction.WEST):   return self._to(TrafficPhase.EW_GREEN)
        if self.pending_pt=="NS": return self._to(TrafficPhase.NS_GREEN)
        if self.pending_pt=="EW": return self._to(TrafficPhase.EW_GREEN)
        return self._to(self._other_green())

    def _other_green(self)->TrafficPhase:
        return TrafficPhase.EW_GREEN if self.last_green==TrafficPhase.NS_GREEN else TrafficPhase.NS_GREEN

    def _to(self,new_phase:TrafficPhase)->bool:
        if new_phase in (TrafficPhase.NS_GREEN,TrafficPhase.EW_GREEN):
            self.last_green=new_phase
            if new_phase==TrafficPhase.NS_GREEN: self.time_since_ns=0.0
            else: self.time_since_ew=0.0
        self.phase=new_phase; self.t=0.0
        if new_phase not in (TrafficPhase.NS_GREEN,TrafficPhase.EW_GREEN): self.adapt=0.0
        return True

    def _to_if(self,cond,new_phase): return self._to(new_phase) if cond else False
    def request_ped(self): self.ped_request=True
    def light_for(self,d:Direction)->LightState:
        if self.phase in (TrafficPhase.ALL_RED,TrafficPhase.PED_WALK): return LightState.RED
        if d in (Direction.NORTH,Direction.SOUTH):
            return LightState.GREEN if self.phase==TrafficPhase.NS_GREEN else (LightState.YELLOW if self.phase==TrafficPhase.NS_YELLOW else LightState.RED)
        return LightState.GREEN if self.phase==TrafficPhase.EW_GREEN else (LightState.YELLOW if self.phase==TrafficPhase.EW_YELLOW else LightState.RED)

# --------------------- SIMULATION ---------------------
class Simulation:
    def __init__(self):
        random.seed(Config.RANDOM_SEED)
        self.ctrl=Controller()
        self.metrics=Metrics()
        self.vehicles:List[Vehicle]=[]
        self.emergencies:List[Vehicle]=[]

        # waiting queues for pedestrians & bikes
        self.wait_ns:int=0; self.wait_ew:int=0
        self.bike_ns:int=0; self.bike_ew:int=0
        self.crossing:List[Walker]=[]

        self.cx=Config.WINDOW_WIDTH//2
        self.cy=Config.WINDOW_HEIGHT//2
        self.half=Config.INTERSECTION_SIZE//2

        self.stop_lines={
            Direction.NORTH: self.cy+self.half+Config.STOP_DISTANCE,
            Direction.SOUTH: self.cy-self.half-Config.STOP_DISTANCE,
            Direction.EAST:  self.cx-self.half-Config.STOP_DISTANCE,
            Direction.WEST:  self.cx+self.half+Config.STOP_DISTANCE,
        }

        self.bg_on=True  # background traffic toggle

    # ----- external spawners (called by UI/click) -----
    def spawn_vehicle(self, d:Direction, vtype:VehicleType):
        lane=random.randint(0,1)
        x,y=self._spawn_pos(d,lane)
        if not self._spawn_ok(d,x,y): return
        speed=(Config.CAR_SPEED if vtype==VehicleType.CAR else
               Config.BUS_SPEED if vtype==VehicleType.BUS else
               Config.TRAM_SPEED if vtype==VehicleType.TRAM else
               Config.CAR_SPEED*1.25)
        v=Vehicle(x=x,y=y,direction=d,vtype=vtype,lane=lane,target_speed=speed)
        if vtype==VehicleType.TRAM:
            # trams on center rails
            v.y=self.cy; v.lane=0; v.speed=speed*0.9
        self.vehicles.append(v)
        if v.vtype==VehicleType.EMERGENCY: self.emergencies.append(v)
        if len(self.vehicles)>Config.MAX_VEHICLES_ON_SCREEN:
            self.vehicles=self.vehicles[-Config.MAX_VEHICLES_ON_SCREEN:]

    def spawn_tram_both(self):
        self.spawn_vehicle(Direction.EAST,VehicleType.TRAM)
        self.spawn_vehicle(Direction.WEST,VehicleType.TRAM)

    def add_peds(self, n:int=6):
        n=max(0,n); self.wait_ns+=n//2; self.wait_ew+=n-n//2

    def add_bikes(self, n:int=4):
        n=max(0,n); self.bike_ns+=n//2; self.bike_ew+=n-n//2

    def request_ped(self): self.ctrl.request_ped()

    # ---------------- core update ----------------
    def update(self,dt:float):
        if self.bg_on:
            self._spawn(dt)

        self._tick(dt)
        queues=self._queue_split()
        emerg_dirs=self._closest_dirs(self.emergencies,220.0)
        pt_corridors=self._pt_corridors(260.0)
        changed=self.ctrl.update(dt,queues,emerg_dirs,pt_corridors)

        if changed:
            self.metrics.phase_changes += 1
            if self.ctrl.phase==TrafficPhase.PED_WALK:
                self._launch_crossers()

        self._move_crossers(dt)
        self._violations()
        self._cull()

    # ---------- walkers ----------
    def _launch_crossers(self):
        n=max(0, min(self.wait_ns, 8)); e=max(0, min(self.wait_ew, 8))
        self.wait_ns = max(0, self.wait_ns - n)
        self.wait_ew = max(0, self.wait_ew - e)
        for _ in range(n):
            s = 1 if random.random()<0.5 else -1
            self.crossing.append(Walker(self.cx - self.half, self.cy + s*self.half,
                                        axis='EW', sign=s, speed=45.0, is_bike=False))
        for _ in range(e):
            s = 1 if random.random()<0.5 else -1
            self.crossing.append(Walker(self.cx + s*self.half, self.cy - self.half,
                                        axis='NS', sign=s, speed=45.0, is_bike=False))
        bn = max(0, min(self.bike_ns, 6)); be = max(0, min(self.bike_ew, 6))
        self.bike_ns = max(0, self.bike_ns - bn)
        self.bike_ew = max(0, self.bike_ew - be)
        for _ in range(bn):
            s = 1 if random.random()<0.5 else -1
            self.crossing.append(Walker(self.cx - self.half, self.cy + s*self.half,
                                        axis='EW', sign=s, speed=70.0, is_bike=True))
        for _ in range(be):
            s = 1 if random.random()<0.5 else -1
            self.crossing.append(Walker(self.cx + s*self.half, self.cy - self.half,
                                        axis='NS', sign=s, speed=70.0, is_bike=True))

    def _move_crossers(self,dt:float):
        keep=[]
        for w in self.crossing:
            if self.ctrl.phase==TrafficPhase.PED_WALK:
                dist = w.speed*dt
                length = Config.INTERSECTION_SIZE
                w.progress = min(1.0, w.progress + dist/length)
                if w.axis=='EW':
                    w.x = (self.cx - self.half) + w.progress * Config.INTERSECTION_SIZE
                    w.y = self.cy + w.sign*self.half
                else:
                    w.y = (self.cy - self.half) + w.progress * Config.INTERSECTION_SIZE
                    w.x = self.cx + w.sign*self.half
            if w.progress<1.0:
                keep.append(w)
            else:
                self.metrics.ped_crossings += 1
        self.crossing = keep
        if len(self.crossing) > Config.MAX_CROSSERS_ON_SCREEN:
            self.crossing = self.crossing[-Config.MAX_CROSSERS_ON_SCREEN:]

    # ---------- vehicle spawning ----------
    def _spawn(self,dt:float):
        for name,rate in Config.SPAWN_RATE.items():
            if random.random()<rate*dt:
                self.spawn_vehicle(Direction[name],VehicleType.CAR)

    def _spawn_pos(self,d:Direction,lane:int)->Tuple[float,float]:
        if d==Direction.NORTH:
            x=self.cx+(lane-0.5)*Config.LANE_WIDTH; y=Config.WINDOW_HEIGHT+30
        elif d==Direction.SOUTH:
            x=self.cx-(lane-0.5)*Config.LANE_WIDTH; y=-30
        elif d==Direction.EAST:
            x=-30; y=self.cy+(lane-0.5)*Config.LANE_WIDTH
        else:
            x=Config.WINDOW_WIDTH+30; y=self.cy-(lane-0.5)*Config.LANE_WIDTH
        return x,y

    def _spawn_ok(self,d:Direction,x:float,y:float)->bool:
        for u in self.vehicles:
            if u.direction!=d: continue
            if math.hypot(u.x-x,u.y-y)<max(Config.MIN_HEADWAY*1.5, Config.CAR_L*2):
                return False
        return True

    # ---------- physics tick ----------
    def _tick(self,dt:float):
        for v in self.vehicles:
            self._tick_vehicle(v,dt)

    def _tick_vehicle(self,v:Vehicle,dt:float):
        # TRAM: rails, simple stopline logic
        if v.vtype==VehicleType.TRAM:
            st = self.ctrl.light_for(v.direction)
            dist = self._dist_to_stop(v)
            stopping = (v.speed**2)/(2*Config.DECEL) + 20.0
            if st == LightState.GREEN or self._past_stop(v):
                if v.speed < v.target_speed:
                    v.speed = min(v.target_speed, v.speed + Config.ACCEL*dt)
            else:
                if dist <= stopping:
                    v.speed = max(0.0, v.speed - Config.DECEL*dt)
                else:
                    if v.speed < v.target_speed:
                        v.speed = min(v.target_speed, v.speed + Config.ACCEL*dt)
            self._advance_linear(v,dt)
            if self._in_box(v) and not v.counted:
                v.counted=True
                self.metrics.vehicles_served+=1
                self.metrics.vehicles_counted+=1
            return

        # cars/buses/emergency
        stop = self._should_stop(v)
        front=self._front_vehicle(v)
        if front:
            gap=max(0.0,self._gap(v,front)-Config.MIN_HEADWAY)
            if gap<40: v.target_speed=min(v.target_speed,max(10.0,gap))
        else:
            v.target_speed = (
                Config.BUS_SPEED if v.vtype==VehicleType.BUS
                else Config.CAR_SPEED*1.25 if v.vtype==VehicleType.EMERGENCY
                else Config.CAR_SPEED
            )

        if stop and not self._past_stop(v):
            v.speed=max(0.0,v.speed-Config.DECEL*dt)
            if v.speed<0.8: v.speed=0.0; self.metrics.total_wait_time+=dt
        else:
            if v.speed<v.target_speed:
                v.speed=min(v.target_speed,v.speed+Config.ACCEL*dt)

        if v.lane==1: self._advance_with_turn(v,dt)
        else:         self._advance_linear(v,dt)

        if self._in_box(v) and not v.counted:
            v.counted=True
            self.metrics.vehicles_served+=1
            self.metrics.vehicles_counted+=1

    def _advance_linear(self,v:Vehicle,dt:float):
        if v.direction==Direction.NORTH: v.y-=v.speed*dt
        elif v.direction==Direction.SOUTH: v.y+=v.speed*dt
        elif v.direction==Direction.EAST:  v.x+=v.speed*dt
        else:                               v.x-=v.speed*dt

    def _advance_with_turn(self,v:Vehicle,dt:float):
        if not v.turning:
            if self._past_stop(v): v.turning=True
        if not v.turning:
            self._advance_linear(v,dt); return

        radius = self.half * 0.9
        ds = v.speed*dt
        v.turn_progress = min(1.0, v.turn_progress + ds/(math.pi*radius/2 + 1e-6))

        cx, cy = self.cx, self.cy
        if v.direction==Direction.NORTH:
            c=(cx - self.half, cy + self.half); a0=-math.pi/2
            th=a0 + v.turn_progress*(math.pi/2)
            v.x=c[0]+radius*math.cos(th); v.y=c[1]+radius*math.sin(th)
            if v.turn_progress>=1.0: v.direction=Direction.WEST; v.turning=False
        elif v.direction==Direction.SOUTH:
            c=(cx + self.half, cy - self.half); a0=math.pi/2
            th=a0 + v.turn_progress*(math.pi/2)
            v.x=c[0]+radius*math.cos(th); v.y=c[1]+radius*math.sin(th)
            if v.turn_progress>=1.0: v.direction=Direction.EAST; v.turning=False
        elif v.direction==Direction.EAST:
            c=(cx + self.half, cy + self.half); a0=math.pi
            th=a0 + v.turn_progress*(math.pi/2)
            v.x=c[0]+radius*math.cos(th); v.y=c[1]+radius*math.sin(th)
            if v.turn_progress>=1.0: v.direction=Direction.NORTH; v.turning=False
        else:
            c=(cx - self.half, cy - self.half); a0=0.0
            th=a0 + v.turn_progress*(math.pi/2)
            v.x=c[0]+radius*math.cos(th); v.y=c[1]+radius*math.sin(th)
            if v.turn_progress>=1.0: v.direction=Direction.SOUTH; v.turning=False

    def _front_vehicle(self,v:Vehicle)->Optional[Vehicle]:
        best=None; best_gap=float("inf")
        for u in self.vehicles:
            if u is v or u.vtype==VehicleType.TRAM: continue
            if u.direction!=v.direction or u.lane!=v.lane: continue
            if v.direction==Direction.NORTH and u.y<v.y: gap=v.y-u.y
            elif v.direction==Direction.SOUTH and u.y>v.y: gap=u.y-v.y
            elif v.direction==Direction.EAST and u.x>v.x: gap=u.x-v.x
            elif v.direction==Direction.WEST and u.x<v.x: gap=v.x-u.x
            else: continue
            if gap<best_gap: best_gap=gap; best=u
        return best

    def _gap(self,f:Vehicle,l:Vehicle)->float:
        if f.direction in (Direction.NORTH,Direction.SOUTH):
            return abs(f.y-l.y)-Config.CAR_L
        return abs(f.x-l.x)-Config.CAR_L

    def _should_stop(self,v:Vehicle)->bool:
        if v.vtype==VehicleType.EMERGENCY: return False
        if v.vtype==VehicleType.TRAM:
            st=self.ctrl.light_for(v.direction)
            return st!=LightState.GREEN
        st=self.ctrl.light_for(v.direction)
        if st==LightState.RED: return True
        if st==LightState.YELLOW:
            dist=self._dist_to_stop(v)
            stopping=(v.speed**2)/(2*Config.DECEL)+6.0
            return dist>stopping
        return False

    def _dist_to_stop(self,v:Vehicle)->float:
        if v.direction==Direction.NORTH: return v.y-self.stop_lines[Direction.NORTH]
        if v.direction==Direction.SOUTH: return self.stop_lines[Direction.SOUTH]-v.y
        if v.direction==Direction.EAST:  return self.stop_lines[Direction.EAST]-v.x
        return v.x-self.stop_lines[Direction.WEST]

    def _past_stop(self,v:Vehicle)->bool:
        return self._dist_to_stop(v)<=0.0

    def _in_box(self,v:Vehicle)->bool:
        return (self.cx-self.half<=v.x<=self.cx+self.half and self.cy-self.half<=v.y<=self.cy+self.half)

    # queues + PT sensing (FIXED implementation)
    def _queue_split(self)->Dict[Direction,Tuple[int,int]]:
        res={d:[0,0] for d in Direction}
        for v in self.vehicles:
            if v.vtype==VehicleType.TRAM: continue
            if v.speed<6.0 and not self._past_stop(v):
                dist=self._dist_to_stop(v)
                if dist<Config.QUEUE_NEAR:
                    res[v.direction][0] += 1
                else:
                    res[v.direction][1] += 1
        return {d:(res[d][0],res[d][1]) for d in Direction}

    def _closest_dirs(self,arr:List[Vehicle],maxd:float)->List[Direction]:
        best=None
        for v in arr:
            dist=math.hypot(v.x-self.cx,v.y-self.cy)
            if dist<=maxd and (best is None or dist<best[0]): best=(dist,v.direction)
        return [best[1]] if best else []

    def _pt_corridors(self,maxd:float)->List[str]:
        ns=False; ew=False
        for v in self.vehicles:
            if v.vtype not in (VehicleType.BUS,VehicleType.TRAM): continue
            dist=math.hypot(v.x-self.cx,v.y-self.cy)
            if dist>maxd: continue
            if v.vtype==VehicleType.TRAM: ew=True
            else:
                if v.direction in (Direction.NORTH,Direction.SOUTH): ns=True
                else: ew=True
        out=[]
        if ns: out.append("NS")
        if ew: out.append("EW")
        return out

    def _violations(self):
        for v in self.vehicles:
            if v.vtype!=VehicleType.CAR or v.violation_logged: continue
            if self._past_stop(v) and self.ctrl.light_for(v.direction)==LightState.RED:
                if random.random()<Config.AGGRESSIVE_VIOLATION_PROB:
                    v.violation_logged=True
                    self.metrics.violations+=1

    def _cull(self):
        m=80
        gone=[]
        for v in self.vehicles:
            if v.x<-m or v.x>Config.WINDOW_WIDTH+m or v.y<-m or v.y>Config.WINDOW_HEIGHT+m:
                gone.append(v)
        for v in gone:
            self.vehicles.remove(v)
            if v in self.emergencies: self.emergencies.remove(v)

# ---------------------- RENDERER ----------------------
class Renderer:
    def __init__(self,screen:pygame.Surface):
        self.screen=screen
        pygame.font.init()
        self.f8=pygame.font.Font(None,18)
        self.f12=pygame.font.Font(None,22)
        self.buttons: Dict[str, pygame.Rect] = {}
        self.spawn_buttons: Dict[str, pygame.Rect] = {}

    def draw(self,sim:Simulation, spawn_mode:str, bg_on:bool):
        self.screen.fill(Config.BG)
        self._roads(sim)
        self._signals(sim.ctrl)
        self._vehicles(sim.vehicles)
        self._walkers(sim.crossing)
        self._hud(sim, spawn_mode, bg_on)
        pygame.display.flip()

    def _roads(self,sim:Simulation):
        cx,cy,hi=sim.cx,sim.cy,sim.half
        pygame.draw.rect(self.screen,Config.ROAD,(cx-Config.LANE_WIDTH,0,Config.LANE_WIDTH*2,Config.WINDOW_HEIGHT))
        pygame.draw.rect(self.screen,Config.ROAD,(0,cy-Config.LANE_WIDTH,Config.WINDOW_WIDTH,Config.LANE_WIDTH*2))
        pygame.draw.rect(self.screen,Config.ROAD,(cx-hi,cy-hi,Config.INTERSECTION_SIZE,Config.INTERSECTION_SIZE))
        for y in range(0,cy-hi,20): pygame.draw.rect(self.screen,Config.LANE,(cx-1,y,2,10))
        for y in range(cy+hi,Config.WINDOW_HEIGHT,20): pygame.draw.rect(self.screen,Config.LANE,(cx-1,y,2,10))
        for x in range(0,cx-hi,20): pygame.draw.rect(self.screen,Config.LANE,(x,cy-1,10,2))
        for x in range(cx+hi,Config.WINDOW_WIDTH,20): pygame.draw.rect(self.screen,Config.LANE,(x,cy-1,10,2))
        for d,pos in sim.stop_lines.items():
            if d in (Direction.NORTH,Direction.SOUTH):
                pygame.draw.rect(self.screen,Config.STOP_LINE,(cx-Config.LANE_WIDTH,pos,Config.LANE_WIDTH*2,3))
            else:
                pygame.draw.rect(self.screen,Config.STOP_LINE,(pos,cy-Config.LANE_WIDTH,3,Config.LANE_WIDTH*2))
        cw=8
        for i in (-1,1):
            y=cy+i*hi
            for x in range(cx-hi,cx+hi,cw*2): pygame.draw.rect(self.screen,Config.CROSSWALK,(x,y-cw//2,cw,cw))
        for i in (-1,1):
            x=cx+i*hi
            for y in range(cy-hi,cy+hi,cw*2): pygame.draw.rect(self.screen,Config.CROSSWALK,(x-cw//2,y,cw,cw))
        # TRAM RAILS
        rail_y = cy
        pygame.draw.rect(self.screen,Config.RAIL,(0,rail_y-6,Config.WINDOW_WIDTH,4))
        pygame.draw.rect(self.screen,Config.RAIL,(0,rail_y+6,Config.WINDOW_WIDTH,4))
        for x in range(cx-hi-60,cx+hi+60,24):
            pygame.draw.rect(self.screen,Config.RAIL_TIE,(x,rail_y-10,4,20))

    def _signals(self,ctrl:Controller):
        cx,cy=Config.WINDOW_WIDTH//2,Config.WINDOW_HEIGHT//2
        L,S=14,24
        pos={Direction.NORTH:(cx+30,cy-50), Direction.SOUTH:(cx-30,cy+50),
             Direction.EAST:(cx+50,cy+30),   Direction.WEST:(cx-50,cy-30)}
        for d,(x,y) in pos.items():
            st=ctrl.light_for(d)
            pygame.draw.rect(self.screen,(55,55,55),(x-S,y-S,S*2,S*3))
            colors=[Config.RED,Config.YELLOW,Config.GREEN]
            for i,c in enumerate(colors):
                yy=y-S+i*S
                on=(st.value==i)  # RED=0, YELLOW=1, GREEN=2
                col=c if on else (c[0]//6,c[1]//6,c[2]//6)
                pygame.draw.circle(self.screen,col,(x,yy),L//2)

    def _vehicles(self,arr:List[Vehicle]):
        for v in arr:
            if v.vtype==VehicleType.EMERGENCY:
                color=Config.EMS; w,h=Config.CAR_W,Config.CAR_L; label="🚓"
            elif v.vtype==VehicleType.BUS:
                color=Config.BUS; w,h=Config.BUS_W,Config.BUS_L; label="🚌"
            elif v.vtype==VehicleType.TRAM:
                color=Config.TRAM
                if v.direction in (Direction.EAST, Direction.WEST):
                    w,h=Config.TRAM_L,Config.TRAM_W
                else:
                    w,h=Config.TRAM_W,Config.TRAM_L
                label="🚋"
            else:
                color=Config.CAR; w,h=Config.CAR_W,Config.CAR_L; label="🚗"
            rect=pygame.Rect(int(v.x-w//2),int(v.y-h//2),int(w),int(h))
            pygame.draw.rect(self.screen,color,rect,border_radius=4 if v.vtype==VehicleType.TRAM else 3)
            t=self.f8.render(label,True,(10,10,10))
            self.screen.blit(t,(rect.x+2,rect.y+2))

    def _walkers(self,people:List[Walker]):
        for w in people:
            col = Config.BIKE if w.is_bike else Config.PED
            r = 6 if w.is_bike else 5
            pygame.draw.circle(self.screen,col,(int(w.x),int(w.y)),r)
            t = self.f8.render("🚴" if w.is_bike else "🚶", True, (20,20,20))
            self.screen.blit(t,(int(w.x)-8,int(w.y)-18))

    def _legend_row(self,x,y,color,label,emoji):
        pygame.draw.rect(self.screen,color,(x,y,14,10))
        self.screen.blit(self.f8.render(f"{emoji}  {label}",True,Config.TEXT),(x+20,y-2))

    def _hud(self,sim:Simulation, spawn_mode:str, bg_on:bool):
        self.buttons.clear(); self.spawn_buttons.clear()
        x,y,w,h=10,10,380,590
        pygame.draw.rect(self.screen,Config.UI_BG,(x-6,y-6,w+12,h+12),border_radius=6)
        self.screen.blit(self.f12.render("Smart Traffic Control",True,Config.TEXT),(x,y)); y+=28

        left=self._left(sim.ctrl)
        self.screen.blit(self.f8.render(f"Phase: {sim.ctrl.phase.name}",True,Config.TEXT),(x,y)); y+=20
        self.screen.blit(self.f8.render(f"Time left: {left:.1f}s",True,Config.TEXT),(x,y)); y+=18

        y+=2; self.screen.blit(self.f8.render("Legend:",True,Config.TEXT),(x,y)); y+=18
        self._legend_row(x,y,Config.CAR,"blue = cars","🚗"); y+=16
        self._legend_row(x,y,Config.BUS,"orange = buses (soft priority)","🚌"); y+=16
        self._legend_row(x,y,Config.TRAM,"purple = tram (corridor priority)","🚋"); y+=16
        self._legend_row(x,y,Config.EMS,"red = emergency (instant green)","🚓"); y+=16
        self._legend_row(x,y,Config.PED,"white = pedestrians (walk)","🚶"); y+=16
        self._legend_row(x,y,Config.BIKE,"green = bicycles (walk)","🚴"); y+=20

        cars=sum(1 for v in sim.vehicles if v.vtype==VehicleType.CAR)
        buses=sum(1 for v in sim.vehicles if v.vtype==VehicleType.BUS)
        trams=sum(1 for v in sim.vehicles if v.vtype==VehicleType.TRAM)
        ems  =sum(1 for v in sim.vehicles if v.vtype==VehicleType.EMERGENCY)
        self.screen.blit(self.f8.render(f"On-screen: Cars {cars}  Buses {buses}  Trams {trams}  EMS {ems}",True,Config.TEXT),(x,y)); y+=20

        qs=sim._queue_split()
        self.screen.blit(self.f8.render("Pressure (near/far):",True,Config.TEXT),(x,y)); y+=18
        for d in (Direction.NORTH,Direction.SOUTH,Direction.EAST,Direction.WEST):
            near,far=qs[d]; total=near+far
            self._bar((x,y,230,12),min(1.0,total/10.0))
            self.screen.blit(self.f8.render(f"{d.name[:1]}: {near}/{far}",True,Config.TEXT),(x+240,y-4)); y+=16

        y+=4
        avg = f"{sim.metrics.avg_wait():.1f}s" if sim.metrics.vehicles_counted>0 else "--"
        mets=[f"Vehicles served: {sim.metrics.vehicles_served}",
              f"Avg wait: {avg}",
              f"Violations: {sim.metrics.violations}",
              f"Emergency events: {sim.metrics.emergency_preemptions}",
              f"Ped crossings: {sim.metrics.ped_crossings}",
              f"Phase changes: {sim.metrics.phase_changes}",
              f"Waiting (ped NS / EW): {sim.wait_ns} / {sim.wait_ew}",
              f"Bikes queued (NS / EW): {sim.bike_ns} / {sim.bike_ew}"]
        self.screen.blit(self.f8.render("Metrics:",True,Config.TEXT),(x,y)); y+=18
        for t in mets:
            self.screen.blit(self.f8.render(t,True,Config.TEXT),(x,y)); y+=16

        y+=6
        self.screen.blit(self.f8.render("Controls (clickable):",True,Config.TEXT),(x,y)); y+=18

        # spawn mode radio buttons
        modes=[("CAR","Spawn cars 🚗"),
               ("BUS","Spawn bus 🚌"),
               ("TRAM","Spawn tram 🚋 (both)"),
               ("EMS","Spawn emergency 🚓"),
               ("PEDS","Add pedestrians 🚶"),
               ("BIKES","Add bicycles 🚴")]
        for key,label in modes:
            rect=pygame.Rect(x, y, 260, 22)
            hovered = rect.collidepoint(pygame.mouse.get_pos())
            pygame.draw.rect(self.screen, Config.BTN_HL if (hovered or key==spawn_mode) else Config.BTN_BG, rect, border_radius=4)
            pygame.draw.rect(self.screen, Config.BTN_OUT, rect, 1, border_radius=4)
            self.screen.blit(self.f8.render(("● " if key==spawn_mode else "○ ")+label,True,Config.TEXT),(rect.x+8,rect.y+3))
            self.spawn_buttons[key]=rect
            y+=26

        # functional buttons
        btns=[("ped","Request walk (P)"),
              ("togglebg", f"BG traffic: {'ON' if bg_on else 'OFF'} (G)"),
              ("shot","Save screenshot (S)"),
              ("reset","Reset metrics (R)"),
              ("quit","Quit (ESC)")]
        for key,label in btns:
            rect=pygame.Rect(x, y, 260, 22)
            hovered=rect.collidepoint(pygame.mouse.get_pos())
            pygame.draw.rect(self.screen, Config.BTN_HL if hovered else Config.BTN_BG, rect, border_radius=4)
            pygame.draw.rect(self.screen, Config.BTN_OUT, rect, 1, border_radius=4)
            self.screen.blit(self.f8.render(label,True,Config.TEXT),(rect.x+8,rect.y+3))
            self.buttons[key]=rect
            y+=26

    def _t(self,font,s,pos,col): self.screen.blit(font.render(s,True,col),pos)
    def _bar(self,rect,frac):
        x,y,w,h=rect
        pygame.draw.rect(self.screen,Config.BAR_BG,(x,y,w,h),border_radius=3)
        pygame.draw.rect(self.screen,Config.BAR,(x,y,int(w*max(0.0,min(frac,1.0))),h),border_radius=3)
    def _left(self,c:Controller)->float:
        if c.phase in (TrafficPhase.NS_GREEN,TrafficPhase.EW_GREEN): return max(0.0,min(Config.MAX_GREEN,Config.MIN_GREEN+c.adapt)-c.t)
        if c.phase in (TrafficPhase.NS_YELLOW,TrafficPhase.EW_YELLOW): return max(0.0,Config.YELLOW_DURATION-c.t)
        if c.phase==TrafficPhase.ALL_RED: return max(0.0,Config.ALL_RED_DURATION-c.t)
        if c.phase==TrafficPhase.PED_WALK: return max(0.0,Config.PED_WALK_TIME-c.t)
        return 0.0

# ------------------------- APP ------------------------
class App:
    def __init__(self):
        pygame.init()
        flags = pygame.SCALED | pygame.DOUBLEBUF
        self.screen = pygame.display.set_mode((Config.WINDOW_WIDTH, Config.WINDOW_HEIGHT), flags)
        pygame.display.set_caption("Smart Traffic — clickable spawner + emoji legend")
        self.clock=pygame.time.Clock()
        self.sim=Simulation()
        self.r=Renderer(self.screen)
        self.running=True

        # UI state
        self.spawn_mode="CAR"   # CAR/BUS/TRAM/EMS/PEDS/BIKES

        pygame.event.set_allowed([pygame.QUIT, pygame.KEYDOWN, pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP])

    def run(self):
        while self.running:
            dt=self.clock.tick(Config.FPS)/1000.0
            dt=min(dt, 1.0/Config.FPS*3.0)
            self._events()
            self.sim.update(dt)
            self.r.draw(self.sim, self.spawn_mode, self.sim.bg_on)
        pygame.quit()

    # where to spawn based on click position
    def _direction_from_click(self, x:int, y:int) -> Direction:
        cx,cy=self.sim.cx,self.sim.cy
        dx=x-cx; dy=y-cy
        if abs(dx)>abs(dy):
            return Direction.EAST if dx>0 else Direction.WEST
        else:
            return Direction.SOUTH if dy>0 else Direction.NORTH

    def _handle_spawn_click(self, x:int, y:int):
        # ignore clicks inside HUD box
        if x < 400 and y < 620:  # HUD area
            return
        d=self._direction_from_click(x,y)
        if self.spawn_mode=="CAR":
            self.sim.spawn_vehicle(d,VehicleType.CAR)
        elif self.spawn_mode=="BUS":
            self.sim.spawn_vehicle(d,VehicleType.BUS)
        elif self.spawn_mode=="TRAM":
            self.sim.spawn_tram_both()
        elif self.spawn_mode=="EMS":
            self.sim.spawn_vehicle(d,VehicleType.EMERGENCY)
            self.sim.metrics.emergency_preemptions += 1
        elif self.spawn_mode=="PEDS":
            self.sim.add_peds(6); self.sim.request_ped()
        elif self.spawn_mode=="BIKES":
            self.sim.add_bikes(4); self.sim.request_ped()

    def _handle_action(self, action:str):
        if action=="ped":      self.sim.request_ped()
        elif action=="togglebg": self.sim.bg_on = not self.sim.bg_on
        elif action=="shot":   self._screenshot()
        elif action=="reset":  self.sim.metrics=Metrics()
        elif action=="quit":   self.running=False

    def _events(self):
        for e in pygame.event.get():
            if e.type==pygame.QUIT:
                self.running=False
            elif e.type==pygame.MOUSEBUTTONUP and e.button==1:
                mx,my=pygame.mouse.get_pos()
                # spawn-mode buttons
                for key,rect in self.r.spawn_buttons.items():
                    if rect.collidepoint((mx,my)):
                        self.spawn_mode=key; break
                # functional buttons
                for key,rect in self.r.buttons.items():
                    if rect.collidepoint((mx,my)):
                        self._handle_action(key); break
                else:
                    # click on road -> spawn
                    self._handle_spawn_click(mx,my)
            elif e.type==pygame.KEYDOWN:
                if e.key==pygame.K_ESCAPE: self._handle_action("quit")
                elif e.key==pygame.K_g:    self._handle_action("togglebg")
                elif e.key==pygame.K_p:    self._handle_action("ped")
                elif e.key==pygame.K_s:    self._handle_action("shot")
                elif e.key==pygame.K_r:    self._handle_action("reset")
                elif e.key==pygame.K_1:    self.spawn_mode="CAR"
                elif e.key==pygame.K_2:    self.spawn_mode="BUS"
                elif e.key==pygame.K_3:    self.spawn_mode="TRAM"
                elif e.key==pygame.K_4:    self.spawn_mode="EMS"
                elif e.key==pygame.K_5:    self.spawn_mode="PEDS"
                elif e.key==pygame.K_6:    self.spawn_mode="BIKES"

    def _screenshot(self):
        folder="screenshots"
        if not os.path.isdir(folder): folder="."
        name=os.path.join(folder,f"traffic_{int(time.time())}.png")
        pygame.image.save(self.screen,name)
        print("Screenshot:",name)

# ------------------------- MAIN -----------------------
def main():
    try:
        App().run()
    except KeyboardInterrupt:
        pygame.quit(); print("\nExited by user (Ctrl+C).")
    except SystemExit:
        pygame.quit(); print("\nExited.")

if __name__=="__main__":
    main()
