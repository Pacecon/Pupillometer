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
from PIL import Image, ImageTk
import cv2
import realtime


# --- API endpoint config ---
PATIENTS_API_URL = os.environ.get(
    'PATIENTS_API_URL',
    'http://192.168.0.114:3000/api/active_patient'
)

METRICS_API_URL = os.environ.get(
    "METRICS_API_URL",
    "http://192.168.0.114:3000/api/store_report"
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

TABLE_API_URL = os.environ.get(
    "TABLE_API_URL",
    "http://192.168.0.114:3000/api/store_report"
)

SAVE_DIR = "/home/parag/pupil_plots"
os.makedirs(SAVE_DIR, exist_ok=True)

def send_table_rows(table_rows, patient_id=None, eye=None):
    table_dict = {label: value for label, value in table_rows}
    payload = {
        "patient_id": patient_id,
        "eye": eye,
        "table": table_dict,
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

# -------- Mock GPIO when not on Raspberry Pi --------
try:
    import RPi.GPIO as GPIO
    import IR
except (ImportError, RuntimeError):
    print("Warning: RPi.GPIO or IR module not found. Using mock GPIO.")
    class MockGPIO:
        BCM="bcm"; IN="in"; PUD_UP="pud_up"; FALLING="falling"
        def setmode(self,m):pass
        def setup(self,p,d,pull_up_down=None):pass
        def add_event_detect(self,p,e,callback,bouncetime):pass
        def cleanup(self):print("Mock GPIO cleanup")
    GPIO=MockGPIO()
    class MockIRController:
        def setup(self):print("Mock IR setup")
        def turn_on_ir(self):print("Mock IR ON")
        def turn_off_ir(self):print("Mock IR OFF")
        def blink_flash(self,duration=0.1):print("Mock Flash blink")
        def cleanup(self):print("Mock IR cleanup")
    class IR: IRController=MockIRController



def table_rows_to_m(rows):
    label_map={
        "Min Size (mm)":"min_size","Max Size (mm)":"max_size",
        "Percentage Change (%)":"pct_change",
        "Dilation Time (s)":"dilation_time","Contraction Time (s)":"contraction_time",
        "Dilation Speed (mm/s)":"dilation_speed","Contraction Speed (mm/s)":"contraction_speed"}
    m={}
    for label,val in rows:
        key=label_map.get(label)
        if not key: continue
        s=str(val).replace("%","").strip()
        try:m[key]=float(s)
        except: m[key]=None
    return m

def rows_to_dict(table_rows, image_url=None):
    mapping={
        "Min Size (mm)":"Min_Size","Max Size (mm)":"Max_Size",
        "Percentage Change (%)":"Percentage","Dilation Time (s)":"Dilation_Time",
        "Dilation Speed (mm/s)":"Dilation_Speed","Contraction Time (s)":"Contraction_Time",
        "Contraction Speed (mm/s)":"Contraction_Speed"}
    result={}
    for label,value in table_rows:
        key=mapping.get(label)
        if key: result[key]=value
    if image_url: result["image"]=image_url
    return result

def render_graph_b64(timestamps,sizes,title="Pupil Dynamics"):
    if not timestamps or not sizes: return None
    try:
        fig=plt.figure(figsize=(6,4),dpi=150)
        ax=fig.add_subplot(111)
        ax.plot(timestamps,sizes)
        ax.set_xlabel("Time (s)")
        ax.set_ylabel("Pupil Size (mm)")
        ax.set_title(title)
        fig.tight_layout()
        buf=io.BytesIO()
        fig.savefig(buf,format="png")
        plt.close(fig)
        buf.seek(0)
        return "data:image/png;base64,"+base64.b64encode(buf.read()).decode()
    except Exception as e:
        print("render_graph_b64 failed:",e)
        return None

def _clamp(x,lo=0.0,hi=1.0): return max(lo,min(hi,x))
def _to_float_safe(v):
    try: return float(str(v).replace("%","").strip())
    except: return None

def augment_metrics_with_pri(rows):
    labels=dict(rows)
    pct=_to_float_safe(labels.get("Percentage Change (%)"))
    d_speed=_to_float_safe(labels.get("Dilation Speed (mm/s)"))
    c_speed=_to_float_safe(labels.get("Contraction Speed (mm/s)"))
    d_time=_to_float_safe(labels.get("Dilation Time (s)"))
    c_time=_to_float_safe(labels.get("Contraction Time (s)"))
    comps=[]
    if pct is not None: comps.append(_clamp(pct/50.0))
    sp=[v for v in (d_speed,c_speed) if v is not None]
    if sp: comps.append(_clamp(sum(sp)/len(sp)/3.0))
    tm=[v for v in (d_time,c_time) if v is not None]
    if tm: comps.append(_clamp((2.0-sum(tm)/len(tm))/2.0))
    if not comps: return rows
    pri=round(5.0*sum(comps)/len(comps),1)
    label="Normal" if pri>=3 else "Borderline" if pri>=1 else "Abnormal"
    return rows+[("Reactivity Index (PRI)",f"{pri:.1f} / 5 → {label}")]

# ---------------- Main App ----------------
class PupillometerApp:
    def __init__(self, root):
        self.root=root
        self.root.title("Pupillometer")
        self.ir_controller=IR.IRController()

        self.colors={
            "bg_primary":"#000000","bg_secondary":"#1C1C1C",
            "accent":"#0D6EFD","text":"#FFFFFF","text_light":"#FFFFFF",
            "highlight":"#333333","disabled":"#555555"}

        self.fonts={
            "header":font.Font(family="Helvetica",size=24,weight="bold"),
            "label":font.Font(family="Helvetica",size=14),
            "button":font.Font(family="Helvetica",size=16,weight="bold"),
            "entry":font.Font(family="Helvetica",size=14)}

        self.nav_map={}
        self.focused_widget=None
        self.active_frame_widgets=[]
        self.setup_gpio_controls()

        self.process=None
        self.data_queue=multiprocessing.Queue()
        self.stop_event=multiprocessing.Event()

        self.patients=[]
        self.fetch_patients_from_api()
        self.reset_session_state()

        self.container=tk.Frame(root,bg=self.colors['bg_primary'])
        self.container.pack(fill="both",expand=True)
        self.container.grid_rowconfigure(0,weight=1)
        self.container.grid_columnconfigure(0,weight=1)

        self.frames = {}
        for F in (SelectPatientPage, AssessmentPage, CameraPreviewPage,
                  AnalysisPage, InterimReportPage, FinalReportPage):
            f = F(self.container, self)
            self.frames[F] = f
            f.grid(row=0, column=0, sticky="nsew")


        self.current_page=None
        self.current_frame=None
        self.root.protocol("WM_DELETE_WINDOW",self.on_closing)
        self.show_frame(SelectPatientPage)

    # ---------- session helpers ----------
    def reset_session_state(self):
        self.current_patient=None
        self.current_eye=None
        self.last_analysis_result=None
        self.left_eye_results=None
        self.right_eye_results=None
        self.left_m=None
        self.right_m=None
    
    def show_camera_preview(self, eye):
        preview = self.frames[CameraPreviewPage]    
        preview.start_preview(eye)
        self.show_frame(CameraPreviewPage)

    
    def setup_gpio_controls(self):
        GPIO.setmode(GPIO.BCM)
        for pin,dir in {5:'up',6:'down',20:'left',21:'right',26:'select'}.items():
            GPIO.setup(pin,GPIO.IN,pull_up_down=GPIO.PUD_UP)
            GPIO.add_event_detect(pin,GPIO.FALLING,
                callback=lambda ch,d=dir:self.handle_gpio_input(d),bouncetime=300)

    def handle_gpio_input(self,d):
        if d=='select':
            try:
                if realtime.close_plot(): self.go_home(); return
            except Exception as e: print("plot close err",e)
            self.select_widget()
        else: self.navigate(d)

    def highlight_widget(self):
        for w in self.active_frame_widgets:
            if isinstance(w, tk.Button):
                default_bg = self.colors['accent'] if w.cget('state') == 'normal' else self.colors['disabled']
                if w == self.focused_widget:
                    # keep original background but add a light border highlight
                    w.config(
                        bg=default_bg,
                        highlightbackground="lightblue",   # border color when unfocused on macOS/others
                        highlightcolor="lightblue",        # border color when focused (Linux/Windows)
                        highlightthickness=3,              # thickness of border
                        bd=3                               # button border width
                    )
                else:
                    w.config(
                        bg=default_bg,
                        highlightthickness=0,
                        bd=1
                    )


    def navigate(self,d):
        if not self.focused_widget and self.active_frame_widgets:
            self.focused_widget=next((w for w in self.active_frame_widgets if w.cget('state')!='disabled'),
                                     self.active_frame_widgets[0])
        elif self.focused_widget in self.nav_map and d in self.nav_map[self.focused_widget]:
            nxt=self.nav_map[self.focused_widget][d]
            if nxt.cget('state')!='disabled': self.focused_widget=nxt
        self.highlight_widget()
        if self.focused_widget: self.focused_widget.focus_set()

    def select_widget(self):
        if self.focused_widget and hasattr(self.focused_widget,'invoke'):
            self.focused_widget.invoke()

    def show_frame(self,page):
        f=self.frames[page]
        if hasattr(f,"update_content"): f.update_content()
        f.tkraise()
        self.current_page=page; self.current_frame=f
        self.nav_map=f.get_nav_map()
        self.active_frame_widgets=f.get_nav_widgets()
        self.focused_widget=next((w for w in self.active_frame_widgets if w.cget('state')!='disabled'),None)
        self.highlight_widget()
        if self.focused_widget: self.focused_widget.focus_set()

    def fetch_patients_from_api(self):
        try:
            r=requests.get(PATIENTS_API_URL,timeout=5); r.raise_for_status()
            data=r.json()
            if isinstance(data,dict) and 'data' in data: data=data['data']
            self.patients=[{'PatientId':p.get('PatientId'),
                            'name':(p.get('Name') or p.get('name') or '').strip()}
                           for p in data if p.get('PatientId') and (p.get('Name') or p.get('name'))]
            return len(self.patients)
        except Exception as e:
            print("Patient fetch fail:",e); return None

    # ---------- flow actions ----------
    def select_patient(self,p):
        self.reset_session_state()
        self.current_patient=p
        print(f"Selected patient {p.get('name')} id={p.get('PatientId')}")
        self.show_frame(AssessmentPage)

    def go_home(self):
        self.reset_session_state(); self.show_frame(SelectPatientPage)
        try:
            self.ir_controller.turn_off_ir()
            self.ir_controller.cleanup()
        except Exception as e:
            print("IR cleanup error.", e)
        self.show_frame(SelectPatientPage)

    def start_realtime(self,eye):
        if self.process and self.process.is_alive():
            print("Already running"); return
        self.current_eye=eye
        self.show_frame(AnalysisPage)
        def ir_sequence():
            #self.ir_controller.setup()
            #self.ir_controller.turn_on_ir()
            #time.sleep(1)
            self.ir_controller.blink_flash(1.0)
        threading.Thread(target=ir_sequence,daemon=True).start()
        self.stop_event.clear()
        self.process=multiprocessing.Process(target=realtime.process_video_and_analyze,
                                             args=(0,self.data_queue,self.stop_event))
        self.process.start()
        self.root.after(6000,self.stop_realtime)
        self.root.after(100,self.check_process)

    def stop_realtime(self):
        if self.process and self.process.is_alive():
            self.frames[AnalysisPage].label.config(text="Stopping... Please wait.")
            self.stop_event.set()
        #try:
            #self.ir_controller.turn_off_ir()
            #self.ir_controller.cleanup()
        #except Exception as e: print("IR cleanup err:",e)

    def check_process(self):
        if not self.process or not self.process.is_alive():
            if self.process:
                self.process.join(); self.process=None
                try:
                    ts,sizes,metrics=self.data_queue.get(timeout=1)
                    if ts and sizes:
                        metrics=augment_metrics_with_pri(metrics)
                        self.last_analysis_result={"timestamps":ts,"sizes":sizes,"metrics":metrics}
                    else: self.last_analysis_result=None
                except Exception as e:
                    print("queue err",e); self.last_analysis_result=None
            self.show_frame(InterimReportPage)
        else: self.root.after(100,self.check_process)

    def save_and_continue(self):
        if not self.last_analysis_result:
            self.show_frame(AssessmentPage); return
        if self.current_eye=="Left":
            self.left_eye_results=self.last_analysis_result
            self.left_m=table_rows_to_m(self.left_eye_results['metrics'])
        elif self.current_eye=="Right":
            self.right_eye_results=self.last_analysis_result
            self.right_m=table_rows_to_m(self.right_eye_results['metrics'])
        self.last_analysis_result=None
        if self.left_eye_results and self.right_eye_results:
            try:
                self.ir_controller.turn_off_ir()
                self.ir_controller.cleanup()
                print("IR Cleanup after both eyes complete.")
            except Exception as e:
                print("IR cleanup error", e)
                
            self.show_frame(FinalReportPage)
        else:
            self.show_frame(AssessmentPage)
        self.root.after(500, lambda:self.root.focus_force())

    def show_final_graphs(self):
        """
        Display one merged graph with left & right eye curves.
        Save:
          • merged graph PNG
          • left-eye table PNG
          • right-eye table PNG
        Automatically close the displayed graph after 5 seconds.
        """
        realtime.close_plot()
        ts = int(time.time())
        merged_path = f"{SAVE_DIR}/{ts}_both_graph.png"

        left = self.left_eye_results
        right = self.right_eye_results
        if not left and not right:
            print("No eye data to plot.")
            return


        # ---- Combined graph ----
        fig, ax = plt.subplots(figsize=(8, 5), facecolor='black')
        ax.set_facecolor('black')

        if left:
            ax.plot(left['timestamps'], left['sizes'],
                    color='cyan', label='Left Eye')
        if right:
            ax.plot(right['timestamps'], right['sizes'],
                    color='yellow', label='Right Eye')

        ax.set_title("Pupil Size vs Time (Both Eyes)", color='white', fontsize=16)
        ax.set_xlabel("Time (s)", color='white')
        ax.set_ylabel("Pupil Size (mm)", color='white')
        ax.tick_params(colors='white')
        ax.legend(facecolor='black', edgecolor='white', labelcolor='white')
        fig.tight_layout()
        fig.savefig(merged_path, dpi=150, facecolor='black')
        print(f"Saved combined graph to {merged_path}")

        # ---- Save left and right eye tables exactly like old code ----
        if left:
            realtime.plot_pupil_dynamics(
                left['timestamps'],
                left['sizes'],
                left['metrics'],
                eye='Left',
                show=False,
                plot_graph=False,
                plot_table=True,
                save_path=f"{SAVE_DIR}/{ts}_left_table.png"
            )

        if right:
            realtime.plot_pupil_dynamics(
                right['timestamps'],
                right['sizes'],
                right['metrics'],
                eye='Right',
                show=False,
                plot_graph=False,
                plot_table=True,
                save_path=f"{SAVE_DIR}/{ts}_right_table.png"
            )

        # ---- Auto-close graph window after 5 seconds ----
        def close_after_delay():
            import time
            time.sleep(5)
            plt.close(fig)
            print("Graph window closed automatically after 5 seconds.")

        threading.Thread(target=close_after_delay, daemon=True).start()

        plt.show()

    def upload_final_report(self):
        """
        Upload final report containing:
        - Patient ID
        - Metrics table for each eye
        - Base64 graph image for each eye
        - Full time-series arrays (time_stamps and pupil_sizes) for each eye
        """
        # Get numeric PatientId stored in current_patient
        patient_id = None
        if self.current_patient:
            patient_id = self.current_patient.get("PatientId")

        payload = {"PatientId": patient_id}

        # ----- LEFT EYE -----
        if self.left_eye_results and self.left_eye_results.get('metrics'):
            rows = self.left_eye_results['metrics']
            left_json = rows_to_dict(rows, image_url="https://example.com/images/left_eye.png")

            # ✅ Include full arrays
            left_json["time_series"] = self.left_eye_results.get("timestamps", [])
            left_json["pupil_sizes"] = self.left_eye_results.get("sizes", [])

            # ✅ Include graph as base64 PNG
            lt = self.left_eye_results.get("timestamps")
            ls = self.left_eye_results.get("sizes")
            left_graph = render_graph_b64(lt, ls, title="Left Eye - Pupil Dynamics")
            if left_graph:
                left_json["graph"] = left_graph

            payload["left"] = left_json

        # ----- RIGHT EYE -----
        if self.right_eye_results and self.right_eye_results.get('metrics'):
            rows = self.right_eye_results['metrics']
            right_json = rows_to_dict(rows, image_url="https://example.com/images/right_eye.png")

            # ✅ Include full arrays
            right_json["time_series"] = self.right_eye_results.get("timestamps", [])
            right_json["pupil_sizes"] = self.right_eye_results.get("sizes", [])

            # ✅ Include graph as base64 PNG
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

        # ----- Send asynchronously so UI doesn't freeze -----
        def _uploader(doc):
            print("Uploading combined report (JSON with base64 graphs and arrays):")
            try:
                # For debug printing (shortened to avoid huge base64 in console)
                debug_doc = {k: v for k, v in doc.items()}
                for side in ("left", "right"):
                    if side in debug_doc:
                        d = dict(debug_doc[side])
                        if "graph" in d:
                            d["graph"] = f"<{side} graph base64, {len(doc[side]['graph'])} chars>"
                        if "time_series" in d:
                            d["time_series"] = f"<{len(doc[side]['time_series'])} timestamps>"
                        if "pupil_sizes" in d:
                            d["pupil_sizes"] = f"<{len(doc[side]['pupil_sizes'])} sizes>"
                        debug_doc[side] = d
                print(debug_doc)

                resp = requests.post(TABLE_API_URL, json=doc, timeout=30)
                resp.raise_for_status()
                try:
                    print("Server response:", resp.json())
                except Exception:
                    print("Server response text:", resp.text)
            except Exception as e:
                print("Upload failed:", e)

        threading.Thread(target=_uploader, args=(payload,), daemon=True).start()
        self.show_notice("Uploading report…")


    def proceed_to_assessment(self):
        #Turn ON IR
        try:
            self.ir_controller.setup()
            self.ir_controller.turn_on_ir()
            print("IR LED turned ON permanently after Proceed")
        except Exception as e:
            print("Error turning ON IR:", e)
            
        if self.patients: self.select_patient(self.patients[0])
        else:
            self.reset_session_state()
            self.current_patient={"name":"No Patient"}
            self.show_frame(AssessmentPage)

    def shutdown_pi(self): os.system("sudo shutdown now")

    def on_closing(self):
        try:
            self.ir_controller.cleanup()
        except Exception:
            pass
        try: GPIO.cleanup()
        except: pass
        if self.process and self.process.is_alive():
            self.stop_event.set(); self.root.after(1000,self.root.destroy)
        else: self.root.destroy()

# ---------- Base Frame ----------
class BaseFrame(tk.Frame):
    def __init__(self,parent,controller):
        super().__init__(parent,bg=controller.colors['bg_primary'])
        self.controller=controller
        self.nav_widgets=[]; self.nav_map={}
    def get_nav_widgets(self): return self.nav_widgets
    def get_nav_map(self): return self.nav_map

# ---------- Pages ----------
class SelectPatientPage(BaseFrame):
    def __init__(self, parent, controller):
        super().__init__(parent, controller)

        # --- Title ---
        tk.Label(
            self,
            text="Select Patient",
            font=controller.fonts['header'],
            bg=self.cget('bg'),
            fg=controller.colors['text']
        ).pack(pady=(40, 20))

        # --- Patient list container ---
        self.patient_frame = tk.Frame(self, bg=self.cget('bg'))
        self.patient_frame.pack(pady=20, fill="both", expand=True)

        # --- Bottom button bar using grid for perfect centering ---
        bottom = tk.Frame(self, bg=self.cget('bg'))
        bottom.pack(side="bottom", fill="x", pady=20)

        # create 3 equal columns
        bottom.columnconfigure(0, weight=1)
        bottom.columnconfigure(1, weight=1)
        bottom.columnconfigure(2, weight=1)

        # Refresh button (left)
        self.refresh_btn = tk.Button(
            bottom,
            text="Refresh",
            font=controller.fonts['button'],
            bg=controller.colors['accent'],
            fg=controller.colors['text_light'],
            width=10,
            command=self.refresh_patient_list
        )
        self.refresh_btn.grid(row=0, column=0, pady=0)

        # Shutdown button (center)
        self.shutdown_btn = tk.Button(
            bottom,
            text="Shutdown",
            font=controller.fonts['button'],
            bg="#DC3545",
            fg=controller.colors['text_light'],
            width=10,
            command=controller.shutdown_pi
        )
        self.shutdown_btn.grid(row=0, column=1, pady=0)

        # Proceed button (right)
        self.proceed_btn = tk.Button(
            bottom,
            text="Proceed",
            font=controller.fonts['button'],
            bg=controller.colors['accent'],
            fg=controller.colors['text_light'],
            width=10,
            command=controller.proceed_to_assessment
        )
        self.proceed_btn.grid(row=0, column=2, pady=0)

        # initialize content and navigation
        self.update_content()

    def refresh_patient_list(self):
        count = self.controller.fetch_patients_from_api()
        self.update_content()
        print("Patients fetched:", count)

    def update_content(self):
        # clear patient list
        for w in self.patient_frame.winfo_children():
            w.destroy()

        self.nav_widgets = []
        nav = {}
        btns = []

        # add patient selection buttons
        for p in self.controller.patients:
            b = tk.Button(
                self.patient_frame,
                text=p['name'],
                font=self.controller.fonts['button'],
                bg=self.controller.colors['accent'],
                fg=self.controller.colors['text_light'],
                width=25,
                command=lambda pp=p: self.controller.select_patient(pp)
            )
            b.pack(pady=10, ipady=8)
            btns.append(b)

        # include bottom buttons in navigation order
        self.nav_widgets.extend(btns + [self.refresh_btn, self.shutdown_btn, self.proceed_btn])

        # navigation map for up/down/left/right (GPIO or keyboard)
        for i, w in enumerate(btns):
            nav[w] = {'down': btns[i + 1] if i < len(btns) - 1 else self.refresh_btn}
            if i > 0:
                nav[w]['up'] = btns[i - 1]

        nav[self.refresh_btn] = {
            'right': self.shutdown_btn,
            'up': btns[-1] if btns else None
        }
        nav[self.shutdown_btn] = {
            'left': self.refresh_btn,
            'right': self.proceed_btn,
            'up': btns[-1] if btns else None
        }
        nav[self.proceed_btn] = {
            'left': self.shutdown_btn,
            'up': btns[-1] if btns else None
        }

        self.nav_map = nav



class AssessmentPage(BaseFrame):
    def __init__(self,parent,controller):
        super().__init__(parent,controller)
        self.patient_name_label=tk.Label(self,text="",font=controller.fonts['header'],
                                         bg=self.cget('bg'),fg=controller.colors['text'])
        self.patient_name_label.pack(pady=(80,10))
        tk.Label(self,text="Select eye for Pupillometer Test",font=controller.fonts['label'],
                 bg=self.cget('bg'),fg=controller.colors['text']).pack(pady=(10,40))
        frame=tk.Frame(self,bg=self.cget('bg')); frame.pack(pady=10)
        self.left_btn = tk.Button(frame, text="Left Eye",
            font=controller.fonts['button'],
            bg=controller.colors['accent'],
            fg=controller.colors['text_light'],
            width=12, height=2,
            command=lambda: controller.show_camera_preview("Left"))

        self.right_btn = tk.Button(frame, text="Right Eye",
            font=controller.fonts['button'],
            bg=controller.colors['accent'],
            fg=controller.colors['text_light'],
            width=12, height=2,
            command=lambda: controller.show_camera_preview("Right"))

        self.left_btn.pack(side=tk.LEFT,padx=20,ipady=10)
        self.right_btn.pack(side=tk.RIGHT,padx=20,ipady=10)
        self.back_btn=tk.Button(self,text="Back to Patient List",font=controller.fonts['button'],
                                bg=controller.colors['accent'],fg=controller.colors['text_light'],
                                width=25,height=2,command=controller.go_home)
        self.back_btn.pack(pady=30,ipady=5)
        self.nav_widgets=[self.left_btn,self.right_btn,self.back_btn]
        self.nav_map={self.left_btn:{'right':self.right_btn,'down':self.back_btn},
                      self.right_btn:{'left':self.left_btn,'down':self.back_btn},
                      self.back_btn:{'up':self.left_btn}}

    def update_content(self):
        name=self.controller.current_patient['name'] if self.controller.current_patient else "No Patient"
        self.patient_name_label.config(text=f"Patient: {name}")
        if self.controller.left_eye_results:
            self.left_btn.config(state='disabled',bg=self.controller.colors['disabled'],text="Left Eye (Done)")
        else:
            self.left_btn.config(state='normal',bg=self.controller.colors['accent'],text="Left Eye")
        if self.controller.right_eye_results:
            self.right_btn.config(state='disabled',bg=self.controller.colors['disabled'],text="Right Eye (Done)")
        else:
            self.right_btn.config(state='normal',bg=self.controller.colors['accent'],text="Right Eye")

class CameraPreviewPage(BaseFrame):
    def __init__(self, parent, controller):
        super().__init__(parent, controller)
        self.controller = controller
        self.cap = None
        self.running = False

        # ==== Main Layout ====
        self.grid_rowconfigure(0, weight=5)   # video takes 5 parts
        self.grid_rowconfigure(1, weight=1)   # button bar takes 1 part
        self.grid_columnconfigure(0, weight=1)

        # ---- Video Preview Area ----
        self.video_label = tk.Label(self, bg="black")
        self.video_label.grid(row=0, column=0, sticky="nsew")

        # ---- Button Bar ----
        btn_frame = tk.Frame(self, bg="black")
        btn_frame.grid(row=1, column=0, sticky="ew", pady=20)

        self.select_btn = tk.Button(
            btn_frame,
            text="Select",
            font=controller.fonts["button"],
            bg=controller.colors["accent"],
            fg=controller.colors["text_light"],
            width=12,
            height=2,
            command=self.start_processing
        )
        self.cancel_btn = tk.Button(
            btn_frame,
            text="Cancel",
            font=controller.fonts["button"],
            bg="#DC3545",
            fg=controller.colors["text_light"],
            width=12,
            height=2,
            command=self.go_back
        )

        self.select_btn.pack(side="left", expand=True, padx=40, pady=10)
        self.cancel_btn.pack(side="right", expand=True, padx=40, pady=10)

        # ---- GPIO navigation map ----
        self.nav_widgets = [self.select_btn, self.cancel_btn]
        self.nav_map = {
            self.select_btn: {'right': self.cancel_btn},
            self.cancel_btn: {'left': self.select_btn}
        }

    # ==== Preview logic ====
    def start_preview(self, eye):
        self.eye = eye
        self.cap = cv2.VideoCapture(0)
        self.running = True
        self.show_frame()

    def show_frame(self):
        if self.running and self.cap.isOpened():
            ret, frame = self.cap.read()
            if ret:
                frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                img = ImageTk.PhotoImage(Image.fromarray(frame))
                self.video_label.imgtk = img
                self.video_label.config(image=img)
            self.after(20, self.show_frame)  # ~50 fps

    def start_processing(self):
        self.stop_preview()
        self.controller.start_realtime(self.eye)

    def go_back(self):
        self.stop_preview()
        self.controller.show_frame(AssessmentPage)

    def stop_preview(self):
        self.running = False
        if self.cap:
            self.cap.release()
            self.cap = None

class AnalysisPage(BaseFrame):
    def __init__(self,parent,controller):
        super().__init__(parent,controller)
        self.label=tk.Label(self,text="Analysis running...",font=controller.fonts['header'],
                            bg=self.cget('bg'),fg=controller.colors['text'])
        self.label.pack(pady=(150,60),expand=True)
        self.stop_btn=tk.Button(self,text="STOP",font=controller.fonts['button'],
                                bg="#DC3545",fg=controller.colors['text_light'],
                                width=20,height=2,command=controller.stop_realtime)
        self.stop_btn.pack(pady=20,ipady=10)
        self.nav_widgets=[self.stop_btn]; self.nav_map={self.stop_btn:{}}

class InterimReportPage(BaseFrame):
    def __init__(self,parent,controller):
        super().__init__(parent,controller)
        self.title_label=tk.Label(self,text="Interim Report",font=controller.fonts['header'],
                                  bg=self.cget('bg'),fg=controller.colors['text'])
        self.title_label.pack(pady=30)
        self.metrics_label=tk.Label(self,text="",font=controller.fonts['label'],
                                    bg=self.cget('bg'),fg=controller.colors['text'],justify=tk.LEFT)
        self.metrics_label.pack(pady=10,fill="x",padx=20)
        self.info_label=tk.Label(self,text="",font=("Helvetica",12,"italic"),
                                 bg=self.cget('bg'),fg=controller.colors['text'],justify=tk.LEFT)
        self.info_label.pack(pady=20,fill="x",padx=20)
        frame=tk.Frame(self,bg=self.cget('bg')); frame.pack(pady=40)
        r=tk.Button(frame,text="Retake",font=controller.fonts['button'],
                    bg=controller.colors['accent'],fg=controller.colors['text_light'],
                    width=15,height=2,command=lambda:controller.show_frame(AssessmentPage))
        s=tk.Button(frame,text="Save & Continue",font=controller.fonts['button'],
                    bg=controller.colors['accent'],fg=controller.colors['text_light'],
                    width=15,height=2,command=controller.save_and_continue)
        r.pack(side=tk.LEFT,padx=20,ipady=5); s.pack(side=tk.RIGHT,padx=20,ipady=5)
        self.nav_widgets=[r,s]; self.nav_map={r:{'right':s},s:{'left':r}}

    def update_content(self):
        eye=self.controller.current_eye
        res=self.controller.last_analysis_result
        self.title_label.config(text=f"Interim Report ({eye} Eye)")
        if res and res['metrics']:
            self.metrics_label.config(text="\n".join(f"{x[0]}: {x[1]}" for x in res['metrics']))
            self.info_label.config(text="Press 'Save & Continue' to accept this result.")
        else:
            self.metrics_label.config(text="No valid metrics were calculated.")
            self.info_label.config(text="Press 'Retake' to try again.")

class FinalReportPage(BaseFrame):
    def __init__(self, parent, controller):
        super().__init__(parent, controller)
        tk.Label(
            self,
            text="Final Analysis Report",
            font=controller.fonts['header'],
            bg=self.cget('bg'),
            fg=controller.colors['text']
        ).pack(pady=20)

        # ---------- Single merged table ----------
        self.table_frame = tk.Frame(self, bg=self.cget('bg'))
        self.table_frame.pack(pady=10, fill="both", expand=True)

        # Table headers
        header_frame = tk.Frame(self.table_frame, bg=self.cget('bg'))
        header_frame.pack(fill="x", pady=(0, 5))
        headers = ["Parameter", "Left Eye", "Right Eye", "Difference"]
        for h in headers:
            tk.Label(
                header_frame,
                text=h,
                font=controller.fonts['label'],
                bg=controller.colors['highlight'],
                fg=controller.colors['text'],
                width=18,
                relief="ridge",
                bd=1
            ).pack(side="left", fill="x", expand=True)

        # Body rows go here
        self.body_frame = tk.Frame(self.table_frame, bg=self.cget('bg'))
        self.body_frame.pack(fill="both", expand=True)

        # ---------- Bottom buttons ----------
        btn_frame = tk.Frame(self, bg=self.cget('bg'))
        btn_frame.pack(pady=20, side="bottom")
        home = tk.Button(btn_frame, text="Home", font=controller.fonts['button'],
                         bg=controller.colors['accent'], fg=controller.colors['text_light'],
                         width=12, height=2, command=controller.go_home)
        graph = tk.Button(btn_frame, text="Graph", font=controller.fonts['button'],
                          bg=controller.colors['accent'], fg=controller.colors['text_light'],
                          width=12, height=2, command=controller.show_final_graphs)
        upload = tk.Button(btn_frame, text="Upload", font=controller.fonts['button'],
                           bg=controller.colors['accent'], fg=controller.colors['text_light'],
                           width=12, height=2, command=controller.upload_final_report)
        shutdown = tk.Button(btn_frame, text="Shutdown", font=controller.fonts['button'],
                             bg="#DC3545", fg=controller.colors['text_light'],
                             width=12, height=2, command=controller.shutdown_pi)
        for b in (home, graph, upload, shutdown):
            b.pack(side=tk.LEFT, padx=15, ipady=5)
        self.nav_widgets = [home, graph, upload, shutdown]
        self.nav_map = {
            home: {'right': graph},
            graph: {'left': home, 'right': upload},
            upload: {'left': graph, 'right': shutdown},
            shutdown: {'left': upload}
        }

    def update_content(self):
        for w in self.body_frame.winfo_children():
            w.destroy()

        left = self.controller.left_eye_results
        right = self.controller.right_eye_results
        if not left or not right:
            tk.Label(
                self.body_frame,
                text="Both left and right eye results are required for final report.",
                font=self.controller.fonts['label'],
                bg=self.cget('bg'),
                fg=self.controller.colors['text']
            ).pack(pady=20)
            return

        left_dict = dict(left['metrics'])
        right_dict = dict(right['metrics'])

        parameters = [
            "Min Size (mm)",
            "Max Size (mm)",
            "Percentage Change (%)",
            "Dilation Time (s)",
            "Contraction Time (s)",
            "Dilation Speed (mm/s)",
            "Contraction Speed (mm/s)",
            "Reactivity Index (PRI)"
        ]

        for param in parameters:
            l_val = left_dict.get(param, "")
            r_val = right_dict.get(param, "")
            diff = ""
            try:
                l_num = float(str(l_val).split()[0])
                r_num = float(str(r_val).split()[0])
                if l_num > r_num:
                    diff = f"L > R {l_num - r_num:.2f}"
                elif r_num > l_num:
                    diff = f"R > L {r_num - l_num:.2f}"
                else:
                    diff = "Equal"
            except Exception:
                pass

            row = tk.Frame(self.body_frame, bg=self.cget('bg'))
            row.pack(fill="x")

            # Parameter name
            tk.Label(
                row,
                text=param,
                font=self.controller.fonts['label'],
                bg=self.cget('bg'),
                fg=self.controller.colors['text'],
                width=18,
                relief="ridge",
                bd=1
            ).pack(side="left", fill="x", expand=True)

            # Left eye value in GREEN
            tk.Label(
                row,
                text=l_val,
                font=self.controller.fonts['label'],
                bg=self.cget('bg'),
                fg="#00FF00",     # bright green
                width=18,
                relief="ridge",
                bd=1
            ).pack(side="left", fill="x", expand=True)

            # Right eye value in YELLOW
            tk.Label(
                row,
                text=r_val,
                font=self.controller.fonts['label'],
                bg=self.cget('bg'),
                fg="#FFFF00",     # yellow
                width=18,
                relief="ridge",
                bd=1
            ).pack(side="left", fill="x", expand=True)

            # Difference in white
            tk.Label(
                row,
                text=diff,
                font=self.controller.fonts['label'],
                bg=self.cget('bg'),
                fg=self.controller.colors['text'],
                width=18,
                relief="ridge",
                bd=1
            ).pack(side="left", fill="x", expand=True)



# ---------- Run ----------
if __name__=="__main__":
    multiprocessing.freeze_support()
    root=tk.Tk()
    root.attributes('-fullscreen',True)
    root.bind("<Escape>",lambda e: root.attributes("-fullscreen",False))
    app=PupillometerApp(root)
    root.mainloop()
