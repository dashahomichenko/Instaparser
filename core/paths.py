"""
Where the app keeps its files (sign-ins, settings, exports, photos, search cache, local database).

Run from source, that is the project folder. Built into an .exe, the code is unpacked to a temporary
folder that is deleted when the app closes, so everything is kept next to the .exe instead.
"""
import os
import sys

if getattr(sys, "frozen", False):  # set by PyInstaller in the built .exe
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
