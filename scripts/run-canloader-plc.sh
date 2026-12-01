#!/usr/bin/env sh
set -eu

CANLOADER_JAR="${CANLOADER_JAR:-Canloader-1.5-SNAPSHOT.jar}"
CANLOADER_JAVA="${CANLOADER_JAVA:-java}"

export CANLOADER_TRANSPORT="${CANLOADER_TRANSPORT:-plc-gateway}"
export CANLOADER_PLC_HOST="${CANLOADER_PLC_HOST:-127.0.0.1}"
export CANLOADER_PLC_PORT="${CANLOADER_PLC_PORT:-40500}"
export CANLOADER_STORAGE_DIR="${CANLOADER_STORAGE_DIR:-/opt/plcnext/data/canloader}"

exec "$CANLOADER_JAVA" \
    -Xms8m \
    -Xmx64m \
    -XX:+UseSerialGC \
    -XX:TieredStopAtLevel=1 \
    -Dcanloader.transport="$CANLOADER_TRANSPORT" \
    -Dcanloader.plc.host="$CANLOADER_PLC_HOST" \
    -Dcanloader.plc.port="$CANLOADER_PLC_PORT" \
    -Dcanloader.storage.dir="$CANLOADER_STORAGE_DIR" \
    -jar "$CANLOADER_JAR" \
    -m can
