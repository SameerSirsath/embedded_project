"""
================================================================================
SMART AI NAVIGATION CANE - COMPLETE UNIFIED MASTER SYSTEM
================================================================================
Integrated Capabilities:
  1. Real-Time Obstacle Detection (Navigation Mode):
     - YOLOv8 (ONNX / PyTorch) real-time inference with spatial corridor analysis
     - Left | Center Path (Direct Hazard) | Right 3-zone collision prediction
     - Directional spoken hazard announcements via non-blocking TTS
     - Ultrasonic HC-SR04 close-hazard detection (<30 cm) + Active Buzzer
  2. OCR Reading Mode (Suspends Obstacle Detection while active):
     - Activated on button tap (or Enter key)
     - Completely pauses YOLO obstacle detection and hazard alerts
     - Silences ultrasonic alerts & buzzer to give full focus to reading
     - Captures sharpest frame, extracts text with RapidOCR
     - Speaks sentences aloud sentence-by-sentence
     - Reading terminates when speech completes OR when user taps button to stop
     - On termination, automatically restores Navigation Mode and resumes obstacle detection
  3. Single-Button Multiplexing (GPIO 17):
     - Single Click  : Start OCR Reading / Stop reading and return to navigation
     - Double Click  : Quick re-read page
     - Hold 2.0s     : EMERGENCY SOS (Telegram alert + GPS Google Maps link)
================================================================================
"""

import argparse
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np
import requests
from ultralytics import YOLO

# Safe GPS library import
try:
    import serial
    import pynmea2
    HAS_GPS_LIBS = True
except ImportError:
    HAS_GPS_LIBS = False

# Safe GPIO library import
try:
    import RPi.GPIO as GPIO
    HAS_RPI_GPIO = True
except Exception:
    HAS_RPI_GPIO = False


# ==============================================================================
# ---------------- CONFIGURATION & PINS ----------------------------------------
# ==============================================================================

# Hardware GPIO Pins
BUTTON_PIN = int(os.getenv("SC_BUTTON_PIN", "17"))   # Multifunction Button
TRIG_PIN   = int(os.getenv("SC_TRIG_PIN", "23"))     # Ultrasonic TRIG
ECHO_PIN   = int(os.getenv("SC_ECHO_PIN", "24"))     # Ultrasonic ECHO
BUZZER_PIN = int(os.getenv("SC_BUZZER_PIN", "18"))   # Active Buzzer

# Telegram Credentials
BOT_TOKEN = os.getenv("SC_BOT_TOKEN", "8781158016:AAEw_jaSW7kqGpDOIJPd9A9d98CcEzT254I")
CHAT_ID   = os.getenv("SC_CHAT_ID", "6019364300")

# Setup Raspberry Pi GPIO (Ultrasonic & Buzzer; Button is managed in HardwareButtonListener)
if HAS_RPI_GPIO:
    try:
        GPIO.setmode(GPIO.BCM)
        GPIO.setwarnings(False)
        GPIO.setup(TRIG_PIN, GPIO.OUT)
        GPIO.setup(ECHO_PIN, GPIO.IN)
        GPIO.setup(BUZZER_PIN, GPIO.OUT)
        GPIO.output(BUZZER_PIN, GPIO.LOW)
    except Exception as e:
        print(f"[!] GPIO initialization warning: {e}")
        HAS_RPI_GPIO = False

# Setup GPS Serial
gps_serial = None
if HAS_GPS_LIBS:
    for port in ["/dev/ttyAMA0", "/dev/ttyS0", "/dev/ttyUSB0"]:
        try:
            gps_serial = serial.Serial(port, 9600, timeout=1.0)
            print(f"[+] GPS connected on {port}")
            break
        except Exception:
            pass


# ==============================================================================
# ---------------- ULTRASONIC & GPS SENSORS ------------------------------------
# ==============================================================================

