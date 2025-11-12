#0 = PC / Test mode   (use saved videos, no GPIO)
# 1 = Raspberry Pi     (use real camera + IR/flash LEDs)
RUN_MODE = 0

import tkinter as tk
from tkinter import font
import multiprocessing
import time, platform
import os
import base64
import requests
import threading
from datetime import datetime
import io
import matplotlib
matplotlib.use("Agg")  # render off-screen (no popups)
import matplotlib.pyplot as plt

# --- API endpoint config ---
PATIENTS_API_URL = os.environ.get(
    'PATIENTS_API_URL',
    'http://192.168.0.114:3000/api/active_patient'
)

METRICS_API_URL = os.environ.get(
    "METRICS_API_URL",
    "http://192.168.0.114:3000/api/store_report"  # <-- your Express route (kept in case you reuse it later)
)

def make_metrics_payload(m, eye=None, extra=None):
    payload = {
        "timestamp": int(time.time()),
        "device": {"model": "Raspberry Pi 5", "platform": platform.platform()},
        "metrics": {
            "min_size_mm": float(m["min_size"]),
            "max_size_mm": float(m["max_size"]),
            "percentage_change_pct": float(m["pct_change"]),
            "dilation_time_s": float(m["dilation_time"]),
            "contraction_time_s": float(m["contraction_time"]),
            "dilation_speed_mm_s": float(m["dilation_speed"]),
            "contraction_speed_mm_s": float(m["contraction_speed"]),
        }
    }
    if eye:
        payload["eye"] = eye
    if extra:
        payload.update(extra)
    return payload

def send_metrics_json(payload):
    try:
        resp = requests.post(METRICS_API_URL, json=payload, timeout=10)
        resp.raise_for_status()
        try:
            return resp.json()
        except ValueError:
            return resp.text
    except Exception as e:
        print("Upload failed:", e)
        return {"error": str(e)}

# === Send the table rows as JSON ===
TABLE_API_URL = os.environ.get(
    "TABLE_API_URL",
    "http://192.168.0.114:3000/api/store_report"  # adjust to your server route
)

# Folder where tables/graphs will be saved (for your "Graph" button saves)
SAVE_DIR = "/home/parag/pupil_plots"
os.makedirs(SAVE_DIR, exist_ok=True)


def send_table_rows(table_rows, patient_id=None, eye=None):
    """
    Send the table_rows as JSON object (key:value) instead of array-of-arrays.
    """
    # convert [["Label", "Value"], ...] -> {"Label": "Value", ...}
    table_dict = {label: value for label, value in table_rows}

    payload = {
        "patient_id": patient_id,
        "eye": eye,
        "table": table_dict,   # now JSON object
        "timestamp": int(time.time()),
    }
    try:
        resp = requests.post(TABLE_API_URL, json=payload, timeout=10)
        resp.raise_for_status()
        try:
            return resp.json()
        except ValueError:
            return resp.text
    except Exception as e:
        print("Table upload failed:", e)
        return {"error": str(e)}

# ---------------- Mock hardware (for non-RPi dev) ----------------
try:
    import RPi.GPIO as GPIO
    import IR  # Your IR script
except (ImportError, RuntimeError):
    print("Warning: RPi.GPIO or IR module not found. Using mock GPIO setup.")

    class MockGPIO:
        BCM = "bcm"
        IN = "in"
        PUD_UP = "pud_up"
        FALLING = "falling"

        def setmode(self, mode): pass
        def setup(self, pin, direction, pull_up_down=None): pass
        def add_event_detect(self, pin, edge, callback, bouncetime): pass
        def cleanup(self): print("Mock GPIO: Cleanup")

    GPIO = MockGPIO()

    class MockIRController:
        def __init__(self): self.gpio_setup = False
        def setup(self): self.gpio_setup = True; print("Mock IR: Setup")
        def turn_on_ir(self): print("Mock IR: ON")
        def turn_off_ir(self): print("Mock IR: OFF")
        def blink_flash(self): print("Mock Flash: Blinking")
        def blink_flash(self, duration): print(f"Mock Flash: Blinking for {duration}s")
        def cleanup(self): self.gpio_setup = False; print("Mock IR: Cleanup")

    # expose IR.IRController API
    class IR:
        IRController = MockIRController

import realtime

def table_rows_to_m(rows):
    """
    Convert table_rows = [[label, value_str], ...] -> dict m with floats.
    """
    label_map = {
        "Min Size (mm)": "min_size",
        "Max Size (mm)": "max_size",
        "Percentage Change (%)": "pct_change",
        "Dilation Time (s)": "dilation_time",
        "Contraction Time (s)": "contraction_time",
        "Dilation Speed (mm/s)": "dilation_speed",
        "Contraction Speed (mm/s)": "contraction_speed",
    }
    m = {}
    for label, val in rows:
        key = label_map.get(label)
        if not key:
            continue
        s = str(val).replace("%", "").strip()
        try:
            m[key] = float(s)
        except ValueError:
            m[key] = None
    return m

