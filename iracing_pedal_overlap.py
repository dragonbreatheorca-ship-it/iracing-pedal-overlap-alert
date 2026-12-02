"""
iRacing Pedal Overlap Alert
---------------------------
Monitors iRacing telemetry and plays short tones when brake and throttle overlap.

Tones:
  * Throttle first, then brake applied  -> HIGH tone   (1300 Hz, double chirp)
  * Brake first, then throttle applied  -> LOW tone    (600 Hz, single longer beep)
  * Both applied at the same moment     -> MID tone    (950 Hz, single short beep)

Threshold (dropdown, percent):
  The pedal that was already down must be at or above the threshold at the moment
  the second pedal is applied, otherwise no alert is played.
  Example: threshold = 20 -> brake applied while throttle >= 20% triggers an alert,
  brake applied while throttle is 10% does not.

Setup (Windows):
  pip install pyirsdk
  python iracing_pedal_overlap.py

Notes:
  * By default the physical pedal values (ThrottleRaw / BrakeRaw) are used, so
    iRacing's automatic throttle blip on downshifts does not cause alerts.
  * "Applied" means a pedal rises above a small activation level (default 2%)
    so pedal noise/deadzone doesn't cause false triggers.
  * After an alert, the next one can only fire after the overlap is released
    (either pedal drops back below the activation level) and the selected
    cooldown (dropdown, 0.0 - 2.0 s) has passed.
"""

import queue
import threading
import time
import tkinter as tk
from tkinter import ttk

try:
    import irsdk
except ImportError:  # allow the UI to open with a helpful message
    irsdk = None

try:
    import winsound
except ImportError:  # non-Windows fallback (iRacing is Windows-only, but be graceful)
    winsound = None

# ----------------------------------------------------------------- config ---
POLL_HZ = 60
ACTIVATION = 0.02          # pedal counts as "applied" above 2%
RECONNECT_S = 1.0          # how often to retry connecting to iRacing
THRESHOLD_CHOICES = [str(p) for p in range(0, 100, 5)]  # 0..95
DEFAULT_THRESHOLD = "20"
# Minimum time between alerts, in seconds (selectable in the UI).
COOLDOWN_CHOICES = ["0.0", "0.1", "0.2", "0.3", "0.5", "0.75", "1.0", "1.5", "2.0"]
DEFAULT_COOLDOWN = "0.3"

# Each tone is a list of (frequency_hz, duration_ms) beeps.
TONES = {
    "throttle_then_brake": [(1300, 60), (1300, 60)],   # high double chirp
    "brake_then_throttle": [(600, 160)],               # low single beep
    "simultaneous":        [(950, 90)],                # mid short beep
}
TONE_LABELS = {
    "throttle_then_brake": "Throttle \u2192 Brake",
    "brake_then_throttle": "Brake \u2192 Throttle",
    "simultaneous": "Simultaneous",
}


# ------------------------------------------------------------------ audio ---
class TonePlayer:
    """Plays tones on a background thread so telemetry polling never blocks."""

    def __init__(self):
        self._q = queue.Queue()
        threading.Thread(target=self._worker, daemon=True).start()

    def play(self, name):
        # Drop alerts if one is still queued, to avoid a backlog of beeps.
        if self._q.qsize() < 2:
            self._q.put(name)

    def _worker(self):
        while True:
            name = self._q.get()
            for freq, ms in TONES[name]:
                if winsound:
                    winsound.Beep(freq, ms)
                else:
                    print("\a", end="", flush=True)
                    time.sleep(ms / 1000)
                time.sleep(0.02)


# ------------------------------------------------------------ overlap logic ---
class OverlapDetector:
    """Edge-based detector. Returns a tone name when an overlap event occurs."""

    def __init__(self):
        self.prev_t = 0.0
        self.prev_b = 0.0
        self.last_alert = 0.0
        self.armed = True   # re-armed once the overlap is released

    def update(self, throttle, brake, threshold_pct, now, cooldown_s):
        thr = threshold_pct / 100.0
        t_on = throttle > ACTIVATION
        b_on = brake > ACTIVATION
        p_t_on = self.prev_t > ACTIVATION
        p_b_on = self.prev_b > ACTIVATION

        event = None

        if not (t_on and b_on):
            self.armed = True   # overlap released
        elif self.armed and not (p_t_on and p_b_on):
            # Both are now down, and they weren't both down last sample:
            # this is the moment the overlap began.
            if p_t_on and not p_b_on:
                # Throttle was already down, brake just applied.
                if self.prev_t >= thr:
                    event = "throttle_then_brake"
            elif p_b_on and not p_t_on:
                # Brake was already down, throttle just applied.
                if self.prev_b >= thr:
                    event = "brake_then_throttle"
            else:
                # Neither was down: both applied within the same sample.
                if throttle >= thr and brake >= thr:
                    event = "simultaneous"

            # Whether or not we alert, this overlap has now been "seen".
            self.armed = False

        if event and (now - self.last_alert) < cooldown_s:
            event = None
        if event:
            self.last_alert = now

        self.prev_t, self.prev_b = throttle, brake
        return event


