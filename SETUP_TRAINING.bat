@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title UnknowCornbot - Real LoRA Training Setup

echo This installs a separate, real model-training environment.
echo It may download several gigabytes. The Bot itself does not need it.
echo.

where nvidia-smi.exe >nul 2>nul
if errorlevel 1 (
  echo No NVIDIA driver was detected. Llama 3.2 3B training is not enabled on CPU by default.
  echo Install a supported NVIDIA GPU driver before continuing.
  pause
  exit /b 1
)

where py.exe >nul 2>nul
if errorlevel 1 (
  echo Python Launcher was not found.
  echo Install 64-bit Python 3.11 from https://www.python.org/downloads/windows/
  echo During setup, enable "Install launcher for all users".
  pause
  exit /b 1
)

py -3.11 -c "import sys; print(sys.version)" >nul 2>nul
if errorlevel 1 (
  echo 64-bit Python 3.11 was not found.
  echo Install it from https://www.python.org/downloads/windows/ and run this file again.
  pause
  exit /b 1
)

echo Training environment: %CD%\data\training-venv
choice /C YN /N /M "Download and install the CUDA training packages now? [Y/N] "
if errorlevel 2 exit /b 0

if not exist "data" mkdir "data"
if not exist "data\training-venv\Scripts\python.exe" (
  py -3.11 -m venv "data\training-venv"
  if errorlevel 1 goto failed
)

"data\training-venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto failed

echo Installing CUDA 12.8 PyTorch. A recent NVIDIA driver is required.
"data\training-venv\Scripts\python.exe" -m pip install torch==2.7.1 --index-url https://download.pytorch.org/whl/cu128
if errorlevel 1 goto failed

"data\training-venv\Scripts\python.exe" -m pip install -r requirements-train.txt
if errorlevel 1 goto failed

"data\training-venv\Scripts\python.exe" -c "import torch,transformers,peft,accelerate; assert torch.cuda.is_available(), 'CUDA is not available to PyTorch'; print('CUDA ready:', torch.cuda.get_device_name(0))"
if errorlevel 1 goto failed

echo.
echo Real LoRA training dependencies are ready.
echo Restart UnknowCornbot, create a training snapshot, then click Start training.
echo For 4-bit QLoRA, install requirements-train-4bit.txt and set TRAINING_QUANTIZATION=4bit.
pause
exit /b 0

:failed
echo.
echo Training setup failed. No training job was marked completed.
echo Review the error above. The normal Bot remains usable.
pause
exit /b 1
