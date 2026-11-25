import threading
import time

from ..config import Config


class OCRButtonController:
    """
    Dedicated OCR Button Controller.
    Counts sequential clicks (1 to 4) and dispatches callback with the click number.
    Resets _click_count to 0 after inactivity cooldown.
    """

    def __init__(self, pin=Config.OCR_BUTTON_PIN, callback=None, on_click=None,
                 bounce_time=Config.OCR_BUTTON_BOUNCE_TIME,
                 cooldown=Config.OCR_CAPTURE_COOLDOWN):
        self.pin = pin
        self.callback = callback or on_click
        self.bounce_time = bounce_time
        self.cooldown = cooldown
        self._click_count = 0
        self._timer = None
        self._lock = threading.Lock()

        try:
            from gpiozero import Button
            self.btn = Button(pin, pull_up=True, bounce_time=self.bounce_time)
            self.btn.when_pressed = self._on_press
        except Exception as e:
            self.btn = None
            print(f"[ocr_button] GPIO unavailable ({e}); use .trigger() for testing")

    @property
    def on_click(self):
        return self.callback

    @on_click.setter
    def on_click(self, cb):
        self.callback = cb

    def _on_press(self):
        with self._lock:
            if self._click_count >= 4:
                self._click_count = 1
            else:
                self._click_count += 1
            current = self._click_count
            self._schedule_reset()

        self._fire(current)

    def _schedule_reset(self):
        if self._timer and self._timer.is_alive():
            self._timer.cancel()
        if self.cooldown and self.cooldown > 0:
            self._timer = threading.Timer(self.cooldown, self._on_timeout)
            self._timer.daemon = True
            self._timer.start()

    def _on_timeout(self):
        with self._lock:
            self._click_count = 0

    def _fire(self, click_num):
        if self.callback:
            try:
                self.callback(click_num)
            except Exception as e:
                print(f"[ocr_button] callback error: {e}")

    def trigger(self, n=None):
        """
        Manual trigger for testing without GPIO.
        If n is given, sets _click_count to n and fires callback(n).
        If n is None, increments sequential count (1..4) and fires callback.
        """
        with self._lock:
            if n is not None:
                self._click_count = n
            else:
                if self._click_count >= 4:
                    self._click_count = 1
                else:
                    self._click_count += 1
            current = self._click_count
            self._schedule_reset()

        self._fire(current)

    def reset(self):
        with self._lock:
            if self._timer and self._timer.is_alive():
                self._timer.cancel()
            self._click_count = 0
