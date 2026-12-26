#!/usr/bin/env bash
# usage: render.sh FILE   prints FILE with the values from local.env
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f local.env ] || { echo "local.env is missing: cp local.env.example local.env, then fill it in" >&2; exit 1; }
# shellcheck disable=SC1091
. ./local.env
[ -d "${SERVICE_HOME:?}" ] || { echo "SERVICE_HOME=$SERVICE_HOME doesn't exist" >&2; exit 1; }
sed -e "s#/home/inference#$SERVICE_HOME#g" -e "s#gpu\.example\.com#${GPU_HOST:?}#g" "$1"