def rows_to_dict(table_rows, image_url=None):
    """
    Convert [["Label", "Value"], ...] into the JSON structure your schema wants.
    Optionally include image URL or base64 string.
    """
    mapping = {
        "Min Size (mm)": "Min_Size",
        "Max Size (mm)": "Max_Size",
        "Percentage Change (%)": "Percentage",
        "Dilation Time (s)": "Dilation_Time",
        "Dilation Speed (mm/s)": "Dilation_Speed",
        "Contraction Time (s)": "Contraction_Time",
        "Contraction Speed (mm/s)": "Contraction_Speed",
    }
    result = {}
    for label, value in table_rows:
        key = mapping.get(label)
        if key:
            result[key] = value
    if image_url:
        result["image"] = image_url
    return result

def render_graph_b64(timestamps, sizes, title="Pupil Dynamics"):
    """
    Make a simple time-series PNG (off-screen), return as data URL "data:image/png;base64,..."
    """
    if not timestamps or not sizes:
        return None
    try:
        fig = plt.figure(figsize=(6, 4), dpi=150)
        ax = fig.add_subplot(111)
        ax.plot(timestamps, sizes)
        ax.set_xlabel("Time (s)")
        ax.set_ylabel("Pupil Size (mm)")
        ax.set_title(title)
        fig.tight_layout()
        # ✅ Fix double zero (force both axes to start from same origin)
        ax.set_xlim(left=0)
        ax.set_ylim(bottom=0)


        buf = io.BytesIO()
        fig.savefig(buf, format="png")
        plt.close(fig)
        buf.seek(0)
        b64 = base64.b64encode(buf.read()).decode("ascii")
        return f"data:image/png;base64,{b64}"
    except Exception as e:
        print("render_graph_b64 failed:", e)
        try:
            plt.close(fig)
        except Exception:
            pass
        return None

# ---------- PRI helper (adds 0–5 with interpretation to the table) ----------
def _clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))

def _to_float_safe(val):
    try:
        return float(str(val).replace("%", "").strip())
    except Exception:
        return None

def augment_metrics_with_pri(table_rows):
    """
    From existing rows, compute a simple PRI (0..5) and append:
    ("Reactivity Index (PRI)", "X.X / 5  →  Normal|Borderline|Abnormal")
    Logic uses available metrics only (robust to missing values).
    """
    # Extract values safely
    labels = dict(table_rows)
    pct = _to_float_safe(labels.get("Percentage Change (%)"))
    d_speed = _to_float_safe(labels.get("Dilation Speed (mm/s)"))
    c_speed = _to_float_safe(labels.get("Contraction Speed (mm/s)"))
    d_time = _to_float_safe(labels.get("Dilation Time (s)"))
    c_time = _to_float_safe(labels.get("Contraction Time (s)"))

    comps = []

    if pct is not None:
        # 50%+ change considered brisk (score 1.0)
        comps.append(_clamp(pct / 50.0, 0.0, 1.0))

    # Average speed; ~3 mm/s or more considered brisk
    speeds = [v for v in (d_speed, c_speed) if v is not None]
    if speeds:
        avg_speed = sum(speeds) / len(speeds)
        comps.append(_clamp(avg_speed / 3.0, 0.0, 1.0))

    # Faster times better; 0s -> 1.0, 2s -> 0.0 (linear clamp)
    times = [v for v in (d_time, c_time) if v is not None]
    if times:
        avg_time = sum(times) / len(times)
        comps.append(_clamp((2.0 - avg_time) / 2.0, 0.0, 1.0))

    if not comps:
        # If nothing to compute from, skip adding PRI
        return table_rows

    avg = sum(comps) / len(comps)
    pri = round(5.0 * avg, 1)

    if pri >= 3.0:
        label = "Normal"
    elif pri >= 1.0:
        label = "Borderline"
    else:
        label = "Abnormal"

    new_rows = list(table_rows)
    new_rows.append(("Reactivity Index (PRI)", f"{pri:.1f} / 5  \u2192  {label}"))
    return new_rows

