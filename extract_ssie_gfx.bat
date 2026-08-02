@echo off
setlocal
rem ---------------------------------------------------------------------------
rem  Extract every known graphic from Sensible Soccer International Edition.
rem
rem  jagfx itself knows nothing about this game - every offset, width, format
rem  and palette below is passed in on the command line, so this file doubles
rem  as the documentation of what lives where in the cartridge.
rem
rem  Layout it expects:
rem      roms\Sensible Soccer International Edition (1995).jag
rem      .venv\Scripts\python.exe      (falls back to python on PATH)
rem  Everything is written under output\.
rem ---------------------------------------------------------------------------

set "HERE=%~dp0"
set "ROM=%HERE%roms\Sensible Soccer International Edition (1995).jag"
set "OUT=%HERE%output"
set "JAGFX=%HERE%jagfx.py"

rem Cartridge images are mapped at $800000; @ADDR offsets are resolved through
rem this, so the numbers below match the addresses in the game's own code.
set "BASE=--base 0x800000"

rem The game keeps two 256-entry CRY palettes and copies whichever the current
rem screen needs into the hardware CLUT at $F00400. They differ in what slots
rem 8-31 hold: in-game those are the grass ramp, on the team screen they are
rem hair and skin ramps - which is why the portraits come out olive under the
rem wrong one.
rem   DRAM $1a8e2 -> file 0x6fa42   in-game (pitch, players, menus)
rem   DRAM $1a4e2 -> file 0x6f642   team / player screen (kits and faces)
set "CLUT=--clut 0x6fa42 --clut-format cry16"
set "CLUTTEAM=--clut 0x6f642 --clut-format cry16"

rem The pitch is different again. Each of the seven surface types has its own
rem 16-entry ramp, and the tile that uses it is indexed into its own band:
rem tile 0 uses 16-31, tile 1 uses 32-47, and so on up to 112-127. The seven
rem ramps sit back to back at DRAM $1ad08 (file 0x6fe68), so reading a 256-entry
rem CLUT from 32 bytes earlier lands all of them on the right indices at once.
rem These ones are RGB16, not CRY.
set "CLUTPITCH=--clut 0x6fe48 --clut-format rgb16"

rem 8bpp assets are written as palette PNGs so the original index values are
rem preserved exactly. Index 0 keeps its palette colour rather than being made
rem transparent; add --transparent 0 here if you want it knocked out instead.
set "IDX=--indexed"

set "PY=%HERE%.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

rem NB: no parenthesised blocks anywhere below - the ROM filename contains
rem "(1995)" and cmd expands variables before matching brackets, so a closing
rem paren inside the path would terminate the block early.
if not exist "%ROM%" goto :missing

if not exist "%OUT%" mkdir "%OUT%"
if not exist "%OUT%\screens" mkdir "%OUT%\screens"
if not exist "%OUT%\pitch" mkdir "%OUT%\pitch"
if not exist "%OUT%\lzj" mkdir "%OUT%\lzj"
if not exist "%OUT%\palette" mkdir "%OUT%\palette"

echo.
echo === Uncompressed screens ===================================================
rem Bounds come from the engine's own blitter calls: back.cry and the team photo
rem are 0x28000 bytes each (320x256 at 16bpp), renlogo is 320x200 blitted as
rem 0x140 x 0xC8. These are true 16bpp, so they stay RGB.
"%PY%" "%JAGFX%" %BASE% extract "%ROM%" @0x8ca508 -f cry16 -w 320 -H 256 -o "%OUT%\screens\back_cry.png"
"%PY%" "%JAGFX%" %BASE% extract "%ROM%" @0x8f2508 -f cry16 -w 320 -H 256 -o "%OUT%\screens\team_photo_cry.png"
"%PY%" "%JAGFX%" %BASE% extract "%ROM%" @0x91a508 -f rgb16 -w 320 -H 200 -o "%OUT%\screens\renegade_logo_rgb.png"
"%PY%" "%JAGFX%" %BASE% extract "%ROM%" @0x886da8 -f cry16 -w 320 -H 87  -o "%OUT%\screens\cry_block.png"

