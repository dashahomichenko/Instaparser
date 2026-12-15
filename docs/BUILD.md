# Building Instaparser.exe

This turns the project into a normal Windows program that someone opens with a double-click, without
installing Python. The tool that does it is **PyInstaller**. It copies Python, every library and the
code into one folder next to an `Instaparser.exe` that starts them.

> **Not tested yet.** The steps below follow the PyInstaller and NiceGUI instructions and what this
> project needs, but the build itself hasn't been run on this project. Do a test run on your own
> computer before you send anything, and if something fails, look at "If something goes wrong" below.

---

## 1. What you need (once)

- Python 3.12 with the project's libraries, the same as for running the app:

  ```powershell
  py -3.12 -m pip install -r requirements.txt
  ```
- PyInstaller:

  ```powershell
  py -3.12 -m pip install pyinstaller
  ```

## 2. Build

Open PowerShell **in the project folder**. First find where NiceGUI is installed (its web files must
be copied in):

```powershell
$ng = py -3.12 -c "import nicegui, os; print(os.path.dirname(nicegui.__file__))"
```

Then build:

```powershell
py -3.12 -m PyInstaller app.py --name Instaparser --windowed --onedir --noconfirm --clean --add-data "$ng;nicegui" --collect-all pymorphy3 --collect-all pymorphy3_dicts_uk --copy-metadata pymorphy3_dicts_uk --collect-data wordcloud --collect-data docx
```

It takes a few minutes. The result is the folder **`dist\Instaparser\`** with `Instaparser.exe` inside.
PyInstaller also leaves a `build\` folder and an `Instaparser.spec` file. Neither is needed for sending,
and git already ignores them (§5).

### What each option means

| Option | Why |
|---|---|
| `app.py` | the file the program starts from |
| `--name Instaparser` | the name of the .exe and the folder |
| `--windowed` | no black console window behind the app. Messages go to `instaparser_log.txt` next to the .exe instead (see `app.py`) |
| `--onedir` | a folder with the .exe and its files. It starts in a few seconds. (`--onefile` makes one big .exe, but it unpacks itself on *every* start, which is much slower for an app this size) |
| `--noconfirm --clean` | replace the previous build without asking, and start from scratch |
| `--add-data "$ng;nicegui"` | NiceGUI's web files (HTML, JavaScript, styles). PyInstaller only follows Python imports, so it would miss them |
| `--collect-all pymorphy3`, `--collect-all pymorphy3_dicts_uk` | the Ukrainian dictionary (data files) and the modules pymorphy3 loads by name |
| `--copy-metadata pymorphy3_dicts_uk` | pymorphy3 *finds* its dictionary through the package's metadata ("entry points"), so the metadata must be copied too, or lemmas silently stop working |
| `--collect-data wordcloud` | wordcloud reads its own stop-word file and font when it is imported. Without them the app crashes on start |
| `--collect-data docx` | python-docx's empty Word template, used for every Word/PDF report |

Libraries that need no option: pywebview, Playwright (it ships its own PyInstaller rules), pandas,
numpy, networkx, matplotlib, openpyxl and the Windows parts of docx2pdf. PyInstaller already knows them.

## 3. Test it before sending

1. Run `dist\Instaparser\Instaparser.exe`. The window should open on the Sign in page.
2. Click **Skip and continue anonymously**.
3. On Home, load **Sample data**. Then open Profiles, Text analysis (the word list must show base
   forms like «смачний», which proves the dictionary was included), BM25 search, Mention graph and
   Audience.
4. Export the sample profile to Word. That proves the docx template was included.
5. Close the app. Next to the .exe you should now see `gui_state.json` (and `exports\` if you
   exported).

**Test on a second computer if you can**, or at least in a fresh folder, because your own computer
has Python installed and can hide a missing file.

## 4. Send it to your teacher

1. Right-click `dist\Instaparser` → **Compress to ZIP file**.
2. Upload the zip to Google Drive or OneDrive and send the link. Email won't take a file this big.
   Check the size after building: probably a few hundred MB.
3. Tell your teacher:
   - unzip the whole folder first (don't run it from inside the zip), then open `Instaparser.exe`;
   - Windows may say "Windows protected your PC" because the program isn't signed. Click
     **More info → Run anyway**;
   - click **Skip and continue anonymously**, then **Sample data** on Home to see every page.

### What your teacher's copy has and doesn't have

| | |
|---|---|
| ✅ every page, sample data, all analysis and exports | the code and libraries are inside |
| ❌ your sign-ins | `instagram_session.json` and `threads_browser_profile\` are not in the build |
| ❌ your collected data | it lives in your PostgreSQL, not in the program. The teacher's copy starts empty. With **Connect** in the sidebar, it can create its own database (Docker, or a 24 MB download after asking) |
| ⚠️ PDF export | needs Microsoft Word on that computer |
| ⚠️ Threads collection | needs Edge or Chrome (every Windows 10/11 has Edge) |
| ⚠️ desktop window | needs Microsoft Edge WebView2, which Windows 10/11 already has |

Where the program saves its files: in the **same folder as `Instaparser.exe`** (settings, exports,
photos, search cache, the portable database). [core/paths.py](../core/paths.py) does this. Without
it, the code would look for those files inside PyInstaller's temporary unpack folder.

## 5. The build stays out of git

`build\`, `dist\`, `Instaparser.spec` and `instaparser_log.txt` are generated and large, so they are
already listed in `.gitignore`. Rebuild them any time with the command in §2.

## 6. If something goes wrong

The window doesn't open, or closes at once: open `instaparser_log.txt` next to the .exe. The last
lines name the problem.

| Message in the log | Fix: add this option and build again |
|---|---|
| `No module named 'xyz'` | `--hidden-import xyz` |
| `FileNotFoundError` with a path inside a library (`...\_internal\somelib\...`) | `--collect-data somelib` |
| pymorphy3 says it can't find a dictionary | check that `--copy-metadata pymorphy3_dicts_uk` is in the command |

To see errors live instead, build once **without** `--windowed`. Then a console window stays open
beside the app and prints every message.