# ---------------- Main App ----------------
class PupillometerApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Pupillometer")

        # Initialize the IR module instance
        self.ir_controller = IR.IRController()

        self.colors = {
            "bg_primary": "#FFFFFF",
            "bg_secondary": "#F0F4F8",
            "accent": "#007BFF",
            "text": "#212529",
            "text_light": "#FFFFFF",
            "highlight": "#BDE0FE",
            "disabled": "#a9a9a9"
        }
        self.fonts = {
            "header": font.Font(family="Helvetica", size=24, weight="bold"),
            "label": font.Font(family="Helvetica", size=14),
            "button": font.Font(family="Helvetica", size=16, weight="bold"),
            "entry": font.Font(family="Helvetica", size=14)
        }

        # --- Navigation and GPIO ---
        self.nav_map = {}
        self.focused_widget = None
        self.active_frame_widgets = []
        self.setup_gpio_controls()

        # --- Multiprocessing ---
        self.process = None
        self.data_queue = multiprocessing.Queue()
        self.stop_event = multiprocessing.Event()

        # --- Patients (loaded via API on Refresh) ---
        self.patients = []
        self.fetch_patients_from_api()  # <-- optional, preloads list at startup

        # --- Session State Variables ---
        self.reset_session_state()

        # --- Frame Setup ---
        self.container = tk.Frame(root, bg=self.colors['bg_primary'])
        self.container.pack(fill="both", expand=True)
        self.container.grid_rowconfigure(0, weight=1)
        self.container.grid_columnconfigure(0, weight=1)

        self.frames = {}
        for F in (SelectPatientPage, AssessmentPage, AnalysisPage, InterimReportPage, FinalReportPage):
            frame = F(self.container, self)
            self.frames[F] = frame
            frame.grid(row=0, column=0, sticky="nsew")

        self.current_page = None
        self.current_frame = None
        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)
        self.show_frame(SelectPatientPage)

    def show_notice(self, text, title=None):
        """
        Pop-ups removed: just log to console; do not display overlay.
        """
        print(f"[Notice] {text}")

    def reset_session_state(self):
        """Resets all data related to a single patient test session."""
        print("Resetting session state.")
        self.current_patient = None
        self.current_eye = None  # 'Left' or 'Right'
        self.last_analysis_result = None
        self.left_eye_results = None
        self.right_eye_results = None   # <-- fixed typo
        self.left_m = None
        self.right_m = None

    def setup_gpio_controls(self):
        # Only navigation controls here. IR controls are handled per test.
        GPIO.setmode(GPIO.BCM)
        gpio_map = {5: 'up', 6: 'down', 20: 'left', 21: 'right', 26: 'select'}
        for pin, direction in gpio_map.items():
            GPIO.setup(pin, GPIO.IN, pull_up_down=GPIO.PUD_UP)
            GPIO.add_event_detect(
                pin,
                GPIO.FALLING,
                callback=lambda ch, dir=direction: self.handle_gpio_input(dir),
                bouncetime=300
            )

    def handle_gpio_input(self, direction):
        if direction == 'select':
            try:
                if realtime.close_plot():
                    self.go_home()
                    return
            except Exception as e:
                print(f"Error checking for plots to close: {e}")
            self.select_widget()
        else:
            self.navigate(direction)

    def highlight_widget(self):
        for widget in self.active_frame_widgets:
            is_focused = widget == self.focused_widget
            if isinstance(widget, tk.Button):
                default_bg = self.colors['accent'] if widget.cget('state') == 'normal' else self.colors['disabled']
                widget.config(bg=self.colors['highlight'] if is_focused else default_bg)

    def navigate(self, direction):
        if not self.focused_widget or not self.nav_map:
            if self.active_frame_widgets:
                self.focused_widget = next((w for w in self.active_frame_widgets if w.cget('state') != 'disabled'),
                                           self.active_frame_widgets[0])
        elif self.focused_widget in self.nav_map:
            nav_options = self.nav_map[self.focused_widget]
            if direction in nav_options:
                next_widget = nav_options[direction]
                if next_widget.cget('state') != 'disabled':
                    self.focused_widget = next_widget
        self.highlight_widget()
        if self.focused_widget:
            self.focused_widget.focus_set()

    def select_widget(self):
        if self.focused_widget and hasattr(self.focused_widget, 'invoke'):
            self.focused_widget.invoke()

    def show_frame(self, page_class):
        frame = self.frames[page_class]
        if hasattr(frame, "update_content"):
            frame.update_content()   # <-- fixed indent
        frame.tkraise()
        self.current_page = page_class
        self.current_frame = frame
        self.nav_map = frame.get_nav_map()
        self.active_frame_widgets = frame.get_nav_widgets()
        self.focused_widget = next((w for w in self.active_frame_widgets if w.cget('state') != 'disabled'), None)
        self.highlight_widget()
        if self.focused_widget:
            self.focused_widget.focus_set()

    # ------ API fetch for patients ------
    def fetch_patients_from_api(self):
        """Fetch patients from local webapp API and update self.patients."""
        try:
            resp = requests.get(PATIENTS_API_URL, timeout=5)
            resp.raise_for_status()
            data = resp.json()
            print("Raw API response:", data)

            if isinstance(data, dict) and 'data' in data:
                data = data['data']

            patients = []
            if isinstance(data, list):
                for item in data:
                    name = (item.get('Name') or
                            item.get('name') or
                            item.get('full_name') or '').strip()

                    pid = item.get('PatientId')

                    if name and pid is not None:
                        # Store with key "PatientId" so later retrieval is consistent
                        patients.append({'PatientId': pid, 'name': name})

            self.patients = patients
            print(f"Mapped {len(patients)} patients -> {patients}")
            return len(patients)
        except Exception as e:
            print(f"Patient refresh failed: {e}")
            return None

    # ------ New Test Flow ------
    def select_patient(self, patient):
        """Starts a new session for the selected patient."""
        self.reset_session_state()
        self.current_patient = patient
        # Print PatientId in terminal when a patient is clicked
        print(f"Selected patient: {patient.get('name')}  PatientId={patient.get('PatientId')}")
        self.show_frame(AssessmentPage)

    def go_home(self):
        """Returns to the patient selection screen, clearing any active session."""
        self.reset_session_state()
        self.show_frame(SelectPatientPage)

    def start_realtime(self, eye):
        """
        Run pupil analysis.
        - PC mode (RUN_MODE = 0): use saved videos, no GPIO.
        - Pi mode (RUN_MODE = 1): use live camera and IR/flash LEDs.
        """
        if self.process is not None and self.process.is_alive():
            self.show_notice("A test is already running.")
            return

        self.current_eye = eye
        print(f"Starting assessment for {eye} eye.")
        self.show_frame(AnalysisPage)

        if RUN_MODE == 1:
            # Raspberry Pi live mode
            video_source = 0  # camera index
            self.ir_controller.setup()
            self.ir_controller.turn_on_ir()
            #time.sleep(1)
            self.ir_controller.blink_flash(1.0)
        else:
            # PC test mode (using recorded videos)
            LEFT_VIDEO_PATH  = "D:\\Nayan\\Pupillometer\\Videos\\WIN_20251016_11_00_05_Pro.mp4"
            RIGHT_VIDEO_PATH = "D:\\Nayan\\Pupillometer\\Videos\\37138351_2025-01-03_12-27-13.mp4"
            video_source = LEFT_VIDEO_PATH if eye == "Left" else RIGHT_VIDEO_PATH

        # ✅ Clear the stop event and launch realtime analysis
        self.stop_event.clear()

        # ✅ Eye label in lowercase ('left' or 'right')
        eye_label = 'left' if eye.lower().startswith('l') else 'right'

        # Always pass the selected eye label explicitly
        eye_label = "left" if eye.lower().startswith("l") else "right"

        self.process = multiprocessing.Process(
            target=realtime.process_video_and_analyze,
            args=(video_source, self.data_queue, self.stop_event, eye_label)
        )

        self.process.start()

        # ✅ Start polling for data from process
        self.root.after(100, self.check_process)


    def stop_realtime(self):
        if self.process and self.process.is_alive():
            print("Stop signal sent to analysis process.")
            self.frames[AnalysisPage].label.config(text="Stopping... Please wait.")
            self.stop_event.set()

        # ✅ Release IR hardware only when running on a Raspberry Pi
        if RUN_MODE == 1:
            self.ir_controller.turn_off_ir()
            self.ir_controller.cleanup()



    def check_process(self):
        if not self.process or not self.process.is_alive():
            if self.process:
                self.process.join()
                self.process = None
                try:
                    time_stamps, pupil_sizes, metrics = self.data_queue.get(timeout=1)
                    if time_stamps and pupil_sizes:
                        # ✅ Convert metrics dict → list of (label, value)
                        if isinstance(metrics, dict):
                            rows = [
                                ("Min Size (mm)", f"{metrics.get('min_size', 0):.2f}"),
                                ("Max Size (mm)", f"{metrics.get('max_size', 0):.2f}"),
                                ("Percentage Change (%)", f"{metrics.get('pct_change', 0):.2f}"),
                                ("Dilation Time (s)", f"{metrics.get('dilation_time', 0):.2f}"),
                                ("Contraction Time (s)", f"{metrics.get('contraction_time', 0):.2f}"),
                                ("Dilation Speed (mm/s)", f"{metrics.get('dilation_speed', 0):.2f}"),
                                ("Contraction Speed (mm/s)", f"{metrics.get('contraction_speed', 0):.2f}")
                                ("Latency (s)", f"{metrics.get('plr_latency', 0):.3f}")
                            ]
                        else:
                            rows = metrics  # already in (label, value) form

                        # ✅ Add PRI (Reactivity Index)
                        rows = augment_metrics_with_pri(rows)

                        self.last_analysis_result = {
                            "timestamps": time_stamps,
                            "sizes": pupil_sizes,
                            "metrics": rows
                        }
                        print(f"Data received for {self.current_eye} eye.")

                    else:
                        self.last_analysis_result = None
                        self.show_notice("No valid pupil data was collected.")
                except Exception as e:
                    print(f"Could not retrieve data from queue: {e}")
                    self.last_analysis_result = None
                    self.show_notice("No data was collected from the analysis.")
                self.show_frame(InterimReportPage)
        else:
            self.root.after(100, self.check_process)

    def save_and_continue(self):
        """Saves the interim result and decides where to go next."""
        if not self.last_analysis_result:
            self.show_notice("No result to save.")
            self.show_frame(AssessmentPage)
            return

        if self.current_eye == 'Left':
            self.left_eye_results = self.last_analysis_result
            try:
                self.left_m = table_rows_to_m(self.left_eye_results['metrics'])
            except Exception as e:
                print("Could not parse left metrics:", e)
                self.left_m = None
            print("Saved Left eye results.")
        elif self.current_eye == 'Right':
            self.right_eye_results = self.last_analysis_result
            try:
                self.right_m = table_rows_to_m(self.right_eye_results['metrics'])
            except Exception as e:
                print("Could not parse right metrics:", e)
                self.right_m = None
            print("Saved Right eye results.")

        # clear the interim result now that it's saved
        self.last_analysis_result = None

        # navigate next
        if self.left_eye_results and self.right_eye_results:
            print("Both eyes tested. Showing final report.")
            self.show_frame(FinalReportPage)
        else:
            print("One eye tested. Returning to assessment page.")
            self.show_frame(AssessmentPage)

    def show_final_graphs(self):
        """
        Display the graph and save BOTH a graph PNG and a table PNG for each eye.
        Files are saved into SAVE_DIR with timestamp-based names.
        """
        # If realtime opened any previous figure, ensure it's closed first
        realtime.close_plot()

        ts = int(time.time())
        outdir = SAVE_DIR  # "/home/parag/pupil_plots"

        # LEFT EYE
        if self.left_eye_results:
            # 1) DISPLAY + SAVE GRAPH
            realtime.plot_pupil_dynamics(
                self.left_eye_results['timestamps'],
                self.left_eye_results['sizes'],
                self.left_eye_results['metrics'],
                eye='Left',
                show=True,               # <-- display the graph
                plot_graph=True,         # <-- include graph
                plot_table=False,        # graph-only for this call
                save_path=f"{outdir}/{ts}_left_graph.png"   # <-- save graph image
            )
            # 2) SAVE TABLE IMAGE (no display)
            realtime.plot_pupil_dynamics(
                self.left_eye_results['timestamps'],
                self.left_eye_results['sizes'],
                self.left_eye_results['metrics'],
                eye='Left',
                show=False,
                plot_graph=False,
                plot_table=True,
                save_path=f"{outdir}/{ts}_left_table.png"   # <-- save table image
            )

        # RIGHT EYE
        if self.right_eye_results:
            # 1) DISPLAY + SAVE GRAPH
            realtime.plot_pupil_dynamics(
                self.right_eye_results['timestamps'],
                self.right_eye_results['sizes'],
                self.right_eye_results['metrics'],
                eye='Right',
                show=True,               # <-- display the graph
                plot_graph=True,         # <-- include graph
                plot_table=False,        # graph-only for this call
                save_path=f"{outdir}/{ts}_right_graph.png"  # <-- save graph image
            )
            # 2) SAVE TABLE IMAGE (no display)
            realtime.plot_pupil_dynamics(
                self.right_eye_results['timestamps'],
                self.right_eye_results['sizes'],
                self.right_eye_results['metrics'],
                eye='Right',
                show=False,
                plot_graph=False,
                plot_table=True,
                save_path=f"{outdir}/{ts}_right_table.png"  # <-- save table image
            )

    def upload_final_report(self):
        # Get numeric PatientId stored in current_patient
        patient_id = None
        if self.current_patient:
            patient_id = self.current_patient.get("PatientId")

        payload = {"PatientId": patient_id}

        # Build left JSON (metrics + graph)
        if self.left_eye_results and self.left_eye_results.get('metrics'):
            rows = self.left_eye_results['metrics']
            left_json = rows_to_dict(rows, image_url="https://example.com/images/left_eye.png")

            # render base64 graph from stored data (no UI change)
            lt = self.left_eye_results.get("timestamps")
            ls = self.left_eye_results.get("sizes")
            left_graph = render_graph_b64(lt, ls, title="Left Eye - Pupil Dynamics")
            if left_graph:
                left_json["graph"] = left_graph

            payload["left"] = left_json

        # Build right JSON (metrics + graph)
        if self.right_eye_results and self.right_eye_results.get('metrics'):
            rows = self.right_eye_results['metrics']
            right_json = rows_to_dict(rows, image_url="https://example.com/images/right_eye.png")

            rt = self.right_eye_results.get("timestamps")
            rs = self.right_eye_results.get("sizes")
            right_graph = render_graph_b64(rt, rs, title="Right Eye - Pupil Dynamics")
            if right_graph:
                right_json["graph"] = right_graph

            payload["right"] = right_json

        # Nothing to send?
        if ("left" not in payload) and ("right" not in payload):
            print("No data to upload.")
            self.show_notice("No table data to upload.")
            return

        def _uploader(doc):
            print("Uploading combined report (JSON with base64 graphs):")
            try:
                # Avoid printing the giant base64 strings to console
                debug_doc = {k: v for k, v in doc.items()}
                for side in ("left", "right"):
                    if side in debug_doc and "graph" in debug_doc[side]:
                        debug_doc[side] = {**debug_doc[side], "graph": f"<{side} graph base64, {len(doc[side]['graph'])} chars>"}
                print(debug_doc)

                resp = requests.post(TABLE_API_URL, json=doc, timeout=15)
                resp.raise_for_status()
                try:
                    print("Server response:", resp.json())
                except Exception:
                    print("Server response text:", resp.text)
            except Exception as e:
                print("Upload failed:", e)

        threading.Thread(target=_uploader, args=(payload,), daemon=True).start()

        self.show_notice("Uploading report…")

    # === Proceed button action ===
    def proceed_to_assessment(self):
        """
        Proceed directly to the eye selection page.
        If patients exist, auto-select the first; else continue with a placeholder.
        """
        if self.patients:
            self.select_patient(self.patients[0])
        else:
            self.reset_session_state()
            self.current_patient = {"name": "No Patient"}
            self.show_frame(AssessmentPage)

    # === NEW: Shutdown action for Final page ===
    def shutdown_pi(self):
        os.system("sudo shutdown now")

    def on_closing(self):
        try:
            GPIO.cleanup()
        except Exception as e:
            print(f"Error during final GPIO cleanup: {e}")

        if self.process and self.process.is_alive():
            self.stop_event.set()
            self.show_notice("Analysis stopping. The app will close.")
            self.root.after(1000, self.root.destroy)
        else:
            self.root.destroy()

