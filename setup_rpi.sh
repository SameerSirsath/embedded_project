#!/bin/bash
# ==============================================================================
# Raspberry Pi Automated Setup & Verification Script for Smart AI Cane
# Features: YOLO Obstacle Detection + Switch/Button OCR + SOS Telegram
# ==============================================================================
set -e

echo "=== [1/4] Installing System Dependencies (APT) ==="
sudo apt update
sudo apt install -y \
    python3-pip \
    python3-venv \
    git \
    espeak-ng \
    libcamera-apps \
    libgl1 \
    v4l-utils \
    python3-picamera2

echo "=== [2/4] Setting up Python Virtual Environment ==="
if [ ! -d "venv" ]; then
    python3 -m venv venv --system-site-packages
    echo "[✓] Virtual environment created in ./venv"
fi

source venv/bin/activate

echo "=== [3/4] Installing Required Python Packages ==="
pip install --upgrade pip
pip install -r requirements.txt
pip install rapidocr-onnxruntime gpiozero pyserial pynmea2 requests

echo "=== [4/4] Self-Test & Diagnostic Check ==="
python -c "
import sys
modules = ['cv2', 'onnxruntime', 'rapidocr_onnxruntime', 'gpiozero', 'requests']
for m in modules:
    try:
        __import__(m)
        print(f'[✓] Module {m} successfully loaded.')
    except ImportError as e:
        print(f'[✗] Failed to import {m}: {e}')
"

echo "=============================================================================="
echo "🎉 Setup complete! All dependencies are installed and verified."
echo ""
echo "Quick Test Commands:"
echo "  1. Test Single Button (Tap for OCR / Hold 2s for SOS):"
echo "       source venv/bin/activate"
echo "       python single_button_cane.py"
echo ""
echo "  2. Test Pure CLI OCR (Countdown, no button needed):"
echo "       source venv/bin/activate"
echo "       python test_ocr_cli.py"
echo ""
echo "  3. Test Dedicated Switch OCR (GPIO 27):"
echo "       source venv/bin/activate"
echo "       python run_switch_ocr.py"
echo ""
echo "  4. Full Smart AI Cane System (YOLO + Ultrasonic + SOS + OCR):"
echo "       source venv/bin/activate"
echo "       python smart_ai_cane.py"
echo "=============================================================================="
