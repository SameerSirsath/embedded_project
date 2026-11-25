import queue
import time
import numpy as np
import pytest

from smart_cane.config import Config
from smart_cane.hardware.ocr_button import OCRButtonController
from smart_cane.core.ocr_mode_manager import OCRModeManager


class FakeTTS:
    def __init__(self):
        self.spoken = []
        self.stopped_count = 0
        self.q = queue.Queue()

    def speak(self, text, interrupt=False):
        self.spoken.append(text)

    def stop(self):
        self.stopped_count += 1
        with self.q.mutex:
            self.q.queue.clear()

    def split(self, text):
        import re
        text = re.sub(r"\s+", " ", text).strip()
        return [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


class FakeCamera:
    def __init__(self):
        self.released = False
        self.reopened = False

    def release(self):
        self.released = True

    def reopen(self):
        self.reopened = True


class FakePageReader:
    def __init__(self, text="First sentence. Second sentence."):
        self.camera = FakeCamera()
        self.capture_fn = self.camera.release  # bound method to test __self__
        self.text = text
        self.grab_called = 0
        self.extract_called = 0

    def grab(self):
        self.grab_called += 1
        if self.text == "__CAPTURE_FAIL__":
            raise RuntimeError("Camera capture error")
        return np.zeros((100, 100, 3), dtype=np.uint8)

    def extract_text(self, img):
        self.extract_called += 1
        if self.text == "__OCR_FAIL__":
            raise RuntimeError("OCR engine error")
        return self.text

    def page_hash(self, img):
        return "fake_page_hash_123"


class FakeDetectorController:
    def __init__(self):
        self.target_fps = Config.NAV_FPS
        self.history = []

    def set_fps(self, fps):
        self.target_fps = fps
        self.history.append(fps)


# ==============================================================================
# 1. OCRButtonController Unit Tests
# ==============================================================================

def test_ocr_button_controller_trigger_n():
    """Verify trigger(n) for n = 1..4 fires callback with correct sequence."""
    received = []
    btn = OCRButtonController(pin=Config.OCR_BUTTON_PIN, callback=lambda n: received.append(n), cooldown=0)

    for n in range(1, 5):
        btn.trigger(n)

    assert received == [1, 2, 3, 4]


def test_ocr_button_controller_sequential_trigger():
    """Verify trigger() with no args advances sequentially 1..4 and wraps around."""
    received = []
    btn = OCRButtonController(pin=Config.OCR_BUTTON_PIN, callback=lambda n: received.append(n), cooldown=0)

    for _ in range(6):
        btn.trigger()

    assert received == [1, 2, 3, 4, 1, 2]


def test_ocr_button_controller_cooldown_reset():
    """Verify click counter resets to 0 after cooldown of inactivity."""
    received = []
    btn = OCRButtonController(pin=Config.OCR_BUTTON_PIN, callback=lambda n: received.append(n), cooldown=0.1)

    btn.trigger()  # click 1
    assert btn._click_count == 1

    time.sleep(0.18)  # wait for cooldown timer
    assert btn._click_count == 0

    btn.trigger()  # next click starts a fresh sequence from 1
    assert received == [1, 1]


def test_ocr_button_controller_reset_method():
    btn = OCRButtonController(pin=Config.OCR_BUTTON_PIN, cooldown=1.0)
    btn.trigger(3)
    assert btn._click_count == 3
    btn.reset()
    assert btn._click_count == 0


# ==============================================================================
# 2. OCRModeManager State Machine Tests
# ==============================================================================

def test_ocr_mode_manager_full_4_step_cycle():
    """
    Test complete 4-state workflow:
      NAVIGATION -> (1) -> OCR_ARMED
      OCR_ARMED  -> (2) -> OCR_READING
      OCR_READING -> (3) -> OCR_ARMED
      OCR_ARMED  -> (4) -> NAVIGATION
    """
    reader = FakePageReader(text="Emergency exit on left. Keep corridor clear.")
    tts = FakeTTS()
    btn = OCRButtonController(pin=Config.OCR_BUTTON_PIN, cooldown=0)
    detector = FakeDetectorController()

    mgr = OCRModeManager(reader, tts, btn, detector)
    mgr.start()

    assert mgr.state == "NAVIGATION"

    # Click 1: NAVIGATION -> OCR_ARMED
    btn.trigger(1)
    assert mgr.state == "OCR_ARMED"
    assert any("OCR ready" in msg for msg in tts.spoken)
    assert detector.target_fps == Config.OCR_PREVIEW_FPS

    # Click 2: OCR_ARMED -> OCR_READING
    btn.trigger(2)
    assert mgr.state == "OCR_READING"
    assert any("Reading." in msg for msg in tts.spoken)
    assert detector.target_fps == 0

    # Wait for reading thread to complete
    if mgr._reading_thread:
        mgr._reading_thread.join(timeout=2.0)

    assert reader.grab_called >= 1
    assert reader.extract_called >= 1
    assert any("Emergency exit on left." in msg for msg in tts.spoken)

    # Click 3: OCR_READING -> OCR_ARMED
    btn.trigger(3)
    assert mgr.state == "OCR_ARMED"
    assert any("Stopped. Press again to re-read." in msg for msg in tts.spoken)
    assert detector.target_fps == Config.OCR_PREVIEW_FPS

    # Click 4: OCR_ARMED -> NAVIGATION
    btn.trigger(4)
    assert mgr.state == "NAVIGATION"
    assert any("Navigation mode." in msg for msg in tts.spoken)
    assert detector.target_fps == Config.NAV_FPS
    assert reader.camera.released is True


def test_ocr_mode_manager_capture_failure():
    """Verify camera grab exception is handled cleanly and remains in OCR_ARMED."""
    reader = FakePageReader(text="__CAPTURE_FAIL__")
    tts = FakeTTS()
    btn = OCRButtonController(pin=Config.OCR_BUTTON_PIN, cooldown=0)
    detector = FakeDetectorController()

    mgr = OCRModeManager(reader, tts, btn, detector)
    mgr.start()

    btn.trigger(1)  # Armed
    btn.trigger(2)  # Reading

    if mgr._reading_thread:
        mgr._reading_thread.join(timeout=2.0)

    # Should fall back to OCR_ARMED with spoken warning
    assert mgr.state == "OCR_ARMED"
    assert any("couldn't capture" in msg for msg in tts.spoken)


def test_ocr_mode_manager_ocr_failure():
    """Verify OCR engine exception is handled cleanly and remains in OCR_ARMED."""
    reader = FakePageReader(text="__OCR_FAIL__")
    tts = FakeTTS()
    btn = OCRButtonController(pin=Config.OCR_BUTTON_PIN, cooldown=0)
    detector = FakeDetectorController()

    mgr = OCRModeManager(reader, tts, btn, detector)
    mgr.start()

    btn.trigger(1)
    btn.trigger(2)

    if mgr._reading_thread:
        mgr._reading_thread.join(timeout=2.0)

    assert mgr.state == "OCR_ARMED"
    assert any("OCR failed" in msg for msg in tts.spoken)


def test_ocr_mode_manager_empty_text():
    """Verify empty text detected results in helpful warning and stays armed."""
    reader = FakePageReader(text="   \n  ")
    tts = FakeTTS()
    btn = OCRButtonController(pin=Config.OCR_BUTTON_PIN, cooldown=0)
    detector = FakeDetectorController()

    mgr = OCRModeManager(reader, tts, btn, detector)
    mgr.start()

    btn.trigger(1)
    btn.trigger(2)

    if mgr._reading_thread:
        mgr._reading_thread.join(timeout=2.0)

    assert mgr.state == "OCR_ARMED"
    assert any("couldn't find any text" in msg for msg in tts.spoken)


def test_ocr_mode_manager_coordination_with_navigation_mode_manager():
    """Verify OCRModeManager informs navigation ModeManager to prevent FPS fighting."""
    class FakeNavModeManager:
        def __init__(self):
            self.mode = "navigation"

    nav_mgr = FakeNavModeManager()
    reader = FakePageReader()
    tts = FakeTTS()
    btn = OCRButtonController(pin=Config.OCR_BUTTON_PIN, cooldown=0)
    detector = FakeDetectorController()

    mgr = OCRModeManager(reader, tts, btn, detector, mode_manager=nav_mgr)
    mgr.start()

    btn.trigger(1)
    assert nav_mgr.mode == "ocr"

    btn.trigger(4)
    assert nav_mgr.mode == "navigation"