# ---------------- Base Frame ----------------
class BaseFrame(tk.Frame):
    def __init__(self, parent, controller):
        super().__init__(parent, bg=controller.colors['bg_primary'])
        self.controller = controller
        self.nav_widgets = []
        self.nav_map = {}

        # Inline notice elements (kept for compatibility; not used)
        self.notice_frame = None
        self.notice_label = None
        self.notice_ok = None
        self._prev_nav_widgets = None
        self._prev_nav_map = None

    def get_nav_widgets(self): return self.nav_widgets
    def get_nav_map(self): return self.nav_map

    # ---- NOTICE SYSTEM DISABLED (no pop-ups/overlays) ----
    def _build_notice(self):
        # No UI overlay creation
        return

    def show_notice(self, text: str):
        # Log only; do not alter navigation or place any overlay
        print(f"[Notice] {text}")

    def hide_notice(self):
        # Nothing to hide since we don't show overlays anymore
        return

# ---------------- Select Patient Page ----------------
class SelectPatientPage(BaseFrame):
    def __init__(self, parent, controller):
        super().__init__(parent, controller)

        # --- Title ---
        tk.Label(self, text="Select Patient", font=controller.fonts['header'], bg=self.cget('bg')).pack(pady=(40, 20))

        # --- Patient List Frame (populated below) ---
        self.patient_frame = tk.Frame(self, bg=self.cget('bg'))
        self.patient_frame.pack(pady=20, fill="both", expand=True)

        # --- Bottom Frame for Action Buttons ---
        bottom_frame = tk.Frame(self, bg=self.cget('bg'))
        bottom_frame.pack(side="bottom", fill="x", anchor="s", pady=20, padx=20)

        # --- Refresh Button ---
        self.refresh_btn = tk.Button(bottom_frame, text="Refresh", font=controller.fonts['button'],
                                     bg=controller.colors['accent'], fg=controller.colors['text_light'],
                                     width=10, command=self.refresh_patient_list)
        self.refresh_btn.pack(side=tk.LEFT)

        # --- Proceed Button (right side of Refresh) ---
        self.proceed_btn = tk.Button(bottom_frame, text="Proceed", font=controller.fonts['button'],
                                     bg=controller.colors['accent'], fg=controller.colors['text_light'],
                                     width=10, command=controller.proceed_to_assessment)
        self.proceed_btn.pack(side=tk.RIGHT)

        self.update_content()

    def refresh_patient_list(self):
        print("Refreshing patient list...")
        count = self.controller.fetch_patients_from_api()
        self.update_content()
        if count is None:
            self.show_notice("Could not reach server.")
        elif count == 0:
            self.show_notice("No patients found.")
        else:
            self.show_notice(f"Patient list updated ({count}).")

    def update_content(self):
        for widget in self.patient_frame.winfo_children():
            widget.destroy()

        self.nav_widgets = []
        public_nav_map = {}

        patient_buttons = []
        for patient in self.controller.patients:
            btn = tk.Button(
                self.patient_frame,
                text=patient['name'],
                font=self.controller.fonts['button'],
                bg=self.controller.colors['accent'],
                fg=self.controller.colors['text_light'],
                width=25,
                command=lambda p=patient: self.controller.select_patient(p)
            )
            btn.pack(pady=10, ipady=8)
            patient_buttons.append(btn)

        # Focus order: all patient buttons, then Refresh, then Proceed
        self.nav_widgets.extend(patient_buttons)
        self.nav_widgets.append(self.refresh_btn)
        self.nav_widgets.append(self.proceed_btn)

        # Vertical nav among patient buttons
        for i, widget in enumerate(patient_buttons):
            public_nav_map[widget] = {}
            if i > 0:
                public_nav_map[widget]['up'] = patient_buttons[i - 1]
            if i < len(patient_buttons) - 1:
                public_nav_map[widget]['down'] = patient_buttons[i + 1]
            else:
                # Last patient goes down to Refresh
                public_nav_map[widget]['down'] = self.refresh_btn

        # Refresh nav
        if patient_buttons:
            public_nav_map[self.refresh_btn] = {'up': patient_buttons[-1], 'right': self.proceed_btn}
        else:
            public_nav_map[self.refresh_btn] = {'right': self.proceed_btn}

        # Proceed nav
        if patient_buttons:
            public_nav_map[self.proceed_btn] = {'left': self.refresh_btn, 'up': patient_buttons[-1]}
        else:
            public_nav_map[self.proceed_btn] = {'left': self.refresh_btn}

        self.nav_map = public_nav_map

