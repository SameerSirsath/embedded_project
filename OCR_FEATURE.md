# 🦯 Button-Driven OCR Reading Feature

This document explains the hardware wiring, state machine architecture, and workflow for the dedicated button-driven Optical Character Recognition (OCR) reading mode in the Smart AI Cane navigation system.

---

## 📌 1. Hardware Wiring

The OCR subsystem uses a dedicated physical push button connected directly to the Raspberry Pi:

| Component | Raspberry Pi Pin | Header Pin Number | Configuration |
|---|---|---|---|
| **OCR Button Leg A** | **GPIO 27** (BCM) | Pin 13 | Configured with internal pull-up (`pull_up=True`) |
| **OCR Button Leg B** | **GND** | Pin 14 (or any GND) | Common ground |

> [!NOTE]
> - **Internal Pull-Up**: No external pull-up resistor is required. Pressing the button pulls GPIO 27 to LOW (active-low logic).
> - **Pin Separation**: GPIO 27 is dedicated to OCR. It is completely independent of GPIO 17 (used for the SOS emergency / navigation button) and ultrasonic pins (GPIO 23/24).
> - **Mechanical Debounce**: Debounced in hardware abstraction via `gpiozero.Button(bounce_time=0.05)`.

---

## 🔄 2. The 4-State OCR State Machine

The OCR subsystem operates a sequential 4-state workflow designed for seamless operation by visually impaired users:

```text
                  [ Click 1 ]
  NAVIGATION  ──────────────────►  OCR_ARMED
      ▲                               │  ▲
      │                               │  │ [ Click 3 ]
      │ [ Click 4 ]       [ Click 2 ] │  │ (Stop TTS)
      │                               ▼  │
  NAVIGATION  ◄──────────────────  OCR_READING
```

| Click | State Transition | System Action & Audio Prompt |
|:---:|---|---|
| **1st** | `NAVIGATION` ➔ `OCR_ARMED` | Initializes camera if needed, sets detector FPS to preview rate (5 FPS), speaks *"OCR ready. Point at text and press again."* |
| **2nd** | `OCR_ARMED` ➔ `OCR_READING` | Pauses obstacle detection FPS (0 FPS) to free CPU/camera, clears TTS queue, speaks *"Reading."*, grabs image burst, extracts text using RapidOCR, and begins reading sentences aloud. |
| **3rd** | `OCR_READING` ➔ `OCR_ARMED` | Immediately stops TTS playback, cancels remaining sentences, restores preview FPS, and speaks *"Stopped. Press again to re-read."* |
| **4th** | `OCR_ARMED` ➔ `NAVIGATION` | Releases camera resources, restores navigation detector FPS (15 FPS), speaks *"Navigation mode."*, and resets click sequence. |

---

## ⚙️ 3. Configuration Constants

Configured in `smart_cane/config.py`:

```python
# --- Dedicated OCR Button -----------------------------------
OCR_BUTTON_PIN         = int(os.getenv("SC_OCR_BUTTON_PIN", "27"))
OCR_BUTTON_BOUNCE_TIME = 0.05    # Mechanical switch debounce (seconds)
OCR_CAPTURE_COOLDOWN   = 0.8     # Cooldown timer to reset idle sequence (seconds)
OCR_PREVIEW_FPS        = 5       # Low-FPS preview rate while armed
```

---

## 🛡️ 4. Safety & Hygiene Architecture

1. **Camera Resource Coordination**:
   - `PiCamera2Capture` and `OpenCVCamera` release underlying camera handles when returning to `NAVIGATION` mode.
   - When entering `OCR_ARMED`, camera captures are cleanly re-opened.
2. **Detector FPS Arbitration**:
   - `OCRModeManager` informs `ModeManager` when active (`mode = "ocr"`) so obstacle detection and OCR reading do not compete for the detector FPS.
   - In `OCR_READING`, detector FPS is reduced to 0 to prioritize RapidOCR ONNX inference on Pi CPU.
   - On exiting back to `NAVIGATION`, detector FPS is safely restored to `Config.NAV_FPS` (15 FPS).
3. **TTS Queue Hygiene & Generation Counter**:
   - Every read increments `reading_generation`. Late-arriving results from previous captures or canceled reads are automatically discarded.
   - TTS queue is cleared via `tts.stop()` before queuing new sentences to prevent stale speech.
   - If capture or OCR encounters an issue (e.g. blurry frame, no text found, camera disconnect), the system speaks a helpful error message and stays in `OCR_ARMED` rather than crashing.

---

## 🧪 5. Verification & Testing

### Running Unit Tests
Unit tests run completely headless without physical GPIO:
```bash
pytest tests/test_ocr_feature.py
```
This tests:
- `OCRButtonController.trigger(n)` for $n = 1 \dots 4$.
- Cooldown timer reset.
- Complete state machine cycle (`NAVIGATION` ➔ `OCR_ARMED` ➔ `OCR_READING` ➔ `OCR_ARMED` ➔ `NAVIGATION`).
- Camera grab & OCR exception handling.
- Obstacle detector FPS transitions.

### Smoke Testing on Raspberry Pi
1. Run system:
   ```bash
   python smart_ai_cane.py
   ```
2. **Press OCR button (GPIO 27) once**:
   - Hear: *"OCR ready. Point at text and press again."*
   - Obstacle detection lowers to 5 FPS preview.
3. **Point camera at a printed document and press button a second time**:
   - Hear: *"Reading."*
   - RapidOCR processes the page (~1 s latency) and begins reading sentences aloud.
4. **Press button a third time while text is being spoken**:
   - Speech stops immediately (< 1 s).
   - Hear: *"Stopped. Press again to re-read."*
5. **Press button a fourth time**:
   - Hear: *"Navigation mode."*
   - Obstacle detector resumes full navigation speed (15 FPS).
