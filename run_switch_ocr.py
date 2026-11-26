#!/usr/bin/env python3
"""
================================================================================
SMART CANE - INTEGRATED SWITCH-DRIVEN OCR SYSTEM FOR RASPBERRY PI
================================================================================
Wiring:
  - Switch Terminal 1 : GPIO 27 (Physical Pin 13)
  - Switch Terminal 2 : GND (Physical Pin 14)
  - Internal pull-up enabled (active-low logic, no external resistor needed)

Switch Behaviors Supported:
  A) Toggle / Rocker / Slide Switch:
     - Flip ON  (Pin pulled to GND) : Activates camera, captures sharpest frame,
                                      extracts text with RapidOCR, and speaks aloud.
     - Flip OFF (Pin opens to 3.3V) : Immediately halts speech, releases camera,
                                      and speaks "OCR disabled. Navigation mode."

  B) Momentary Push Button:
     - Press once: Captures, extracts, and reads aloud.
     - Press while reading: Stops speech immediately.

  C) Terminal Fallback:
     - Press [ENTER] in terminal to toggle if hardware switch is not yet connected.
     - Type 'q' + [ENTER] to exit.
================================================================================
"""

import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import cv2
import numpy as np

# GPIO Pin Configuration
SWITCH_PIN = 27
BOUNCE_TIME = 0.05
BURST_COUNT = 3
BURST_DELAY = 0.12


