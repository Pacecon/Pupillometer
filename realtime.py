#*************************************
# ------------SLOW ONE--------------
#************************************

import os
import cv2
import numpy as np
import matplotlib
matplotlib.use('TkAgg')
import matplotlib.pyplot as plt
import time
from threading import Event

# ==============================
# --- MOCK GPIO SETUP ---
# ==============================
try:
    import RPi.GPIO as GPIO
except (ImportError, RuntimeError):
    class MockGPIO:
        BCM = BOARD = OUT = IN = LOW = HIGH = None
        def setmode(self, *a, **kw): pass
        def setup(self, *a, **kw): pass
        def output(self, *a, **kw): pass
        def input(self, *a, **kw): return 0
        def cleanup(self, *a, **kw): print("Mock GPIO: Cleanup")
    GPIO = MockGPIO()
    print("Warning: RPi.GPIO not found. Using mock GPIO setup.")

# ==============================
# --- ORIGINAL realtime0.py CODE BELOW ---
# (unchanged logic)
# ==============================

LAST_FIGS = []
prev_center = None
prev_radius = None


def detect_pupil_by_shape(frame):
    MIN_PUPIL_AREA = 400
    MAX_PUPIL_AREA = 10000
    MIN_CIRCULARITY = 0.6

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (7, 7), 0)
    minVal, _, _, _ = cv2.minMaxLoc(gray)
    dynamic_thresh = int(minVal + 35)
    _, binary = cv2.threshold(gray, dynamic_thresh, 255, cv2.THRESH_BINARY_INV)

    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel)
    binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel)

    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best_contour = None
    best_score = 0
    for c in contours:
        area = cv2.contourArea(c)
        if area < MIN_PUPIL_AREA or area > MAX_PUPIL_AREA:
            continue
        perimeter = cv2.arcLength(c, True)
        if perimeter == 0:
            continue
        circularity = 4 * np.pi * (area / (perimeter * perimeter))
        score = circularity * area
        if circularity > MIN_CIRCULARITY and score > best_score:
            best_score = score
            best_contour = c

    if best_contour is not None and len(best_contour) >= 5:
        ellipse = cv2.fitEllipse(best_contour)
        (x, y), (MA, ma), _ = ellipse
        radius = int((MA + ma) / 4)
        global prev_center, prev_radius
        if prev_center is not None and prev_radius is not None:
            x = int(0.7 * prev_center[0] + 0.3 * x)
            y = int(0.7 * prev_center[1] + 0.3 * y)
            radius = int(0.7 * prev_radius + 0.3 * radius)
        prev_center, prev_radius = (x, y), radius
        cv2.circle(frame, (int(x), int(y)), radius, (0, 255, 0), 2)
        return (x, y), radius
    return None


def calculate_pupil_size(pupil_pixel_diameter, distance_mm, sensor_width_mm, resolution_width, focal_length_mm):
    if pupil_pixel_diameter is None or pupil_pixel_diameter == 0:
        return 0
    pupil_sensor_size_mm = (pupil_pixel_diameter / float(resolution_width)) * sensor_width_mm
    pupil_real_size_mm = (pupil_sensor_size_mm * distance_mm) / focal_length_mm
    return pupil_real_size_mm * 0.7


def reject_and_interpolate_outliers(times, values, jump_frac=0.5, max_run=20):
    if len(values) < 3:
        return times, values
    t = np.asarray(times, dtype=float)
    y = np.asarray(values, dtype=float)
    good = np.ones_like(y, dtype=bool)
    y_f = y.copy()
    last_good = y_f[0]
    for i in range(1, len(y_f)):
        if last_good <= 0:
            good[i] = False
            continue
        if abs(y_f[i] - last_good) / last_good > jump_frac:
            good[i] = False
        else:
            last_good = y_f[i]
    i = 0
    n = len(y_f)
    while i < n:
        if good[i]:
            i += 1
            continue
        run_start = i
        while i < n and not good[i]:
            i += 1
        run_end = i - 1
        left = run_start - 1
        right = i if i < n else None
        if left >= 0 and right is not None and good[left] and good[right]:
            t0, y0 = t[left], y_f[left]
            t1, y1 = t[right], y_f[right]
            dt = max(t1 - t0, 1e-9)
            for k in range(run_start, run_end + 1):
                alpha = (t[k] - t0) / dt
                y_f[k] = (1 - alpha) * y0 + alpha * y1
        elif left >= 0 and good[left]:
            y_f[run_start:run_end + 1] = y_f[left]
        elif right is not None and good[right]:
            y_f[run_start:run_end + 1] = y_f[right]
        else:
            y_f[:] = np.nan
            break
    return t.tolist(), y_f.tolist()