# ---------------- Assessment Page ----------------
class AssessmentPage(BaseFrame):
    def __init__(self, parent, controller):
        super().__init__(parent, controller)
        self.patient_name_label = tk.Label(self, text="", font=controller.fonts['header'], bg=self.cget('bg'))
        self.patient_name_label.pack(pady=(80, 10))

        tk.Label(self, text="Select eye for Pupillometer Test", font=controller.fonts['label'],
                 bg=self.cget('bg')).pack(pady=(10, 40))

        button_frame = tk.Frame(self, bg=self.cget('bg'))
        button_frame.pack(pady=10)

        self.left_btn = tk.Button(button_frame, text="Left Eye", font=controller.fonts['button'],
                                  bg=controller.colors['accent'], fg=controller.colors['text_light'],
                                  width=12, height=2, command=lambda: controller.start_realtime("Left"))
        self.right_btn = tk.Button(button_frame, text="Right Eye", font=controller.fonts['button'],
                                   bg=controller.colors['accent'], fg=controller.colors['text_light'],
                                   width=12, height=2, command=lambda: controller.start_realtime("Right"))

        self.left_btn.pack(side=tk.LEFT, padx=20, ipady=10)
        self.right_btn.pack(side=tk.RIGHT, padx=20, ipady=10)

        self.back_btn = tk.Button(self, text="Back to Patient List", font=controller.fonts['button'],
                                  bg=controller.colors['accent'], fg=controller.colors['text_light'],
                                  width=25, height=2, command=controller.go_home)
        self.back_btn.pack(pady=30, ipady=5)

        self.nav_widgets = [self.left_btn, self.right_btn, self.back_btn]
        self.nav_map = {
            self.left_btn: {'right': self.right_btn, 'down': self.back_btn},
            self.right_btn: {'left': self.left_btn, 'down': self.back_btn},
            self.back_btn: {'up': self.left_btn}
        }

    def update_content(self):
        patient_name = self.controller.current_patient['name'] if self.controller.current_patient else "No Patient"
        self.patient_name_label.config(text=f"Patient: {patient_name}")

        if self.controller.left_eye_results:
            self.left_btn.config(state='disabled', bg=self.controller.colors['disabled'], text="Left Eye (Done)")
        else:
            self.left_btn.config(state='normal', bg=self.controller.colors['accent'], text="Left Eye")

        if self.controller.right_eye_results:
            self.right_btn.config(state='disabled', bg=self.controller.colors['disabled'], text="Right Eye (Done)")
        else:
            self.right_btn.config(state='normal', bg=self.controller.colors['accent'], text="Right Eye")

