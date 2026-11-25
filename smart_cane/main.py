from .config import Config
from .core.mode_manager import ModeManager
from .core.ocr_mode_manager import OCRModeManager
from .hardware.button import ButtonController
from .hardware.ocr_button import OCRButtonController
from .hardware.camera import OpenCVCamera, PiCamera2Capture
from .services.audio import ReadingTTS
from .services.bookmarks import BookmarkStore
from .services.ocr_reader import PageReader


def make_camera():
    try:
        return PiCamera2Capture(Config.CAMERA_WIDTH,
                                Config.CAMERA_HEIGHT)
    except Exception:
        return OpenCVCamera(Config.CAMERA_INDEX,
                            Config.CAMERA_WIDTH,
                            Config.CAMERA_HEIGHT)


def init_ocr_subsystem(reader, tts, detector_controller=None, mode_manager=None):
    """
    Initializes dedicated 4-click button-driven OCR subsystem.
    Returns (ocr_manager, ocr_button).
    """
    ocr_button = OCRButtonController(
        pin         = Config.OCR_BUTTON_PIN,
        bounce_time = Config.OCR_BUTTON_BOUNCE_TIME,
        cooldown    = Config.OCR_CAPTURE_COOLDOWN,
    )
    ocr_manager = OCRModeManager(
        page_reader         = reader,
        tts                 = tts,
        button              = ocr_button,
        detector_controller = detector_controller,
        mode_manager        = mode_manager,
    )
    ocr_manager.start()
    return ocr_manager, ocr_button


def init_reader_subsystem(detector_controller=None, capture_fn=None):
    """
    Call once from smart_ai_cane.py at startup.
    Returns (mode_manager, tts).
    """
    tts = ReadingTTS(rate=Config.TTS_RATE, voice=Config.TTS_VOICE)

    if capture_fn is None:
        try:
            cam = make_camera()
            capture_fn = cam.capture
        except Exception as e:
            print(f"[reader] camera init note: {e}")
            capture_fn = lambda: None

    bookmarks       = BookmarkStore(Config.BOOKMARKS_PATH)
    reader          = PageReader(
        capture_fn   = capture_fn,
        engine       = Config.OCR_ENGINE,
        mode         = Config.OCR_MODE,
        burst_frames = Config.OCR_BURST_FRAMES,
        burst_delay  = Config.OCR_BURST_DELAY,
    )
    reader.bookmarks = bookmarks

    button = ButtonController(
        pin            = Config.BUTTON_PIN,
        long_press_sec = Config.BUTTON_LONG_PRESS_SEC,
        double_gap     = Config.BUTTON_DOUBLE_GAP,
    )

    manager = ModeManager(reader, tts, button, detector_controller)
    manager.start()
    tts.speak("Smart cane ready.")
    return manager, tts