def _compute_phase_metrics(times, sizes_mm):
    t = np.asarray(times)
    s = np.asarray(sizes_mm)
    if len(s) < 2:
        return {k: 0 for k in ["min_size", "max_size", "pct_change", "dilation_time",
                               "contraction_time", "dilation_speed", "contraction_speed"]}
    min_idx = np.argmin(s)
    max_idx = np.argmax(s)
    min_size, max_size = s[min_idx], s[max_idx]
    dt = abs(t[max_idx] - t[min_idx]) if max_idx != min_idx else 0
    delta = max_size - min_size
    return {
        "min_size": round(float(min_size), 3),
        "max_size": round(float(max_size), 3),
        "pct_change": round((delta / max_size) * 100, 2) if max_size > 0 else 0,
        "dilation_time": round(dt, 3),
        "contraction_time": round(dt, 3),
        "dilation_speed": round(delta / dt, 3) if dt > 0 else 0,
        "contraction_speed": round(delta / dt, 3) if dt > 0 else 0,
    }


def plot_pupil_dynamics(time_stamps, pupil_sizes, metrics,
                        save_path=None, eye=None, show=True,
                        return_fig=False, plot_graph=True, plot_table=True):
    if not time_stamps or not pupil_sizes:
        print("No data to plot.")
        return

    m = _compute_phase_metrics(time_stamps, pupil_sizes)
    created_figs = []

    if plot_graph:
        fig_graph = plt.figure(figsize=(9, 5), facecolor='black')
        ax = fig_graph.add_subplot(111, facecolor='black')

        line_color = 'yellow' if (eye or '').lower().startswith('l') else 'lime'
        ax.plot(time_stamps, pupil_sizes, label=f"{eye or 'Eye'}", color=line_color, linewidth=2)
        # Mark the flash onset (time = 0s)
        ax.axvline(1, color='cyan', linestyle='--', linewidth=1.5, label='Flash Onset')

        if m["min_size"] > 0 or m["max_size"] > 0:
            ax.axhline(m["min_size"], linestyle="--", color='white', label=f"Min: {m['min_size']} mm")
            ax.axhline(m["max_size"], linestyle="--", color='white', label=f"Max: {m['max_size']} mm")

        ax.set_title("Pupil Size Over Time", color='white')
        ax.set_xlabel("Time (s)", color='white')
        ax.set_ylabel("Pupil Diameter (mm)", color='white')
        ax.grid(True, color='#555555')
        ax.tick_params(colors='white')
        for sp in ax.spines.values():
            sp.set_color('white')
        # --- Align origin (0,0) to the corner ---
        ax.spines['left'].set_position(('data', 0))      # y-axis passes through x=0
        ax.spines['bottom'].set_position(('data', 0))    # x-axis passes through y=0
        ax.spines['right'].set_color('none')
        ax.spines['top'].set_color('none')
        ax.xaxis.set_ticks_position('bottom')
        ax.yaxis.set_ticks_position('left')

        # ✅ Make axes share a single origin (remove double-zero appearance)
        # ax.spines['left'].set_position('zero')
        # ax.spines['bottom'].set_position('zero')
        ax.spines['right'].set_color('none')
        ax.spines['top'].set_color('none')

        # Optional: prevent duplicate 0 tick labels
        ax.xaxis.set_tick_params(labelbottom=True)
        ax.yaxis.set_tick_params(labelleft=True)

        leg = ax.legend(loc="best", facecolor='black', edgecolor='white')
        for txt in leg.get_texts():
            txt.set_color('white')

        # ✅ Adaptive Y-axis scaling (keeps 3–8 default but expands if needed)
        if pupil_sizes:
            y_min = min(3, min(pupil_sizes) - 1)
            y_max = max(5, max(pupil_sizes) + 1)
            ax.set_ylim(max(0, y_min), y_max)
        else:
            ax.set_ylim(2, 8)

        fig_graph.tight_layout()
        created_figs.append(fig_graph)

    # ✅ Save the plotted graph as a numbered PNG image
    if save_path:
        os.makedirs(save_path, exist_ok=True)
        eye_name = (eye or "unknown").lower()

        # Count existing images to assign serial number
        import glob
        existing_images = glob.glob(os.path.join(save_path, f"{eye_name}_eye_*_graph.png"))
        serial_number = len(existing_images) + 1

        image_filename = f"{eye_name}_eye_{serial_number:03d}_graph.png"
        image_path = os.path.join(save_path, image_filename)

        plt.savefig(image_path, dpi=300, facecolor='black', bbox_inches='tight')
        print(f"[Saved] Graph image saved to {image_path}")

    if show:
        LAST_FIGS.clear()
        LAST_FIGS.extend(created_figs)
        if created_figs:
            #plt.show(block=False)
            for fig in created_figs:
            #     t = fig.canvas.new_timer(interval=5000)
            #     t.add_callback(plt.close, fig)
            #     t.start()
            # plt.pause(0.001)
                plt.show()



