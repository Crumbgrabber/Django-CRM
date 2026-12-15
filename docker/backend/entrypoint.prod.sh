#!/bin/bash
# Production start: wait for Postgres, migrate, collectstatic, serve with gunicorn.
set -e
until python -c "import socket,os;socket.create_connection((os.environ['DBHOST'],int(os.environ['DBPORT'])),2)" 2>/dev/null; do
  echo "waiting for PostgreSQL..."; sleep 1
done
python manage.py migrate --noinput
python manage.py create_default_admin
python manage.py collectstatic --noinput
exec gunicorn crm.wsgi:application --bind 0.0.0.0:8000 --workers 3 --threads 4 --timeout 60 --access-logfile -
