#!/usr/bin/env bash
d=${0%/*}; [ "$d" = "$0" ] && d=.; "$BASH" "$d/launch.sh" brief-checked block || exit 2