echo.
echo === Pitch tiles (grass.256) ================================================
rem A 320x256 8bpp sheet of 64x64 tiles. The sheet has its own description
rem painted into it: "grafs for pitch (grass) / 64*64 block (rept) /
rem 16 colour (16-31)". The engine picks one of seven by pitch type; those
rem seven are the first seven cells of the grid.
"%PY%" "%JAGFX%" %BASE% extract "%ROM%" @0x8b6508 -f pal8 -w 320 -H 256 %CLUTPITCH% --indexed -o "%OUT%\pitch\grass_sheet.png"
"%PY%" "%JAGFX%" %BASE% tiles   "%ROM%" @0x8b6508 -f pal8 -w 64 -H 64 --sheet-width 320 -n 7 %CLUTPITCH% --indexed --split "%OUT%\pitch"

echo.
echo === LZJ packed banks =======================================================
rem Nine streams, one per .lzj file named in the ROM's leftover build strings.
rem Each unpacks to exactly 81920 bytes = 320x256 at 8bpp.
call :lzj 0x8947c0 font_and_icons    "%CLUT%"
call :lzj 0x8993d8 flags_goal_pitch  "%CLUT%"
call :lzj 0x89d0b0 referee_and_icons "%CLUT%"
call :lzj 0x8a02e8 player_frames     "%CLUT%"
call :lzj 0x8a35c0 title_logo        "%CLUT%"
call :lzj 0x8a7840 kit_graphics      "%CLUTTEAM%"
call :lzj 0x8ac828 sprites_1         "%CLUT%"
call :lzj 0x8afb58 sprites_2         "%CLUT%"
call :lzj 0x8b2fe0 sprites_3         "%CLUT%"

echo.
echo === Cut-outs ===============================================================
rem Player animation frames on a 16x16 grid, one PNG each.
echo   sprite_frames
"%PY%" "%JAGFX%" %BASE% tiles "%ROM%" @0x8ac828 -c lz-bits -f pal8 -w 16 -H 16 --sheet-width 320 -n 320 %CLUT% %IDX% --skip-blank --split "%OUT%\lzj\frames"

echo.
echo === Palettes ===============================================================
rem Swatch grids to look at, plus Paint.NET .txt palettes to load in an editor.
"%PY%" "%JAGFX%" %BASE% clut "%ROM%" --offset 0x6fa42 -f cry16 -o "%OUT%\palette\clut_6FA42_ingame.png"
"%PY%" "%JAGFX%" %BASE% clut "%ROM%" --offset 0x6fa42 -f cry16 -o "%OUT%\palette\clut_6FA42_ingame.txt"
"%PY%" "%JAGFX%" %BASE% clut "%ROM%" --offset 0x6f642 -f cry16 -o "%OUT%\palette\clut_6F642_team.png"
"%PY%" "%JAGFX%" %BASE% clut "%ROM%" --offset 0x6f642 -f cry16 -o "%OUT%\palette\clut_6F642_team.txt"
"%PY%" "%JAGFX%" %BASE% clut "%ROM%" --offset 0x6fe48 -f rgb16 -o "%OUT%\palette\clut_6FE48_pitch.png"
"%PY%" "%JAGFX%" %BASE% clut "%ROM%" --offset 0x6fe48 -f rgb16 -o "%OUT%\palette\clut_6FE48_pitch.txt"

echo.
echo === Sweep check ============================================================
rem Not needed for the extraction above - this just re-derives the nine stream
rem offsets from scratch, to confirm nothing has been missed.
"%PY%" "%JAGFX%" %BASE% streams "%ROM%" --start 0x86000 --end 0xb7000 --align 8 --limit 0x14000 --min-output 0x8000 --quiet

echo.
echo Done. Output is in %OUT%
exit /b 0

:missing
echo ERROR: ROM not found:
echo   %ROM%
exit /b 1

rem ---------------------------------------------------------------------------
:lzj
rem  %1 = cartridge address of the packed stream, %2 = output name,
rem  %~3 = the palette options to use for it.
rem  The @ makes %1 a CPU address resolved through --base; without it the
rem  number is taken as a file offset, which for $8xxxxx lands past the end of
rem  the image and silently yields a blank picture.
echo   %2
"%PY%" "%JAGFX%" %BASE% extract "%ROM%" @%1 -c lz-bits -f pal8 -w 320 -H 256 %~3 %IDX% -o "%OUT%\lzj\%2.png"
exit /b 0