def get_distance():
    """Measures distance in cm using HC-SR04 with timeout protection."""
    if not HAS_RPI_GPIO:
        return -1

    try:
        GPIO.output(TRIG_PIN, False)
        time.sleep(0.005)
        GPIO.output(TRIG_PIN, True)
        time.sleep(0.00001)
        GPIO.output(TRIG_PIN, False)

        pulse_start = time.time()
        timeout = pulse_start + 0.04
        while GPIO.input(ECHO_PIN) == 0:
            pulse_start = time.time()
            if pulse_start > timeout:
                return -1

        pulse_end = time.time()
        timeout = pulse_end + 0.04
        while GPIO.input(ECHO_PIN) == 1:
            pulse_end = time.time()
            if pulse_end > timeout:
                return -1

        duration = pulse_end - pulse_start
        distance = duration * 17150
        return round(distance, 1)
    except Exception:
        return -1


def get_gps_location():
    """Extracts latitude & longitude from GPS receiver NMEA sentences."""
    if gps_serial is None:
        return None, None

    start_time = time.time()
    while time.time() - start_time < 3.0:
        try:
            if hasattr(gps_serial, 'in_waiting') and gps_serial.in_waiting:
                data = gps_serial.readline().decode('ascii', errors='replace')
                if data.startswith('$GPGGA') or data.startswith('$GNGGA'):
                    msg = pynmea2.parse(data)
                    if msg.latitude != 0 and msg.longitude != 0:
                        return msg.latitude, msg.longitude
        except Exception:
            pass
        time.sleep(0.05)
    return None, None


def send_telegram_sos(message):
    """Sends background emergency alert to Telegram bot."""
    def _send():
        try:
            url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
            requests.post(url, data={"chat_id": CHAT_ID, "text": message}, timeout=5)
            print("\n[✓] Telegram SOS message delivered successfully!")
        except Exception as e:
            print(f"\n[!] Failed to send Telegram SOS: {e}")

    threading.Thread(target=_send, daemon=True).start()


# ==============================================================================
# ---------------- NON-BLOCKING AUDIO ENGINE -----------------------------------
# ==============================================================================

class UnifiedAudioEngine:
    """Non-blocking, interruptible speech synthesizer for Raspberry Pi."""
    def __init__(self, rate=165):
        self.rate = rate
        self.queue = queue.Queue()
        self.stop_event = threading.Event()
        self.current_process = None
        self._is_speaking = False
        self.last_spoken_text = ""
        self.last_spoken_time = 0.0

        self._worker_thread = threading.Thread(target=self._run, daemon=True)
        self._worker_thread.start()

    def is_speaking(self):
        return self._is_speaking or not self.queue.empty()

    def wait_until_done(self, timeout=None):
        start = time.time()
        while self.is_speaking():
            if self.stop_event.is_set():
                break
            if timeout and (time.time() - start) > timeout:
                break
            time.sleep(0.08)

    def speak(self, text: str, interrupt: bool = False, force: bool = False, cooldown: float = 2.5):
        if not text or not text.strip():
            return

        now = time.time()
        if not force and not interrupt:
            if text == self.last_spoken_text and (now - self.last_spoken_time) < cooldown:
                return
            if (now - self.last_spoken_time) < 1.5:
                return

        if interrupt:
            self.stop()

        self.last_spoken_text = text
        self.last_spoken_time = now

        for sent in self._split(text):
            self.queue.put(sent)

    def stop(self):
        self.stop_event.set()
        with self.queue.mutex:
            self.queue.queue.clear()
        if self.current_process and self.current_process.poll() is None:
            try:
                self.current_process.terminate()
            except Exception:
                pass
        self.stop_event.clear()
        self._is_speaking = False

    @staticmethod
    def _split(text):
        clean = re.sub(r"\s+", " ", text).strip()
        parts = [s.strip() for s in re.split(r"(?<=[.!?\n])\s+", clean) if s.strip()]
        return parts if parts else [clean]

    def _run(self):
        while True:
            try:
                sent = self.queue.get(timeout=0.1)
            except queue.Empty:
                self._is_speaking = False
                continue

            if self.stop_event.is_set():
                self.queue.task_done()
                continue

            self._is_speaking = True
            try:
                # 1. Native espeak-ng on Raspberry Pi
                self.current_process = subprocess.Popen(
                    ["espeak-ng", "-s", str(self.rate), sent],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL
                )
                self.current_process.wait()
            except FileNotFoundError:
                try:
                    # 2. espeak fallback
                    self.current_process = subprocess.Popen(
                        ["espeak", "-s", str(self.rate), sent],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL
                    )
                    self.current_process.wait()
                except Exception:
                    # 3. Windows PowerShell fallback if testing on Windows
                    if os.name == 'nt':
                        clean_sent = sent.replace("'", "").replace('"', '')
                        cmd = f"Add-Type -AssemblyName System.speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('{clean_sent}');"
                        subprocess.run(["powershell", "-NoProfile", "-Command", cmd], creationflags=subprocess.CREATE_NO_WINDOW, timeout=4.0)
            finally:
                self.current_process = None
                self.queue.task_done()


