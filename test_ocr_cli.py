#!/usr/bin/env python3
import os
import re
import sys
import time
import subprocess
import cv2
import numpy as np

def speak(text, rate=170):
    if not text or not text.strip():
        return
    print(f"\n[🔊 Speaking aloud]: \"{text}\"")
    clean = re.sub(r"\s+", " ", text).strip()
    sentences = [s.strip() for s in re.split(r"(?<=[.!?\n])\s+", clean) if s.strip()]
    if not sentences:
        sentences = [clean]
    for sent in sentences:
        try:
            subprocess.run(["espeak-ng", "-s", str(rate), sent], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            try:
                subprocess.run(["espeak", "-s", str(rate), sent], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                try:
                    import pyttsx3
                    engine = pyttsx3.init()
                    engine.setProperty("rate", rate)
                    engine.say(sent)
                    engine.runAndWait()
                except Exception as e:
                    print(f"[!] TTS error: {e}")

def get_camera_frame_burst(burst_count=3, burst_delay=0.15, width=1280, height=720):
    cam = None
    backend = None
    try:
        from picamera2 import Picamera2
        cam = Picamera2()
        cfg = cam.create_preview_configuration(main={"size": (width, height), "format": "RGB888"})
        cam.configure(cfg)
        cam.start()
        backend = "picamera2"
        print("[📷] Connected to Raspberry Pi Camera Module (libcamera).")
    except Exception as e:
        print(f"[ℹ] PiCamera2 not detected ({e}). Trying USB / V4L2 camera (Index 0)...")

    if backend is None:
        try:
            cap = cv2.VideoCapture(0)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
            if cap.isOpened():
                cam = cap
                backend = "opencv"
                print("[📷] Connected to USB / OpenCV Camera (Index 0).")
        except Exception as e:
            print(f"[!] OpenCV camera init failed: {e}")

    if backend is None:
        print("[⚠️] No camera hardware detected! Generating synthetic test image with text.")
        img = np.ones((height, width, 3), dtype=np.uint8) * 255
        cv2.putText(img, "SMART CANE OCR TEST", (100, 260), cv2.FONT_HERSHEY_SIMPLEX, 1.8, (0, 0, 0), 4)
        cv2.putText(img, "Raspberry Pi OCR Feature verified successfully.", (100, 360), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2)
        return [img]

    frames = []
    try:
        for _ in range(burst_count):
            if backend == "picamera2":
                rgb = cam.capture_array()
                frames.append(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
            elif backend == "opencv":
                ret, frame = cam.read()
                if ret and frame is not None:
                    frames.append(frame)
            time.sleep(burst_delay)
    finally:
        if backend == "picamera2":
            cam.stop()
        elif backend == "opencv":
            cam.release()
    return frames

def pick_sharpest_frame(frames):
    best_frame = frames[0]
    best_score = -1.0
    for f in frames:
        gray = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
        score = cv2.Laplacian(gray, cv2.CV_64F).var()
        if score > best_score:
            best_score = score
            best_frame = f
    return best_frame, best_score

def run_ocr(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
    enhanced = clahe.apply(gray)
    blurred = cv2.GaussianBlur(enhanced, (5, 5), 0)
    thresh = cv2.adaptiveThreshold(blurred, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 25, 15)

    try:
        from rapidocr_onnxruntime import RapidOCR
        ocr = RapidOCR()
        results, _ = ocr(thresh)
        if not results:
            results, _ = ocr(image)
        if results:
            results.sort(key=lambda b: b[0][0][1])
            lines = [b[1].strip() for b in results if float(b[2]) > 0.40 and len(b[1].strip()) > 0]
            return " ".join(lines), "rapidocr"
    except ImportError:
        pass

    try:
        import pytesseract
        text = pytesseract.image_to_string(thresh).strip()
        if text:
            return text, "tesseract"
    except ImportError:
        pass

    return "", "none"

def main():
    print("=" * 65)
    print("   RASPBERRY PI OCR FEATURE - COMMAND-LINE TEST")
    print("=" * 65)

    if len(sys.argv) > 1 and os.path.exists(sys.argv[1]):
        image_path = sys.argv[1]
        print(f"[+] Loading image from file: {image_path}")
        best_frame = cv2.imread(image_path)
        focus_score = cv2.Laplacian(cv2.cvtColor(best_frame, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()
    else:
        print("[+] Starting test from camera...")
        speak("Hold text in front of camera. Capturing in 3 seconds.")
        for remaining in range(3, 0, -1):
            print(f"    --> Capturing in {remaining}...")
            time.sleep(1.0)

        print("[+] Grabbing 3-frame burst...")
        frames = get_camera_frame_burst(burst_count=3)
        if not frames:
            print("[!] Failed to obtain any camera frames.")
            speak("Error capturing image from camera.")
            return

        best_frame, focus_score = pick_sharpest_frame(frames)
        print(f"[+] Selected sharpest frame (Focus score: {focus_score:.1f})")

    print("[+] Running OCR extraction...")
    t0 = time.time()
    text, engine_used = run_ocr(best_frame)
    latency_ms = (time.time() - t0) * 1000.0

    print("-" * 65)
    print(f" Engine Used : {engine_used.upper()}")
    print(f" OCR Latency : {latency_ms:.1f} ms")
    print(f" Text Length : {len(text)} characters")
    print("-" * 65)

    if text:
        print("\n=== EXTRACTED TEXT ===")
        print(text)
        print("======================\n")
        speak(text)
    else:
        print("\n[!] No clear text was detected.")
        speak("I could not find any text on that page.")

    print("\n[✓] Test completed successfully.")

if __name__ == "__main__":
    main()
