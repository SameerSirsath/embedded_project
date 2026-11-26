#!/usr/bin/env python3
"""
================================================================================
SMART CANE - SINGLE BUTTON MULTIPLEXED SYSTEM (OCR + EMERGENCY SOS)
================================================================================
Hardware Connection:
  - Single Push Button : GPIO 17 (Physical Pin 11) to GND (Physical Pin 9 or 14)
  - Uses Raspberry Pi internal pull-up (Active-LOW logic)

Button Actions:
  1. Single Click (Tap once) :
       - If idle: Captures sharpest frame, runs RapidOCR, and reads aloud.
       - If currently speaking: Instantly stops reading.
  2. Double Click (Tap twice) :
       - Forces a fresh capture and re-reads the page.
  3. Long Press (Hold for >= 2.0 seconds) :
       - Triggers EMERGENCY SOS!
       - Immediately interrupts any speech.
       - Speaks: "Emergency alert activated! Sending live location."
       - Sends Telegram SOS message with live Google Maps GPS coordinates.
================================================================================
"""

import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import cv2
import numpy as np
import requests

# ---------------- CONFIGURATION ----------------
BUTTON_PIN = int(os.getenv("SC_BUTTON_PIN", "17"))
HOLD_TIME_SEC = 2.0       # Hold 2 seconds for SOS
DOUBLE_CLICK_GAP = 0.45    # Time window for double click (seconds)

# Telegram Credentials
BOT_TOKEN = os.getenv("SC_BOT_TOKEN", "9089048383:AAHl9P7B4zchlIpdtYIGXdX3V77UocG2Y2A")
CHAT_ID = os.getenv("SC_CHAT_ID", "6019364300")

# Camera & OCR Settings
CAMERA_WIDTH = 1280
CAMERA_HEIGHT = 720
BURST_COUNT = 3
BURST_DELAY = 0.12


