#!/bin/sh
set -e
export FLASK_APP=wsgi:app
flask db upgrade -d migrations   # apply pending migrations before serving
exec "$@"
