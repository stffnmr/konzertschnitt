#!/usr/bin/env bash
# Konzertschnitt starten – auch von einer externen Platte auf einem anderen Rechner.
#   ./starten.sh [projekt.json]
# Der Code liegt hier (neben diesem Skript), die Python-Umgebung auf dem
# jeweiligen Rechner (~/.cache/konzertschnitt-venv) – eine venv auf der Platte
# hinge an Einhängepfad und Python-Version des Rechners, auf dem sie entstand.
# Beim ersten Start wird sie eingerichtet (Internet nötig, ein paar Minuten).
set -euo pipefail
CODE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
VENV="${KONZERTSCHNITT_VENV:-${XDG_CACHE_HOME:-$HOME/.cache}/konzertschnitt-venv}"

# Systempakete, die pip nicht liefern kann
fehlt=()
command -v ffmpeg >/dev/null || fehlt+=(ffmpeg)
command -v ffprobe >/dev/null || fehlt+=(ffmpeg)
python3 -c 'import ctypes.util, sys; sys.exit(0 if ctypes.util.find_library("mpv") else 1)' \
  || fehlt+=("libmpv2")
python3 -c 'import ctypes.util, sys; sys.exit(0 if ctypes.util.find_library("xcb-cursor") else 1)' \
  || fehlt+=(libxcb-cursor0)
python3 -c 'import venv, ensurepip' 2>/dev/null || fehlt+=(python3-venv)
if ((${#fehlt[@]})); then
  echo "Es fehlen Systempakete. Bitte einmal installieren:"
  echo "  sudo apt install $(printf '%s\n' "${fehlt[@]}" | sort -u | tr '\n' ' ')"
  echo "(Ubuntu 22.04 / Mint 21: libmpv1 statt libmpv2)"
  exit 1
fi

# Python-Umgebung auf diesem Rechner (Abhängigkeiten wie in pyproject.toml)
if ! "$VENV/bin/python" -c 'import numpy, scipy, PySide6, mpv' 2>/dev/null; then
  echo "Richte die Python-Umgebung ein (einmalig) in $VENV …"
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install -q --upgrade pip
  "$VENV/bin/pip" install -q numpy scipy PySide6-Essentials mpv
fi

export PYTHONPATH="$CODE${PYTHONPATH:+:$PYTHONPATH}"
exec "$VENV/bin/python" -m konzertschnitt.cli gui "$@"
