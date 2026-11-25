"""
================================================================================
  AUDIO & SPEECH SYNTHESIS DIAGNOSTIC TOOL
================================================================================
Run this tool to diagnose and test audio outputs and voice generation on Windows.
It tests both your built-in laptop speakers and any connected Bluetooth headphones.

Usage:
  python test_audio.py
================================================================================
"""

import os
import sys
import time

def run_diagnostics():
    print("=" * 70)
    print(" 🔊 AUDIO & VOICE SYNTHESIS DIAGNOSTIC")
    print("=" * 70)

    # 1. Test Windows System Chime
    if os.name == "nt":
        try:
            import winsound
            print("\n[1/3] Testing Windows System Chime...")
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
            print("  [OK] System chime command executed.")
        except Exception as e:
            print(f"  [!] Winsound chime error: {e}")

    # 2. Test SAPI Speech Synthesizer & Audio Outputs
    if os.name == "nt":
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            print("\n[2/3] Initializing Windows SAPI.SpVoice...")
            sapi = win32com.client.Dispatch("SAPI.SpVoice")
            sapi.Volume = 100
            sapi.Rate = 0

            # List voices
            voices = sapi.GetVoices()
            print(f"  [OK] Installed SAPI Voices ({voices.Count}):")
            for i in range(voices.Count):
                print(f"    - Voice [{i}]: {voices.Item(i).GetDescription()}")

            # List Audio Output Endpoints
            outputs = sapi.GetAudioOutputs()
            current_output = sapi.AudioOutput.GetDescription()
            print(f"\n  [OK] Detected Audio Output Devices ({outputs.Count}):")
            for i in range(outputs.Count):
                desc = outputs.Item(i).GetDescription()
                is_curr = (desc == current_output)
                print(f"    - Device [{i}]: {desc} {'<-- WINDOWS ACTIVE' if is_curr else ''}")

            # Test speaking through each detected audio output device
            print("\n[3/3] Testing speech output on each device...")
            for i in range(outputs.Count):
                desc = outputs.Item(i).GetDescription()
                print(f"\n  --> Activating Device [{i}]: {desc}")
                sapi.AudioOutput = outputs.Item(i)
                time.sleep(0.3)
                test_phrase = f"Testing audio on {desc}. If you can hear this, audio device {i} is working."
                print(f"      Speaking: \"{test_phrase}\"")
                sapi.Speak(test_phrase)
                time.sleep(0.5)

            print("\n" + "=" * 70)
            print(" [OK] All audio output tests completed successfully!")
            print("=" * 70)
            return

        except Exception as e:
            print(f"\n  [!] SAPI COM Error: {e}")

    # Fallback for Linux / pyttsx3
    try:
        import pyttsx3
        print("\nTesting pyttsx3 speech engine...")
        eng = pyttsx3.init()
        eng.setProperty("rate", 160)
        eng.setProperty("volume", 1.0)
        eng.say("Text to speech diagnostic test complete.")
        eng.runAndWait()
        print("  [OK] pyttsx3 spoke successfully.")
    except Exception as e:
        print(f"  [!] pyttsx3 error: {e}")

if __name__ == "__main__":
    run_diagnostics()
