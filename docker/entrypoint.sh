#!/bin/sh
# Применяет миграции и запускает переданную команду.
# exec: процесс приложения становится PID 1 и сам получает SIGTERM,
# поэтому lifespan корректно останавливает фоновую задачу и клиентов.
set -eu

if [ "${RUN_MIGRATIONS:-true}" = "true" ]; then
    echo "Применяю миграции: alembic upgrade head"
    alembic upgrade head
fi

exec "$@"