# ==============================================================================
# 1. Non-Blocking Interruptible TTS Engine (Linux espeak-ng / pyttsx3)
# ==============================================================================
class AsyncTTS:
    def __init__(self, rate=170):
        self.rate = rate
        self.queue = queue.Queue()
        self.stop_event = threading.Event()
        self.current_process = None
        self._worker_thread = threading.Thread(target=self._run, daemon=True)
        self._worker_thread.start()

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
                continue

            if self.stop_event.is_set():
                self.queue.task_done()
                continue

            print(f" [🔊 TTS]: \"{sent}\"")
            try:
                # 1. Standard Raspberry Pi speech engine
                self.current_process = subprocess.Popen(
                    ["espeak-ng", "-s", str(self.rate), sent],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                self.current_process.wait()
            except FileNotFoundError:
                try:
                    # 2. Older espeak fallback
                    self.current_process = subprocess.Popen(
                        ["espeak", "-s", str(self.rate), sent],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    self.current_process.wait()
                except Exception:
                    # 3. pyttsx3 fallback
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
# 2. Camera Subsystem (PiCamera2 with OpenCV USB Webcam Fallback)
# ==============================================================================
class CameraManager:
    def __init__(self, width=1280, height=720):
        self.width = width
        self.height = height
        self.cam = None
        self.backend = None

    def open(self):
        if self.cam is not None:
            return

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
            print(" [📷 CAMERA] Connected to Raspberry Pi Camera Module (libcamera).")
            return
        except Exception as e:
            print(f" [ℹ] PiCamera2 not detected ({e}). Trying USB / OpenCV...")

        # 2. Try OpenCV (USB webcam Index 0)
        try:
            cap = cv2.VideoCapture(0)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
            if cap.isOpened():
                self.cam = cap
                self.backend = "opencv"
                print(" [📷 CAMERA] Connected to USB / OpenCV Webcam (Index 0).")
                return
        except Exception as e:
            print(f" [!] OpenCV Camera init error: {e}")

        # 3. Fallback dummy frame generator
        self.backend = "dummy"
        print(" [⚠️ CAMERA] Running with synthetic camera frame generator.")

    def capture_burst(self, count=BURST_COUNT, delay=BURST_DELAY):
        if self.cam is None and self.backend != "dummy":
            self.open()

        frames = []
        if self.backend == "dummy":
            blank = np.ones((self.height, self.width, 3), dtype=np.uint8) * 255
            cv2.putText(blank, "SMART CANE OCR SYSTEM", (120, 260), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (0, 0, 0), 4)
            cv2.putText(blank, "Switch-driven OCR is working properly.", (120, 360), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2)
            cv2.putText(blank, "Safe navigation active.", (120, 440), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2)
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
                print(f" [!] Capture exception: {e}")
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
        self.cam = None
        self.backend = None


# ==============================================================================
# 3. OCR Engine (RapidOCR ONNX with Tesseract fallback)
# ==============================================================================
class OCREngine:
    def __init__(self):
        self.engine = None
        try:
            from rapidocr_onnxruntime import RapidOCR
            self.engine = RapidOCR()
            print(" [🔍 OCR] Initialized RapidOCR (ONNX Runtime engine).")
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
            return "OCR library not installed."

        proc = self.preprocess(image)

        # RapidOCR
        if hasattr(self.engine, "__call__"):
            results, _ = self.engine(proc)
            if not results:
                results, _ = self.engine(image)
            if not results:
                return ""
            # Sort top to bottom
            results.sort(key=lambda b: b[0][0][1])
            lines = [b[1].strip() for b in results if float(b[2]) > 0.40 and len(b[1].strip()) > 0]
            return " ".join(lines)

        # Tesseract fallback
        import pytesseract
        return pytesseract.image_to_string(proc).strip()


# ==============================================================================
# 4. Integrated Switch & Feature Controller
# ==============================================================================
class SwitchOCRController:
    def __init__(self, camera, ocr, tts):
        self.camera = camera
        self.ocr = ocr
        self.tts = tts
        self.is_active = False
        self.generation = 0
        self.lock = threading.Lock()

    def enable_ocr(self):
        """Called when switch is turned ON or pressed."""
        with self.lock:
            if self.is_active:
                # If already active, trigger re-read
                print("\n[⚡ SWITCH] Re-reading text...")
                self._trigger_read()
                return

            self.is_active = True
            self.generation += 1

        print("\n" + "=" * 60)
        print(" [🟢 SWITCH ON] ===> OCR FEATURE ENABLED")
        print("=" * 60)

        self.tts.speak("OCR mode enabled. Point at text.", interrupt=True)
        self.camera.open()
        time.sleep(0.5)
        self._trigger_read()

    def disable_ocr(self):
        """Called when switch is turned OFF or pressed to stop."""
        with self.lock:
            if not self.is_active:
                return
            self.is_active = False
            self.generation += 1

        print("\n" + "=" * 60)
        print(" [🔴 SWITCH OFF] ===> OCR FEATURE DISABLED (NAVIGATION MODE)")
        print("=" * 60)

        self.tts.stop()
        self.tts.speak("OCR disabled. Navigation mode.", interrupt=True)
        self.camera.close()

    def toggle(self):
        """Toggle state on push button press."""
        with self.lock:
            active = self.is_active

        if active:
            self.disable_ocr()
        else:
            self.enable_ocr()

    def _trigger_read(self):
        with self.lock:
            self.generation += 1
            gen = self.generation
        threading.Thread(target=self._run_pipeline, args=(gen,), daemon=True).start()

    def _run_pipeline(self, gen):
        self.tts.speak("Reading.", interrupt=True)

        # 1. Grab burst frames
        print(" [📸] Capturing frames...")
        frames = self.camera.capture_burst(count=BURST_COUNT, delay=BURST_DELAY)
        if not frames:
            self.tts.speak("Camera capture failed. Try again.")
            return

        best_frame, focus_score = self.ocr.get_sharpest(frames)
        print(f" [🎯] Sharpest frame selected (Laplacian focus score: {focus_score:.1f})")

        # 2. Run OCR
        t0 = time.time()
        text = self.ocr.extract(best_frame)
        latency = (time.time() - t0) * 1000.0

        with self.lock:
            if not self.is_active or self.generation != gen:
                print(" [⏹] Reading canceled by switch toggle.")
                return

        print(f" [⚡] OCR Inference: {latency:.0f} ms | Chars: {len(text)}")

        if not text:
            print(" [ℹ] No readable text found.")
            self.tts.speak("I couldn't find any text on that page.")
            return

        print("\n" + "-" * 60)
        print(" EXTRACTED TEXT:")
        print(text)
        print("-" * 60 + "\n")

        # 3. Read aloud sentence-by-sentence
        sentences = self.tts._split(text)
        for s in sentences:
            with self.lock:
                if not self.is_active or self.generation != gen:
                    break
            self.tts.speak(s)


# ==============================================================================
# 5. Main Execution Entry Point
# ==============================================================================
def main():
    print("=" * 70)
    print(" SMART CANE: SWITCH-DRIVEN OCR SYSTEM")
    print("=" * 70)
    print(f" * Switch Pin : GPIO {SWITCH_PIN} (Physical Header Pin 13)")
    print(" * Ground Pin : GND     (Physical Header Pin 14)")
    print("=" * 70)

    tts = AsyncTTS()
    camera = CameraManager()
    ocr = OCREngine()
    controller = SwitchOCRController(camera, ocr, tts)

    # Setup GPIO switch using gpiozero
    gpio_ready = False
    try:
        from gpiozero import Button
        # Active-low (pull_up=True): closing switch connects pin 27 to GND
        switch = Button(SWITCH_PIN, pull_up=True, bounce_time=BOUNCE_TIME)

        # Detect both Toggle Switch (ON/OFF) and Push Button
        switch.when_pressed = controller.enable_ocr
        switch.when_released = controller.disable_ocr

        gpio_ready = True
        print(f"[OK] Switch hardware listener active on GPIO {SWITCH_PIN}.")
    except Exception as e1:
        try:
            import RPi.GPIO as GPIO
            GPIO.setmode(GPIO.BCM)
            GPIO.setup(SWITCH_PIN, GPIO.IN, pull_up_down=GPIO.PUD_UP)

            def _gpio_event(channel):
                is_pressed = (GPIO.input(SWITCH_PIN) == 0)
                if is_pressed:
                    controller.enable_ocr()
                else:
                    controller.disable_ocr()

            GPIO.add_event_detect(
                SWITCH_PIN, GPIO.BOTH, callback=_gpio_event, bouncetime=int(BOUNCE_TIME * 1000)
            )
            gpio_ready = True
            print(f"[OK] Switch hardware listener active on GPIO {SWITCH_PIN} (RPi.GPIO).")
        except Exception as e2:
            print(f"[!] GPIO not initialized ({e2}). Terminal simulation enabled.")

    print("\n--- SYSTEM READY ---")
    print("Usage:")
    print("  - Flip / Press Switch ON  ➔ Enables OCR, captures, and reads aloud")
    print("  - Flip / Press Switch OFF ➔ Stops audio and switches back to Navigation")
    print("  - Terminal fallback       ➔ Press [ENTER] to toggle switch state")
    print("  - Quit                    ➔ Type 'q' + [ENTER] or press Ctrl+C\n")

    tts.speak("Smart Cane system ready.")

    try:
        while True:
            cmd = input().strip().lower()
            if cmd == "q":
                break
            else:
                controller.toggle()
    except KeyboardInterrupt:
        print("\nExiting...")
    finally:
        controller.disable_ocr()
        tts.stop()
        camera.close()
        try:
            import RPi.GPIO as GPIO
            GPIO.cleanup()
        except Exception:
            pass
        print("[Done] System cleanly shut down.")


if __name__ == "__main__":
    main()