# ==============================================================================
# ---------------- OCR ENGINE (RapidOCR ONNX) ----------------------------------
# ==============================================================================

class RapidOCRExtractor:
    def __init__(self):
        self.engine = None
        try:
            from rapidocr_onnxruntime import RapidOCR
            self.engine = RapidOCR()
            print("[+] RapidOCR engine initialized.")
        except ImportError:
            try:
                import pytesseract
                self.engine = pytesseract
                print("[+] Tesseract OCR fallback initialized.")
            except ImportError:
                print("[!] No OCR library found.")

    @staticmethod
    def preprocess(image):
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
        enhanced = clahe.apply(gray)
        blurred = cv2.GaussianBlur(enhanced, (5, 5), 0)
        return cv2.adaptiveThreshold(
            blurred, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 25, 15
        )

    def extract_text(self, image):
        if self.engine is None:
            return ""

        proc = self.preprocess(image)

        # RapidOCR
        if hasattr(self.engine, "__call__"):
            results, _ = self.engine(proc)
            if not results:
                results, _ = self.engine(image)
            if not results:
                return ""
            results.sort(key=lambda b: b[0][0][1])  # Top-to-bottom
            lines = [b[1].strip() for b in results if float(b[2]) > 0.40 and len(b[1].strip()) > 0]
            return " ".join(lines)

        # PyTesseract fallback
        import pytesseract
        return pytesseract.image_to_string(proc).strip()


# ==============================================================================
# ---------------- VIDEO STREAM ------------------------------------------------
# ==============================================================================

class CameraVideoStream:
    """Threaded VideoStream for smooth, low-latency webcam or PiCamera capture."""
    def __init__(self, src=0, resolution=(640, 480)):
        self.src = int(src) if str(src).isdigit() else str(src)
        self.resolution = resolution
        self.stream = None
        self.grabbed = False
        self.frame = None
        self.stopped = False
        self.lock = threading.Lock()

        # Connect
        self.stream = cv2.VideoCapture(self.src)
        if not self.stream.isOpened() and isinstance(self.src, int) and os.name == 'nt':
            self.stream = cv2.VideoCapture(self.src, cv2.CAP_DSHOW)

        self.stream.set(cv2.CAP_PROP_FRAME_WIDTH, resolution[0])
        self.stream.set(cv2.CAP_PROP_FRAME_HEIGHT, resolution[1])
        self.stream.set(cv2.CAP_PROP_BUFFERSIZE, 1)

        self.grabbed, self.frame = self.stream.read()

    def start(self):
        threading.Thread(target=self._update, daemon=True).start()
        return self

    def _update(self):
        while not self.stopped:
            if not self.stream.isOpened():
                time.sleep(0.02)
                continue
            grabbed, frame = self.stream.read()
            if grabbed and frame is not None:
                with self.lock:
                    self.grabbed = grabbed
                    self.frame = frame
            else:
                time.sleep(0.01)

    def read(self):
        with self.lock:
            if not self.grabbed or self.frame is None:
                return None
            return self.frame.copy()

    def stop(self):
        self.stopped = True
        if self.stream.isOpened():
            self.stream.release()


# ==============================================================================
# ---------------- SPATIAL CORRIDOR ANALYSIS -----------------------------------
# ==============================================================================