# ==============================================================================
# 1. Non-Blocking Interruptible TTS Engine
# ==============================================================================
class AsyncTTS:
    def __init__(self, rate=170):
        self.rate = rate
        self.queue = queue.Queue()
        self.stop_event = threading.Event()
        self.current_process = None
        self._is_speaking = False
        self._worker_thread = threading.Thread(target=self._run, daemon=True)
        self._worker_thread.start()

    def is_speaking(self):
        return self._is_speaking or not self.queue.empty()

    def speak(self, text, interrupt=False):
        if not text or not text.strip():
            return
        if interrupt:
            self.stop()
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
        text = re.sub(r"\s+", " ", text).strip()
        parts = [s.strip() for s in re.split(r"(?<=[.!?\n])\s+", text) if s.strip()]
        return parts if parts else [text]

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
            print(f" [🔊 TTS]: \"{sent}\"")
            try:
                self.current_process = subprocess.Popen(
                    ["espeak-ng", "-s", str(self.rate), sent],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                self.current_process.wait()
            except FileNotFoundError:
                try:
                    self.current_process = subprocess.Popen(
                        ["espeak", "-s", str(self.rate), sent],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    self.current_process.wait()
                except Exception:
                    try:
                        import pyttsx3
                        eng = pyttsx3.init()
                        eng.setProperty("rate", self.rate)
                        eng.say(sent)
                        eng.runAndWait()
                    except Exception as e:
                        print(f" [!] TTS error: {e}")
            finally:
                self.current_process = None
                self.queue.task_done()


# ==============================================================================
# 2. Camera Manager (PiCamera2 + OpenCV USB Fallback)
# ==============================================================================
class CameraManager:
    def __init__(self, width=CAMERA_WIDTH, height=CAMERA_HEIGHT):
        self.width = width
        self.height = height
        self.cam = None
        self.backend = None
        self._init_camera()

    def _init_camera(self):
        # 1. Try PiCamera2 (Raspberry Pi Camera Module via libcamera)
        try:
            from picamera2 import Picamera2
            self.cam = Picamera2()
            cfg = self.cam.create_preview_configuration(
                main={"size": (self.width, self.height), "format": "RGB888"}
            )
            self.cam.configure(cfg)
            self.cam.start()
            self.backend = "picamera2"
            print(" [📷 CAMERA] Initialized Raspberry Pi Camera (libcamera).")
            return
        except Exception as e:
            print(f" [ℹ] PiCamera2 not detected ({e}). Trying USB Webcam...")

        # 2. Try OpenCV (USB webcam Index 0)
        try:
            cap = cv2.VideoCapture(0)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
            if cap.isOpened():
                self.cam = cap
                self.backend = "opencv"
                print(" [📷 CAMERA] Initialized USB Camera (Index 0).")
                return
        except Exception as e:
            print(f" [!] OpenCV Camera init error: {e}")

        # 3. Fallback dummy frame
        self.backend = "dummy"
        print(" [⚠️ CAMERA] Running with synthetic camera frame generator.")

    def capture_burst(self, count=BURST_COUNT, delay=BURST_DELAY):
        frames = []
        if self.backend == "dummy":
            blank = np.ones((self.height, self.width, 3), dtype=np.uint8) * 255
            cv2.putText(blank, "SMART CANE OCR DEMO", (120, 260), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (0, 0, 0), 4)
            cv2.putText(blank, "Single button OCR read feature working.", (120, 360), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2)
            return [blank]

        for _ in range(count):
            try:
                if self.backend == "picamera2":
                    rgb = self.cam.capture_array()
                    frames.append(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
                elif self.backend == "opencv":
                    ret, frame = self.cam.read()
                    if ret and frame is not None:
                        frames.append(frame)
            except Exception as e:
                print(f" [!] Capture error: {e}")
            time.sleep(delay)
        return frames

    def close(self):
        if self.backend == "picamera2" and self.cam:
            try:
                self.cam.stop()
                self.cam.close()
            except Exception:
                pass
        elif self.backend == "opencv" and self.cam:
            self.cam.release()


# ==============================================================================
# 3. OCR Engine (RapidOCR ONNX with Tesseract Fallback)
# ==============================================================================
class OCREngine:
    def __init__(self):
        self.engine = None
        try:
            from rapidocr_onnxruntime import RapidOCR
            self.engine = RapidOCR()
            print(" [🔍 OCR] Initialized RapidOCR (ONNX).")
        except ImportError:
            try:
                import pytesseract
                self.engine = pytesseract
                print(" [🔍 OCR] Initialized Tesseract OCR.")
            except ImportError:
                print(" [!] Neither RapidOCR nor pytesseract found.")

    @staticmethod
    def get_sharpest(frames):
        best, best_score = frames[0], -1.0
        for f in frames:
            gray = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
            score = cv2.Laplacian(gray, cv2.CV_64F).var()
            if score > best_score:
                best_score = score
                best = f
        return best, best_score

    @staticmethod
    def preprocess(image):
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
        enhanced = clahe.apply(gray)
        blurred = cv2.GaussianBlur(enhanced, (5, 5), 0)
        return cv2.adaptiveThreshold(
            blurred, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 25, 15
        )

    def extract(self, image):
        if self.engine is None:
            return "OCR engine not installed."

        proc = self.preprocess(image)

        # RapidOCR
        if hasattr(self.engine, "__call__"):
            results, _ = self.engine(proc)
            if not results:
                results, _ = self.engine(image)
            if not results:
                return ""
            results.sort(key=lambda b: b[0][0][1])
            lines = [b[1].strip() for b in results if float(b[2]) > 0.40 and len(b[1].strip()) > 0]
            return " ".join(lines)

        # Tesseract fallback
        import pytesseract
        return pytesseract.image_to_string(proc).strip()


# ==============================================================================
# 4. GPS & Telegram Subsystems
# ==============================================================================
def get_gps_location():
    """Reads NMEA GPS coordinates from hardware serial if available."""
    try:
        import serial
        import pynmea2
        with serial.Serial("/dev/ttyAMA0", baudrate=9600, timeout=1.5) as ser:
            start = time.time()
            while time.time() - start < 3.0:
                line = ser.readline().decode('ascii', errors='replace')
                if line.startswith('$GPGGA') or line.startswith('$GNGGA'):
                    msg = pynmea2.parse(line)
                    if msg.latitude != 0 and msg.longitude != 0:
                        return msg.latitude, msg.longitude
    except Exception:
        pass
    return None, None


def send_telegram_alert(message):
    """Sends background emergency alert to Telegram bot."""
    def _send():
        try:
            url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
            payload = {"chat_id": CHAT_ID, "text": message}
            requests.post(url, data=payload, timeout=5)
            print("[✓] Telegram SOS message sent successfully!")
        except Exception as e:
            print(f"[!] Failed to send Telegram SOS message: {e}")

    threading.Thread(target=_send, daemon=True).start()


# ==============================================================================
# 5. Multiplexed Single-Button Cane Controller
# ==============================================================================
class SmartCaneController:
    def __init__(self, camera, ocr, tts):
        self.camera = camera
        self.ocr = ocr
        self.tts = tts
        self.reading_generation = 0
        self.lock = threading.Lock()
        self.is_reading = False

    # ---------------- SOS ACTION (LONG PRESS) ----------------
    def trigger_sos(self):
        print("\n" + "!" * 65)
        print(" 🚨 [LONG PRESS DETECTED] ===> TRIGGERING EMERGENCY SOS!")
        print("!" * 65)

        # 1. Immediately cancel any OCR reading
        with self.lock:
            self.reading_generation += 1
            self.is_reading = False
        self.tts.stop()

        # 2. Speak urgent voice alert
        self.tts.speak("Emergency alert activated! Sending live location.", interrupt=True)

        # 3. Retrieve GPS location
        lat, lon = get_gps_location()
        if lat and lon:
            maps_link = f"https://maps.google.com/?q={lat},{lon}"
            msg = f"🚨 EMERGENCY SOS FROM SMART CANE!\n\nUser pressed the emergency button.\n\n📍 Live Location:\n{maps_link}"
        else:
            msg = "🚨 EMERGENCY SOS FROM SMART CANE!\n\nUser pressed the emergency button.\n(GPS coordinates currently acquiring)"

        # 4. Dispatch Telegram message
        send_telegram_alert(msg)

    # ---------------- OCR ACTION (SINGLE / DOUBLE CLICK) ----------------
    def trigger_ocr_click(self, double=False):
        with self.lock:
            # If already reading, a single click acts as a stop button
            if self.is_reading and not double:
                print("\n[⏹ STOP] Halting OCR reading...")
                self.reading_generation += 1
                self.is_reading = False
                self.tts.stop()
                self.tts.speak("Stopped.")
                return

            self.reading_generation += 1
            gen = self.reading_generation
            self.is_reading = True

        tag = "DOUBLE CLICK" if double else "SINGLE CLICK"
        print(f"\n[📖 {tag}] ===> Capturing & reading page text...")
        threading.Thread(target=self._run_ocr_pipeline, args=(gen,), daemon=True).start()

    def _run_ocr_pipeline(self, gen):
        self.tts.speak("Reading.", interrupt=True)

        # Grab frames
        frames = self.camera.capture_burst(count=BURST_COUNT, delay=BURST_DELAY)
        if not frames:
            with self.lock:
                self.is_reading = False
            self.tts.speak("Camera capture failed. Try again.")
            return

        best_frame, focus = self.ocr.get_sharpest(frames)
        print(f" [🎯] Sharpest frame picked (Laplacian score: {focus:.1f})")

        # Run OCR
        t0 = time.time()
        text = self.ocr.extract(best_frame)
        latency = (time.time() - t0) * 1000.0

        with self.lock:
            if self.reading_generation != gen or not self.is_reading:
                return

        print(f" [⚡] OCR Inference: {latency:.0f} ms | Chars: {len(text)}")

        if not text:
            with self.lock:
                self.is_reading = False
            self.tts.speak("I couldn't find any text on that page.")
            return

        print("\n" + "=" * 60)
        print(" EXTRACTED TEXT:")
        print(text)
        print("=" * 60 + "\n")

        # Speak text sentence by sentence
        sentences = self.tts._split(text)
        for s in sentences:
            with self.lock:
                if self.reading_generation != gen or not self.is_reading:
                    break
            self.tts.speak(s)

        with self.lock:
            if self.reading_generation == gen:
                self.is_reading = False


# ==============================================================================
# 6. Button Hardware Listener (Single, Double, and Long-Press Hold)
# ==============================================================================
class ButtonMultiplexer:
    def __init__(self, pin, controller, hold_time=HOLD_TIME_SEC, gap=DOUBLE_CLICK_GAP):
        self.pin = pin
        self.controller = controller
        self.hold_time = hold_time
        self.gap = gap
        self.click_count = 0
        self.press_start = 0.0
        self.timer = None
        self.held_triggered = False
        self.lock = threading.Lock()

        try:
            from gpiozero import Button
            self.btn = Button(pin, pull_up=True, bounce_time=0.05, hold_time=self.hold_time)
            self.btn.when_held = self._on_held
            self.btn.when_pressed = self._on_press
            self.btn.when_released = self._on_release
            print(f"[OK] Hardware button listener active on GPIO {pin}.")
        except Exception as e:
            print(f"[!] GPIO error: {e}. Terminal fallback active.")

    def _on_held(self):
        with self.lock:
            self.held_triggered = True
            self.click_count = 0
            if self.timer and self.timer.is_alive():
                self.timer.cancel()
        self.controller.trigger_sos()

    def _on_press(self):
        with self.lock:
            self.press_start = time.time()
            self.held_triggered = False
            self.click_count += 1

    def _on_release(self):
        with self.lock:
            if self.held_triggered:
                return
            if self.timer and self.timer.is_alive():
                self.timer.cancel()
            self.timer = threading.Timer(self.gap, self._evaluate_clicks)
            self.timer.start()

    def _evaluate_clicks(self):
        with self.lock:
            n = self.click_count
            self.click_count = 0
            if self.held_triggered:
                return

        if n == 1:
            self.controller.trigger_ocr_click(double=False)
        elif n >= 2:
            self.controller.trigger_ocr_click(double=True)


# ==============================================================================
# 7. Main Function
# ==============================================================================
def main():
    print("=" * 70)
    print(" SMART CANE: SINGLE BUTTON MULTIPLEXED SYSTEM (OCR + SOS)")
    print("=" * 70)
    print(f" * Button Pin : GPIO {BUTTON_PIN} (Physical Pin 11)")
    print(" * Controls:")
    print("     - Tap 1 time   ➔ OCR Read aloud (or Stop speaking)")
    print("     - Tap 2 times  ➔ Force Re-read page")
    print("     - Hold 2 sec   ➔ EMERGENCY SOS (Telegram Alert + GPS)")
    print("     - Terminal     ➔ Press [ENTER] to simulate click; 'sos' for SOS; 'q' to quit")
    print("=" * 70 + "\n")

    tts = AsyncTTS()
    camera = CameraManager()
    ocr = OCREngine()
    controller = SmartCaneController(camera, ocr, tts)
    ButtonMultiplexer(pin=BUTTON_PIN, controller=controller)

    tts.speak("Smart Cane system ready.")

    try:
        while True:
            cmd = input().strip().lower()
            if cmd == "q":
                break
            elif cmd == "sos":
                controller.trigger_sos()
            elif cmd == "2":
                controller.trigger_ocr_click(double=True)
            else:
                controller.trigger_ocr_click(double=False)
    except KeyboardInterrupt:
        print("\nExiting...")
    finally:
        tts.stop()
        camera.close()
        try:
            import RPi.GPIO as GPIO
            GPIO.cleanup()
        except Exception:
            pass
        print("[Done] Exited cleanly.")


if __name__ == "__main__":
    main()
