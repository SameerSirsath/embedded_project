import threading
import time

from ..config import Config


class OCRModeManager:
    """
    Dedicated 4-state OCR Mode Manager for Smart Cane.

    State Transitions:
      NAVIGATION   -> (Click 1) -> OCR_ARMED    (preview on, tts prompts user)
      OCR_ARMED    -> (Click 2) -> OCR_READING  (capture, rapidocr, start tts)
      OCR_READING  -> (Click 3) -> OCR_ARMED    (stop tts, ready to re-read)
      OCR_ARMED    -> (Click 4) -> NAVIGATION   (release camera, restore nav fps)
    """

    def __init__(self, page_reader, tts, button, detector_controller=None, mode_manager=None):
        self.reader = page_reader
        self.tts = tts
        self.button = button
        self.detector = detector_controller
        self.mode_manager = mode_manager

        self.state = "NAVIGATION"
        self.reading_generation = 0
        self._page_hash = None
        self._stopped_from_reading = False
        self._lock = threading.Lock()
        self._reading_thread = None

    def start(self):
        """Attaches button callbacks to start monitoring clicks."""
        if self.button:
            self.button.callback = self.handle_click
            self.button.on_click = self.handle_click

    def handle_click(self, click_num=None):
        """Dispatch state transitions based on click number (1-4) or sequential press."""
        with self._lock:
            current_state = self.state

            # Explicit click numbers (1-4)
            if click_num == 1:
                if current_state == "NAVIGATION":
                    self._enter_armed()
                elif current_state == "OCR_ARMED":
                    # If button counter reset after cooldown, pressing again in OCR_ARMED triggers reading
                    self._start_reading()
            elif click_num == 2:
                if current_state in ("OCR_ARMED", "NAVIGATION"):
                    self._start_reading()
            elif click_num == 3:
                if current_state in ("OCR_READING", "OCR_ARMED"):
                    self._stop_reading()
            elif click_num == 4:
                self._exit_to_navigation()
            elif click_num is None:
                # Cycle sequentially based on state
                if current_state == "NAVIGATION":
                    self._enter_armed()
                elif current_state == "OCR_ARMED":
                    if self._stopped_from_reading:
                        self._exit_to_navigation()
                    else:
                        self._start_reading()
                elif current_state == "OCR_READING":
                    self._stop_reading()

    # --------- State Transitions --------------------------------
    def _enter_armed(self):
        """Click 1: NAVIGATION -> OCR_ARMED"""
        self.state = "OCR_ARMED"
        self._stopped_from_reading = False

        if self.mode_manager:
            self.mode_manager.mode = "ocr"

        self._reopen_camera()

        # Lower detector FPS to preview FPS while armed
        if self.detector:
            preview_fps = getattr(Config, "OCR_PREVIEW_FPS", 5)
            self.detector.set_fps(preview_fps)

        if self.tts:
            self.tts.speak("OCR ready. Point at text and press again.")

    def _start_reading(self, sync=False):
        """Click 2: OCR_ARMED -> OCR_READING"""
        self.state = "OCR_READING"
        self._stopped_from_reading = False
        self.reading_generation += 1
        gen = self.reading_generation

        # Pause or lower obstacle detector FPS to near-zero to free camera / CPU
        if self.detector:
            self.detector.set_fps(0)

        # Clear any stale sentences in TTS queue
        if self.tts:
            self.tts.stop()
            self.tts.speak("Reading.")

        if sync:
            self._execute_read(gen)
        else:
            self._reading_thread = threading.Thread(
                target=self._execute_read, args=(gen,), daemon=True
            )
            self._reading_thread.start()

    def _execute_read(self, generation):
        """Captures frame and runs OCR pipeline."""
        if not self.reader:
            with self._lock:
                if self.reading_generation == generation:
                    self.state = "OCR_ARMED"
            if self.tts:
                self.tts.speak("Reader not available.")
            return

        try:
            img = self.reader.grab()
        except Exception as e:
            print(f"[OCRModeManager] capture error: {e}")
            with self._lock:
                if self.reading_generation == generation:
                    self.state = "OCR_ARMED"
            if self.tts:
                self.tts.speak("I couldn't capture the page. Try again.")
            return

        if img is None:
            with self._lock:
                if self.reading_generation == generation:
                    self.state = "OCR_ARMED"
            if self.tts:
                self.tts.speak("Camera returned no image. Try again.")
            return

        try:
            text = self.reader.extract_text(img)
        except Exception as e:
            print(f"[OCRModeManager] ocr error: {e}")
            with self._lock:
                if self.reading_generation == generation:
                    self.state = "OCR_ARMED"
            if self.tts:
                self.tts.speak("OCR failed. More light, or hold still.")
            return

        # Check generation counter to ignore late results if canceled/stopped
        with self._lock:
            if self.reading_generation != generation or self.state != "OCR_READING":
                return

        if not text or not text.strip():
            with self._lock:
                self.state = "OCR_ARMED"
            if self.tts:
                self.tts.speak("I couldn't find any text on that page.")
            return

        # Text found: split into sentences and speak
        if hasattr(self.reader, "page_hash"):
            try:
                self._page_hash = self.reader.page_hash(img)
            except Exception:
                pass

        if self.tts:
            sentences = self.tts.split(text)
            for sentence in sentences:
                with self._lock:
                    if self.reading_generation != generation or self.state != "OCR_READING":
                        break
                self.tts.speak(sentence)

    def _stop_reading(self):
        """Click 3: OCR_READING -> OCR_ARMED (stop TTS, ready to re-read)"""
        self.reading_generation += 1
        self.state = "OCR_ARMED"
        self._stopped_from_reading = True

        if self.detector:
            preview_fps = getattr(Config, "OCR_PREVIEW_FPS", 5)
            self.detector.set_fps(preview_fps)

        if self.tts:
            self.tts.stop()
            self.tts.speak("Stopped. Press again to re-read.")

    def _exit_to_navigation(self):
        """Click 4: OCR_ARMED -> NAVIGATION"""
        self.reading_generation += 1
        self.state = "NAVIGATION"
        self._stopped_from_reading = False

        if self.mode_manager:
            self.mode_manager.mode = "navigation"

        if self.tts:
            self.tts.stop()

        self._release_camera()

        # Restore navigation FPS
        if self.detector:
            self.detector.set_fps(Config.NAV_FPS)

        if self.tts:
            self.tts.speak("Navigation mode.")

        if self.button:
            self.button.reset()

    # --------- Camera Helpers ------------------------------------
    def _get_camera(self):
        if not self.reader:
            return None
        cam = getattr(self.reader, "camera", None)
        if cam is None and hasattr(self.reader, "capture_fn"):
            fn = self.reader.capture_fn
            if hasattr(fn, "__self__"):
                cam = fn.__self__
        return cam

    def _reopen_camera(self):
        cam = self._get_camera()
        if cam:
            if hasattr(cam, "reopen"):
                try:
                    cam.reopen()
                except Exception as e:
                    print(f"[OCRModeManager] camera reopen note: {e}")
            elif hasattr(cam, "start"):
                try:
                    cam.start()
                except Exception as e:
                    print(f"[OCRModeManager] camera start note: {e}")

    def _release_camera(self):
        cam = self._get_camera()
        if cam:
            if hasattr(cam, "release"):
                try:
                    cam.release()
                except Exception as e:
                    print(f"[OCRModeManager] camera release note: {e}")
            elif hasattr(cam, "close"):
                try:
                    cam.close()
                except Exception as e:
                    print(f"[OCRModeManager] camera close note: {e}")
            elif hasattr(cam, "stop"):
                try:
                    cam.stop()
                except Exception as e:
                    print(f"[OCRModeManager] camera stop note: {e}")