def analyze_navigation_corridors(w: int, h: int, boxes, names_map):
    """
    Partitions view into Left, Center Path, and Right corridors.
    Assigns urgency based on distance and corridor position.
    """
    left_boundary = w * 0.33
    right_boundary = w * 0.66
    alerts = []

    for box in boxes:
        x1, y1, x2, y2 = box.xyxy[0].tolist()
        conf = float(box.conf[0])
        cls_id = int(box.cls[0])
        label = names_map.get(cls_id, f"Object_{cls_id}")

        cx = (x1 + x2) / 2.0
        box_h = y2 - y1
        height_ratio = box_h / max(h, 1)

        if cx < left_boundary:
            zone = "Left"
            zone_code = 1
        elif cx > right_boundary:
            zone = "Right"
            zone_code = 2
        else:
            zone = "Center Path"
            zone_code = 0  # Highest priority

        if height_ratio > 0.40:
            proximity = "Critical (< 1.5m)"
            urgency = 3
        elif height_ratio > 0.20:
            proximity = "Warning (2-3m)"
            urgency = 2
        else:
            proximity = "Distant (> 3m)"
            urgency = 1

        alerts.append({
            "label": label,
            "conf": conf,
            "zone": zone,
            "zone_code": zone_code,
            "proximity": proximity,
            "urgency": urgency,
            "bbox": (int(x1), int(y1), int(x2), int(y2))
        })

    alerts.sort(key=lambda a: (-a["urgency"], a["zone_code"]))
    return alerts


def generate_voice_alert(alert):
    """Formats clear spoken direction for navigation."""
    label = alert["label"]
    zone = alert["zone"]
    urgency = alert["urgency"]

    if urgency == 3:
        if "Center" in zone:
            return f"Caution! {label} directly ahead, very close!"
        elif "Left" in zone:
            return f"Watch out! {label} close on your left!"
        else:
            return f"Watch out! {label} close on your right!"
    elif urgency == 2:
        if "Center" in zone:
            return f"{label} ahead in your path."
        elif "Left" in zone:
            return f"{label} on your left."
        else:
            return f"{label} on your right."
    else:
        return f"{label} detected in distance."


# ==============================================================================
# ---------------- MASTER CANE CONTROLLER --------------------------------------
# ==============================================================================

