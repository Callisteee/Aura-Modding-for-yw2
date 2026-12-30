@echo off
cd /d "%~dp0"
title Aura Yo-kai
echo.
echo   AURA YO-KAI
echo   Give an aura to any Yo-kai in Yo-kai Watch 2
echo.
echo   HOW TO USE
echo     1. Choose the Yo-kai .xc file   (example: y152000_p00.xc)
echo     2. Choose the .fa file          (yw2_a.fa)
echo     3. Pick the aura color
echo     4. Set the aura size            (50%% to 200%%)
echo     5. Set the aura opacity         (5%% to 200%%, original: 70%%)
echo     6. Choose the output:
echo          - Modified .fa          the aura is installed into your .fa
echo          - Modified files only   you get just the changed files
echo     7. Click the button at the bottom
echo.
echo   MODIFIED .FA
echo     - The .xc and its aura are installed directly into your .fa
echo     - The original .fa is kept next to it as yw2_a.fa.bak
echo     - To undo everything: delete yw2_a.fa and rename the .bak
echo     - About 1 GB of free space is needed
echo.
echo   MODIFIED FILES ONLY
echo     - Your .fa is only read, never changed
echo     - The files go into the "Modified files" folder, next to this program
echo     - They keep the game's folders, so you know where they go in the .fa
echo     - If you use another .fa, a new folder is made ("Modified files 2"...)
echo.
echo   Do it again with other Yo-kai: the auras add up in both cases.
echo.
echo   COMPATIBLE GAMES
echo     - Yo-kai Watch 2: Psychic Specters (Europe)   tested
echo.
echo   MAY WORK, NOT TESTED
echo     - Yo-kai Watch 2: Psychic Specters (America)
echo     - Yo-kai Watch 2: Bony Spirits     (Europe, America)
echo     - Yo-kai Watch 2: Fleshy Souls     (Europe, America)
echo     - Yo-kai Watch 2: Ganso, Honke, Shin'uchi (Japan)
echo.
echo   NOT COMPATIBLE
echo     - Any other Yo-kai Watch game (1, 3, Blasters, Blasters 2...)
echo     - Game files other than the .fa (.cia, .3ds, .cxi...)
echo.
python -c "import sys, tkinter; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if errorlevel 1 (
    echo   Python is missing or too old.
    echo   Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH", then run this file again.
    echo   Press any key to close...
    pause >nul
    exit /b 1
)
python -c "import numpy" >nul 2>nul
if errorlevel 1 (
    echo   First launch: installing numpy...
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo   Installation failed. Check your Internet connection, then run this file again.
        echo   Press any key to close...
        pause >nul
        exit /b 1
    )
)
echo   Keep this window open while you use the program.
python aura_yokai.py %1
if errorlevel 1 (
    echo   Press any key to close...
    pause >nul
)
