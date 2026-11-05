@echo off
rem Lab only: lets the app see Aider as an agent with ACP.
if exist "%~dp0local-key.txt" set /p OPENROUTER_API_KEY=<"%~dp0local-key.txt"
set AIDER_MODEL=openrouter/deepseek/deepseek-v4.1-flash-1017
set AIDER_MODEL_2=openrouter/deepseek/deepseek-chat
set PYTHONIOENCODING=utf-8
"D:\pm-research\acp-lab\aider-env\venv\Scripts\python.exe" "D:\pm-research\acp-lab\gen\aider_adapter.py"