class MasterCaneController:
    """
    Coordinates:
      - NAVIGATION Mode: YOLO Obstacle Detection active
      - OCR_READING Mode: Obstacle Detection suspended, text reading aloud
      - EMERGENCY_SOS Mode: Instant alert + GPS live location
    """
    def __init__(self, tts, ocr):
        self.tts = tts
        self.ocr = ocr
        self.mode = "NAVIGATION"  # NAVIGATION | OCR_READING | EMERGENCY_SOS
        self.lock = threading.Lock()
        self.ocr_generation = 0
        self.current_ocr_text = ""
        self.latest_frame_ref = None

    def set_current_frame(self, frame):
        self.latest_frame_ref = frame

    # ---------- EMERGENCY SOS (LONG PRESS) ----------
    def trigger_sos(self):
        with self.lock:
            self.mode = "EMERGENCY_SOS"
            self.ocr_generation += 1

        print("\n" + "!" * 70)
        print(" 🚨 [LONG PRESS DETECTED] ===> TRIGGERING EMERGENCY SOS!")
        print("!" * 70)

        self.tts.stop()
        self.tts.speak("Emergency alert activated! Sending live location.", force=True, interrupt=True)

        lat, lon = get_gps_location()
        if lat and lon:
            maps_link = f"https://maps.google.com/?q={lat},{lon}"
            msg = f"🚨 EMERGENCY SOS FROM SMART CANE!\n\nUser pressed the emergency button.\n\n📍 Live Location:\n{maps_link}"
        else:
            msg = "🚨 EMERGENCY SOS FROM SMART CANE!\n\nUser pressed the emergency button.\n(GPS coordinates acquiring)"

        send_telegram_sos(msg)

        time.sleep(1.0)
        with self.lock:
            self.mode = "NAVIGATION"
        print("[+] Returning to Navigation Mode. Obstacle detection active.")

    # ---------- OCR ACTION (SINGLE / DOUBLE CLICK) ----------
    def trigger_ocr_click(self, double=False):
        with self.lock:
            curr_mode = self.mode

            # If already reading, clicking terminates reading immediately and resumes navigation
            if curr_mode == "OCR_READING" and not double:
                print("\n[⏹ STOP] Terminating OCR Reading Mode...")
                self.ocr_generation += 1
                self.mode = "NAVIGATION"
                self.current_ocr_text = ""
                self.tts.stop()
                self.tts.speak("Reading stopped. Navigation mode resumed.", interrupt=True)
                print("[✓] Obstacle detection resumed.")
                return

            self.mode = "OCR_READING"
            self.ocr_generation += 1
            gen = self.ocr_generation

        tag = "DOUBLE CLICK (RE-READ)" if double else "SINGLE CLICK (START OCR)"
        print(f"\n[📖 {tag}] ===> Suspending Obstacle Detection. Starting OCR Reading Mode...")
        threading.Thread(target=self._run_ocr_pipeline, args=(gen,), daemon=True).start()

    def _run_ocr_pipeline(self, gen):
        self.tts.speak("Reading.", interrupt=True)

        # 1. Grab sharpest burst frame from stream
        frames = []
        for _ in range(3):
            f = self.latest_frame_ref
            if f is not None:
                frames.append(f)
            time.sleep(0.08)

        if not frames:
            with self.lock:
                self.mode = "NAVIGATION"
            self.tts.speak("Camera frame unavailable. Resuming navigation.")
            print("[!] Camera frame unavailable. Navigation resumed.")
            return

        best_frame = frames[-1]
        best_score = -1.0
        for f in frames:
            gray = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
            score = cv2.Laplacian(gray, cv2.CV_64F).var()
            if score > best_score:
                best_score = score
                best_frame = f

        t0 = time.time()
        text = self.ocr.extract_text(best_frame)
        latency = (time.time() - t0) * 1000.0

        with self.lock:
            if self.ocr_generation != gen or self.mode != "OCR_READING":
                return
            self.current_ocr_text = text

        print(f" [⚡] OCR Inference: {latency:.0f} ms | Focus Score: {best_score:.1f} | Chars: {len(text)}")

        if not text:
            print(" [ℹ] No readable text found.")
            self.tts.speak("I couldn't find any text on that page.")
            # Wait for message to speak before switching back to navigation
            self.tts.wait_until_done(timeout=4.0)
            with self.lock:
                if self.ocr_generation == gen:
                    self.mode = "NAVIGATION"
                    print("\n[✓] Navigation Mode Resumed. Obstacle detection active.")
            return

        print("\n" + "=" * 65)
        print(" 📄 OCR EXTRACTED TEXT:")
        print(text)
        print("=" * 65 + "\n")

        sentences = self.tts._split(text)
        for s in sentences:
            with self.lock:
                if self.ocr_generation != gen or self.mode != "OCR_READING":
                    break
            self.tts.speak(s)

        # Stay in OCR_READING mode until reading finishes or user stops it
        while self.tts.is_speaking():
            with self.lock:
                if self.ocr_generation != gen or self.mode != "OCR_READING":
                    break
            time.sleep(0.1)

        with self.lock:
            if self.ocr_generation == gen and self.mode == "OCR_READING":
                self.mode = "NAVIGATION"
                print("\n[✓] Reading completed. Navigation Mode Resumed. Obstacle detection active.")
                self.tts.speak("Reading finished. Navigation mode.", interrupt=True)


# ==============================================================================
# ---------------- DUAL-ENGINE BUTTON LISTENER (GPIO 17) -----------------------
# ==============================================================================