# ---------------- Analysis Page ----------------
class AnalysisPage(BaseFrame):
    def __init__(self, parent, controller):
        super().__init__(parent, controller)
        self.label = tk.Label(self, text="Analysis running...", font=controller.fonts['header'], bg=self.cget('bg'))
        self.label.pack(pady=(150, 60), expand=True)
        self.stop_btn = tk.Button(self, text="STOP", font=controller.fonts['button'],
                                  bg="#DC3545", fg=controller.colors['text_light'],
                                  width=20, height=2, command=controller.stop_realtime)
        self.stop_btn.pack(pady=20, ipady=10)

        self.nav_widgets = [self.stop_btn]
        self.nav_map = {self.stop_btn: {}}

# ---------------- Interim Report Page ----------------
class InterimReportPage(BaseFrame):
    def __init__(self, parent, controller):
        super().__init__(parent, controller)
        self.title_label = tk.Label(self, text="Interim Report", font=controller.fonts['header'], bg=self.cget('bg'))
        self.title_label.pack(pady=30)

        self.metrics_label = tk.Label(self, text="", font=controller.fonts['label'], justify=tk.LEFT,
                                      bg=self.cget('bg'))
        self.metrics_label.pack(pady=10, fill="x", padx=20)

        self.info_label = tk.Label(self, text="", font=("Helvetica", 12, "italic"), justify=tk.LEFT,
                                   bg=self.cget('bg'))
        self.info_label.pack(pady=20, fill="x", padx=20)

        button_frame = tk.Frame(self, bg=self.cget('bg'))
        button_frame.pack(pady=40)

        retake_btn = tk.Button(button_frame, text="Retake", font=controller.fonts['button'],
                               bg=controller.colors['accent'], fg=controller.colors['text_light'],
                               width=15, height=2, command=lambda: controller.show_frame(AssessmentPage))

        save_btn = tk.Button(button_frame, text="Save & Continue", font=controller.fonts['button'],
                             bg=controller.colors['accent'], fg=controller.colors['text_light'],
                             width=15, height=2, command=controller.save_and_continue)

        retake_btn.pack(side=tk.LEFT, padx=20, ipady=5)
        save_btn.pack(side=tk.RIGHT, padx=20, ipady=5)

        self.nav_widgets = [retake_btn, save_btn]
        self.nav_map = {
            retake_btn: {'right': save_btn},
            save_btn: {'left': retake_btn}
        }

    def update_content(self):
        eye = self.controller.current_eye
        result = self.controller.last_analysis_result
        self.title_label.config(text=f"Interim Report ({eye} Eye)")

        if result and result['metrics']:
            metrics_text = "\n".join([f"{row[0]}: {row[1]}" for row in result['metrics']])
            self.metrics_label.config(text=metrics_text)
            self.info_label.config(text="Press 'Save & Continue' to accept this result.")
        else:
            self.metrics_label.config(text="No valid metrics were calculated.")
            self.info_label.config(text="Press 'Retake' to try again.")