def process_video_and_analyze(video_source, data_queue, stop_event, eye_label="unknown"):
    cap = cv2.VideoCapture(video_source)
    if not cap.isOpened():
        print(f"Error: Cannot open video source {video_source}")
        return
    
    # Create resizable window and position it
    cv2.namedWindow("Pupil Detection", cv2.WINDOW_NORMAL)
    cv2.resizeWindow("Pupil Detection", 900, 600)   # width × height
    cv2.moveWindow("Pupil Detection", 400, 100)      # x, y position on screen

    # Use the eye label directly from the argument (set by the button press)
    print(f"[Eye Selected] Processing {eye_label.capitalize()} Eye...")

    ts = int(time.time())
    save_dir = "/home/parag/pupil_videos"
    os.makedirs(save_dir, exist_ok=True)
    video_path = os.path.join(save_dir, f"{ts}_session.avi")
    fourcc = cv2.VideoWriter_fourcc(*'XVID')
    fps = cap.get(cv2.CAP_PROP_FPS)
    if fps <= 1 or np.isnan(fps):
        fps = 30.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    out = cv2.VideoWriter(video_path, fourcc, fps, (width, height))
    frame_delay = 1.0 / fps
    print(f"[Video] Saving session: {video_path}")
    focal_length_mm = 2.45
    sensor_width_mm = 3.6
    distance_mm = 50.8
    resolution_width = width
    time_stamps, pupil_sizes = [], []
    print("[Realtime] Starting fast detection (green circle only)...")
    while not stop_event.is_set():
        ret, frame = cap.read()
        if not ret:
            break
        frame = cv2.flip(frame, -1)
        pupil_circle = detect_pupil_by_shape(frame)
        if pupil_circle:
            _, radius = pupil_circle
            pupil_mm = calculate_pupil_size(radius * 2, distance_mm, sensor_width_mm, resolution_width, focal_length_mm)
            if pupil_mm > 0:
                current_time = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
                time_stamps.append(current_time)
                pupil_sizes.append(pupil_mm)
                print(f"Pupil detected: {pupil_mm:.2f} mm at {current_time:.2f}s") 
        out.write(frame)
        cv2.imshow("Pupil Detection", frame)
        if cv2.waitKey(1) & 0xFF in [ord('q'), 27]:
            stop_event.set()
            break
        #time.sleep(frame_delay)
    cap.release()
    out.release()
    cv2.destroyAllWindows()
    print("[Realtime] Detection done. Processing buffered data...")
    if not pupil_sizes:
        print("No valid pupil data captured.")
        return
    time_stamps, pupil_sizes = reject_and_interpolate_outliers(time_stamps, pupil_sizes, jump_frac=0.1, max_run=20)
    smoothed = np.convolve(pupil_sizes, np.ones(5) / 5, mode='same').tolist()
    m = _compute_phase_metrics(time_stamps, smoothed)

    # ---  LATENCY CALCULATION START ---
    if time_stamps and smoothed:
        flash_start_time = time_stamps[0]  # assuming first frame ≈ flash onset
        baseline = np.median(smoothed[:5]) if len(smoothed) >= 5 else smoothed[0]
        derivatives = np.diff(smoothed)
        onset_index = None
        for i, d in enumerate(derivatives):
            if d < -0.05 * baseline:  # drop >5% from baseline
                onset_index = i
                break
        if onset_index is not None:
            contraction_start_time = time_stamps[onset_index]
            plr_latency = contraction_start_time - flash_start_time
        else:
            plr_latency = 0.0

        m["plr_latency"] = round(float(plr_latency), 3)
        print(f"[Latency] PLR latency = {plr_latency:.3f} seconds")
    # ---  LATENCY CALCULATION END ---

    data_queue.put((time_stamps, smoothed, m))
    print("[Realtime] Processing complete. Graph ready.")
    # Choose platform-appropriate path
    if os.name == "nt":
        save_dir_data = r"D:\Nayan\Pupillometer\pupil_data"
    else:
        save_dir_data = "/home/parag/pupil_data"
    os.makedirs(save_dir_data, exist_ok=True)

    np.savetxt(os.path.join(save_dir_data, "pupil_sizes.txt"), smoothed)
    with open(os.path.join(save_dir_data, "pupil_sizes_length.txt"), "w") as f:
        f.write(str(len(smoothed)))
    print(f"[Saved] Processed data in {save_dir_data}")

    # 🟩 1. Print time vs pupil size as an array of dictionaries
    time_size_array = [
        {"time": round(t, 2), "pupil_size": round(s, 2)}
        for t, s in zip(time_stamps, smoothed)
    ]

    print("\n--- Pupil Analysis Results ---")
    print("--- Time vs Pupil Size (as array) ---")
    print(time_size_array)

    # 🟩 2. Save array to CSV file (left_eye_001.csv / right_eye_001.csv)
    import csv
    import glob

    # ✅ Folder to save
    save_dir_data = r"D:\Nayan\Pupillometer\pupil_data"
    os.makedirs(save_dir_data, exist_ok=True)

    # ✅ Determine which eye
    eye_name = eye_label.lower() if eye_label else "unknown"

    # ✅ Count existing CSV files to create unique filenames
    existing_files = glob.glob(os.path.join(save_dir_data, f"{eye_name}_eye_*.csv"))
    serial_number = len(existing_files) + 1

    # ✅ Generate file path
    csv_save_path = os.path.join(save_dir_data, f"{eye_name}_eye_{serial_number:03d}.csv")

    # ✅ Write data to CSV
    with open(csv_save_path, mode="w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["time", "pupil_size"])
        writer.writeheader()
        for row in time_size_array:
            writer.writerow(row)

    plot_pupil_dynamics(time_stamps, smoothed, m, eye=eye_label, show=True, save_path=r"D:\Nayan\Pupillometer\pupil_graphs")
    print(f"[Saved] Time vs Pupil Size array saved to {csv_save_path}")





def close_plot():
    closed = False
    try:
        global LAST_FIGS
        if LAST_FIGS:
            for f in list(LAST_FIGS):
                if f is not None and plt.fignum_exists(f.number):
                    plt.close(f)
                    closed = True
            LAST_FIGS.clear()
        open_figs = plt.get_fignums()
        if open_figs:
            plt.close('all')
            closed = True
    except Exception as e:
        print(f"[Plot Close Error] {e}")
    return closed


if __name__ == '__main__':
    class DummyQueue:
        def put(self, data):
            print(f"Data queued. Frames: {len(data[0])}")
    print("Running realtime0.py in standalone test mode...")
    process_video_and_analyze(0, DummyQueue(), Event())
