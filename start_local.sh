#!/usr/bin/env bash
# DataNaut portal - start on this computer (macOS / Linux): bash start_local.sh
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Creating the Python environment (first time only)..."
  python3 -m venv .venv
fi
source .venv/bin/activate
echo "Installing / updating packages..."
python -m pip install -q --upgrade pip
pip install -q -r requirements.txt
if [ ! -f .env ]; then
  printf 'DJANGO_DEBUG=1\nADMIN_REQUIRE_2FA=0\n' > .env
  echo "Created .env with local settings."
fi
python manage.py migrate
python manage.py setup_local
echo
echo "Open http://127.0.0.1:8000/en/portal/login/  (Ctrl+C stops the portal)"
( sleep 4; (command -v open >/dev/null && open http://127.0.0.1:8000/en/portal/login/) || (command -v xdg-open >/dev/null && xdg-open http://127.0.0.1:8000/en/portal/login/) || true ) &
python manage.py runserver 127.0.0.1:8000