# ---------------- Final Report Page ----------------
class FinalReportPage(BaseFrame):
    def __init__(self, parent, controller):
        super().__init__(parent, controller)
        tk.Label(self, text="Final Analysis Report", font=controller.fonts['header'], bg=self.cget('bg')).pack(pady=20)

        reports_frame = tk.Frame(self, bg=self.cget('bg'))
        reports_frame.pack(pady=10, fill="both", expand=True)
        reports_frame.columnconfigure(0, weight=1)
        reports_frame.columnconfigure(1, weight=1)

        left_frame = tk.Frame(reports_frame, bg=self.cget('bg'), bd=1, relief="solid")
        left_frame.grid(row=0, column=0, padx=10, pady=5, sticky="nsew")
        tk.Label(left_frame, text="Left Eye Results", font=controller.fonts['label'], bg=self.cget('bg')).pack(pady=5)
        self.left_metrics_label = tk.Label(left_frame, text="", font=controller.fonts['label'], justify=tk.LEFT,
                                           bg=self.cget('bg'))
        self.left_metrics_label.pack(pady=10, padx=10)
        self.left_path_label = tk.Label(left_frame, text="", font=("Helvetica", 10, "italic"), wraplength=250,
                                        bg=self.cget('bg'))
        self.left_path_label.pack(pady=5, padx=10)

        right_frame = tk.Frame(reports_frame, bg=self.cget('bg'), bd=1, relief="solid")
        right_frame.grid(row=0, column=1, padx=10, pady=5, sticky="nsew")
        tk.Label(right_frame, text="Right Eye Results", font=controller.fonts['label'], bg=self.cget('bg')).pack(pady=5)
        self.right_metrics_label = tk.Label(right_frame, text="", font=controller.fonts['label'], justify=tk.LEFT,
                                            bg=self.cget('bg'))
        self.right_metrics_label.pack(pady=10, padx=10)
        self.right_path_label = tk.Label(right_frame, text="", font=("Helvetica", 10, "italic"), wraplength=250,
                                         bg=self.cget('bg'))
        self.right_path_label.pack(pady=5, padx=10)

        button_frame = tk.Frame(self, bg=self.cget('bg'))
        button_frame.pack(pady=20, side="bottom")

        home_btn = tk.Button(button_frame, text="Home", font=controller.fonts['button'],
                             bg=controller.colors['accent'], fg=controller.colors['text_light'],
                             width=12, height=2, command=controller.go_home)

        graph_btn = tk.Button(button_frame, text="Graph", font=controller.fonts['button'],
                              bg=controller.colors['accent'], fg=controller.colors['text_light'],
                              width=12, height=2, command=controller.show_final_graphs)

        upload_btn = tk.Button(button_frame, text="Upload", font=controller.fonts['button'],
                               bg=controller.colors['accent'], fg=controller.colors['text_light'],
                               width=12, height=2, command=controller.upload_final_report)

        # --- NEW: Shutdown button (added last) ---
        shutdown_btn = tk.Button(button_frame, text="Shutdown", font=controller.fonts['button'],
                                 bg="#DC3545", fg=controller.colors['text_light'],
                                 width=12, height=2, command=controller.shutdown_pi)

        home_btn.pack(side=tk.LEFT, padx=15, ipady=5)
        graph_btn.pack(side=tk.LEFT, padx=15, ipady=5)
        upload_btn.pack(side=tk.LEFT, padx=15, ipady=5)
        shutdown_btn.pack(side=tk.LEFT, padx=15, ipady=5)

        # Update nav to include Shutdown at the end
        self.nav_widgets = [home_btn, graph_btn, upload_btn, shutdown_btn]
        self.nav_map = {
            home_btn: {'right': graph_btn},
            graph_btn: {'left': home_btn, 'right': upload_btn},
            upload_btn: {'left': graph_btn, 'right': shutdown_btn},
            shutdown_btn: {'left': upload_btn}
        }

    def update_content(self):
        if self.controller.left_eye_results:
            rows = self.controller.left_eye_results['metrics']  # table_rows
            metrics_text = "\n".join([f"{row[0]}: {row[1]}" for row in rows])
            self.left_metrics_label.config(text=metrics_text)

        if self.controller.right_eye_results:
            rows = self.controller.right_eye_results['metrics']  # table_rows
            metrics_text = "\n".join([f"{row[0]}: {row[1]}" for row in rows])
            self.right_metrics_label.config(text=metrics_text)

# ---------------- Uploader helper ----------------
def send_report_image(path, server_url="http://192.168.0.114:3000/api/store_report"):
    try:
        if not os.path.exists(path):
            raise FileNotFoundError(f"Image not found: {path}")

        print(f"[Uploader] Preparing to send {os.path.basename(path)} to {server_url}")

        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        payload = {"image": f"data:image/png;base64,{b64}"}

        r = requests.post(server_url, json=payload, timeout=10)
        print(f"[Uploader] HTTP status: {r.status_code}")

        r.raise_for_status()
        try:
            resp_json = r.json()
            print("[Uploader] Response JSON:", resp_json)
            return resp_json
        except Exception:
            print("[Uploader] Non-JSON response:", r.text[:200])
            return {"status": "ok", "http_status": r.status_code}

    except Exception as e:
        print(f"[Uploader] Error while sending {os.path.basename(path)}:", e)
        raise

# ---------------- Main ----------------
if __name__ == "__main__":
    multiprocessing.freeze_support()
    root = tk.Tk()
    root.attributes('-fullscreen', True)
    root.bind("<Escape>", lambda e: root.attributes("-fullscreen", False))
    app = PupillometerApp(root)
    root.mainloop()