# --------------------------------------------------------------------- UI ---
class App:
    def __init__(self, root):
        self.root = root
        root.title("iRacing Pedal Overlap Alert")
        root.resizable(False, False)

        self.player = TonePlayer()
        self.detector = OverlapDetector()
        self.ir = irsdk.IRSDK() if irsdk else None
        self.connected = False
        self.last_connect_try = 0.0

        self.threshold_var = tk.StringVar(value=DEFAULT_THRESHOLD)
        self.cooldown_var = tk.StringVar(value=DEFAULT_COOLDOWN)
        self.enabled_var = tk.BooleanVar(value=True)
        self.raw_var = tk.BooleanVar(value=True)
        self.status_var = tk.StringVar(value="Waiting for iRacing...")
        self.last_event_var = tk.StringVar(value="Last alert: none")
        self.alert_count = 0

        self._build_ui()
        if not irsdk:
            self.status_var.set("pyirsdk not installed: run  pip install pyirsdk")
        self._tick()

    def _build_ui(self):
        pad = {"padx": 10, "pady": 4}
        frm = ttk.Frame(self.root, padding=10)
        frm.grid()

        ttk.Label(frm, textvariable=self.status_var).grid(
            row=0, column=0, columnspan=3, sticky="w", **pad)

        ttk.Label(frm, text="Threshold (%):").grid(row=1, column=0, sticky="w", **pad)
        combo = ttk.Combobox(frm, textvariable=self.threshold_var,
                             values=THRESHOLD_CHOICES, width=6, state="readonly")
        combo.grid(row=1, column=1, sticky="w", **pad)
        ttk.Checkbutton(frm, text="Alerts on", variable=self.enabled_var).grid(
            row=1, column=2, sticky="w", **pad)

        ttk.Label(frm, text="Cooldown (s):").grid(row=2, column=0, sticky="w", **pad)
        cd_combo = ttk.Combobox(frm, textvariable=self.cooldown_var,
                                values=COOLDOWN_CHOICES, width=6, state="readonly")
        cd_combo.grid(row=2, column=1, sticky="w", **pad)

        ttk.Label(frm, text="Throttle").grid(row=3, column=0, sticky="w", **pad)
        self.t_bar = ttk.Progressbar(frm, length=220, maximum=100)
        self.t_bar.grid(row=3, column=1, columnspan=2, **pad)

        ttk.Label(frm, text="Brake").grid(row=4, column=0, sticky="w", **pad)
        self.b_bar = ttk.Progressbar(frm, length=220, maximum=100)
        self.b_bar.grid(row=4, column=1, columnspan=2, **pad)

        ttk.Label(frm, textvariable=self.last_event_var).grid(
            row=5, column=0, columnspan=3, sticky="w", **pad)

        ttk.Label(frm, text="Test tones:").grid(row=6, column=0, sticky="w", **pad)
        btns = ttk.Frame(frm)
        btns.grid(row=6, column=1, columnspan=2, sticky="w")
        for key, label in TONE_LABELS.items():
            ttk.Button(btns, text=label, command=lambda k=key: self.player.play(k)
                       ).pack(side="left", padx=2)

        ttk.Checkbutton(
            frm, text="Use raw pedal input (ignores auto-blip on downshifts)",
            variable=self.raw_var
        ).grid(row=7, column=0, columnspan=3, sticky="w", **pad)

        self.root.attributes("-topmost", True)

    # ---- iRacing connection ------------------------------------------------
    def _ensure_connection(self, now):
        if not self.ir:
            return False
        if self.connected:
            if not (self.ir.is_initialized and self.ir.is_connected):
                self.connected = False
                self.ir.shutdown()
                self.status_var.set("iRacing disconnected. Waiting...")
        elif now - self.last_connect_try >= RECONNECT_S:
            self.last_connect_try = now
            if self.ir.startup() and self.ir.is_initialized and self.ir.is_connected:
                self.connected = True
                self.status_var.set("Connected to iRacing")
        return self.connected

    # ---- main loop ---------------------------------------------------------
    def _tick(self):
        now = time.time()
        if self._ensure_connection(now):
            try:
                throttle = brake = None
                if self.raw_var.get():
                    # Physical pedal position: unaffected by the sim's auto-blip.
                    throttle = self.ir["ThrottleRaw"]
                    brake = self.ir["BrakeRaw"]
                if throttle is None or brake is None:
                    throttle = self.ir["Throttle"]
                    brake = self.ir["Brake"]
                throttle = float(throttle or 0.0)
                brake = float(brake or 0.0)
            except Exception:
                throttle = brake = 0.0

            self.t_bar["value"] = throttle * 100
            self.b_bar["value"] = brake * 100

            event = self.detector.update(
                throttle, brake, int(self.threshold_var.get()), now,
                float(self.cooldown_var.get()))
            if event and self.enabled_var.get():
                self.player.play(event)
                self.alert_count += 1
                self.last_event_var.set(
                    f"Last alert: {TONE_LABELS[event]}  (#{self.alert_count})")
        else:
            self.t_bar["value"] = 0
            self.b_bar["value"] = 0

        self.root.after(int(1000 / POLL_HZ), self._tick)

    def close(self):
        if self.ir:
            try:
                self.ir.shutdown()
            except Exception:
                pass
        self.root.destroy()


def main():
    root = tk.Tk()
    app = App(root)
    root.protocol("WM_DELETE_WINDOW", app.close)
    root.mainloop()


if __name__ == "__main__":
    main()
