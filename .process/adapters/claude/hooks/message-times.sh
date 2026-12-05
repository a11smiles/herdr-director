#!/usr/bin/env bash
d=${0%/*}; [ "$d" = "$0" ] && d=.; "$BASH" "$d/launch.sh" message-times block || exit 2