class HardwareButtonListener:
    """
    Fail-safe multiplexed button handler for GPIO 17:
      1. Tries gpiozero.Button (native event callbacks).
      2. If gpiozero fails or pin is blocked, falls back to direct RPi.GPIO polling.
      3. Guaranteed to capture presses, releases, and 2-second holds.
    """
    def __init__(self, pin, controller, hold_time=2.0, gap=0.45):
        self.pin = pin
        self.controller = controller
        self.hold_time = hold_time
        self.gap = gap
        self.click_count = 0
        self.timer = None
        self.held_active = False
        self.lock = threading.Lock()
        self.running = True
        self.active_backend = None
        self.btn = None

        # Method 1: Try gpiozero
        try:
            from gpiozero import Button
            self.btn = Button(pin, pull_up=True, bounce_time=0.05, hold_time=self.hold_time)
            self.btn.when_held = self._on_held
            self.btn.when_pressed = self._on_press
            self.btn.when_released = self._on_release
            self.active_backend = "gpiozero"
            print(f"[OK] Hardware button multiplexer armed on GPIO {pin} (gpiozero).")
            return
        except Exception as e1:
            print(f"[ℹ] gpiozero button note: {e1}. Starting fail-safe RPi.GPIO poller...")

        # Method 2: Fail-safe RPi.GPIO Polling Thread
        try:
            import RPi.GPIO as GPIO
            GPIO.setmode(GPIO.BCM)
            GPIO.setup(pin, GPIO.IN, pull_up_down=GPIO.PUD_UP)
            self.active_backend = "rpi_gpio_poller"
            self.poll_thread = threading.Thread(target=self._rpi_gpio_poll_loop, daemon=True)
            self.poll_thread.start()
            print(f"[OK] Hardware button multiplexer armed on GPIO {pin} (RPi.GPIO poller).")
        except Exception as e2:
            print(f"[!] Both button backends failed ({e2}). Terminal keyboard simulation active.")

    def _rpi_gpio_poll_loop(self):
        """Dedicated high-frequency poller (66 Hz) for reliable physical switch detection."""
        import RPi.GPIO as GPIO
        prev_state = 1
        press_start = 0.0
        held_fired = False

        while self.running:
            try:
                curr_state = GPIO.input(self.pin)
            except Exception:
                break

            now = time.time()

            # Button Pressed (Active-LOW: 1 -> 0)
            if prev_state == 1 and curr_state == 0:
                press_start = now
                held_fired = False
                self._on_press()

            # Button Continuously Held Down
            elif curr_state == 0 and not held_fired:
                if (now - press_start) >= self.hold_time:
                    held_fired = True
                    self._on_held()

            # Button Released (0 -> 1)
            elif prev_state == 0 and curr_state == 1:
                if not held_fired:
                    self._on_release()

            prev_state = curr_state
            time.sleep(0.015)

    def _on_held(self):
        print(f"\n[👉 BUTTON HELD 2s] Triggering Emergency SOS on GPIO {self.pin}!")
        with self.lock:
            self.held_active = True
            self.click_count = 0
            if self.timer and self.timer.is_alive():
                self.timer.cancel()
        self.controller.trigger_sos()

    def _on_press(self):
        print(f"\n[👉 BUTTON CLICK DETECTED] Pin: GPIO {self.pin}")
        with self.lock:
            self.held_active = False
            self.click_count += 1

    def _on_release(self):
        with self.lock:
            if self.held_active:
                return
            if self.timer and self.timer.is_alive():
                self.timer.cancel()
            self.timer = threading.Timer(self.gap, self._dispatch)
            self.timer.start()

    def _dispatch(self):
        with self.lock:
            n = self.click_count
            self.click_count = 0
            if self.held_active:
                return

        if n == 1:
            self.controller.trigger_ocr_click(double=False)
        elif n >= 2:
            self.controller.trigger_ocr_click(double=True)

    def stop(self):
        self.running = False


# ==============================================================================
# ---------------- MAIN APPLICATION --------------------------------------------
# ==============================================================================

def resolve_model_path(user_path: str) -> str:
    candidates = [
        user_path,
        "weights/obstacle_yolo_best.onnx",
        "weights/obstacle_yolo_best.pt",
        "yolov8n.pt"
    ]
    for c in candidates:
        if c and Path(c).exists():
            return str(Path(c).resolve())
    return "yolov8n.pt"


def terminal_input_thread(controller):
    """Allows SSH / Terminal users to simulate button presses and controls."""
    while True:
        try:
            cmd = input().strip().lower()
            if cmd == "q":
                os._exit(0)
            elif cmd == "sos":
                controller.trigger_sos()
            elif cmd == "2":
                controller.trigger_ocr_click(double=True)
            else:
                controller.trigger_ocr_click(double=False)
        except Exception:
            break


