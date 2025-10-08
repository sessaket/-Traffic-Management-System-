# file: traffic_sim.py
# Simple traffic light simulator (cars + pedestrian + tram/bus priority)
# No hardware required; uses Tkinter GUI.

import tkinter as tk
import time

# ======= timings (seconds) =======
MIN_GREEN = 10
MAX_GREEN = 35
YELLOW = 3
ALL_RED = 1
PED_WALK = 7
PED_CLEAR = 10   # "flashing" don't-walk simulated by blinking text

TICK_MS = 100    # scheduler tick (ms)

# States
NS_GREEN, NS_YELLOW, ALL_RED_1, PED_WALKING, PED_CLEARING, EW_GREEN, EW_YELLOW, ALL_RED_2 = range(8)

class TrafficSim:
    def __init__(self, root):
        self.root = root
        root.title("Traffic Light Simulator — NS/EW + Pedestrian + Tram Priority")

        # Flags
        self.ped_requested = False
        self.tram_detected = False

        # Canvas for drawing lights
        self.c = tk.Canvas(root, width=700, height=420, highlightthickness=0)
        self.c.grid(row=0, column=0, columnspan=3, padx=12, pady=12)

        # Buttons
        self.btn_ped = tk.Button(root, text="Pedestrian Request", command=self.request_ped, width=20)
        self.btn_tram = tk.Button(root, text="Tram/Bus Detected", command=self.detect_tram, width=20)
        self.btn_ped.grid(row=1, column=0, padx=12, pady=(0,12), sticky="w")
        self.btn_tram.grid(row=1, column=1, padx=12, pady=(0,12))

        # Status label
        self.status = tk.Label(root, text="", font=("Segoe UI", 12))
        self.status.grid(row=1, column=2, padx=12, pady=(0,12), sticky="e")

        # Draw lamp housings (positions)
        # Left cluster = NS direction; Right cluster = EW direction
        self.ns_lamps = self.draw_veh_cluster(120, 120, label="NS")
        self.ew_lamps = self.draw_veh_cluster(580, 120, label="EW")
        self.ped_group = self.draw_ped_cluster(350, 315)

        # FSM
        self.state = NS_GREEN
        self.state_t0 = time.time()

        self.render()  # initial paint
        self.tick()    # start loop

    # ---------- UI drawing helpers ----------
    def draw_veh_cluster(self, x, y, label=""):
        # returns dict with 'R','Y','G' oval ids
        self.c.create_text(x, y-70, text=f"{label} vehicles", font=("Segoe UI", 12, "bold"))
        r = self.c.create_oval(x-20, y-20, x+20, y+20, fill="gray25", outline="")
        yel = self.c.create_oval(x-20, y+35, x+20, y+75, fill="gray25", outline="")
        g = self.c.create_oval(x-20, y+90, x+20, y+130, fill="gray25", outline="")
        return {"R": r, "Y": yel, "G": g}

    def draw_ped_cluster(self, x, y):
        self.c.create_text(x, y-60, text="Pedestrians", font=("Segoe UI", 12, "bold"))
        dw = self.c.create_rectangle(x-70, y-20, x, y+20, fill="gray25", outline="")
        wk = self.c.create_rectangle(x+10, y-20, x+80, y+20, fill="gray25", outline="")
        self.c.create_text(x-35, y+38, text="DON'T WALK", font=("Segoe UI", 10))
        self.c.create_text(x+45, y+38, text="WALK", font=("Segoe UI", 10))
        return {"DW": dw, "WK": wk}

    def set_veh(self, cluster, r=False, y=False, g=False):
        self.c.itemconfig(cluster["R"], fill="red" if r else "gray25")
        self.c.itemconfig(cluster["Y"], fill="yellow" if y else "gray25")
        self.c.itemconfig(cluster["G"], fill="green" if g else "gray25")

    def set_ped(self, walk=False, dont=False, blink=False):
        if blink:
            now = int(time.time() * 1000)
            on = (now // 300) % 2 == 0
            self.c.itemconfig(self.ped_group["WK"], fill="green" if on else "gray25")
        else:
            self.c.itemconfig(self.ped_group["WK"], fill="green" if walk else "gray25")
        self.c.itemconfig(self.ped_group["DW"], fill="tomato" if dont else "gray25")

    # ---------- Buttons ----------
    def request_ped(self):
        self.ped_requested = True

    def detect_tram(self):
        self.tram_detected = True

    # ---------- FSM helpers ----------
    def elapsed(self):
        return time.time() - self.state_t0

    def goto(self, new_state):
        self.state = new_state
        self.state_t0 = time.time()

    # ---------- Main tick ----------
    def tick(self):
        e = self.elapsed()

        if self.state == NS_GREEN:
            self.set_veh(self.ns_lamps, r=False, y=False, g=True)
            self.set_veh(self.ew_lamps, r=True, y=False, g=False)
            self.set_ped(walk=False, dont=True)
            self.status.config(text=f"State: NS_GREEN  t={e:.1f}s  tram={self.tram_detected}  ped_req={self.ped_requested}")
            if e < MIN_GREEN:
                pass
            else:
                if self.tram_detected and e < MAX_GREEN:
                    pass  # extend green
                elif self.ped_requested or e >= MAX_GREEN:
                    self.goto(NS_YELLOW)

        elif self.state == NS_YELLOW:
            self.set_veh(self.ns_lamps, r=False, y=True, g=False)
            self.set_veh(self.ew_lamps, r=True, y=False, g=False)
            self.set_ped(walk=False, dont=True)
            self.status.config(text="State: NS_YELLOW")
            if e >= YELLOW:
                if self.ped_requested:
                    self.goto(ALL_RED_1)
                else:
                    self.goto(ALL_RED_2)

        elif self.state == ALL_RED_1:
            self.set_veh(self.ns_lamps, r=True, y=False, g=False)
            self.set_veh(self.ew_lamps, r=True, y=False, g=False)
            self.set_ped(walk=False, dont=True)
            self.status.config(text="State: ALL_RED before PED")
            if e >= ALL_RED:
                self.goto(PED_WALKING)

        elif self.state == PED_WALKING:
            self.set_veh(self.ns_lamps, r=True, y=False, g=False)
            self.set_veh(self.ew_lamps, r=True, y=False, g=False)
            self.set_ped(walk=True, dont=False)
            self.status.config(text="State: PED_WALK")
            if e >= PED_WALK:
                self.goto(PED_CLEARING)

        elif self.state == PED_CLEARING:
            self.set_veh(self.ns_lamps, r=True, y=False, g=False)
            self.set_veh(self.ew_lamps, r=True, y=False, g=False)
            self.set_ped(walk=False, dont=True, blink=True)
            self.status.config(text="State: PED_CLEAR")
            if e >= PED_CLEAR:
                self.ped_requested = False
                self.goto(ALL_RED_2)

        elif self.state == EW_GREEN:
            self.set_veh(self.ns_lamps, r=True, y=False, g=False)
            self.set_veh(self.ew_lamps, r=False, y=False, g=True)
            self.set_ped(walk=False, dont=True)
            self.status.config(text=f"State: EW_GREEN  t={e:.1f}s  tram={self.tram_detected}  ped_req={self.ped_requested}")
            if e < MIN_GREEN:
                pass
            else:
                if not self.tram_detected and e < MAX_GREEN and not self.ped_requested:
                    pass
                else:
                    self.goto(EW_YELLOW)

        elif self.state == EW_YELLOW:
            self.set_veh(self.ns_lamps, r=True, y=False, g=False)
            self.set_veh(self.ew_lamps, r=False, y=True, g=False)
            self.set_ped(walk=False, dont=True)
            self.status.config(text="State: EW_YELLOW")
            if e >= YELLOW:
                self.goto(ALL_RED_2)

        elif self.state == ALL_RED_2:
            self.set_veh(self.ns_lamps, r=True, y=False, g=False)
            self.set_veh(self.ew_lamps, r=True, y=False, g=False)
            self.set_ped(walk=False, dont=True)
            self.status.config(text="State: ALL_RED")
            if e >= ALL_RED:
                if self.state_before_all_red_was_ew():
                    self.tram_detected = False  # consumed
                    self.goto(NS_GREEN)
                else:
                    self.goto(EW_GREEN)

        self.render()
        self.root.after(TICK_MS, self.tick)

    def state_before_all_red_was_ew(self):
        last = self.status.cget("text")
        return "EW_YELLOW" in last

    def render(self):
        pass

if __name__ == "__main__":
    root = tk.Tk()
    app = TrafficSim(root)
    root.mainloop()
