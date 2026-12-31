#!/bin/sh
# eph-broker on the PATH of the host. It looks at the config that the service has (eph-broker.service).
: "${BROKER_CONFIG_DIR:=/etc/eph-broker}"
export BROKER_CONFIG_DIR
exec /usr/bin/python3 /opt/eph-broker/tools/eph-broker "$@"