def main():
    parser = argparse.ArgumentParser(description="Smart AI Navigation Cane - Unified Master System")
    parser.add_argument('--weights', default='weights/obstacle_yolo_best.onnx', help='Path to YOLO weights (.onnx or .pt)')
    parser.add_argument('--conf', type=float, default=0.35, help='Confidence threshold')
    parser.add_argument('--cam', default='0', help='Camera index or stream URL')
    parser.add_argument('--resolution', default='640x480', help='Resolution WxH')
    parser.add_argument('--no-show', action='store_true', help='Run headless without GUI window')
    args = parser.parse_args()

    resW, resH = map(int, args.resolution.split('x'))

    print("\n" + "=" * 70)
    print(" 🦯 SMART AI NAVIGATION CANE - COMPLETE UNIFIED SYSTEM")
    print("=" * 70)
    print(" Active Features:")
    print("   • Continuous YOLOv8 Obstacle Detection with 3-Zone Corridors")
    print(f"   • Multifunction Button on GPIO {BUTTON_PIN}:")
    print("       - 1 Click   : Read Text (OCR) / Stop reading")
    print("       - 2 Clicks  : Re-read Text (OCR)")
    print("       - Hold 2s   : Emergency SOS (Telegram + GPS Location)")
    print("   • Reading Mode isolates OCR: Obstacle detection pauses while reading!")
    print("   • Ultrasonic Distance Protection (<30 cm buzzer)")
    print("   • Live Visual & Terminal HUD Status Interface")
    print("=" * 70 + "\n")

    # 1. Initialize Subsystems
    tts = UnifiedAudioEngine()
    ocr = RapidOCRExtractor()
    controller = MasterCaneController(tts, ocr)

    # Keep listener persistent so garbage collection doesn't drop it
    button_listener = HardwareButtonListener(pin=BUTTON_PIN, controller=controller)
    controller.button_listener = button_listener

    # Start background keyboard thread
    threading.Thread(target=terminal_input_thread, args=(controller,), daemon=True).start()

    # 2. Load YOLO Model
    model_file = resolve_model_path(args.weights)
    print(f"[+] Loading YOLO Obstacle Model: {model_file}")
    model = YOLO(model_file)

    # 3. Start Camera Stream
    print(f"[+] Connecting Camera Index: {args.cam} ({resW}x{resH})...")
    videostream = CameraVideoStream(src=args.cam, resolution=(resW, resH)).start()
    time.sleep(1.0)

    tts.speak("Smart Cane system fully activated. Navigation ready.", force=True)

    frame_count = 0
    distance = -1
    last_terminal_print = 0.0
    last_ultrasonic_speech = 0.0
    fps_history = []

    try:
        while True:
            t0 = time.perf_counter()
            frame = videostream.read()
            if frame is None:
                time.sleep(0.01)
                continue

            frame_count += 1
            controller.set_current_frame(frame)

            # ==================================================================
            # ISOLATION GATE: IF IN OCR_READING OR EMERGENCY_SOS,
            # SUSPEND ALL OBSTACLE DETECTION AND ULTRASONIC SENSORS!
            # ==================================================================
            if controller.mode != "NAVIGATION":
                if HAS_RPI_GPIO:
                    GPIO.output(BUZZER_PIN, GPIO.LOW)

                now = time.time()
                if (now - last_terminal_print) > 1.0:
                    if controller.mode == "OCR_READING":
                        print(f"\r[📖 OCR READING ACTIVE] Obstacle detection suspended. Tap button to stop...   ", end="", flush=True)
                    elif controller.mode == "EMERGENCY_SOS":
                        print(f"\r[🚨 EMERGENCY SOS ACTIVE] Sending live GPS coordinates to Telegram...             ", end="", flush=True)
                    last_terminal_print = now

                # Render GUI banner if visual window is active
                if not args.no_show:
                    display_frame = frame.copy()
                    cv2.rectangle(display_frame, (0, 0), (resW, 36), (15, 15, 15), -1)
                    cv2.putText(display_frame, "MODE: OCR READING (OBSTACLE DETECTION PAUSED)", (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 220, 255), 2)
                    try:
                        cv2.imshow('🦯 Smart AI Navigation Cane - Live Vision', display_frame)
                        if cv2.waitKey(1) & 0xFF == ord('q'):
                            break
                    except Exception:
                        args.no_show = True

                time.sleep(0.03)
                continue

            # ==================================================================
            # 1. Ultrasonic Sensor (<30 cm Critical Hazard) - NAVIGATION ONLY
            # ==================================================================
            if frame_count % 4 == 0:
                distance = get_distance()

            if distance != -1 and distance < 30:
                if HAS_RPI_GPIO:
                    GPIO.output(BUZZER_PIN, GPIO.HIGH)
                now = time.time()
                if (now - last_ultrasonic_speech) > 4.0:
                    tts.speak(f"Stop! Obstacle very close at {int(distance)} centimeters!", force=True)
                    last_ultrasonic_speech = now
            else:
                if HAS_RPI_GPIO:
                    GPIO.output(BUZZER_PIN, GPIO.LOW)

            # ==================================================================
            # 2. YOLO Obstacle Detection - NAVIGATION ONLY
            # ==================================================================
            results = model(
                frame,
                conf=args.conf,
                imgsz=640,
                verbose=False
            )[0]

            alerts = analyze_navigation_corridors(resW, resH, results.boxes, results.names)

            # Announce hazards if ultrasonic is not active
            if alerts and (distance == -1 or distance >= 30):
                top_hazard = alerts[0]
                if top_hazard["urgency"] >= 2:
                    voice_msg = generate_voice_alert(top_hazard)
                    tts.speak(voice_msg, cooldown=3.0)

            # ==================================================================
            # 3. Compute FPS & Terminal Interface
            # ==================================================================
            dt = time.perf_counter() - t0
            fps = 1.0 / max(dt, 1e-4)
            fps_history.append(fps)
            if len(fps_history) > 15:
                fps_history.pop(0)
            avg_fps = sum(fps_history) / len(fps_history)

            now = time.time()
            if (now - last_terminal_print) > 1.2:
                dist_info = f"{int(distance)}cm" if distance != -1 else "--"
                if alerts:
                    top = alerts[0]
                    hazard_str = f"⚠️ [{top['label'].upper()}] in {top['zone']} ({top['proximity']})"
                else:
                    hazard_str = "🟢 Path Clear"
                print(f"\r[NAVIGATION] FPS: {avg_fps:.1f} | Dist: {dist_info} | {hazard_str} | Hazards: {len(alerts)}     ", end="", flush=True)
                last_terminal_print = now

            # ==================================================================
            # 4. GUI Window HUD Overlay
            # ==================================================================
            if not args.no_show:
                display_frame = frame.copy()
                line1 = int(resW * 0.33)
                line2 = int(resW * 0.66)

                # Draw corridor lines
                cv2.line(display_frame, (line1, 0), (line1, resH), (0, 255, 255), 1)
                cv2.line(display_frame, (line2, 0), (line2, resH), (0, 255, 255), 1)

                # Status Header
                cv2.rectangle(display_frame, (0, 0), (resW, 32), (18, 18, 18), -1)
                cv2.putText(display_frame, f"MODE: NAVIGATION", (10, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 255, 120), 2)
                cv2.putText(display_frame, f"FPS: {avg_fps:.1f} | Dist: {dist_info}", (resW - 170, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (0, 255, 255), 1)

                # Draw detected obstacle boxes
                for a in alerts:
                    x1, y1, x2, y2 = a["bbox"]
                    color = (0, 0, 255) if a["urgency"] == 3 else ((0, 165, 255) if a["urgency"] == 2 else (0, 220, 0))
                    cv2.rectangle(display_frame, (x1, y1), (x2, y2), color, 2)
                    tag = f"{a['label'].upper()} ({a['conf']*100:.0f}%)"
                    cv2.putText(display_frame, tag, (x1, max(15, y1 - 5)), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1)

                # Bottom Info Bar
                cv2.rectangle(display_frame, (0, resH - 30), (resW, resH), (15, 15, 15), -1)
                if alerts:
                    top = alerts[0]
                    cv2.putText(display_frame, f">> {top['label'].upper()} in {top['zone']} - {top['proximity']}", (10, resH - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 180, 255), 1)
                else:
                    cv2.putText(display_frame, ">> PATH CLEAR - Safe to proceed", (10, resH - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 255, 100), 1)

                try:
                    cv2.imshow('🦯 Smart AI Navigation Cane - Live Vision', display_frame)
                    if cv2.waitKey(1) & 0xFF == ord('q'):
                        break
                except Exception:
                    args.no_show = True

            time.sleep(0.01)

    except KeyboardInterrupt:
        print("\n[*] Exiting Smart Cane System...")
    finally:
        button_listener.stop()
        tts.stop()
        videostream.stop()
        cv2.destroyAllWindows()
        if HAS_RPI_GPIO:
            try:
                GPIO.output(BUZZER_PIN, GPIO.LOW)
                GPIO.cleanup()
            except Exception:
                pass
        print("\n[✓] System shut down cleanly.")


if __name__ == '__main__':
    main()
