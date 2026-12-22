@echo off
rem Builds tools\sh\msvc\sh3emu.dll for navbox.py. Run it in a "x64 Native Tools Command Prompt".
cd /d %~dp0
cl /nologo /O2 /std:c11 /LD /DSH3EMU_LIB /D_CRT_SECURE_NO_WARNINGS /D_CRT_NONSTDC_NO_WARNINGS /I. ..\sh3emu.c /Fe:sh3emu.dll /link /DEF:sh3emu.def
