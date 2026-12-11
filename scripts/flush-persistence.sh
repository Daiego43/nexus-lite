#!/usr/bin/env bash
set -euo pipefail

if [[ ${1:-} == --help && $# == 1 ]]; then
    printf '%s\n' 'Stop the Nexus Lite backend, then run: scripts/flush-persistence.sh --yes'
    printf '%s\n' 'Deletes the local mission checkpoint and robot telemetry. Keep both database containers running.'
    exit 0
fi

if [[ ${1:-} != --yes || $# != 1 ]]; then
    printf '%s\n' 'Pass --yes to delete the local Nexus Lite data, or --help for usage.' >&2
    exit 2
fi

cd "$(dirname "${BASH_SOURCE[0]}")/.."

docker compose exec -T influxdb influx ping >/dev/null

# Clear the checkpoint first so it never references deleted telemetry.
docker compose exec -T mongodb mongosh nexus --quiet --eval '
    const result = db.missions.deleteOne({_id: "factory"});
    if (!result.acknowledged) quit(1);
    print("MongoDB checkpoints deleted: " + result.deletedCount);
'

docker compose exec -T influxdb sh -ec '
    influx delete \
        --org "${DOCKER_INFLUXDB_INIT_ORG}" \
        --bucket "${DOCKER_INFLUXDB_INIT_BUCKET}" \
        --token "${DOCKER_INFLUXDB_INIT_ADMIN_TOKEN}" \
        --start 1970-01-01T00:00:00Z \
        --stop 2262-04-11T23:47:16Z \
        --predicate "_measurement=robot_state"
'

printf '%s\n' 'InfluxDB robot telemetry deleted.'
